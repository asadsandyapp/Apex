"""REST API routes."""

from __future__ import annotations

from pydantic import BaseModel, Field

from ..analysis.multi_tf import analyze_symbol
from ..config import settings
from ..core.guards import daily_loss_guard
from ..core.scanner import scanner
from ..core.signal_engine import generate_signal
from ..core.signal_manager import compute_stats
from ..data.exchange import market_data
from ..models.database import SessionLocal
from ..models.signal import Signal, SignalStatus, list_active_signals, list_recent_signals
from ..strategies.backtest import backtest, portfolio_backtest


async def get_session() -> AsyncSession:
    async with SessionLocal() as session:
        yield session


class PortfolioBacktestRequest(BaseModel):
    """Run the same walk-forward engine across multiple symbols (aggregate stats)."""

    symbols: List[str] = Field(..., min_length=1, description="ccxt-style symbols, e.g. BTC/USDT")
    timeframes: Optional[str] = Field(None, description="comma-separated; default from settings")
    anchor_timeframe: Optional[str] = Field(None, description="step calendar on this TF, e.g. 1h")
    bars: int = Field(300, ge=80, le=1200)
    walk_forward: int = Field(1200, ge=100, le=1500, description="anchor steps (capped by exchange OHLCV limit)")
    forward_bars: int = Field(96, ge=24, le=300)
    max_signals_per_symbol: int = Field(120, ge=5, le=500)
    min_total_signals: int = Field(200, ge=10, le=5000)
    anchor_step: int = Field(1, ge=1, le=12, description="evaluate every Nth anchor bar (speed vs resolution)")
    progress_every: int = Field(50, ge=0, le=500, description="log progress every N loop iterations; 0 disables")

router = APIRouter()


def _signal_audit_summary(steps: List[Dict[str, Any]]) -> Dict[str, Any]:
    """First failed step is the effective block; steps are ordered pipeline checks."""
    failed = next((s for s in steps if s.get("ok") is False), None)
    return {
        "steps": steps,
        "blocked_stage": failed.get("stage") if failed else None,
        "blocked_detail": failed.get("detail") if failed else None,
    }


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
        "funding_leaderboard_min_pct": settings.funding_leaderboard_min_pct,
        "ai_configured": any([
            settings.groq_api_key,
            settings.gemini_api_key,
            settings.deepseek_api_key,
            settings.qwen_api_key,
            settings.mistral_api_key,
            settings.openrouter_api_key,
            settings.openai_api_key,
        ]),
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
async def analyze(
    symbol: str,
    timeframes: Optional[str] = None,
    run_ai: bool = True,
    db: AsyncSession = Depends(get_session),
) -> Dict[str, Any]:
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
    audit_steps: List[Dict[str, Any]] = []
    # RR-6: daily loss halt — surface guard + pnl % for transparency.
    dlg, session_pnl_pct = await daily_loss_guard(db)
    extras["session_pnl_pct"] = session_pnl_pct
    if dlg.blocked:
        audit_steps.append(
            {"stage": "daily_loss_guard", "ok": False, "detail": dlg.reason, "flag": dlg.flag}
        )
        return {
            "analysis": analysis.as_dict(),
            "extras": extras,
            "signal": None,
            "signal_audit": _signal_audit_summary(audit_steps),
        }
    audit_steps.append({"stage": "daily_loss_guard", "ok": True, "detail": dlg.reason})
    candidate = await generate_signal(analysis, extras=extras, use_ai=run_ai, audit=audit_steps)
    signal_payload = None if candidate is None else {
            "symbol": candidate.symbol,
            "direction": candidate.direction.value,
            "timeframe": candidate.timeframe,
            "entry": candidate.plan.entry,
            "stop_loss": candidate.plan.stop_loss,
            "take_profit_1": candidate.plan.take_profit_1,
            "take_profit_2": candidate.plan.take_profit_2,
            "take_profit_3": candidate.plan.take_profit_3,
            "rr": candidate.plan.rr,
            "rr_at_tp1": candidate.rr_at_tp1,
            "rr_at_tp2": candidate.rr_at_tp2,
            "rr_at_tp3": candidate.rr_at_tp3,
            "sl_source": candidate.plan.sl_source,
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
            "execution_quality": candidate.execution_quality,
            "location_score": candidate.location_score,
            "asymmetry_ratio": candidate.asymmetry_ratio,
            "delivery_phase": candidate.delivery_phase,
            "trend_stage": candidate.trend_stage,
            # Apex Section 5 — extra audit fields
            "rvol": candidate.rvol,
            "mfi": candidate.mfi,
            "mfi_divergence": candidate.mfi_divergence,
            "squeeze_state": candidate.squeeze_state,
            "avwap_levels": candidate.avwap_levels,
            "vwap_band_position": candidate.vwap_band_position,
            "oi_roc_fast": candidate.oi_roc_fast,
            "oi_roc_slow": candidate.oi_roc_slow,
            "btc_correlation_24h": candidate.btc_correlation_24h,
            "regime_vote_score": candidate.regime_vote_score,
            "confluence_breakdown": candidate.confluence_breakdown,
            "session_pnl_guard": candidate.session_pnl_guard,
            "flags": candidate.flags,
            "ai": candidate.ai.as_dict() if candidate.ai else None,
        }
    return {
        "analysis": analysis.as_dict(),
        "extras": extras,
        "signal": signal_payload,
        "signal_audit": _signal_audit_summary(audit_steps),
    }


@router.post("/backtest/{symbol:path}")
async def run_backtest(
    symbol: str,
    timeframes: Optional[str] = None,
    bars: int = Query(300, ge=80, le=1200),
    walk_forward: int = Query(1200, ge=100, le=1500),
    anchor_timeframe: Optional[str] = Query(
        None,
        description="Walk calendar on this TF (default: coarsest in ladder, e.g. 4h)",
    ),
    forward_bars: int = Query(96, ge=24, le=300),
    max_signals: int = Query(400, ge=10, le=2000),
    use_ai: bool = Query(False, description="keep false for bulk reproducible tests"),
    anchor_step: int = Query(1, ge=1, le=12, description="evaluate every Nth anchor bar (large speedup)"),
    progress_every: int = Query(50, ge=0, le=500, description="log every N loop iterations; 0=off"),
) -> Dict[str, Any]:
    if "/" not in symbol and symbol.endswith(settings.quote_currency):
        symbol = f"{symbol[:-len(settings.quote_currency)]}/{settings.quote_currency}"
    tfs = [t.strip() for t in timeframes.split(",")] if timeframes else settings.scan_timeframes
    return await backtest(
        symbol,
        timeframes=tfs,
        anchor_timeframe=anchor_timeframe,
        bars=bars,
        walk_forward=walk_forward,
        forward_bars=forward_bars,
        max_signals=max_signals,
        use_ai=use_ai,
        anchor_step=anchor_step,
        progress_every=progress_every,
    )


@router.post("/backtest/portfolio")
async def run_portfolio_backtest(body: PortfolioBacktestRequest) -> Dict[str, Any]:
    tfs = [t.strip() for t in body.timeframes.split(",")] if body.timeframes else settings.scan_timeframes
    return await portfolio_backtest(
        body.symbols,
        timeframes=tfs,
        anchor_timeframe=body.anchor_timeframe,
        bars=body.bars,
        walk_forward=body.walk_forward,
        forward_bars=body.forward_bars,
        max_signals_per_symbol=body.max_signals_per_symbol,
        min_total_signals=body.min_total_signals,
        anchor_step=body.anchor_step,
        progress_every=body.progress_every,
    )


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
