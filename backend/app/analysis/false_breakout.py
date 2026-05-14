"""
False Breakout Detection Engine.

Score the most recent breakout attempt against the canonical hedge-fund
checklist. The output is a tuple of:

  * ``risk_score``  0..1 — higher = more likely fake
  * ``reasons``     human-readable explanations
  * ``is_fake``     bool — convenience flag (risk_score >= 0.6 by default)

Inputs are deliberately raw OHLCV + a few derived values so the engine is
self-contained.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .indicators import atr
from .session import session_for


@dataclass
class FalseBreakoutResult:
    risk_score: float
    is_fake: bool
    direction: Optional[str]   # 'up' | 'down' | None — direction of attempted breakout
    reasons: List[str]

    def as_dict(self) -> Dict:
        return asdict(self)


def detect_false_breakout(df: pd.DataFrame) -> FalseBreakoutResult:
    if len(df) < 25:
        return FalseBreakoutResult(0.0, False, None, ["insufficient history"])

    last = df.iloc[-1]
    prev = df.iloc[-15:-1]
    recent_high = float(prev["high"].max())
    recent_low = float(prev["low"].min())

    last_high = float(last["high"])
    last_low = float(last["low"])
    last_open = float(last["open"])
    last_close = float(last["close"])
    last_vol = float(last["volume"])

    avg_vol = float(df["volume"].tail(20).mean()) or 1e-9
    last_atr = float(atr(df, 14).iloc[-1]) or last_close * 0.005

    direction: Optional[str] = None
    reasons: List[str] = []
    risk = 0.0

    # Upward attempt
    if last_high > recent_high:
        direction = "up"
        wick_top = last_high - max(last_open, last_close)
        body = abs(last_close - last_open)
        rng = max(last_high - last_low, 1e-12)

        if last_close < recent_high:
            risk += 0.35
            reasons.append("price closed back below broken high")
        if wick_top > 1.5 * body:
            risk += 0.20
            reasons.append("upper wick > 1.5x body")
        if last_vol < 1.1 * avg_vol:
            risk += 0.15
            reasons.append("weak breakout volume")
        if (last_high - recent_high) < 0.25 * last_atr:
            risk += 0.10
            reasons.append("breakout extension < 0.25 ATR")
        if wick_top / rng > 0.5:
            risk += 0.10
            reasons.append("upper wick > 50% of range")

    elif last_low < recent_low:
        direction = "down"
        wick_bot = min(last_open, last_close) - last_low
        body = abs(last_close - last_open)
        rng = max(last_high - last_low, 1e-12)

        if last_close > recent_low:
            risk += 0.35
            reasons.append("price closed back above broken low")
        if wick_bot > 1.5 * body:
            risk += 0.20
            reasons.append("lower wick > 1.5x body")
        if last_vol < 1.1 * avg_vol:
            risk += 0.15
            reasons.append("weak breakdown volume")
        if (recent_low - last_low) < 0.25 * last_atr:
            risk += 0.10
            reasons.append("breakdown extension < 0.25 ATR")
        if wick_bot / rng > 0.5:
            risk += 0.10
            reasons.append("lower wick > 50% of range")

    # Session penalty — breakouts in quiet/Asian sessions are statistically weak
    sess = session_for()
    if direction is not None and sess.session in {"asian", "quiet"}:
        risk += 0.10
        reasons.append(f"breakout during {sess.session} session")

    risk = max(0.0, min(1.0, risk))
    return FalseBreakoutResult(
        risk_score=round(risk, 3),
        is_fake=risk >= 0.6,
        direction=direction,
        reasons=reasons,
    )
