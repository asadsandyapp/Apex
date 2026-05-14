"""
Walk-forward backtest using the **same** :func:`generate_signal` pipeline as live.

Replays historical OHLCV on the configured timeframe ladder, evaluates the
signal engine at each anchor bar (with ``as_of`` set to that bar's time so
session/news guards use **replay** time, not wall-clock), then forward-simulates
fills on the primary timeframe with conservative same-bar priority (stop
before targets).

Use this to answer: "Does the engine publish enough signals, and do TP1/TP2/TP3
outcomes look acceptable vs MIN_RR?" — not tick-perfect execution.
"""

from __future__ import annotations

import asyncio
import statistics
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from ..analysis.divergence import detect_divergences
from ..analysis.false_breakout import detect_false_breakout
from ..analysis.indicators import compute_indicators
from ..analysis.liquidity import detect_liquidity
from ..analysis.market_phase import detect_delivery_phase, detect_trend_maturity
from ..analysis.multi_tf import SymbolAnalysis, TFAnalysis, TF_WEIGHTS
from ..analysis.order_flow import detect_order_flow
from ..analysis.patterns import detect_patterns
from ..analysis.pd_zones import detect_pd
from ..analysis.regime import detect_regime
from ..analysis.smc import compute_smc
from ..analysis.volume_profile_advanced import compute_advanced_volume_profile
from ..config import settings
from ..core.signal_engine import GeneratedSignal, generate_signal
from ..data.exchange import market_data
from ..utils.logger import get_logger

log = get_logger("apex.backtest")

_OHLCV_CHUNK = 1000
_MAX_OHLCV_BACK_PAGES = 45

_TF_SECONDS: Dict[str, int] = {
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
    take_profit_3: Optional[float]
    rr_at_tp1: float
    rr_at_tp2: float
    rr_at_tp3: Optional[float]
    confidence: float
    setup_grade: str
    outcome: str  # 'TP1' | 'TP2' | 'TP3' | 'SL' | 'OPEN'
    pnl_r: float

    def as_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "direction": self.direction,
            "opened_at": self.opened_at.isoformat(),
            "closed_at": self.closed_at.isoformat() if self.closed_at else None,
            "entry": self.entry,
            "stop_loss": self.stop_loss,
            "take_profit_1": self.take_profit_1,
            "take_profit_2": self.take_profit_2,
            "take_profit_3": self.take_profit_3,
            "rr_at_tp1": round(self.rr_at_tp1, 3),
            "rr_at_tp2": round(self.rr_at_tp2, 3),
            "rr_at_tp3": round(self.rr_at_tp3, 3) if self.rr_at_tp3 is not None else None,
            "confidence": self.confidence,
            "setup_grade": self.setup_grade,
            "outcome": self.outcome,
            "pnl_r": round(self.pnl_r, 3),
        }


def _slice_to(df: pd.DataFrame, ts: pd.Timestamp) -> pd.DataFrame:
    return df.loc[df.index <= ts]


def _ts_to_aware_utc(ts: pd.Timestamp) -> datetime:
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            return ts.replace(tzinfo=timezone.utc)
        return ts.astimezone(timezone.utc)
    t = pd.Timestamp(ts)
    if t.tzinfo is None:
        t = t.tz_localize("UTC")
    return t.to_pydatetime()


def _required_history_seconds(
    timeframes: List[str],
    anchor_tf: str,
    bars: int,
    walk_forward: int,
) -> int:
    """Minimum shared wall-clock span so coarse TFs still have rows after start-align."""
    coarse_sec = max(_TF_SECONDS.get(tf, 3600) for tf in timeframes)
    anchor_sec = _TF_SECONDS.get(anchor_tf, 3600)
    anchor_window = anchor_sec * (bars + walk_forward + 120)
    coarse_window = coarse_sec * 60
    return int(max(anchor_window, coarse_window))


