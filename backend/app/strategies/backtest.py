"""
Lightweight bar-by-bar backtester.

Replays historical OHLCV across the configured timeframe ladder, applies a
**simplified** subset of the live decision stack (direction proposal, trade
plan, confluence count, heuristic confidence only), then walks forward on the
primary timeframe to see whether TP1 / TP2 or SL is touched first within a
short bar window.

This is **not** the full ``generate_signal`` pipeline (no AI, smart_skip,
execution-quality gates, correlation, grade gate, etc.). Win rates over a few
dozen closed trades are **not** statistically meaningful — use ``meta`` in the
response and larger ``walk_forward`` for exploratory robustness only.

For **full-engine** replay across the top-N universe, see
``portfolio_scanner_backtest.run_portfolio_scanner_backtest``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional

import pandas as pd

from ..config import settings
from ..core.risk_manager import build_trade_plan
from ..core.signal_engine import _confluences, _propose_direction
from ..data.exchange import market_data
from ..utils.json_safe import sanitize_for_json
from ..utils.logger import get_logger

from .replay_analysis import (
    build_tf_map_at_cutoff,
    fetch_ohlcv_ladder,
    primary_timeframe,
    symbol_analysis_from_tf_map,
)

log = get_logger("apex.backtest")

# How many primary-TF bars we look ahead to decide TP vs SL (not tick-accurate).
FORWARD_HORIZON_BARS = 48
# Skip bars after a trade so we do not stack identical entries bar-after-bar.
COOLDOWN_BARS_BETWEEN_TRADES = 12
# Bump when response shape changes (clients can `jq .schema_version`).
BACKTEST_SCHEMA_VERSION = 2
# Below this many *closed* trades, win% swings wildly — do not treat as edge.
MIN_CLOSED_FOR_WINRATE_CONTEXT = 15


def _finite_float(x: Any, *, default: float = 0.0) -> float:
    """JSON-safe float (jq rejects NaN / Infinity which Python's json may emit)."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(v):
        return default
    return v


def _stats_skeleton(
    *,
    error: Optional[str] = None,
    message: Optional[str] = None,
    trades: int = 0,
    closed: int = 0,
    wins: int = 0,
    losses: int = 0,
    win_rate: float = 0.0,
    expectancy_r: float = 0.0,
    avg_confidence: float = 0.0,
) -> Dict[str, Any]:
    """Always the same keys so clients (e.g. jq '.stats') never see a missing object."""
    out: Dict[str, Any] = {
        "trades": trades,
        "closed": closed,
        "wins": wins,
        "losses": losses,
        "open": trades - closed,
        "win_rate": round(_finite_float(win_rate), 2),
        "expectancy_r": round(_finite_float(expectancy_r), 3),
        "avg_confidence": round(_finite_float(avg_confidence), 2),
        "message": message,
    }
    if error:
        out["error"] = error
    return out


def _backtest_meta(
    *,
    closed_trades: int,
    primary_tf: Optional[str],
    failed_timeframe: Optional[str] = None,
) -> Dict[str, Any]:
    """Always attached so `jq .meta` is never null on successful JSON responses."""
    meta: Dict[str, Any] = {
        "schema_version": BACKTEST_SCHEMA_VERSION,
        "model": "walkforward.heuristic_v1",
        "not_live_pipeline": True,
        "summary": (
            "Heuristic replay: direction + trade plan + confluence count + simple confidence. "
            "Does NOT run generate_signal (no smart_skip, execution_quality, BTC alignment, "
            "news filter, grade gate, or AI)."
        ),
        "forward_horizon_bars": FORWARD_HORIZON_BARS,
        "cooldown_bars_between_trades": COOLDOWN_BARS_BETWEEN_TRADES,
        "closed_trades": closed_trades,
        "win_rate_meaningful_sample": closed_trades >= MIN_CLOSED_FOR_WINRATE_CONTEXT,
        "primary_tf": primary_tf,
    }
    if failed_timeframe:
        meta["failed_timeframe"] = failed_timeframe
    return meta


@dataclass
class BacktestTrade:
    symbol: str
    timeframe: str
    direction: str
    opened_at: datetime
    closed_at: Optional[datetime]
    entry: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    rr: float
    confidence: float
    outcome: str  # 'TP1' | 'TP2' | 'SL' | 'OPEN'
    pnl_r: float  # PnL in R multiples

    def as_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "direction": self.direction,
            "opened_at": self.opened_at.isoformat(),
            "closed_at": self.closed_at.isoformat() if self.closed_at else None,
            "entry": _finite_float(self.entry),
            "stop_loss": _finite_float(self.stop_loss),
            "take_profit_1": _finite_float(self.take_profit_1),
            "take_profit_2": _finite_float(self.take_profit_2),
            "rr": round(_finite_float(self.rr), 4),
            "confidence": round(_finite_float(self.confidence), 2),
            "outcome": self.outcome,
            "pnl_r": round(_finite_float(self.pnl_r), 3),
        }


