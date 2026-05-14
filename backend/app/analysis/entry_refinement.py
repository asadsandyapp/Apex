"""
Entry Refinement + Displacement / Impulse Engine.

Refines the *moment* of entry rather than just direction. An "elite" trader
does not enter on a feeling — they require, in some combination:

  * a **reclaim** of a swept liquidity level (failed breakdown / breakout trap),
  * a **displacement candle** (big body, dominance of body over wick),
  * an **impulse confirmation** (1–2 follow-through bars in the same direction),
  * **microstructure agreement** (last few candles printing the new intent).

This module produces a small bundle of booleans + a 0..1 quality score that
the engine uses as a gate ("require reclaim or displacement after sweep")
and as a confluence ("displacement candle confirms").
"""

from __future__ import annotations

from dataclasses import dataclass, asdict, field
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .indicators import atr
from .liquidity import LiquiditySnapshot
from .smc import SMCSnapshot


@dataclass
class Displacement:
    present: bool
    direction: Optional[str]   # 'bull' | 'bear'
    body_atr: float            # body size relative to ATR
    body_ratio: float          # body / total range  (0..1)
    follow_through: bool       # next bar continues
    score: float               # 0..1

    def as_dict(self) -> Dict:
        return asdict(self)


@dataclass
class EntryRefinement:
    reclaim: Optional[str]     # 'bull' (failed breakdown) | 'bear' (failed breakout) | None
    displacement: Displacement
    impulse_bars: int          # contiguous bars in proposed direction
    micro_aligned: bool        # last 3 closes net move in proposed direction
    refined: bool              # at least one strong refinement present
    score: float               # 0..1 composite
    reasons: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict:
        return {
            "reclaim": self.reclaim,
            "displacement": self.displacement.as_dict(),
            "impulse_bars": self.impulse_bars,
            "micro_aligned": self.micro_aligned,
            "refined": self.refined,
            "score": self.score,
            "reasons": self.reasons,
        }


def _detect_displacement(df: pd.DataFrame, last_atr: float) -> Displacement:
    if len(df) < 2 or last_atr <= 0:
        return Displacement(False, None, 0.0, 0.0, False, 0.0)

    last_open = float(df["open"].iloc[-1])
    last_close = float(df["close"].iloc[-1])
    last_high = float(df["high"].iloc[-1])
    last_low = float(df["low"].iloc[-1])
    body = abs(last_close - last_open)
    rng = max(1e-9, last_high - last_low)
    body_atr = body / last_atr
    body_ratio = body / rng

    direction: Optional[str] = None
    if last_close > last_open:
        direction = "bull"
    elif last_close < last_open:
        direction = "bear"

    present = body_atr >= 1.0 and body_ratio >= 0.55

    follow = False
    if present and len(df) >= 3:
        prev_open = float(df["open"].iloc[-2])
        prev_close = float(df["close"].iloc[-2])
        if direction == "bull" and prev_close > prev_open and last_close > prev_close:
            follow = True
        if direction == "bear" and prev_close < prev_open and last_close < prev_close:
            follow = True

    score = 0.0
    if present:
        score = min(1.0, 0.4 + 0.4 * min(1.5, body_atr) / 1.5 + 0.2 * body_ratio)
        if follow:
            score = min(1.0, score + 0.1)
    return Displacement(
        present=bool(present),
        direction=direction,
        body_atr=round(body_atr, 3),
        body_ratio=round(body_ratio, 3),
        follow_through=bool(follow),
        score=round(score, 3),
    )


def _detect_reclaim(df: pd.DataFrame, smc: SMCSnapshot, liquidity: Optional[LiquiditySnapshot]) -> Optional[str]:
    """Failed breakdown (bull reclaim) or failed breakout (bear reclaim) in the last 3 bars."""
    if len(df) < 3:
        return None
    last3 = df.tail(3)
    swept_low = False
    swept_high = False
    if liquidity is not None:
        if liquidity.equal_lows:
            ref_low = min(liquidity.equal_lows)
            if (last3["low"].min() < ref_low) and (float(last3["close"].iloc[-1]) > ref_low):
                swept_low = True
        if liquidity.equal_highs:
            ref_high = max(liquidity.equal_highs)
            if (last3["high"].max() > ref_high) and (float(last3["close"].iloc[-1]) < ref_high):
                swept_high = True
    if not swept_low and smc.pivots_low:
        ref_low = smc.pivots_low[-1].price
        if last3["low"].min() < ref_low and float(last3["close"].iloc[-1]) > ref_low:
            swept_low = True
    if not swept_high and smc.pivots_high:
        ref_high = smc.pivots_high[-1].price
        if last3["high"].max() > ref_high and float(last3["close"].iloc[-1]) < ref_high:
            swept_high = True
    if swept_low and not swept_high:
        return "bull"
    if swept_high and not swept_low:
        return "bear"
    return None


def evaluate_entry_refinement(
    df: pd.DataFrame,
    direction: str,
    smc: SMCSnapshot,
    liquidity: Optional[LiquiditySnapshot],
) -> EntryRefinement:
    if len(df) < 5:
        empty = Displacement(False, None, 0.0, 0.0, False, 0.0)
        return EntryRefinement(None, empty, 0, False, False, 0.0, ["insufficient history"])

    a = atr(df, 14)
    last_atr = float(a.iloc[-1]) or float(df["close"].iloc[-1]) * 0.005

    displacement = _detect_displacement(df, last_atr)
    reclaim = _detect_reclaim(df, smc, liquidity)

    closes = df["close"].tail(5).to_numpy()
    diffs = np.diff(closes)
    impulse_bars = 0
    if direction == "LONG":
        for d in reversed(diffs):
            if d > 0:
                impulse_bars += 1
            else:
                break
    elif direction == "SHORT":
        for d in reversed(diffs):
            if d < 0:
                impulse_bars += 1
            else:
                break
    micro_aligned = False
    if len(closes) >= 4:
        net = closes[-1] - closes[-4]
        micro_aligned = (direction == "LONG" and net > 0) or (direction == "SHORT" and net < 0)

    reasons: List[str] = []
    score = 0.0
    if reclaim is not None and ((reclaim == "bull" and direction == "LONG") or (reclaim == "bear" and direction == "SHORT")):
        reasons.append("reclaim of swept liquidity")
        score += 0.45
    if displacement.present and ((displacement.direction == "bull" and direction == "LONG") or (displacement.direction == "bear" and direction == "SHORT")):
        reasons.append(f"displacement candle {displacement.body_atr:.2f} ATR")
        score += 0.35 if displacement.follow_through else 0.25
    if impulse_bars >= 2:
        reasons.append(f"impulse continuation {impulse_bars} bars")
        score += 0.15
    if micro_aligned:
        reasons.append("microstructure aligned")
        score += 0.10

    score = min(1.0, score)
    refined = score >= 0.45

    return EntryRefinement(
        reclaim=reclaim,
        displacement=displacement,
        impulse_bars=int(impulse_bars),
        micro_aligned=bool(micro_aligned),
        refined=bool(refined),
        score=round(score, 3),
        reasons=reasons,
    )
