"""REST API routes."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select

from ..analysis.multi_tf import analyze_symbol
from ..config import settings
from ..core.scanner import scanner
from ..core.signal_engine import generate_signal
from ..core.signal_manager import compute_stats
from ..data.exchange import market_data
from ..models.database import SessionLocal
from ..models.signal import Signal, SignalStatus, list_active_signals, list_recent_signals
from ..strategies.backtest import backtest, portfolio_backtest

router = APIRouter()


@router.get("/health")
async def health() -> Dict[str, Any]:
    return {"ok": True, "scanner_running": scanner.running}


@router.get("/config")
async def get_config() -> Dict[str, Any]:
    return {
        "app_name": settings.app_name,
        "primary_exchange": settings.primary_exchange,
        "extra_exchanges": settings.extra_exchanges,
        "scan_timeframes": settings.scan_timeframes,
        "scan_interval_seconds": settings.scan_interval_seconds,
        "min_rr": settings.min_rr,
        "min_confidence": settings.min_confidence,
        "top_symbols_limit": settings.top_symbols_limit,
        "use_futures": settings.use_futures,
        "ai_providers": settings.ai_providers,
        "min_setup_grade": settings.min_setup_grade,
        "ai_configured": any([
            settings.groq_api_key,
            settings.gemini_api_key,
            settings.deepseek_api_key,
            settings.qwen_api_key,
            settings.mistral_api_key,
            settings.openrouter_api_key,
            settings.openai_api_key,
        ]),
        "backtest_initial_equity_usd": settings.backtest_initial_equity_usd,
        "backtest_assumed_leverage": settings.backtest_assumed_leverage,
        "backtest_slippage_bps": settings.backtest_slippage_bps,
    }


@router.get("/status")
async def status() -> Dict[str, Any]:
    return scanner.snapshot()


@router.get("/stats")
async def stats() -> Dict[str, Any]:
    return await compute_stats()


@router.get("/signals/active")
async def signals_active() -> List[Dict[str, Any]]:
    async with SessionLocal() as session:
        rows = await list_active_signals(session)
    return [r.to_dict() for r in rows]


@router.get("/signals")
async def signals_recent(
    limit: int = Query(100, ge=1, le=500),
    status_filter: Optional[str] = Query(None, alias="status"),
    symbol: Optional[str] = None,
) -> List[Dict[str, Any]]:
    async with SessionLocal() as session:
        stmt = select(Signal).order_by(Signal.created_at.desc()).limit(limit)
        if status_filter:
            try:
                stmt = stmt.where(Signal.status == SignalStatus(status_filter.upper()))
            except ValueError:
                raise HTTPException(status_code=400, detail="invalid status filter")
        if symbol:
            stmt = stmt.where(Signal.symbol == symbol)
        res = await session.execute(stmt)
        rows = list(res.scalars().all())
    return [r.to_dict() for r in rows]


@router.get("/signals/{signal_id}")
async def get_signal(signal_id: str) -> Dict[str, Any]:
    async with SessionLocal() as session:
        res = await session.execute(select(Signal).where(Signal.id == signal_id))
        s = res.scalar_one_or_none()
    if s is None:
        raise HTTPException(status_code=404, detail="not found")
    return s.to_dict()


@router.get("/symbols")
async def symbols(limit: int = Query(60, ge=1, le=200)) -> List[str]:
    return await market_data.top_symbols(limit=limit)


@router.get("/ohlcv")
async def ohlcv(symbol: str, timeframe: str = "1h", limit: int = Query(200, ge=20, le=1000)) -> List[Dict[str, Any]]:
    df = await market_data.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
    if df is None:
        raise HTTPException(status_code=404, detail="symbol not found or no data")
    out = []
    for ts, row in df.iterrows():
        out.append({
            "time": int(ts.timestamp()),
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
            "volume": float(row["volume"]),
        })
    return out


@router.post("/analyze/{symbol:path}")
async def analyze(symbol: str, timeframes: Optional[str] = None, run_ai: bool = True) -> Dict[str, Any]:
    if "/" not in symbol and len(symbol) > 3:
        # Allow "BTCUSDT" shorthand
        symbol = f"{symbol[:-len(settings.quote_currency)]}/{settings.quote_currency}" if symbol.endswith(settings.quote_currency) else symbol
    tfs = [t.strip() for t in timeframes.split(",")] if timeframes else settings.scan_timeframes
    analysis = await analyze_symbol(symbol, tfs)
    if analysis is None:
        raise HTTPException(status_code=404, detail="no data")
    extras: Dict[str, Any] = {}
    if settings.use_futures and symbol.endswith("/USDT"):
        fr = await market_data.funding_rate(symbol)
        oi = await market_data.open_interest(symbol)
        if fr is not None:
            extras["funding_rate"] = fr
        if oi is not None:
            extras["open_interest"] = oi
    candidate = await generate_signal(analysis, extras=extras, use_ai=run_ai)
    return {
        "analysis": analysis.as_dict(),
        "extras": extras,
        "signal": None if candidate is None else {
            "symbol": candidate.symbol,
            "direction": candidate.direction.value,
            "timeframe": candidate.timeframe,
            "entry": candidate.plan.entry,
            "stop_loss": candidate.plan.stop_loss,
            "take_profit_1": candidate.plan.take_profit_1,
            "take_profit_2": candidate.plan.take_profit_2,
            "rr": candidate.plan.rr,
            "position_size": candidate.plan.position_size,
            "tp_sources": getattr(candidate.plan, "tp_sources", []),
            "confidence": candidate.confidence,
            "setup_grade": candidate.setup_grade,
            "market_regime": candidate.market_regime,
            "session": candidate.session,
            "pd_location": candidate.pd_location,
            "btc_alignment": candidate.btc_alignment,
            "fakeout_risk": candidate.fakeout_risk,
            "setup_reason": candidate.setup_reason,
            "confluences": candidate.confluences,
            "ai": candidate.ai.as_dict() if candidate.ai else None,
        },
    }


@router.post("/backtest/{symbol:path}")
async def run_backtest(
    symbol: str,
    timeframes: Optional[str] = None,
    bars: int = Query(800, ge=200, le=2000),
    walk_forward: int = Query(200, ge=50, le=1000),
) -> Dict[str, Any]:
    if "/" not in symbol and symbol.endswith(settings.quote_currency):
        symbol = f"{symbol[:-len(settings.quote_currency)]}/{settings.quote_currency}"
    tfs = [t.strip() for t in timeframes.split(",")] if timeframes else settings.scan_timeframes
    return await backtest(symbol, timeframes=tfs, bars=bars, walk_forward=walk_forward)


@router.post("/backtest/portfolio")
async def run_portfolio_backtest(
    symbols: str = Query(..., min_length=3, description="Comma-separated ccxt symbols, e.g. BTC/USDT,ETH/USDT"),
    timeframes: Optional[str] = None,
    bars: int = Query(800, ge=200, le=2000),
    walk_forward: int = Query(200, ge=50, le=1000),
) -> Dict[str, Any]:
    syms: List[str] = []
    for raw in symbols.split(","):
        s = raw.strip()
        if not s:
            continue
        if "/" not in s and s.endswith(settings.quote_currency):
            s = f"{s[: -len(settings.quote_currency)]}/{settings.quote_currency}"
        syms.append(s)
    if not syms:
        raise HTTPException(status_code=400, detail="No symbols provided")
    tfs = [t.strip() for t in timeframes.split(",")] if timeframes else settings.scan_timeframes
    return await portfolio_backtest(syms, timeframes=tfs, bars=bars, walk_forward=walk_forward)


@router.get("/sentiment")
async def sentiment() -> Dict[str, Any]:
    fng = await market_data.fear_and_greed()
    trending = await market_data.trending_coins()
    return {"fear_and_greed": fng, "trending": trending}


@router.post("/scanner/start")
async def scanner_start() -> Dict[str, Any]:
    await scanner.start()
    return {"running": scanner.running}


@router.post("/scanner/stop")
async def scanner_stop() -> Dict[str, Any]:
    await scanner.stop()
    return {"running": scanner.running}
