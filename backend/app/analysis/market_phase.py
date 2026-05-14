"""
Market Phase + Trend Maturity Engine.

Two complementary lenses on broader market context:

1. **Delivery phase (AMD)** — tag the current behaviour as one of:
   - ``accumulation``    : tight range / low ATR, equal H/L, prior trend faded.
   - ``manipulation``    : recent sweep/inducement against the next direction;
                          stop-hunt phase. Entering here is dangerous.
   - ``distribution``    : choppy top/bottom, repeated rejection of opposite
                          side, divergences forming.
   - ``expansion``       : impulsive break out of accumulation / distribution.
                          The "real" leg. We *want* to be in this phase.

2. **Trend maturity** — is the trend young, mature or exhausted? Reversal
   trades require **exhaustion**; continuation trades require **not parabolic**.

Both are derived from OHLCV alone using ATR, BB width, range efficiency,
EMA stretch (% from EMA20), and pivot structure (BOS density). Outputs are
small, explainable dataclasses used by gates + the Execution Quality Score.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict, field
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .indicators import atr, ema
from .liquidity import LiquiditySnapshot
from .regime import RegimeSnapshot
from .smc import SMCSnapshot


@dataclass
class DeliveryPhase:
    phase: str          # 'accumulation' | 'manipulation' | 'distribution' | 'expansion' | 'unknown'
    confidence: float   # 0..1
    reasons: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict:
        return asdict(self)


@dataclass
class TrendMaturity:
    stage: str          # 'young' | 'mature' | 'late' | 'exhausted' | 'undefined'
    age_bars: int
    ema_stretch_pct: float       # |close - EMA20| / EMA20 * 100
    extension_score: float       # 0..1 — how stretched the move is
    exhaustion: bool             # parabolic + diverging volume / momentum
    reasons: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict:
        return asdict(self)


def detect_delivery_phase(
    df: pd.DataFrame,
    regime: RegimeSnapshot,
    smc: SMCSnapshot,
    liquidity: Optional[LiquiditySnapshot],
) -> DeliveryPhase:
    if len(df) < 30:
        return DeliveryPhase("unknown", 0.0, ["insufficient history"])

    reasons: List[str] = []
    close = df["close"]
    last_close = float(close.iloc[-1])

    a = atr(df, 14)
    last_atr = float(a.iloc[-1]) or last_close * 0.005

    # Recent displacement: last bar body vs ATR
    last_body = abs(float(df["close"].iloc[-1]) - float(df["open"].iloc[-1]))
    displacement = last_body / last_atr if last_atr else 0.0

    # Manipulation cues: inducement / engineered sweep, fake breakout in last 5 bars
    manip_score = 0
    if liquidity is not None:
        if liquidity.inducement in {"bull", "bear"}:
            manip_score += 1
            reasons.append(f"inducement={liquidity.inducement}")
        if liquidity.engineered_sweep in {"bull", "bear"}:
            manip_score += 1
            reasons.append(f"engineered sweep={liquidity.engineered_sweep}")
    if smc.liquidity_sweep in {"bull", "bear"}:
        manip_score += 1
        reasons.append(f"recent sweep={smc.liquidity_sweep}")

    # Accumulation cues
    accum = 0
    if "compression" in regime.labels:
        accum += 1
        reasons.append("compression regime")
    if liquidity is not None and (liquidity.equal_highs or liquidity.equal_lows):
        accum += 1
        reasons.append("equal H/L stacked")
    if regime.range_efficiency < 0.25 and regime.atr_percentile < 50:
        accum += 1
        reasons.append("low range-efficiency, low ATR")

    # Distribution cues
    dist = 0
    if regime.range_efficiency < 0.30 and regime.atr_percentile >= 50:
        dist += 1
        reasons.append("choppy with elevated ATR")
    if "high_volatility" in regime.labels and "trending" not in regime.labels:
        dist += 1
        reasons.append("high vol w/o clear trend")

    # Expansion cues
    expand = 0
    if "expansion" in regime.labels:
        expand += 1
        reasons.append("regime=expansion")
    if "trending" in regime.labels and regime.range_efficiency >= 0.5:
        expand += 1
        reasons.append("trending with directional purity")
    if displacement >= 1.4:
        expand += 1
        reasons.append(f"last bar body {displacement:.2f} ATR")

    scores = {
        "manipulation": manip_score,
        "accumulation": accum,
        "distribution": dist,
        "expansion": expand,
    }
    phase, top = max(scores.items(), key=lambda kv: kv[1])
    if top == 0:
        return DeliveryPhase("unknown", 0.0, reasons or ["no dominant phase"])
    confidence = min(1.0, top / 3.0)
    return DeliveryPhase(phase=phase, confidence=round(confidence, 3), reasons=reasons[:6])


def detect_trend_maturity(df: pd.DataFrame, smc: SMCSnapshot) -> TrendMaturity:
    if len(df) < 60:
        return TrendMaturity("undefined", 0, 0.0, 0.0, False, ["insufficient history"])

    close = df["close"]
    last_close = float(close.iloc[-1])
    ema20 = ema(close, 20)
    e20 = float(ema20.iloc[-1])
    stretch_pct = abs(last_close - e20) / e20 * 100.0 if e20 else 0.0

    # Find how many bars since the last opposite BOS — proxy for trend age
    age_bars = 0
    if smc.last_structure is not None:
        age_bars = max(0, len(df) - 1 - smc.last_structure.idx)

    # Parabolic / extension detection: look at last ~30 bars
    seg = close.tail(30)
    diffs = seg.diff().dropna()
    pos = float(diffs[diffs > 0].sum())
    neg = float(-diffs[diffs < 0].sum())
    directional_purity = abs(pos - neg) / max(1e-9, (pos + neg))
    moves_per_bar = (pos + neg) / max(1, len(diffs))
    a = atr(df, 14)
    last_atr = float(a.iloc[-1]) or last_close * 0.005
    pace_atr = moves_per_bar / last_atr if last_atr else 0.0

    extension = min(1.0, stretch_pct / 6.0)
    if directional_purity > 0.6 and pace_atr > 0.55:
        extension = min(1.0, extension + 0.3)

    # Volume divergence on the impulse: recent push on falling 20-bar avg volume
    vol = df["volume"]
    avg20_now = float(vol.tail(10).mean())
    avg20_prev = float(vol.iloc[-30:-10].mean()) if len(vol) >= 30 else avg20_now
    vol_falling = avg20_prev > 0 and avg20_now < avg20_prev * 0.85

    reasons: List[str] = [f"EMA20 stretch {stretch_pct:.2f}%", f"trend age ≈ {age_bars} bars"]
    if vol_falling:
        reasons.append("volume falling into push")

    exhaustion = extension >= 0.85 and (vol_falling or directional_purity > 0.75)

    if age_bars <= 6 and extension < 0.45:
        stage = "young"
    elif extension >= 0.85:
        stage = "exhausted" if exhaustion else "late"
    elif extension >= 0.55:
        stage = "mature"
    else:
        stage = "young"

    return TrendMaturity(
        stage=stage,
        age_bars=int(age_bars),
        ema_stretch_pct=round(stretch_pct, 3),
        extension_score=round(extension, 3),
        exhaustion=bool(exhaustion),
        reasons=reasons,
    )
