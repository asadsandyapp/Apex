"""
Advanced Liquidity Engine.

Goes beyond the basic ``smc.detect_liquidity_sweep`` to expose the actual
liquidity map smart-money traders watch:

  * Equal Highs / Equal Lows (clustered swing points within tolerance).
  * Buy-side liquidity pools (above price — stops of shorts).
  * Sell-side liquidity pools (below price — stops of longs).
  * Liquidity voids (low-volume gaps where price is likely to travel fast).
  * Inducement (price runs the wrong way into liquidity, then reverses —
    typical smart-money trap before the real move).
  * Engineered sweeps (most recent bar takes out equal-h/l then closes back
    on the other side of it).

All distances and tolerances scale with ATR so they work across BTC and
micro-cap alts alike.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict, field
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .indicators import atr
from .smc import Pivot, find_pivots


@dataclass
class LiquidityPool:
    price: float
    kind: str            # 'BSL' (buy-side) | 'SSL' (sell-side)
    strength: int        # how many swings cluster here
    distance_pct: float  # distance from last close as %

    def as_dict(self) -> Dict:
        return asdict(self)


@dataclass
class LiquidityVoid:
    top: float
    bottom: float
    direction: str  # 'up' | 'down' — direction price moved through the void

    def as_dict(self) -> Dict:
        return asdict(self)


@dataclass
class LiquiditySnapshot:
    equal_highs: List[float]
    equal_lows: List[float]
    buy_side_pools: List[LiquidityPool]
    sell_side_pools: List[LiquidityPool]
    voids: List[LiquidityVoid]
    inducement: Optional[str]      # 'bull' (sweep low, reverse up) | 'bear' (sweep high, reverse down)
    engineered_sweep: Optional[str]  # same vocabulary
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict:
        return {
            "equal_highs": self.equal_highs[:5],
            "equal_lows": self.equal_lows[:5],
            "buy_side_pools": [p.as_dict() for p in self.buy_side_pools[:5]],
            "sell_side_pools": [p.as_dict() for p in self.sell_side_pools[:5]],
            "voids": [v.as_dict() for v in self.voids[-5:]],
            "inducement": self.inducement,
            "engineered_sweep": self.engineered_sweep,
            "notes": self.notes,
        }


def _cluster(values: List[float], tolerance: float) -> List[Dict[str, float]]:
    """Group close values within ``tolerance`` (absolute units)."""
    if not values:
        return []
    sorted_vals = sorted(values)
    clusters: List[List[float]] = [[sorted_vals[0]]]
    for v in sorted_vals[1:]:
        if v - clusters[-1][-1] <= tolerance:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [{"price": float(np.mean(c)), "count": len(c)} for c in clusters]


def detect_liquidity(df: pd.DataFrame) -> LiquiditySnapshot:
    if len(df) < 30:
        return LiquiditySnapshot([], [], [], [], [], None, None, ["insufficient history"])

    last_close = float(df["close"].iloc[-1])
    a = atr(df, 14)
    last_atr = float(a.iloc[-1]) or last_close * 0.005
    tolerance = max(last_atr * 0.4, last_close * 0.0008)

    pivots_high, pivots_low = find_pivots(df, left=3, right=3)
    highs = [p.price for p in pivots_high]
    lows = [p.price for p in pivots_low]

    eh = [c["price"] for c in _cluster(highs, tolerance) if c["count"] >= 2]
    el = [c["price"] for c in _cluster(lows, tolerance) if c["count"] >= 2]

    bsl = sorted(
        [
            LiquidityPool(
                price=c["price"],
                kind="BSL",
                strength=int(c["count"]),
                distance_pct=round((c["price"] - last_close) / last_close * 100.0, 3),
            )
            for c in _cluster(highs, tolerance)
            if c["price"] > last_close
        ],
        key=lambda p: p.price,
    )
    ssl = sorted(
        [
            LiquidityPool(
                price=c["price"],
                kind="SSL",
                strength=int(c["count"]),
                distance_pct=round((c["price"] - last_close) / last_close * 100.0, 3),
            )
            for c in _cluster(lows, tolerance)
            if c["price"] < last_close
        ],
        key=lambda p: p.price,
        reverse=True,
    )

    # Liquidity voids: large displacement bars (range >= 2x ATR) with weak
    # opposing volume. Indicates price travelled through air — likely revisits.
    voids: List[LiquidityVoid] = []
    rng = (df["high"] - df["low"])
    avg_range = rng.rolling(20).mean()
    for i in range(max(20, len(df) - 80), len(df) - 1):
        if avg_range.iloc[i] <= 0:
            continue
        if rng.iloc[i] >= 2.0 * avg_range.iloc[i]:
            direction = "up" if df["close"].iloc[i] > df["open"].iloc[i] else "down"
            voids.append(
                LiquidityVoid(
                    top=float(df["high"].iloc[i]),
                    bottom=float(df["low"].iloc[i]),
                    direction=direction,
                )
            )

    # Inducement: within last 5 bars price wicked beyond an EH/EL then closed back
    inducement: Optional[str] = None
    engineered: Optional[str] = None
    tail = df.tail(5)
    for ts, row in tail.iterrows():
        hi, lo, cl = float(row["high"]), float(row["low"]), float(row["close"])
        if eh and hi > max(eh) and cl < max(eh):
            inducement = "bear"
        if el and lo < min(el) and cl > min(el):
            inducement = "bull"

    # Engineered sweep — strict version on the most recent closed bar.
    last = df.iloc[-1]
    if eh and last["high"] > max(eh) and last["close"] < max(eh):
        engineered = "bear"
    if el and last["low"] < min(el) and last["close"] > min(el):
        engineered = "bull"

    notes: List[str] = []
    if bsl:
        nearest = bsl[0]
        notes.append(f"Nearest BSL @ {nearest.price:.6g} ({nearest.distance_pct:+.2f}%)")
    if ssl:
        nearest = ssl[0]
        notes.append(f"Nearest SSL @ {nearest.price:.6g} ({nearest.distance_pct:+.2f}%)")

    return LiquiditySnapshot(
        equal_highs=eh,
        equal_lows=el,
        buy_side_pools=bsl,
        sell_side_pools=ssl,
        voids=voids[-6:],
        inducement=inducement,
        engineered_sweep=engineered,
        notes=notes,
    )
