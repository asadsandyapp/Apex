"""
Time-based Market Behavior + Retail Psychology / Trap Engine.

Two related discretionary lenses that have nothing to do with classic
indicators:

1. **Time behavior at levels** — how long does price *spend* near key
   levels? Acceptance vs rejection vs auction failure tells you whether
   the market is digesting a level or just running it.

   - ``fast_rejection``    : wick + immediate close back through level.
   - ``slow_grind``        : multiple closes camped at level — weakens
                            mean-reversion trades.
   - ``acceptance``        : bars closing on the other side of level.
   - ``compression_release``: long compression then expansion ⇒ favours
                            breakout continuation.

2. **Retail psychology / trap detection** — emotional crowd behaviours:

   - **Breakout chase**  : strong impulse straight into HTF resistance.
   - **Panic spike**     : single-bar capitulation against the trend.
   - **Late entry**      : trend already mature + parabolic + entering now.
   - **Crowded long/short**: extreme funding + same-direction OI build.

Both produce small dataclasses; their *negatives* (slow grind, breakout
chase, late entry) downgrade or veto trades.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict, field
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .indicators import atr
from .smc import SMCSnapshot


@dataclass
class TimeBehavior:
    label: str   # 'fast_rejection' | 'slow_grind' | 'acceptance' | 'compression_release' | 'neutral'
    score: float
    reasons: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict:
        return asdict(self)


@dataclass
class RetailTrap:
    breakout_chase: bool
    panic_spike: bool
    late_entry: bool
    crowded: bool
    reasons: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict:
        return asdict(self)


def evaluate_time_behavior(df: pd.DataFrame, smc: SMCSnapshot, direction: str) -> TimeBehavior:
    if len(df) < 20:
        return TimeBehavior("neutral", 0.5, ["insufficient history"])

    closes = df["close"]
    highs = df["high"]
    lows = df["low"]
    last_close = float(closes.iloc[-1])

    a = atr(df, 14)
    last_atr = float(a.iloc[-1]) or last_close * 0.005

    # Nearest opposing key level
    if direction == "LONG":
        levels = [lv for lv in smc.resistance if lv > last_close]
        ref = min(levels) if levels else None
    elif direction == "SHORT":
        levels = [lv for lv in smc.support if lv < last_close]
        ref = max(levels) if levels else None
    else:
        ref = None

    reasons: List[str] = []
    if ref is None:
        return TimeBehavior("neutral", 0.5, ["no nearby opposing level"])

    band = 0.6 * last_atr
    # How many of the last 10 bars closed inside the band around ref?
    last10 = closes.tail(10)
    near_count = int(((last10 - ref).abs() <= band).sum())

    last_hi = float(highs.iloc[-1])
    last_lo = float(lows.iloc[-1])
    last_op = float(df["open"].iloc[-1])

    fast_reject = False
    if direction == "LONG" and last_hi > ref and last_close < ref - 0.2 * last_atr:
        fast_reject = True
    if direction == "SHORT" and last_lo < ref and last_close > ref + 0.2 * last_atr:
        fast_reject = True

    acceptance = False
    if direction == "LONG" and last_close > ref + 0.3 * last_atr and float(closes.iloc[-2]) > ref:
        acceptance = True
    if direction == "SHORT" and last_close < ref - 0.3 * last_atr and float(closes.iloc[-2]) < ref:
        acceptance = True

    slow_grind = near_count >= 5 and not fast_reject and not acceptance

    # Compression release: prior 10-bar range tight, current bar expands
    prev10_range = float(highs.iloc[-12:-2].max() - lows.iloc[-12:-2].min())
    last_range = float(last_hi - last_lo)
    compression_release = (
        prev10_range > 0
        and last_range >= 1.6 * (prev10_range / 10.0)
        and abs(last_close - last_op) >= 0.6 * last_range
    )

    if fast_reject:
        reasons.append("fast rejection")
        return TimeBehavior("fast_rejection", 0.8, reasons)
    if compression_release:
        reasons.append("compression release")
        return TimeBehavior("compression_release", 0.75, reasons)
    if acceptance:
        reasons.append("acceptance through level")
        return TimeBehavior("acceptance", 0.7, reasons)
    if slow_grind:
        reasons.append(f"slow grind ({near_count}/10 bars at level)")
        return TimeBehavior("slow_grind", 0.25, reasons)
    return TimeBehavior("neutral", 0.5, ["no decisive behaviour"])


def evaluate_retail_trap(
    df: pd.DataFrame,
    direction: str,
    smc: SMCSnapshot,
    funding_rate: Optional[float],
    open_interest: Optional[float],
    prev_open_interest: Optional[float],
    trend_extension_score: float,
) -> RetailTrap:
    reasons: List[str] = []
    if len(df) < 5:
        return RetailTrap(False, False, False, False, ["insufficient history"])

    last = df.iloc[-1]
    last_close = float(last["close"])
    last_open = float(last["open"])
    last_hi = float(last["high"])
    last_lo = float(last["low"])
    a = atr(df, 14)
    last_atr = float(a.iloc[-1]) or last_close * 0.005
    body = abs(last_close - last_open)

    # Breakout chase: strong bull body straight into nearest resistance OR
    # strong bear body straight into nearest support.
    breakout_chase = False
    if direction == "LONG":
        res = [lv for lv in smc.resistance if lv > last_close]
        if res:
            dist = min(res) - last_close
            if body >= 1.2 * last_atr and dist < 0.5 * last_atr:
                breakout_chase = True
                reasons.append("LONG body chasing into nearest resistance")
    elif direction == "SHORT":
        sup = [lv for lv in smc.support if lv < last_close]
        if sup:
            dist = last_close - max(sup)
            if body >= 1.2 * last_atr and dist < 0.5 * last_atr:
                breakout_chase = True
                reasons.append("SHORT body chasing into nearest support")

    # Panic spike: single bar with huge range and weak close on the other side
    panic_spike = False
    rng = max(1e-9, last_hi - last_lo)
    if rng >= 2.0 * last_atr:
        if direction == "LONG" and last_close < last_open and (last_close - last_lo) / rng < 0.3:
            panic_spike = True
            reasons.append("panic down spike near low")
        if direction == "SHORT" and last_close > last_open and (last_hi - last_close) / rng < 0.3:
            panic_spike = True
            reasons.append("panic up spike near high")

    # Late entry: trend extension already very high
    late_entry = trend_extension_score >= 0.85
    if late_entry:
        reasons.append("trend already over-extended")

    # Crowded: extreme funding aligned with proposed direction + OI rising fast
    crowded = False
    if funding_rate is not None:
        f = float(funding_rate)
        oi_change = None
        if open_interest is not None and prev_open_interest:
            oi_change = (open_interest - prev_open_interest) / max(1e-9, prev_open_interest)
        if direction == "LONG" and f > 0.0008 and (oi_change is None or oi_change > 0.04):
            crowded = True
            reasons.append(f"crowded LONG (funding={f * 100:.3f}%/period)")
        if direction == "SHORT" and f < -0.0008 and (oi_change is None or oi_change > 0.04):
            crowded = True
            reasons.append(f"crowded SHORT (funding={f * 100:.3f}%/period)")

    return RetailTrap(
        breakout_chase=bool(breakout_chase),
        panic_spike=bool(panic_spike),
        late_entry=bool(late_entry),
        crowded=bool(crowded),
        reasons=reasons,
    )