async def _extend_ohlcv_to_older(
    symbol: str,
    tf: str,
    df: pd.DataFrame,
    oldest_target: pd.Timestamp,
    *,
    chunk: int,
    max_rounds: int,
) -> pd.DataFrame:
    """Prepend older candles until ``df.index.min() <= oldest_target`` or pages exhausted."""
    tf_sec = _TF_SECONDS.get(tf, 3600)
    if df is None or len(df) == 0:
        return df
    tgt = oldest_target
    if isinstance(tgt, pd.Timestamp) and tgt.tzinfo is None:
        tgt = tgt.tz_localize("UTC")
    elif isinstance(tgt, pd.Timestamp):
        tgt = tgt.tz_convert("UTC")
    rounds = 0
    while df.index.min() > tgt and rounds < max_rounds:
        rounds += 1
        edge = df.index.min()
        since_ms = int((edge - pd.Timedelta(seconds=tf_sec * chunk)).timestamp() * 1000)
        prev = await market_data.fetch_ohlcv(symbol, timeframe=tf, limit=chunk, since_ms=since_ms)
        await asyncio.sleep(0)
        if prev is None or len(prev) == 0:
            break
        prev = prev.loc[prev.index < edge]
        if len(prev) == 0:
            break
        df = pd.concat([prev, df]).sort_index()
        df = df[~df.index.duplicated(keep="last")]
    return df


def _build_tf_analysis(df: pd.DataFrame, tf: str) -> TFAnalysis:
    inds = compute_indicators(df, tf)
    smc = compute_smc(df)
    pats = detect_patterns(df)
    regime = detect_regime(df)
    liquidity = detect_liquidity(df)
    pd_zones = detect_pd(df)
    order_flow = detect_order_flow(df)
    divergences = detect_divergences(df)
    fake_breakout = detect_false_breakout(df)
    vp_advanced = compute_advanced_volume_profile(df)
    delivery_phase = detect_delivery_phase(df, regime, smc, liquidity)
    trend_maturity = detect_trend_maturity(df, smc)
    return TFAnalysis(
        timeframe=tf,
        df=df,
        indicators=inds,
        smc=smc,
        patterns=pats,
        regime=regime,
        liquidity=liquidity,
        pd_zones=pd_zones,
        order_flow=order_flow,
        divergences=divergences,
        fake_breakout=fake_breakout,
        vp_advanced=vp_advanced,
        delivery_phase=delivery_phase,
        trend_maturity=trend_maturity,
    )


