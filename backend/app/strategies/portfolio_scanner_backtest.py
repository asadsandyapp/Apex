"""
Portfolio walk-forward replay — **full** ``generate_signal`` stack vs historical OHLCV.

Replays the Apex **scanner + analyser** path (multi-TF ladder → ``generate_signal``,
no AI by default) across the top-N volume symbols, resolves TP1/TP2 vs SL on the
primary timeframe, then aggregates **win rate**, **expectancy (R)**, and **max
drawdown (R)** on the combined closed-trade stream sorted by exit time.

**Caveats**
  * Bar-level fills (not tick); ``FORWARD_HORIZON`` bars of lookahead per signal.
  * ``correlation`` singleton is **mutated** per replay bar from sliced BTC/ETH
    ladders (same cutoff as the alt) then restored — replays run **sequentially**
    to avoid races.
  * Funding / OI extras are omitted (neutral derivatives context) unless extended later.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from ..analysis.correlation import correlation
from ..config import settings
from ..core.signal_engine import generate_signal
from ..data.exchange import market_data
from ..utils.json_safe import sanitize_for_json
from ..utils.logger import get_logger

from .replay_analysis import (
    build_tf_map_at_cutoff,
    fetch_ohlcv_ladder,
    primary_timeframe,
    symbol_analysis_from_tf_map,
)

log = get_logger("apex.portfolio_bt")

PORTFOLIO_SCHEMA_VERSION = 1
FORWARD_HORIZON_BARS = 48
COOLDOWN_BARS_BETWEEN_TRADES = 12
DEFAULT_ANCHOR_STEP = 2


@dataclass
class LeaderSnapshot:
    btc_bias: Any
    btc_score: float
    eth_bias: Any
    eth_score: float
    updated_at: Any


def _backup_correlation() -> LeaderSnapshot:
    c = correlation
    return LeaderSnapshot(c.btc_bias, c.btc_score, c.eth_bias, c.eth_score, c.updated_at)


def _restore_correlation(snap: LeaderSnapshot) -> None:
    c = correlation
    c.btc_bias = snap.btc_bias
    c.btc_score = snap.btc_score
    c.eth_bias = snap.eth_bias
    c.eth_score = snap.eth_score
    c.updated_at = snap.updated_at


def _apply_leader_at_cutoff(
    btc_analysis,
    eth_analysis: Optional[Any],
) -> None:
    c = correlation
    c.updated_at = datetime.now(timezone.utc)
    c.btc_bias = btc_analysis.htf_bias
    c.btc_score = float(btc_analysis.htf_score)
    if eth_analysis is not None:
        c.eth_bias = eth_analysis.htf_bias
        c.eth_score = float(eth_analysis.htf_score)


def _finite_float(x: Any, *, default: float = 0.0) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(v):
        return default
    return v


def _resolve_forward(
    direction: str,
    plan: Any,
    forward: pd.DataFrame,
) -> Tuple[str, Optional[pd.Timestamp], float]:
    outcome = "OPEN"
    closed_at: Optional[pd.Timestamp] = None
    pnl_r = 0.0
    for ts, row in forward.iterrows():
        hi, lo = float(row["high"]), float(row["low"])
        if direction == "LONG":
            if lo <= plan.stop_loss:
                outcome, closed_at, pnl_r = "SL", ts, -1.0
                break
            if hi >= plan.take_profit_2:
                outcome, closed_at = "TP2", ts
                pnl_r = (plan.take_profit_2 - plan.entry) / (plan.entry - plan.stop_loss)
                break
            if hi >= plan.take_profit_1:
                outcome, closed_at = "TP1", ts
                pnl_r = (plan.take_profit_1 - plan.entry) / (plan.entry - plan.stop_loss)
                break
        else:
            if hi >= plan.stop_loss:
                outcome, closed_at, pnl_r = "SL", ts, -1.0
                break
            if lo <= plan.take_profit_2:
                outcome, closed_at = "TP2", ts
                pnl_r = (plan.entry - plan.take_profit_2) / (plan.stop_loss - plan.entry)
                break
            if lo <= plan.take_profit_1:
                outcome, closed_at = "TP1", ts
                pnl_r = (plan.entry - plan.take_profit_1) / (plan.stop_loss - plan.entry)
                break
    return outcome, closed_at, _finite_float(pnl_r)


def _max_drawdown_r(events: List[Tuple[Any, float]]) -> float:
    """Max peak-to-trough drawdown on cumulative R, events sorted by exit time."""
    if not events:
        return 0.0
    ordered = sorted(events, key=lambda x: x[0])
    eq = 0.0
    peak = 0.0
    mdd = 0.0
    for _, r in ordered:
        eq += r
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    return round(mdd, 4)


async def _replay_one_symbol(
    symbol: str,
    timeframes: List[str],
    bars: int,
    walk_forward: int,
    anchor_step: int,
    btc_frames: Dict[str, pd.DataFrame],
    eth_frames: Optional[Dict[str, pd.DataFrame]],
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Returns (trade dicts, error)."""
    sym = market_data._format_symbol(symbol)
    limit = bars + walk_forward + 50
    dfs, bad = await fetch_ohlcv_ladder(sym, timeframes, limit, min_bars=bars + 10)
    if bad is not None:
        return [], f"ohlcv:{bad}"

    primary_tf = primary_timeframe(timeframes)
    anchor = dfs[primary_tf]
    if len(anchor) < bars + 50:
        return [], "anchor_short"

    walk_end = min(len(anchor) - 1, bars + walk_forward)
    out: List[Dict[str, Any]] = []
    cooldown_until = -1

    for i in range(bars, walk_end, anchor_step):
        if i < cooldown_until:
            continue
        cutoff = anchor.index[i]

        btc_map = build_tf_map_at_cutoff(btc_frames, timeframes, cutoff)
        btc_a = symbol_analysis_from_tf_map("BTC/USDT", btc_map)
        if btc_a is None:
            continue
        eth_a = None
        if eth_frames:
            eth_map = build_tf_map_at_cutoff(eth_frames, timeframes, cutoff)
            eth_a = symbol_analysis_from_tf_map("ETH/USDT", eth_map)

        snap = _backup_correlation()
        try:
            _apply_leader_at_cutoff(btc_a, eth_a)
            alt_map = build_tf_map_at_cutoff(dfs, timeframes, cutoff)
            analysis = symbol_analysis_from_tf_map(sym, alt_map)
            if analysis is None:
                continue
            extras: Dict[str, Any] = {"fear_greed": None}
            sig = await generate_signal(analysis, extras=extras, use_ai=False)
            if sig is None:
                continue
            direction = sig.direction.value
            plan = sig.plan
            forward = dfs[primary_tf].loc[dfs[primary_tf].index > cutoff].head(FORWARD_HORIZON_BARS)
            outcome, closed_ts, pnl_r = _resolve_forward(direction, plan, forward)
            opened = cutoff.to_pydatetime() if hasattr(cutoff, "to_pydatetime") else cutoff
            closed_dt = (
                closed_ts.to_pydatetime()
                if closed_ts is not None and hasattr(closed_ts, "to_pydatetime")
                else closed_ts
            )
            out.append(
                {
                    "symbol": sym,
                    "timeframe": sig.timeframe,
                    "direction": direction,
                    "opened_at": opened.isoformat() if hasattr(opened, "isoformat") else str(opened),
                    "closed_at": closed_dt.isoformat() if closed_dt and hasattr(closed_dt, "isoformat") else None,
                    "entry": _finite_float(plan.entry),
                    "stop_loss": _finite_float(plan.stop_loss),
                    "take_profit_1": _finite_float(plan.take_profit_1),
                    "take_profit_2": _finite_float(plan.take_profit_2),
                    "rr": round(_finite_float(plan.rr), 4),
                    "confidence": _finite_float(sig.confidence),
                    "setup_grade": sig.setup_grade,
                    "outcome": outcome,
                    "pnl_r": round(pnl_r, 4),
                    "sort_ts": closed_ts if closed_ts is not None else pd.Timestamp(opened),
                }
            )
            cooldown_until = i + COOLDOWN_BARS_BETWEEN_TRADES
        finally:
            _restore_correlation(snap)

    return out, None


