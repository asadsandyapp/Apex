"""
Async market scanner.

Continuously discovers top symbols, runs multi-timeframe analysis, and feeds
the signal engine. Uses a bounded `asyncio.Semaphore` so we never hammer
exchanges or AI providers, and a per-tick AI budget so free-tier quotas hold
up under load.

Architecture (no Redis required for default deployment, but the same shape
slots into Celery/Redis once you scale beyond a single process):

  ┌──────────────────────────┐
  │   scan_tick (every N s)  │
  ├──────────────────────────┤
  │  fetch top symbols       │
  │  fan out analyses ──┐    │
  │                     ▼    │
  │  signal_engine.generate  │
  │  signal_manager.persist  │
  │  broadcaster.publish     │
  │  update_active_signals   │
  └──────────────────────────┘
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

from datetime import datetime, timezone

from ..ai.ai_analyst import ai_analyst
from ..analysis.correlation import correlation
from ..analysis.multi_tf import analyze_symbol
from ..config import settings
from ..data.exchange import market_data
from ..models.database import SessionLocal
from ..models.signal import SignalDirection
from ..utils.logger import get_logger
from .guards import daily_loss_guard
from .broadcast import broadcaster
from .signal_engine import generate_signal
from .signal_manager import compute_stats, persist_signal, update_active_signals

log = get_logger("apex.scanner")


class Scanner:
    def __init__(self) -> None:
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._last_tick: Optional[float] = None
        self._last_stats: Dict[str, Any] = {}
        self._last_symbols: List[str] = []
        self._last_market_overview: Dict[str, Any] = {}
        # Cache of prior open-interest per symbol so derivatives.interpret can
        # see the *delta* not just the absolute value.
        self._prev_oi: Dict[str, float] = {}
        # Rolling OI history per symbol (max 30 ticks) for OI ROC fast/slow.
        self._oi_history: Dict[str, List[float]] = {}
        # Cached BTC hourly closes for 24h Pearson correlation.
        self._btc_hourly_returns: Optional[List[float]] = None

    @property
    def running(self) -> bool:
        return self._running

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        log.info("Scanner starting (interval=%ss, timeframes=%s)",
                 settings.scan_interval_seconds, settings.scan_timeframes)
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        # First tick after a small delay so the API can come up
        await asyncio.sleep(2)
        while self._running:
            t0 = time.time()
            try:
                await self._tick()
            except Exception as exc:
                log.exception("Scanner tick failed: %s", exc)
            self._last_tick = time.time()
            elapsed = self._last_tick - t0
            sleep_for = max(5.0, settings.scan_interval_seconds - elapsed)
            log.info("Scanner tick done in %.2fs — sleeping %.1fs", elapsed, sleep_for)
            try:
                await asyncio.sleep(sleep_for)
            except asyncio.CancelledError:
                break

    async def _tick(self) -> None:
        ai_analyst.reset_tick_budget()

        # 1) update active signals first so dashboard reflects fresh PnL
        await update_active_signals()

        # 2) discover symbols
        symbols = await market_data.top_symbols()
        if not symbols:
            log.warning("No symbols available from %s", settings.primary_exchange)
            return
        self._last_symbols = symbols

        # 2b) refresh BTC/ETH correlation snapshot before fan-out
        await self._refresh_correlation()

        # Shared Fear&Greed value for the news filter
        fng = await market_data.fear_and_greed()
        fng_value: Optional[int] = None
        if isinstance(fng, dict):
            try:
                fng_value = int(fng.get("value")) if fng.get("value") is not None else None
            except (TypeError, ValueError):
                fng_value = None

        # 3) fan out analyses with bounded concurrency
        sem = asyncio.Semaphore(settings.max_concurrent_scans)
        results: List[Dict[str, Any]] = []

        # Compute rolling 24h BTC return series once per tick for ρ calc.
        await self._refresh_btc_returns()

        # Daily loss halt — when triggered we still scan (for overview metrics
        # and lifecycle management), but new signals are suppressed.
        publish_halted = False
        session_pnl_pct = 0.0
        try:
            async with SessionLocal() as session:
                dlg, session_pnl_pct = await daily_loss_guard(session)
            publish_halted = dlg.blocked
        except Exception as exc:
            log.debug("daily_loss_guard failed: %s", exc)

        async def worker(sym: str) -> None:
            async with sem:
                try:
                    analysis = await analyze_symbol(sym, settings.scan_timeframes)
                    if analysis is None:
                        return
                    extras: Dict[str, Any] = {"fear_greed": fng_value}
                    if settings.use_futures and "/USDT" in sym.upper():
                        fr = await market_data.funding_rate(sym)
                        oi = await market_data.open_interest(sym)
                        if fr is not None:
                            extras["funding_rate"] = fr
                        if oi is not None:
                            prev = self._prev_oi.get(sym)
                            extras["open_interest"] = oi
                            if prev is not None:
                                extras["prev_open_interest"] = prev
                            self._prev_oi[sym] = oi
                            hist = self._oi_history.setdefault(sym, [])
                            hist.append(float(oi))
                            if len(hist) > 30:
                                del hist[: len(hist) - 30]
                            if len(hist) >= 6 and hist[-6] > 0:
                                extras["oi_roc_fast"] = (hist[-1] - hist[-6]) / hist[-6] * 100.0
                            if len(hist) >= 21 and hist[-21] > 0:
                                extras["oi_roc_slow"] = (hist[-1] - hist[-21]) / hist[-21] * 100.0
                    # 10-bar price delta % to evaluate OI behavior context
                    primary = analysis.primary_tf()
                    if primary is not None and len(primary.df) >= 11:
                        c0 = float(primary.df["close"].iloc[-11])
                        c1 = float(primary.df["close"].iloc[-1])
                        if c0:
                            extras["price_delta_pct"] = (c1 - c0) / c0 * 100.0
                    rho = self._symbol_btc_rho(sym, analysis)
                    if rho is not None:
                        correlation.symbol_rho[sym] = rho
                    extras["session_pnl_pct"] = session_pnl_pct
                    if publish_halted:
                        results.append({
                            "symbol": sym,
                            "score": analysis.weighted_score,
                            "htf_bias": analysis.htf_bias,
                            "atr_pct": analysis.atr_pct,
                            "price": analysis.last_price,
                            "funding_rate": extras.get("funding_rate"),
                        })
                        return
                    signal = await generate_signal(analysis, extras=extras)
                    if signal is not None:
                        saved = await persist_signal(signal)
                        if saved is not None:
                            log.info("Signal: %s %s [%s] grade=%s conf=%.1f rr=1:%.2f",
                                     saved.symbol, saved.direction.value, saved.timeframe,
                                     saved.setup_grade, saved.confidence, saved.rr)
                    results.append({
                        "symbol": sym,
                        "score": analysis.weighted_score,
                        "htf_bias": analysis.htf_bias,
                        "atr_pct": analysis.atr_pct,
                        "price": analysis.last_price,
                        "funding_rate": extras.get("funding_rate"),
                    })
                except Exception as exc:
                    log.warning("worker(%s) failed: %s", sym, exc)

        await asyncio.gather(*(worker(s) for s in symbols))

        # 4) refresh + broadcast stats / overview
        stats = await compute_stats()
        self._last_stats = stats
        trending = await market_data.trending_coins()
        min_funding_abs = settings.funding_leaderboard_min_pct / 100.0

        def _funding_row_from_rate(sym: str, fr: float) -> Dict[str, Any]:
            return {
                "symbol": sym,
                "funding_rate": fr,
                "funding_pct": round(fr * 100.0, 4),
            }

        top_funding_pos: List[Dict[str, Any]] = []
        top_funding_neg: List[Dict[str, Any]] = []
        funding_scope = "scanned"

        all_rates: List[Dict[str, Any]] = []
        if settings.use_futures and settings.primary_exchange == "binance":
            all_rates = await market_data.all_binance_usdt_funding_rates()

        if all_rates:
            funding_scope = "binance_usdt_m_all"
            pos = sorted(
                (x for x in all_rates if x["rate"] >= min_funding_abs),
                key=lambda x: x["rate"],
                reverse=True,
            )[:5]
            neg = sorted(
                (x for x in all_rates if x["rate"] <= -min_funding_abs),
                key=lambda x: x["rate"],
            )[:5]
            top_funding_pos = [_funding_row_from_rate(x["symbol"], x["rate"]) for x in pos]
            top_funding_neg = [_funding_row_from_rate(x["symbol"], x["rate"]) for x in neg]
        else:
            with_funding = [r for r in results if r.get("funding_rate") is not None]
            top_funding_pos = [
                _funding_row_from_rate(r["symbol"], float(r["funding_rate"]))
                for r in sorted(
                    (x for x in with_funding if x["funding_rate"] >= min_funding_abs),
                    key=lambda x: x["funding_rate"],
                    reverse=True,
                )[:5]
            ]
            top_funding_neg = [
                _funding_row_from_rate(r["symbol"], float(r["funding_rate"]))
                for r in sorted(
                    (x for x in with_funding if x["funding_rate"] <= -min_funding_abs),
                    key=lambda x: x["funding_rate"],
                )[:5]
            ]

        self._last_market_overview = {
            "fear_and_greed": fng,
            "trending": trending,
            "scanned": len(symbols),
            "bullish_count": sum(1 for r in results if r["htf_bias"] == "bullish"),
            "bearish_count": sum(1 for r in results if r["htf_bias"] == "bearish"),
            "neutral_count": sum(1 for r in results if r["htf_bias"] == "neutral"),
            "top_bullish": sorted(results, key=lambda r: r["score"], reverse=True)[:8],
            "top_bearish": sorted(results, key=lambda r: r["score"])[:8],
            "top_funding_positive": top_funding_pos,
            "top_funding_negative": top_funding_neg,
            "funding_threshold_pct": settings.funding_leaderboard_min_pct,
            "funding_leaderboard_scope": funding_scope,
            "correlation": correlation.as_dict(),
            "tick_at": time.time(),
        }
        await broadcaster.publish("stats", stats)
        await broadcaster.publish("market_overview", self._last_market_overview)

    async def _refresh_correlation(self) -> None:
        """Refresh BTC / ETH alignment snapshot once per tick."""
        try:
            btc = await analyze_symbol("BTC/USDT", settings.scan_timeframes)
            if btc is not None:
                correlation.btc_bias = btc.htf_bias
                correlation.btc_score = float(btc.weighted_score)
                correlation.btc_atr_pct = float(btc.atr_pct)
                primary = btc.primary_tf()
                if primary is not None:
                    correlation.notes = list(primary.regime.notes)
        except Exception as exc:
            log.debug("BTC correlation refresh failed: %s", exc)

        try:
            eth = await analyze_symbol("ETH/USDT", settings.scan_timeframes)
            if eth is not None:
                correlation.eth_bias = eth.htf_bias
                correlation.eth_score = float(eth.weighted_score)
        except Exception as exc:
            log.debug("ETH correlation refresh failed: %s", exc)

        correlation.updated_at = datetime.now(timezone.utc)

    async def _refresh_btc_returns(self) -> None:
        """Cache last ~24h BTC hourly returns for symbol-vs-BTC ρ calc."""
        try:
            df = await market_data.fetch_ohlcv("BTC/USDT", timeframe="1h", limit=30)
            if df is None or len(df) < 5:
                self._btc_hourly_returns = None
                return
            returns = df["close"].pct_change().dropna().tail(24).tolist()
            self._btc_hourly_returns = [float(x) for x in returns]
        except Exception as exc:
            log.debug("BTC hourly refresh failed: %s", exc)
            self._btc_hourly_returns = None

    def _symbol_btc_rho(self, symbol: str, analysis: Any) -> Optional[float]:
        """Pearson ρ between symbol's last ~24 hourly returns and BTC's."""
        if symbol.startswith("BTC/") or not self._btc_hourly_returns:
            return None
        # Pull the 1h TF if present, else best available high TF.
        ta = analysis.timeframes.get("1h")
        if ta is None:
            order = sorted(analysis.timeframes.keys())
            ta = analysis.timeframes.get(order[-1]) if order else None
        if ta is None:
            return None
        try:
            closes = ta.df["close"].pct_change().dropna().tail(len(self._btc_hourly_returns)).tolist()
        except Exception:
            return None
        n = min(len(closes), len(self._btc_hourly_returns))
        if n < 6:
            return None
        x = closes[-n:]
        y = self._btc_hourly_returns[-n:]
        mean_x = sum(x) / n
        mean_y = sum(y) / n
        num = sum((xi - mean_x) * (yi - mean_y) for xi, yi in zip(x, y))
        den_x = sum((xi - mean_x) ** 2 for xi in x) ** 0.5
        den_y = sum((yi - mean_y) ** 2 for yi in y) ** 0.5
        den = den_x * den_y
        if den <= 0:
            return None
        return max(-1.0, min(1.0, num / den))

    # Snapshots for REST API
    def snapshot(self) -> Dict[str, Any]:
        return {
            "running": self._running,
            "last_tick": self._last_tick,
            "stats": self._last_stats,
            "market_overview": self._last_market_overview,
            "scanned_symbols": self._last_symbols,
            "config": {
                "timeframes": settings.scan_timeframes,
                "interval_seconds": settings.scan_interval_seconds,
                "min_rr": settings.min_rr,
                "min_confidence": settings.min_confidence,
                "primary_exchange": settings.primary_exchange,
                "funding_leaderboard_min_pct": settings.funding_leaderboard_min_pct,
            },
        }


scanner = Scanner()
