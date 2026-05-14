"""
Multi-exchange data layer using CCXT (async).

Exposes:
  * `MarketData` — wraps multiple ccxt exchanges, with the primary as authoritative
    OHLCV source and the others as cross-confirmation. Falls back gracefully when
    an exchange is offline or rate-limited.
  * Free auxiliary endpoints:
      - Binance futures funding rate (no API key)
      - Binance futures open interest (no API key)
      - alternative.me Fear & Greed index
      - CoinGecko trending coins

All methods are async and safe to call concurrently. Exchange instances are
created lazily and reused for the process lifetime.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional, Tuple

import ccxt.async_support as ccxt_async
import httpx
import pandas as pd

from ..config import settings
from ..utils.logger import get_logger

log = get_logger("apex.data")


# Timeframe -> (seconds, ccxt-compatible string)
TF_SECONDS: Dict[str, int] = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "2h": 7200,
    "4h": 14400,
    "6h": 21600,
    "12h": 43200,
    "1d": 86400,
    "1w": 604800,
}


def normalize_tf(tf: str) -> str:
    """Accept friendly aliases like 'Daily', '1H', '1day'."""
    if not tf:
        return "1h"
    t = tf.strip().lower().replace("daily", "1d").replace("day", "1d").replace("hour", "h").replace("min", "m")
    return t


class MarketData:
    """
    Thin async wrapper over ccxt exchanges that emphasises resilience over
    completeness. Each public method tries the primary exchange first, then
    iterates through the configured extras until one succeeds.
    """

    def __init__(self) -> None:
        self._exchanges: Dict[str, Any] = {}
        self._exchange_order: List[str] = []
        self._ticker_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
        self._symbols_cache: Dict[str, Tuple[float, List[str]]] = {}
        self._lock = asyncio.Lock()
        self._http: Optional[httpx.AsyncClient] = None

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    async def start(self) -> None:
        async with self._lock:
            if self._exchanges:
                return
            order = [settings.primary_exchange] + [
                e for e in settings.extra_exchanges if e != settings.primary_exchange
            ]
            for name in order:
                try:
                    klass = getattr(ccxt_async, name)
                except AttributeError:
                    log.warning("Exchange %s not supported by ccxt, skipping.", name)
                    continue
                inst = klass({
                    "enableRateLimit": True,
                    "timeout": 20_000,
                    "options": {"defaultType": "future" if settings.use_futures and name in {"binance", "bybit", "okx"} else "spot"},
                })
                self._exchanges[name] = inst
                self._exchange_order.append(name)
            self._http = httpx.AsyncClient(timeout=settings.http_timeout_seconds, headers={
                "User-Agent": "ApexSignalEngine/1.0"
            })
            log.info("MarketData ready with exchanges=%s", self._exchange_order)

    async def close(self) -> None:
        async with self._lock:
            for name, inst in self._exchanges.items():
                try:
                    await inst.close()
                except Exception as exc:  # pragma: no cover
                    log.debug("close(%s) failed: %s", name, exc)
            self._exchanges.clear()
            self._exchange_order.clear()
            if self._http is not None:
                await self._http.aclose()
                self._http = None

    # ------------------------------------------------------------------ #
    # Symbols
    # ------------------------------------------------------------------ #
    async def top_symbols(self, limit: Optional[int] = None) -> List[str]:
        """
        Return top symbols by 24h quote volume on the primary exchange.

        Restricts to spot-style pairs quoted in `settings.quote_currency`.
        Result is cached for 60 seconds.
        """
        limit = limit or settings.top_symbols_limit
        cache_key = f"top:{settings.primary_exchange}:{settings.quote_currency}:{limit}"
        now = time.time()
        cached = self._symbols_cache.get(cache_key)
        if cached and (now - cached[0] < 60):
            return cached[1][:limit]

        # Manual whitelist overrides automatic discovery
        if settings.symbol_whitelist:
            symbols = [s if "/" in s else self._format_symbol(s) for s in settings.symbol_whitelist]
            self._symbols_cache[cache_key] = (now, symbols)
            return symbols[:limit]

        tickers = None
        for name in self._exchange_order:
            ex = self._exchanges.get(name)
            if ex is None:
                continue
            try:
                tickers = await ex.fetch_tickers()
                if tickers:
                    if name != settings.primary_exchange:
                        log.info("top_symbols: fell back to %s after %s failed", name, settings.primary_exchange)
                    break
            except Exception as exc:
                log.warning("fetch_tickers failed on %s: %s", name, exc)
                continue
        if not tickers:
            return []
        rows: List[Tuple[str, float]] = []
        for sym, t in tickers.items():
            if not sym.endswith(f"/{settings.quote_currency}") and not sym.endswith(
                f"/{settings.quote_currency}:USDT"
            ):
                continue
            qv = t.get("quoteVolume") or t.get("info", {}).get("quoteVolume") or 0.0
            try:
                rows.append((sym, float(qv)))
            except (TypeError, ValueError):
                continue
        rows.sort(key=lambda x: x[1], reverse=True)
        symbols = [s for s, _ in rows[: limit * 3]]  # keep some slack
        # Drop obvious leveraged tokens (UP/DOWN, BULL/BEAR)
        symbols = [s for s in symbols if not any(tok in s for tok in ("UP/", "DOWN/", "BULL", "BEAR"))]
        symbols = symbols[:limit]
        self._symbols_cache[cache_key] = (now, symbols)
        return symbols

    def _format_symbol(self, sym: str) -> str:
        sym = sym.upper().replace("-", "/")
        if "/" not in sym and sym.endswith(settings.quote_currency):
            base = sym[: -len(settings.quote_currency)]
            return f"{base}/{settings.quote_currency}"
        return sym

    # ------------------------------------------------------------------ #
    # OHLCV
    # ------------------------------------------------------------------ #
    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str = "1h",
        limit: int = 300,
        exchange: Optional[str] = None,
        *,
        since_ms: Optional[int] = None,
    ) -> Optional[pd.DataFrame]:
        """
        Fetch OHLCV from the requested exchange (or auto-fallback). Returns a
        DataFrame indexed by UTC timestamp with columns: open, high, low, close, volume.

        ``since_ms`` is the candle-open time in milliseconds (UTC), inclusive — used by
        backtests to page backward through shallow timeframes without changing live callers.
        """
        tf = normalize_tf(timeframe)
        order = [exchange] if exchange else self._exchange_order
        last_exc: Optional[Exception] = None
        for name in order:
            ex = self._exchanges.get(name)
            if ex is None:
                continue
            try:
                if not ex.has.get("fetchOHLCV", True):
                    continue
                raw = await ex.fetch_ohlcv(symbol, timeframe=tf, since=since_ms, limit=limit)
                if not raw or len(raw) < 30:
                    continue
                df = pd.DataFrame(raw, columns=["ts", "open", "high", "low", "close", "volume"])
                df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
                df = df.set_index("ts").astype(float)
                df = df[~df.index.duplicated(keep="last")].sort_index()
                return df
            except ccxt_async.BadSymbol:
                continue
            except Exception as exc:
                last_exc = exc
                log.debug(
                    "fetch_ohlcv(%s,%s,limit=%s,since_ms=%s) failed on %s: %s",
                    symbol,
                    tf,
                    limit,
                    since_ms,
                    name,
                    exc,
                )
                continue
        if last_exc is not None:
            log.debug("fetch_ohlcv: all exchanges failed for %s %s", symbol, tf)
        return None

    async def fetch_ticker(self, symbol: str) -> Optional[Dict[str, Any]]:
        for name in self._exchange_order:
            ex = self._exchanges.get(name)
            if ex is None:
                continue
            try:
                t = await ex.fetch_ticker(symbol)
                return t
            except Exception:
                continue
        return None

    # ------------------------------------------------------------------ #
    # Derivatives data (futures only, Binance public REST — no key needed)
    # ------------------------------------------------------------------ #
    async def funding_rate(self, symbol: str) -> Optional[float]:
        """Latest funding rate from Binance futures, e.g. for BTC/USDT."""
        if self._http is None:
            return None
        try:
            base, quote = symbol.split("/")
        except ValueError:
            return None
        binance_sym = f"{base}{quote}".replace(":USDT", "")
        url = f"https://fapi.binance.com/fapi/v1/premiumIndex?symbol={binance_sym}"
        try:
            r = await self._http.get(url)
            if r.status_code != 200:
                return None
            data = r.json()
            rate = data.get("lastFundingRate")
            return float(rate) if rate is not None else None
        except Exception:
            return None

    async def all_binance_usdt_funding_rates(self) -> List[Dict[str, Any]]:
        """
        All USDⓈ-M perpetual last funding rates in a single public request.

        Same universe Binance sorts in its app — not limited to our volume-scanned
        symbol list. Each row: ``symbol`` (ccxt-style ``BASE/USDT:USDT``), ``rate``.
        """
        if self._http is None:
            return []
        url = "https://fapi.binance.com/fapi/v1/premiumIndex"
        try:
            r = await self._http.get(url)
            if r.status_code != 200:
                return []
            data = r.json()
            if not isinstance(data, list):
                return []
        except Exception as exc:
            log.debug("all_binance_usdt_funding_rates failed: %s", exc)
            return []

        out: List[Dict[str, Any]] = []
        for row in data:
            if not isinstance(row, dict):
                continue
            bsym = row.get("symbol")
            fr = row.get("lastFundingRate")
            if not bsym or fr is None:
                continue
            if not str(bsym).endswith("USDT"):
                continue
            try:
                rate = float(fr)
            except (TypeError, ValueError):
                continue
            base = str(bsym)[:-4]  # strip USDT
            ccxt_sym = f"{base}/USDT:USDT"
            out.append({"symbol": ccxt_sym, "rate": rate})
        return out

    async def open_interest(self, symbol: str) -> Optional[float]:
        if self._http is None:
            return None
        try:
            base, quote = symbol.split("/")
        except ValueError:
            return None
        binance_sym = f"{base}{quote}".replace(":USDT", "")
        url = f"https://fapi.binance.com/fapi/v1/openInterest?symbol={binance_sym}"
        try:
            r = await self._http.get(url)
            if r.status_code != 200:
                return None
            data = r.json()
            return float(data.get("openInterest", 0.0))
        except Exception:
            return None

    # ------------------------------------------------------------------ #
    # Sentiment (free)
    # ------------------------------------------------------------------ #
    async def fear_and_greed(self) -> Optional[Dict[str, Any]]:
        if self._http is None or not settings.enable_sentiment:
            return None
        try:
            r = await self._http.get("https://api.alternative.me/fng/?limit=1")
            data = r.json().get("data", [])
            if not data:
                return None
            row = data[0]
            return {
                "value": int(row["value"]),
                "label": row["value_classification"],
                "ts": row["timestamp"],
            }
        except Exception:
            return None

    async def trending_coins(self) -> List[str]:
        if self._http is None or not settings.enable_sentiment:
            return []
        try:
            r = await self._http.get("https://api.coingecko.com/api/v3/search/trending")
            coins = r.json().get("coins", [])
            return [c["item"]["symbol"].upper() for c in coins][:7]
        except Exception:
            return []


# Singleton instance used throughout the app
market_data = MarketData()