def _summarize_trades(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    closed = [t for t in trades if t.get("outcome") != "OPEN"]
    wins = [t for t in closed if float(t.get("pnl_r") or 0) > 0]
    losses = [t for t in closed if float(t.get("pnl_r") or 0) <= 0]
    n_closed = len(closed)
    wr = (len(wins) / n_closed * 100.0) if n_closed else 0.0
    exp = (sum(float(t.get("pnl_r") or 0) for t in closed) / n_closed) if n_closed else 0.0
    dd_events: List[Tuple[Any, float]] = []
    for t in closed:
        ts = t.get("sort_ts")
        if ts is not None and hasattr(ts, "timestamp"):
            dd_events.append((ts, float(t.get("pnl_r") or 0)))
        else:
            dd_events.append((t.get("closed_at") or t.get("opened_at"), float(t.get("pnl_r") or 0)))
    mdd = _max_drawdown_r(dd_events)
    return {
        "trades": len(trades),
        "closed": n_closed,
        "wins": len(wins),
        "losses": len(losses),
        "open": len(trades) - n_closed,
        "win_rate": round(wr, 2),
        "expectancy_r": round(exp, 4),
        "max_drawdown_r": mdd,
    }


async def run_portfolio_scanner_backtest(
    *,
    symbol_limit: Optional[int] = None,
    timeframes: Optional[List[str]] = None,
    bars: int = 400,
    walk_forward: int = 200,
    anchor_step: int = DEFAULT_ANCHOR_STEP,
) -> Dict[str, Any]:
    """
    Walk-forward replay across ``top_symbols`` using ``generate_signal`` (no AI).

    Runs **sequentially** per symbol so ``correlation`` leader snapshots stay coherent.
    """
    tfs = timeframes or settings.scan_timeframes
    limit = bars + walk_forward + 50
    lim = symbol_limit if symbol_limit is not None else settings.top_symbols_limit

    symbols = await market_data.top_symbols(limit=lim)
    if not symbols:
        return sanitize_for_json(
            {
                "schema_version": PORTFOLIO_SCHEMA_VERSION,
                "aggregate": _summarize_trades([]),
                "by_symbol": [],
                "trades": [],
                "meta": {"error": "no_symbols", "message": "top_symbols() returned empty"},
            }
        )

    btc_frames, btc_bad = await fetch_ohlcv_ladder("BTC/USDT", tfs, limit, min_bars=bars + 10)
    if btc_bad:
        return sanitize_for_json(
            {
                "schema_version": PORTFOLIO_SCHEMA_VERSION,
                "aggregate": _summarize_trades([]),
                "by_symbol": [],
                "trades": [],
                "meta": {"error": f"btc_ohlcv:{btc_bad}"},
            }
        )

    eth_frames: Optional[Dict[str, pd.DataFrame]] = None
    eth_tmp, eth_bad = await fetch_ohlcv_ladder("ETH/USDT", tfs, limit, min_bars=bars + 10)
    if eth_bad is None:
        eth_frames = eth_tmp

    all_trades: List[Dict[str, Any]] = []
    dd_events_global: List[Tuple[Any, float]] = []
    per_sym: List[Dict[str, Any]] = []

    log.info(
        "Portfolio scanner backtest: %d symbols, tfs=%s bars=%d walk=%d step=%d",
        len(symbols),
        tfs,
        bars,
        walk_forward,
        anchor_step,
    )

    for sym in symbols:
        rows, err = await _replay_one_symbol(sym, tfs, bars, walk_forward, anchor_step, btc_frames, eth_frames)
        for r in rows:
            if r.get("outcome") != "OPEN" and r.get("sort_ts") is not None:
                dd_events_global.append((r["sort_ts"], float(r.get("pnl_r") or 0)))
        for r in rows:
            all_trades.append({k: v for k, v in r.items() if k != "sort_ts"})
        st = _summarize_trades([{k: v for k, v in r.items() if k != "sort_ts"} for r in rows])
        st["symbol"] = market_data._format_symbol(sym)
        if err:
            st["error"] = err
        per_sym.append(st)

    agg = _summarize_trades(all_trades)
    agg["max_drawdown_r"] = _max_drawdown_r(dd_events_global)

    payload = {
        "schema_version": PORTFOLIO_SCHEMA_VERSION,
        "model": "portfolio.generate_signal_walkforward_v1",
        "symbols_scanned": len(symbols),
        "timeframes": tfs,
        "bars": bars,
        "walk_forward": walk_forward,
        "anchor_step": anchor_step,
        "forward_horizon_bars": FORWARD_HORIZON_BARS,
        "use_ai": False,
        "aggregate": agg,
        "by_symbol": per_sym,
        "trades": all_trades[:500],
        "trades_truncated": max(0, len(all_trades) - 500),
        "meta": {
            "summary": (
                "Full generate_signal replay per bar (no AI). BTC/ETH correlation refreshed "
                "each bar from sliced leaders. Drawdown is max peak-to-trough on cumulative R "
                "of closed trades ordered by closed_at. Bar fills only — not tick execution."
            ),
        },
    }
    return sanitize_for_json(payload)
