"""
Premium / Discount Engine (ICT-style).

For a chosen dealing range (most recent swing-high / swing-low) we compute:

  * Equilibrium (50% of the range).
  * Discount zone (lower 50%, with a tighter ``deep_discount`` band).
  * Premium zone (upper 50%, with ``deep_premium``).

Smart-money rule of thumb:

  * LONGS should originate from **discount** (price ≤ equilibrium).
  * SHORTS should originate from **premium** (price ≥ equilibrium).

The engine returns where price currently sits and a clean gate the signal
engine can use to veto setups initiated on the wrong side.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, Optional

import pandas as pd


@dataclass
class PDZones:
    high: float
    low: float
    equilibrium: float
    discount_top: float
    premium_bottom: float
    location: str            # 'deep_discount' | 'discount' | 'equilibrium' | 'premium' | 'deep_premium'
    long_allowed: bool       # price not in premium
    short_allowed: bool      # price not in discount

    def as_dict(self) -> Dict:
        return asdict(self)


def detect_pd(df: pd.DataFrame, lookback: int = 80) -> Optional[PDZones]:
    if len(df) < 20:
        return None
    seg = df.tail(lookback)
    hi = float(seg["high"].max())
    lo = float(seg["low"].min())
    if hi <= lo:
        return None
    eq = (hi + lo) / 2.0
    last_close = float(df["close"].iloc[-1])
    rng = hi - lo

    deep_disc = lo + rng * 0.25
    deep_prem = hi - rng * 0.25

    if last_close <= deep_disc:
        location = "deep_discount"
    elif last_close < eq:
        location = "discount"
    elif last_close <= eq + rng * 0.05:
        location = "equilibrium"
    elif last_close < deep_prem:
        location = "premium"
    else:
        location = "deep_premium"

    long_allowed = last_close <= eq + rng * 0.05  # within or below equilibrium
    short_allowed = last_close >= eq - rng * 0.05

    return PDZones(
        high=hi,
        low=lo,
        equilibrium=round(eq, 8),
        discount_top=round(eq, 8),
        premium_bottom=round(eq, 8),
        location=location,
        long_allowed=long_allowed,
        short_allowed=short_allowed,
    )
