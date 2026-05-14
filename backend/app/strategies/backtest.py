"""
Lightweight bar-by-bar backtester.

Replays historical OHLCV across the configured timeframe ladder, calling the
same directional + plan pipeline used in live mode at each anchor bar, then
walks forward on the primary timeframe to see whether TP1, TP2, or SL hits
first (conservative intrabar ordering: SL before targets).

Outputs rich trade rows and portfolio analytics for the Backtest Lab UI.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import pandas as pd

from ..analysis.divergence import detect_divergences
from ..analysis.false_breakout import detect_false_breakout
from ..analysis.indicators import compute_indicators
from ..analysis.liquidity import detect_liquidity
from ..analysis.multi_tf import SymbolAnalysis, TFAnalysis, TF_WEIGHTS
from ..analysis.order_flow import detect_order_flow
from ..analysis.patterns import detect_patterns
from ..analysis.pd_zones import detect_pd
from ..analysis.regime import detect_regime
from ..analysis.session import session_for
from ..analysis.smc import compute_smc
from ..analysis.volume_profile_advanced import compute_advanced_volume_profile
from ..config import settings
from ..core.risk_manager import build_trade_plan
from ..core.signal_engine import _confluences, _propose_direction
from ..data.exchange import market_data
from ..utils.logger import get_logger
from .backtest_analytics import compute_full_analytics

log = get_logger("apex.backtest")


def _slice_to(df: pd.DataFrame, ts) -> pd.DataFrame:
    return df.loc[df.index <= ts]


def _as_utc_dt(ts) -> datetime:
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            return ts.replace(tzinfo=timezone.utc)
        return ts.astimezone(timezone.utc)
    if hasattr(ts, "to_pydatetime"):
        return _as_utc_dt(ts.to_pydatetime())
    return datetime.now(timezone.utc)


def _grade_from_conf(c: float) -> str:
    if c >= 96:
        return "S"
    if c >= 92:
        return "A+"
    if c >= 88:
        return "A"
    if c >= 82:
        return "B"
    return "IGNORE"


def _strategy_type(regime_label: str) -> str:
    if regime_label in ("range_bound", "choppy", "compression"):
        return "REVERSION"
    return "TREND"


def _exit_price(direction: str, outcome: str, plan) -> Optional[float]:
    if outcome == "OPEN":
        return None
    if outcome == "SL":
        return float(plan.stop_loss)
    if outcome == "TP1":
        return float(plan.take_profit_1)
    if outcome == "TP2":
        return float(plan.take_profit_2)
    return None


def _fee_usd(entry: float, position_size: float) -> float:
    bps = float(settings.fee_round_trip_bps or 0.0)
    if bps <= 0 or position_size <= 0:
        return 0.0
    return abs(position_size) * abs(entry) * (bps / 10_000.0)


def _slippage_usd(notional: float) -> float:
    bps = float(getattr(settings, "backtest_slippage_bps", 0.0) or 0.0)
    if bps <= 0 or notional <= 0:
        return 0.0
    return notional * (bps / 10_000.0)


def _pnl_usd_net(direction: str, entry: float, exit_px: float, position_size: float, fee_usd: float) -> float:
    if direction == "LONG":
        gross = position_size * (exit_px - entry)
    else:
        gross = position_size * (entry - exit_px)
    return gross - fee_usd


def _pnl_pct(direction: str, entry: float, exit_px: float) -> float:
    if entry == 0:
        return 0.0
    if direction == "LONG":
        return (exit_px - entry) / entry * 100.0
    return (entry - exit_px) / entry * 100.0


def _exec_quality(outcome: str, pnl_r: float, fake_risk: float) -> int:
    if outcome == "TP2":
        return int(min(100, max(70, 85 + min(15, pnl_r * 3))))
    if outcome == "TP1":
        return int(min(95, max(60, 72 + pnl_r * 5)))
    if outcome == "SL":
        base = 55 - int(fake_risk * 25)
        return max(15, min(70, base))
    return 50


def _trade_status(outcome: str) -> str:
    mapping = {"TP1": "HIT_TP1", "TP2": "HIT_TP2", "SL": "HIT_SL", "OPEN": "OPEN"}
    return mapping.get(outcome, outcome)


def build_rich_trade_row(
    *,
    plan,
    primary: TFAnalysis,
    symbol: str,
    confluences: List[str],
    opened_at: datetime,
    closed_at: Optional[datetime],
    outcome: str,
    pnl_r: float,
) -> Dict[str, Any]:
    regime = primary.regime.label
    sess = session_for(opened_at)
    fake = primary.fake_breakout
    fake_risk = float(fake.risk_score) if fake else 0.0
    exit_px = _exit_price(plan.direction, outcome, plan)
    fee = _fee_usd(float(plan.entry), float(plan.position_size))
    slip = _slippage_usd(float(plan.notional))
    lev = float(getattr(settings, "backtest_assumed_leverage", 1.0) or 1.0)
    lev = max(lev, 0.01)
    margin = float(plan.notional) / lev
    duration_s: Optional[float] = None
    if closed_at is not None:
        duration_s = max(0.0, (closed_at - opened_at).total_seconds())

    pnl_usd = None
    pnl_pct = None
    if exit_px is not None:
        pnl_usd = round(_pnl_usd_net(plan.direction, float(plan.entry), exit_px, float(plan.position_size), fee) - slip, 4)
        pnl_pct = round(_pnl_pct(plan.direction, float(plan.entry), exit_px), 4)

    reason_entry = "; ".join(confluences[:8]) if confluences else "Multi-factor confluence"
    reason_exit = {
        "TP1": "TP1 reached first (simplified full exit at TP1 in this backtest).",
        "TP2": "TP2 reached — full target.",
        "SL": "Stop loss level traded first (conservative intrabar ordering).",
        "OPEN": "Still open at forward horizon.",
    }.get(outcome, outcome)

    timeline: List[Dict[str, Any]] = [
        {
            "time": opened_at.isoformat(),
            "event": "PLAN",
            "detail": f"{plan.direction} confluence stack evaluated at bar close.",
        },
        {
            "time": opened_at.isoformat(),
            "event": "ENTRY_MODEL",
            "detail": "Synthetic fill at plan entry (live engine uses wick touch + WAITING state).",
        },
    ]
    if closed_at is not None:
        timeline.append(
            {
                "time": closed_at.isoformat(),
                "event": _trade_status(outcome),
                "detail": reason_exit,
            }
        )

    return {
        "id": str(uuid.uuid4()),
        "symbol": symbol,
        "exchange": settings.primary_exchange,
        "direction": plan.direction,
        "timeframe": primary.timeframe,
        "entry": float(plan.entry),
        "exit_price": exit_px,
        "stop_loss": float(plan.stop_loss),
        "take_profit_1": float(plan.take_profit_1),
        "take_profit_2": float(plan.take_profit_2),
        "rr": float(plan.rr),
        "leverage_assumed": lev,
        "margin_used_usd": round(margin, 2),
        "position_size": float(plan.position_size),
        "notional_usd": float(plan.notional),
        "confidence": 0.0,
        "setup_grade": "—",
        "outcome_code": outcome,
        "market_regime": regime,
        "session_type": sess.session,
        "opened_at": opened_at.isoformat(),
        "closed_at": closed_at.isoformat() if closed_at else None,
        "duration_seconds": duration_s,
        "trade_status": _trade_status(outcome),
        "pnl_pct": pnl_pct,
        "pnl_usd": pnl_usd,
        "pnl_r": round(pnl_r, 4),
        "fees_usd": round(fee, 4),
        "slippage_usd": round(slip, 4),
        "execution_quality_score": _exec_quality(outcome, pnl_r, fake_risk),
        "ai_validation_result": "HEURISTIC_ONLY (AI not invoked in batch backtest)",
        "reason_for_entry": reason_entry[:1800],
        "reason_for_exit": reason_exit,
        "confluences": confluences,
        "strategy_type": _strategy_type(regime),
        "fakeout_risk_score": fake_risk,
        "tp_sources": list(plan.tp_sources),
        "context": {
            "regime": primary.regime.as_dict(),
            "session": sess.as_dict(),
            "fake_breakout": fake.as_dict() if fake else {},
            "order_flow": primary.order_flow.as_dict(),
            "pd_zones": primary.pd_zones.as_dict() if primary.pd_zones else {},
        },
        "management_timeline": timeline,
    }


def _exit_bar_index_on_anchor(
    anchor: pd.DataFrame,
    closed_at: Optional[datetime],
    entry_i: int,
    forward_bars: int,
) -> int:
    """Index on anchor frame of the bar where the trade resolved, or horizon if still open."""
    last_i = len(anchor.index) - 1
    if closed_at is None:
        return min(entry_i + forward_bars, last_i)
    ts = pd.Timestamp(closed_at)
    try:
        if anchor.index.tz is not None and ts.tzinfo is None:
            ts = ts.tz_localize("UTC").tz_convert(anchor.index.tz)
        elif anchor.index.tz is None and ts.tzinfo is not None:
            ts = ts.tz_convert("UTC").tz_localize(None)
    except Exception:
        pass
    ix_arr = anchor.index.get_indexer([ts], method="nearest")
    ix = int(ix_arr[0])
    if ix < 0:
        return min(entry_i + forward_bars, last_i)
    return max(entry_i, min(ix, last_i))


def _patch_confidence(row: Dict[str, Any], conf: float) -> Dict[str, Any]:
    row["confidence"] = round(conf, 2)
    row["setup_grade"] = _grade_from_conf(conf)
    row["execution_quality_score"] = _exec_quality(
        str(row.get("outcome_code") or "OPEN"),
        float(row.get("pnl_r") or 0.0),
        float(row.get("fakeout_risk_score") or 0.0),
    )
    return row


async def backtest(
    symbol: str,
    timeframes: Optional[List[str]] = None,
    bars: int = 800,
    walk_forward: int = 200,
    **_: Any,
) -> Dict[str, Any]:
    """
    Run a walk-forward backtest on ``symbol``.

    Extra keyword arguments are ignored for CLI compatibility.
    """
    timeframes = timeframes or settings.scan_timeframes
    log.info("Backtest %s on %s, bars=%d walk=%d", symbol, timeframes, bars, walk_forward)

    dataframes: Dict[str, pd.DataFrame] = {}
    for tf in timeframes:
        df = await market_data.fetch_ohlcv(symbol, timeframe=tf, limit=bars + walk_forward + 50)
        if df is None or len(df) < bars + 10:
            log.warning("Insufficient data for %s on %s", symbol, tf)
            return {"trades": [], "stats": {"error": f"insufficient data for {tf}"}, "analytics": {}}
        dataframes[tf] = df

    primary_tf = min(timeframes, key=lambda tf: TF_WEIGHTS.get(tf, 1.0))
    anchor = dataframes[primary_tf]
    if len(anchor) < bars + 50:
        return {"trades": [], "stats": {"error": "not enough anchor candles"}, "analytics": {}}

    walk_end = min(len(anchor) - 1, bars + walk_forward)
    rich_rows: List[Dict[str, Any]] = []
    forward_n = max(5, int(getattr(settings, "backtest_forward_bars", 48) or 48))
    cool_n = max(0, int(getattr(settings, "backtest_cooldown_bars_after_close", 12) or 12))
    next_allowed_i = 0

    for i in range(bars, walk_end):
        if i < next_allowed_i:
            continue
        cutoff = anchor.index[i]
        tf_map: Dict[str, TFAnalysis] = {}
        for tf, df in dataframes.items():
            sliced = _slice_to(df, cutoff)
            if len(sliced) < 50:
                continue
            tf_map[tf] = TFAnalysis(
                timeframe=tf,
                df=sliced,
                indicators=compute_indicators(sliced, tf),
                smc=compute_smc(sliced),
                patterns=detect_patterns(sliced),
                regime=detect_regime(sliced),
                liquidity=detect_liquidity(sliced),
                pd_zones=detect_pd(sliced),
                order_flow=detect_order_flow(sliced),
                divergences=detect_divergences(sliced),
                fake_breakout=detect_false_breakout(sliced),
                vp_advanced=compute_advanced_volume_profile(sliced),
            )
        if not tf_map:
            continue

        order = sorted(tf_map.keys(), key=lambda tf: TF_WEIGHTS.get(tf, 1.0))
        htf_keys = order[len(order) // 2 :] if len(order) > 1 else order
        ws, tw = 0.0, 0.0
        hs, hw = 0.0, 0.0
        for tf, ta in tf_map.items():
            w = TF_WEIGHTS.get(tf, 1.0)
            ws += ta.directional_score() * w
            tw += w
            if tf in htf_keys:
                hs += ta.directional_score() * w
                hw += w
        weighted = ws / max(tw, 1e-9)
        htf_score = hs / max(hw, 1e-9)
        htf_bias = "bullish" if htf_score > 0.15 else "bearish" if htf_score < -0.15 else "neutral"

        primary = tf_map[order[0]]
        analysis = SymbolAnalysis(
            symbol=symbol,
            timeframes=tf_map,
            htf_bias=htf_bias,
            htf_score=htf_score,
            weighted_score=weighted,
            last_price=primary.indicators.last_close,
            atr_pct=primary.indicators.atr_pct,
        )

        direction = _propose_direction(analysis)
        if direction is None:
            continue
        plan = build_trade_plan(
            direction,
            primary.indicators,
            primary.smc,
            liquidity=primary.liquidity,
            vp_advanced=primary.vp_advanced,
        )
        if plan is None:
            continue
        if float(plan.rr) < float(settings.min_rr):
            continue
        confluences = _confluences(analysis, direction)
        if len(confluences) < 4:
            continue
        conf = min(100.0, 50.0 + 60.0 * abs(weighted) + 3.0 * len(confluences))
        if conf < settings.min_confidence - 5:
            continue

        forward = dataframes[primary_tf].loc[dataframes[primary_tf].index > cutoff].head(forward_n)
        outcome = "OPEN"
        closed_at = None
        pnl_r = 0.0
        for ts, row in forward.iterrows():
            hi, lo = float(row["high"]), float(row["low"])
            if direction == "LONG":
                if lo <= plan.stop_loss:
                    outcome = "SL"
                    pnl_r = -1.0
                    closed_at = _as_utc_dt(ts)
                    break
                if hi >= plan.take_profit_2:
                    outcome = "TP2"
                    pnl_r = (plan.take_profit_2 - plan.entry) / (plan.entry - plan.stop_loss)
                    closed_at = _as_utc_dt(ts)
                    break
                if hi >= plan.take_profit_1:
                    outcome = "TP1"
                    pnl_r = (plan.take_profit_1 - plan.entry) / (plan.entry - plan.stop_loss)
                    closed_at = _as_utc_dt(ts)
                    break
            else:
                if hi >= plan.stop_loss:
                    outcome = "SL"
                    pnl_r = -1.0
                    closed_at = _as_utc_dt(ts)
                    break
                if lo <= plan.take_profit_2:
                    outcome = "TP2"
                    pnl_r = (plan.entry - plan.take_profit_2) / (plan.stop_loss - plan.entry)
                    closed_at = _as_utc_dt(ts)
                    break
                if lo <= plan.take_profit_1:
                    outcome = "TP1"
                    pnl_r = (plan.entry - plan.take_profit_1) / (plan.stop_loss - plan.entry)
                    closed_at = _as_utc_dt(ts)
                    break

        opened_at = _as_utc_dt(cutoff)
        row = build_rich_trade_row(
            plan=plan,
            primary=primary,
            symbol=symbol,
            confluences=confluences,
            opened_at=opened_at,
            closed_at=closed_at,
            outcome=outcome,
            pnl_r=pnl_r,
        )
        rich_rows.append(_patch_confidence(row, conf))
        if outcome == "OPEN":
            next_allowed_i = max(next_allowed_i, i + forward_n + 1)
        else:
            exit_i = _exit_bar_index_on_anchor(anchor, closed_at, i, forward_n)
            next_allowed_i = max(next_allowed_i, exit_i + 1 + cool_n)

    initial = float(getattr(settings, "backtest_initial_equity_usd", 100_000.0) or 100_000.0)
    analytics = compute_full_analytics(rich_rows, initial_equity=initial)

    closed = [t for t in rich_rows if t.get("trade_status") != "OPEN"]
    wins = [t for t in closed if (t.get("pnl_usd") or 0) > 0]
    losses = [t for t in closed if (t.get("pnl_usd") or 0) < 0]
    win_rate = (len(wins) / len(closed) * 100.0) if closed else 0.0
    expectancy = (sum(float(t.get("pnl_r") or 0) for t in closed) / len(closed)) if closed else 0.0

    return {
        "symbol": symbol,
        "trades": rich_rows,
        "meta": {
            "anchor_timeframe": primary_tf,
            "scan_timeframes": list(timeframes),
            "forward_bars": forward_n,
            "cooldown_bars_after_close": cool_n,
            "min_rr_enforced": float(settings.min_rr),
        },
        "stats": {
            "trades": len(rich_rows),
            "closed": len(closed),
            "wins": len(wins),
            "losses": len(losses),
            "open": len(rich_rows) - len(closed),
            "win_rate": round(win_rate, 2),
            "expectancy_r": round(expectancy, 3),
            "avg_confidence": round(sum(t["confidence"] for t in rich_rows) / len(rich_rows), 2) if rich_rows else 0.0,
        },
        "analytics": analytics,
    }


async def portfolio_backtest(
    symbols: List[str],
    timeframes: Optional[List[str]] = None,
    bars: int = 800,
    walk_forward: int = 200,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Run ``backtest`` per symbol and merge rows sorted by entry time."""
    per_symbol: Dict[str, Any] = {}
    merged: List[Dict[str, Any]] = []
    for sym in symbols:
        out = await backtest(sym, timeframes=timeframes, bars=bars, walk_forward=walk_forward, **kwargs)
        per_symbol[sym] = {k: v for k, v in out.items() if k != "trades"}
        merged.extend(out.get("trades") or [])
    merged.sort(key=lambda t: t.get("opened_at") or "")
    initial = float(getattr(settings, "backtest_initial_equity_usd", 100_000.0) or 100_000.0)
    analytics = compute_full_analytics(merged, initial_equity=initial)
    closed = [t for t in merged if t.get("trade_status") != "OPEN"]
    wins = [t for t in closed if (t.get("pnl_usd") or 0) > 0]
    first_meta = (per_symbol.get(symbols[0]) or {}).get("meta") if symbols else None
    return {
        "portfolio": True,
        "symbols": symbols,
        "trades": merged,
        "meta": first_meta,
        "per_symbol": per_symbol,
        "stats": {
            "trades": len(merged),
            "closed": len(closed),
            "wins": len(wins),
            "losses": len([t for t in closed if (t.get("pnl_usd") or 0) < 0]),
            "open": len(merged) - len(closed),
            "win_rate": round(len(wins) / len(closed) * 100.0, 2) if closed else 0.0,
        },
        "analytics": analytics,
    }