async def backtest(
    symbol: str,
    timeframes: Optional[List[str]] = None,
    bars: int = 800,
    walk_forward: int = 200,
) -> Dict[str, Any]:
    """
    Run a walk-forward backtest on `symbol`.

    `bars`         — how many bars of context the lowest TF has at the start.
    `walk_forward` — how many additional bars to step through, generating trade
                     attempts on each.
    """
    timeframes = timeframes or settings.scan_timeframes
    symbol = market_data._format_symbol(symbol)
    log.info("Backtest %s on %s, bars=%d walk=%d", symbol, timeframes, bars, walk_forward)

    dataframes, bad_tf = await fetch_ohlcv_ladder(
        symbol, timeframes, bars + walk_forward + 50, min_bars=bars + 10
    )
    if bad_tf is not None:
        df0 = None
        log.warning("Insufficient data for %s on %s", symbol, bad_tf)
        return sanitize_for_json(
            {
                "schema_version": BACKTEST_SCHEMA_VERSION,
                "trades": [],
                "symbol": symbol,
                "primary_tf": None,
                "stats": _stats_skeleton(
                    error=f"insufficient data for {bad_tf}",
                    message="OHLCV fetch did not return enough bars for this timeframe.",
                ),
                "meta": _backtest_meta(
                    closed_trades=0, primary_tf=None, failed_timeframe=bad_tf
                ),
            }
        )

    primary_tf = primary_timeframe(timeframes)
    anchor = dataframes[primary_tf]
    if len(anchor) < bars + 50:
        return sanitize_for_json(
            {
                "schema_version": BACKTEST_SCHEMA_VERSION,
                "trades": [],
                "symbol": symbol,
                "primary_tf": primary_tf,
                "stats": _stats_skeleton(
                    error=f"not enough anchor candles on {primary_tf} (len={len(anchor)})",
                    message="Anchor series shorter than bars + warmup; reduce bars or walk_forward.",
                ),
                "meta": _backtest_meta(closed_trades=0, primary_tf=primary_tf),
            }
        )

    walk_end = min(len(anchor) - 1, bars + walk_forward)
    trades: List[BacktestTrade] = []
    cooldown_until_idx = -1

    for i in range(bars, walk_end):
        if i < cooldown_until_idx:
            continue
        cutoff = anchor.index[i]
        tf_map = build_tf_map_at_cutoff(dataframes, timeframes, cutoff)
        analysis = symbol_analysis_from_tf_map(symbol, tf_map)
        if analysis is None:
            continue

        direction = _propose_direction(analysis)
        if direction is None:
            continue
        primary = analysis.primary_tf()
        if primary is None:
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
        confluences = _confluences(analysis, direction)
        if len(confluences) < 4:
            continue
        conf = min(100.0, 50.0 + 60.0 * abs(analysis.weighted_score) + 3.0 * len(confluences))
        if conf < settings.min_confidence - 5:
            continue

        forward = dataframes[primary_tf].loc[dataframes[primary_tf].index > cutoff].head(FORWARD_HORIZON_BARS)
        outcome = "OPEN"
        closed_at = None
        pnl_r = 0.0
        for ts, row in forward.iterrows():
            hi, lo = float(row["high"]), float(row["low"])
            if direction == "LONG":
                if lo <= plan.stop_loss:
                    outcome = "SL"
                    pnl_r = -1.0
                    closed_at = ts
                    break
                if hi >= plan.take_profit_2:
                    outcome = "TP2"
                    pnl_r = (plan.take_profit_2 - plan.entry) / (plan.entry - plan.stop_loss)
                    closed_at = ts
                    break
                if hi >= plan.take_profit_1:
                    outcome = "TP1"
                    pnl_r = (plan.take_profit_1 - plan.entry) / (plan.entry - plan.stop_loss)
                    closed_at = ts
                    break
            else:
                if hi >= plan.stop_loss:
                    outcome = "SL"
                    pnl_r = -1.0
                    closed_at = ts
                    break
                if lo <= plan.take_profit_2:
                    outcome = "TP2"
                    pnl_r = (plan.entry - plan.take_profit_2) / (plan.stop_loss - plan.entry)
                    closed_at = ts
                    break
                if lo <= plan.take_profit_1:
                    outcome = "TP1"
                    pnl_r = (plan.entry - plan.take_profit_1) / (plan.stop_loss - plan.entry)
                    closed_at = ts
                    break

        pnl_r = _finite_float(pnl_r)

        trades.append(
            BacktestTrade(
                symbol=symbol,
                timeframe=primary.timeframe,
                direction=direction,
                opened_at=cutoff.to_pydatetime() if hasattr(cutoff, "to_pydatetime") else cutoff,
                closed_at=closed_at.to_pydatetime() if closed_at is not None and hasattr(closed_at, "to_pydatetime") else closed_at,
                entry=plan.entry,
                stop_loss=plan.stop_loss,
                take_profit_1=plan.take_profit_1,
                take_profit_2=plan.take_profit_2,
                rr=plan.rr,
                confidence=round(conf, 2),
                outcome=outcome,
                pnl_r=pnl_r,
            )
        )
        cooldown_until_idx = i + COOLDOWN_BARS_BETWEEN_TRADES

    closed = [t for t in trades if t.outcome != "OPEN"]
    wins = [t for t in closed if t.pnl_r > 0]
    losses = [t for t in closed if t.pnl_r <= 0]
    win_rate = (len(wins) / len(closed) * 100.0) if closed else 0.0
    expectancy = (sum(t.pnl_r for t in closed) / len(closed)) if closed else 0.0
    closed_n = len(closed)
    if not trades:
        msg = (
            "No trades in this window — direction/confidence/confluence filters "
            "matched no bar (see backtest.py). Try more walk_forward or looser env gates."
        )
    elif closed_n < MIN_CLOSED_FOR_WINRATE_CONTEXT:
        msg = (
            f"Only {closed_n} closed trade(s) in this window — win% and expectancy_r are "
            "path-dependent noise, not proof of edge. Raise walk_forward (e.g. 1500–2000) "
            "or run many symbols; live signals use the full engine (gates + optional AI)."
        )
    else:
        msg = (
            f"{closed_n} closed trades — win% is still from the heuristic walk-forward only "
            "(not full generate_signal); use as coarse diagnostics only."
        )
    payload = {
        "schema_version": BACKTEST_SCHEMA_VERSION,
        "trades": [t.as_dict() for t in trades],
        "symbol": symbol,
        "primary_tf": primary_tf,
        "stats": _stats_skeleton(
            trades=len(trades),
            closed=closed_n,
            wins=len(wins),
            losses=len(losses),
            win_rate=win_rate,
            expectancy_r=expectancy,
            avg_confidence=(sum(t.confidence for t in trades) / len(trades)) if trades else 0.0,
            message=msg,
        ),
        "meta": _backtest_meta(closed_trades=closed_n, primary_tf=primary_tf),
    }
    return sanitize_for_json(payload)