def _build_symbol_analysis(symbol: str, tf_map: Dict[str, TFAnalysis]) -> SymbolAnalysis:
    order = sorted(tf_map.keys(), key=lambda tf: TF_WEIGHTS.get(tf, 1.0))
    htf_keys = order[len(order) // 2 :] if len(order) > 1 else order
    htf_scores: List[float] = []
    htf_weights: List[float] = []
    for tf in htf_keys:
        w = TF_WEIGHTS.get(tf, 1.0)
        htf_scores.append(tf_map[tf].directional_score() * w)
        htf_weights.append(w)
    htf_score = sum(htf_scores) / max(1e-9, sum(htf_weights))
    if htf_score > 0.15:
        htf_bias = "bullish"
    elif htf_score < -0.15:
        htf_bias = "bearish"
    else:
        htf_bias = "neutral"

    weighted = 0.0
    total_w = 0.0
    for tf, ta in tf_map.items():
        w = TF_WEIGHTS.get(tf, 1.0)
        weighted += ta.directional_score() * w
        total_w += w
    weighted_score = weighted / max(1e-9, total_w)

    primary = tf_map[order[0]]
    return SymbolAnalysis(
        symbol=symbol,
        timeframes=tf_map,
        htf_bias=htf_bias,
        htf_score=htf_score,
        weighted_score=weighted_score,
        last_price=primary.indicators.last_close,
        atr_pct=primary.indicators.atr_pct,
    )


def _simulate_path(
    forward: pd.DataFrame,
    direction: str,
    entry: float,
    sl: float,
    tp1: float,
    tp2: float,
    tp3: Optional[float],
) -> Tuple[str, Optional[pd.Timestamp], float]:
    """
    Conservative intrabar priority: if SL and a TP could both print inside
    the same candle, count the stop first.
    """
    risk = abs(entry - sl)
    if risk <= 0:
        return "OPEN", None, 0.0

    for ts, row in forward.iterrows():
        hi, lo = float(row["high"]), float(row["low"])
        if direction == "LONG":
            if lo <= sl:
                return "SL", ts, -1.0
            if tp3 is not None and hi >= tp3:
                return "TP3", ts, (tp3 - entry) / risk
            if hi >= tp2:
                return "TP2", ts, (tp2 - entry) / risk
            if hi >= tp1:
                return "TP1", ts, (tp1 - entry) / risk
        else:
            if hi >= sl:
                return "SL", ts, -1.0
            if tp3 is not None and lo <= tp3:
                return "TP3", ts, (entry - tp3) / risk
            if lo <= tp2:
                return "TP2", ts, (entry - tp2) / risk
            if lo <= tp1:
                return "TP1", ts, (entry - tp1) / risk
    return "OPEN", None, 0.0


def _aggregate_stats(trades: List[BacktestTrade]) -> Dict[str, Any]:
    closed = [t for t in trades if t.outcome != "OPEN"]
    wins = [t for t in closed if t.pnl_r > 0]
    losses = [t for t in closed if t.pnl_r <= 0]
    rr1_list = [t.rr_at_tp1 for t in trades]
    pnl_list = [t.pnl_r for t in closed]

    def _median(xs: List[float]) -> Optional[float]:
        if not xs:
            return None
        return float(statistics.median(xs))

    outcomes: Dict[str, int] = {}
    for t in trades:
        outcomes[t.outcome] = outcomes.get(t.outcome, 0) + 1

    return {
        "signals": len(trades),
        "closed": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "open": outcomes.get("OPEN", 0),
        "win_rate_pct": round(len(wins) / len(closed) * 100.0, 2) if closed else 0.0,
        "expectancy_r": round(sum(pnl_list) / len(pnl_list), 4) if pnl_list else 0.0,
        "avg_pnl_r": round(sum(pnl_list) / len(pnl_list), 4) if pnl_list else 0.0,
        "median_pnl_r": round(_median(pnl_list), 4) if pnl_list else None,
        "avg_rr_at_tp1": round(sum(rr1_list) / len(rr1_list), 4) if rr1_list else 0.0,
        "median_rr_at_tp1": round(_median(rr1_list), 4) if rr1_list else None,
        "outcomes": outcomes,
        "avg_confidence": round(sum(t.confidence for t in trades) / len(trades), 2) if trades else 0.0,
    }


async def backtest(
    symbol: str,
    timeframes: Optional[List[str]] = None,
    *,
    anchor_timeframe: Optional[str] = None,
    bars: int = 300,
    walk_forward: int = 1200,
    forward_bars: int = 96,
    max_signals: int = 400,
    use_ai: bool = False,
    anchor_step: int = 1,
    progress_every: int = 50,
) -> Dict[str, Any]:
    """
    Walk-forward replay on ``symbol``.

    Parameters
    ----------
    bars
        Minimum bars required on each TF before the first evaluation step.
    walk_forward
        Number of anchor bars to step through (depth of history test).
    anchor_timeframe
        Which TF's calendar to step (defaults to **coarsest** in the ladder so
        one step ≈ more calendar time — better for multi-month windows).
    forward_bars
        Max primary-TF candles to simulate after each signal.
    max_signals
        Stop early after this many emitted signals (saves CPU).
    use_ai
        Keep ``False`` for reproducible bulk tests (recommended).
    anchor_step
        Evaluate every Nth anchor bar only (``2`` ≈ 2× faster, coarser time grid).
        Default ``1`` = every bar. Large runs are CPU-heavy; try ``2``–``4`` first.
    progress_every
        Emit a log line every this many **loop** iterations so long runs do not
        look stuck (each iteration rebuilds all TFs and calls ``generate_signal``).
    """
    timeframes = timeframes or list(settings.scan_timeframes)
    if not timeframes:
        return {"trades": [], "stats": {"error": "no timeframes"}}

    await market_data.start()

    anchor_tf = anchor_timeframe or max(timeframes, key=lambda tf: TF_WEIGHTS.get(tf, 1.0))
    if anchor_tf not in timeframes:
        anchor_tf = max(timeframes, key=lambda tf: TF_WEIGHTS.get(tf, 1.0))

    wall_sec = _required_history_seconds(timeframes, anchor_tf, bars, walk_forward)
    log.info(
        "Backtest %s TFs=%s anchor=%s wall≈%dd walk=%d",
        symbol,
        timeframes,
        anchor_tf,
        max(1, wall_sec // 86400),
        walk_forward,
    )

    dataframes: Dict[str, pd.DataFrame] = {}
    for tf in timeframes:
        df = await market_data.fetch_ohlcv(symbol, timeframe=tf, limit=_OHLCV_CHUNK)
        if df is None or len(df) < max(80, bars + 15):
            log.warning("Insufficient data for %s on %s", symbol, tf)
            return {"trades": [], "stats": {"error": f"insufficient data for {tf}"}}
        dataframes[tf] = df

    common_end = min(d.index.max() for d in dataframes.values())
    oldest_target = common_end - pd.Timedelta(seconds=wall_sec)

    for tf in timeframes:
        df = dataframes[tf].loc[:common_end].copy()
        df = await _extend_ohlcv_to_older(
            symbol,
            tf,
            df,
            oldest_target,
            chunk=_OHLCV_CHUNK,
            max_rounds=_MAX_OHLCV_BACK_PAGES,
        )
        if df.index.min() > oldest_target:
            log.warning(
                "Backtest %s %s: oldest candle %s is newer than target %s after %d page(s)",
                symbol,
                tf,
                df.index.min(),
                oldest_target,
                _MAX_OHLCV_BACK_PAGES,
            )
        dataframes[tf] = df

    # Align start time across TFs: each initial ``limit`` pulls the last N bars of that TF,
    # so naive max(min) without paging left 4h with only ~30 rows when 5m capped depth.
    common_start = max(d.index.min() for d in dataframes.values())
    for tf in list(dataframes.keys()):
        dataframes[tf] = dataframes[tf].loc[common_start:].copy()
        if len(dataframes[tf]) < 50:
            log.warning("After TF start-align, insufficient rows for %s on %s", symbol, tf)
            return {"trades": [], "stats": {"error": f"insufficient rows after align for {tf}"}}

    anchor = dataframes[anchor_tf]
    primary_tf = min(timeframes, key=lambda tf: TF_WEIGHTS.get(tf, 1.0))
    primary_series = dataframes[primary_tf]

    anchor_idx_end = min(len(anchor) - 1, bars + walk_forward - 1)
    if anchor_idx_end <= bars:
        return {"trades": [], "stats": {"error": "walk_forward too small for bars"}}

    trades: List[BacktestTrade] = []
    reject_hist: Dict[str, int] = {}
    skipped_cooldown = 0
    incomplete_tf_skips = 0
    generate_signal_calls = 0
    cooldown_until = -1
    sec = _TF_SECONDS.get(anchor_tf, 3600)
    cooldown_bars = max(1, int(settings.signal_cooldown_seconds / sec))
    step = max(1, int(anchor_step))
    anchor_range = range(bars, anchor_idx_end + 1, step)
    total_anchor_steps = len(anchor_range)
    t0 = time.perf_counter()
    log.info(
        "Backtest %s: entering walk-forward (~%d steps, anchor_step=%d). "
        "Each step rebuilds all TFs and runs generate_signal — this is slow.",
        symbol,
        total_anchor_steps,
        step,
    )

    for loop_n, i in enumerate(anchor_range):
        if loop_n == 0:
            log.info(
                "Backtest %s: first anchor index=%d (building %d TFs + pipeline…)",
                symbol,
                i,
                len(timeframes),
            )
        if len(trades) >= max_signals:
            break
        if loop_n % 5 == 0:
            await asyncio.sleep(0)
        if progress_every > 0 and loop_n > 0 and loop_n % progress_every == 0:
            elapsed = time.perf_counter() - t0
            log.info(
                "Backtest %s progress: step %d/%d (anchor idx %d) signals=%d elapsed=%.1fs",
                symbol,
                loop_n,
                total_anchor_steps,
                i,
                len(trades),
                elapsed,
            )
        if i < cooldown_until:
            skipped_cooldown += 1
            continue
        cutoff = anchor.index[i]
        tf_map: Dict[str, TFAnalysis] = {}
        for tf, df in dataframes.items():
            sliced = _slice_to(df, cutoff)
            if len(sliced) < 50:
                continue
            tf_map[tf] = _build_tf_analysis(sliced, tf)
        if len(tf_map) < len(timeframes):
            incomplete_tf_skips += 1
            reject_hist["_incomplete_tf_slice"] = reject_hist.get("_incomplete_tf_slice", 0) + 1
            continue

        analysis = _build_symbol_analysis(symbol, tf_map)
        as_of = _ts_to_aware_utc(cutoff)
        extras: Dict[str, Any] = {
            "session_pnl_pct": 0.0,
            "oi_roc_fast": None,
            "oi_roc_slow": None,
            "apex_backtest": True,
        }

        audit_row: List[Dict[str, Any]] = []
        generate_signal_calls += 1
        sig: Optional[GeneratedSignal] = await generate_signal(
            analysis,
            extras=extras,
            use_ai=use_ai,
            audit=audit_row,
            as_of=as_of,
        )
        if sig is None:
            if audit_row:
                failed = next((s for s in reversed(audit_row) if s.get("ok") is False), None)
                if failed:
                    stg = str(failed.get("stage") or "unknown")
                    reject_hist[stg] = reject_hist.get(stg, 0) + 1
            continue

        plan = sig.plan
        entry = plan.entry
        sl = plan.stop_loss
        tp1, tp2 = plan.take_profit_1, plan.take_profit_2
        tp3 = plan.take_profit_3

        forward = primary_series.loc[primary_series.index > cutoff].head(forward_bars)
        outcome, closed_ts, pnl_r = _simulate_path(forward, sig.direction.value, entry, sl, tp1, tp2, tp3)

        closed_dt = _ts_to_aware_utc(closed_ts) if closed_ts is not None else None
        trades.append(
            BacktestTrade(
                symbol=symbol,
                timeframe=sig.timeframe,
                direction=sig.direction.value,
                opened_at=as_of,
                closed_at=closed_dt,
                entry=entry,
                stop_loss=sl,
                take_profit_1=tp1,
                take_profit_2=tp2,
                take_profit_3=tp3,
                rr_at_tp1=sig.rr_at_tp1,
                rr_at_tp2=sig.rr_at_tp2,
                rr_at_tp3=sig.rr_at_tp3,
                confidence=sig.confidence,
                setup_grade=sig.setup_grade,
                outcome=outcome,
                pnl_r=pnl_r,
            )
        )
        cooldown_until = i + cooldown_bars * step

    elapsed_total = time.perf_counter() - t0
    log.info(
        "Backtest %s finished: signals=%d anchor_step=%d elapsed=%.1fs",
        symbol,
        len(trades),
        step,
        elapsed_total,
    )

    stats = _aggregate_stats(trades)
    stats.update(
        {
            "symbol": symbol,
            "timeframes": timeframes,
            "anchor_timeframe": anchor_tf,
            "primary_timeframe": primary_tf,
            "bars_warmup": bars,
            "walk_forward_steps": walk_forward,
            "anchor_step": step,
            "elapsed_seconds": round(elapsed_total, 2),
            "forward_bars": forward_bars,
            "max_signals_cap": max_signals,
            "rejection_histogram": reject_hist,
            "replay_diagnostics": {
                "planned_anchor_steps": total_anchor_steps,
                "generate_signal_calls": generate_signal_calls,
                "skipped_cooldown_steps": skipped_cooldown,
                "incomplete_tf_skips": incomplete_tf_skips,
            },
            "apex_backtest_note": (
                "Replay uses extras['apex_backtest']=True: relaxed confluence, confidence, "
                "grade, execution quality, smart_skip, ATR news pause, HTF lock, and some gates vs live."
            ),
            "note": (
                "Candle-level simulation: same-bar SL before TP. Uses generate_signal "
                "(no AI by default). Not tick-accurate; use for relative engine quality only."
            ),
        }
    )
    return {"trades": [t.as_dict() for t in trades], "stats": stats}


async def portfolio_backtest(
    symbols: List[str],
    timeframes: Optional[List[str]] = None,
    *,
    anchor_timeframe: Optional[str] = None,
    bars: int = 300,
    walk_forward: int = 1200,
    forward_bars: int = 96,
    max_signals_per_symbol: int = 120,
    min_total_signals: int = 200,
    anchor_step: int = 1,
    progress_every: int = 50,
) -> Dict[str, Any]:
    """
    Run :func:`backtest` across many symbols and aggregate RR / PnL stats.

    Stops early once ``min_total_signals`` trades are collected (if reached).
    """
    await market_data.start()
    all_trades: List[BacktestTrade] = []
    per_symbol: Dict[str, Any] = {}

    for sym in symbols:
        sym = sym.strip()
        if not sym:
            continue
        one = await backtest(
            sym,
            timeframes=timeframes,
            anchor_timeframe=anchor_timeframe,
            bars=bars,
            walk_forward=walk_forward,
            forward_bars=forward_bars,
            max_signals=max_signals_per_symbol,
            use_ai=False,
            anchor_step=anchor_step,
            progress_every=progress_every,
        )
        st = one.get("stats") or {}
        per_symbol[sym] = {k: v for k, v in st.items() if k != "note"}
        for row in one.get("trades") or []:
            all_trades.append(
                BacktestTrade(
                    symbol=row["symbol"],
                    timeframe=row["timeframe"],
                    direction=row["direction"],
                    opened_at=datetime.fromisoformat(row["opened_at"].replace("Z", "+00:00")),
                    closed_at=(
                        datetime.fromisoformat(row["closed_at"].replace("Z", "+00:00"))
                        if row.get("closed_at")
                        else None
                    ),
                    entry=float(row["entry"]),
                    stop_loss=float(row["stop_loss"]),
                    take_profit_1=float(row["take_profit_1"]),
                    take_profit_2=float(row["take_profit_2"]),
                    take_profit_3=float(row["take_profit_3"]) if row.get("take_profit_3") is not None else None,
                    rr_at_tp1=float(row["rr_at_tp1"]),
                    rr_at_tp2=float(row["rr_at_tp2"]),
                    rr_at_tp3=float(row["rr_at_tp3"]) if row.get("rr_at_tp3") is not None else None,
                    confidence=float(row["confidence"]),
                    setup_grade=str(row.get("setup_grade") or ""),
                    outcome=row["outcome"],
                    pnl_r=float(row["pnl_r"]),
                )
            )
        if len(all_trades) >= min_total_signals:
            break

    agg = _aggregate_stats(all_trades)
    agg.update(
        {
            "symbols_tested": list(per_symbol.keys()),
            "min_total_signals_target": min_total_signals,
            "note": (
                "Portfolio aggregate — expectancy and median RR matter more than win rate "
                "for judging this engine. Interpret with sample size caveat."
            ),
        }
    )
    return {
        "stats": agg,
        "per_symbol": per_symbol,
        "trades": [t.as_dict() for t in all_trades],
    }
