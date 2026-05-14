"""
Smart Money Concepts / ICT engine.

Detects:
  * Swing pivots (fractals) — used for market structure
  * Break of Structure (BOS) and Change of Character (CHOCH)
  * Order blocks (last opposite candle before a strong impulse)
  * Fair Value Gaps (3-candle imbalance)
  * Liquidity sweeps (wick beyond a known swing followed by displacement back)
  * Supply / Demand zones (recent consolidation followed by displacement)
  * Support / Resistance from clustered pivots

The detectors are intentionally simple and explainable — every output carries
the candle index, price level and direction so downstream code (and the AI
analyst) can reason about *why* a level matters.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, List, Optional

import numpy as np
import pandas as pd


# --------------------------------------------------------------------- #
# Data classes
# --------------------------------------------------------------------- #
@dataclass
class Pivot:
    idx: int
    price: float
    kind: str  # 'high' | 'low'

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class OrderBlock:
    idx: int
    top: float
    bottom: float
    direction: str  # 'bull' | 'bear'

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class FVG:
    idx: int
    top: float
    bottom: float
    direction: str  # 'bull' | 'bear'

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Zone:
    top: float
    bottom: float
    kind: str  # 'demand' | 'supply'

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class StructureEvent:
    kind: str  # 'BOS' | 'CHOCH'
    direction: str  # 'bull' | 'bear'
    level: float
    idx: int

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class SMCSnapshot:
    pivots_high: List[Pivot]
    pivots_low: List[Pivot]
    trend: str  # 'bullish' | 'bearish' | 'ranging'
    last_structure: Optional[StructureEvent]
    order_blocks: List[OrderBlock]
    fvgs: List[FVG]
    demand_zones: List[Zone]
    supply_zones: List[Zone]
    liquidity_sweep: Optional[str]  # 'bull' | 'bear' | None
    support: List[float]
    resistance: List[float]

    def as_dict(self) -> dict:
        return {
            "pivots_high": [p.as_dict() for p in self.pivots_high[-5:]],
            "pivots_low": [p.as_dict() for p in self.pivots_low[-5:]],
            "trend": self.trend,
            "last_structure": self.last_structure.as_dict() if self.last_structure else None,
            "order_blocks": [o.as_dict() for o in self.order_blocks[-5:]],
            "fvgs": [f.as_dict() for f in self.fvgs[-5:]],
            "demand_zones": [z.as_dict() for z in self.demand_zones[-3:]],
            "supply_zones": [z.as_dict() for z in self.supply_zones[-3:]],
            "liquidity_sweep": self.liquidity_sweep,
            "support": self.support[:5],
            "resistance": self.resistance[:5],
        }


# --------------------------------------------------------------------- #
# Pivots / fractals
# --------------------------------------------------------------------- #
def find_pivots(df: pd.DataFrame, left: int = 3, right: int = 3) -> tuple[List[Pivot], List[Pivot]]:
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    n = len(df)
    pivots_high: List[Pivot] = []
    pivots_low: List[Pivot] = []
    for i in range(left, n - right):
        h_window = highs[i - left:i + right + 1]
        l_window = lows[i - left:i + right + 1]
        if highs[i] == h_window.max() and (h_window == highs[i]).sum() == 1:
            pivots_high.append(Pivot(idx=i, price=float(highs[i]), kind="high"))
        if lows[i] == l_window.min() and (l_window == lows[i]).sum() == 1:
            pivots_low.append(Pivot(idx=i, price=float(lows[i]), kind="low"))
    return pivots_high, pivots_low


# --------------------------------------------------------------------- #
# Structure: BOS / CHOCH
# --------------------------------------------------------------------- #
def detect_structure(
    df: pd.DataFrame,
    pivots_high: List[Pivot],
    pivots_low: List[Pivot],
) -> tuple[str, Optional[StructureEvent]]:
    """
    Determine current trend by inspecting last 2 highs and 2 lows.

    Returns the trend label and the most recent structural event (if any
    occurred within the last `displacement_lookback` candles).
    """
    if len(pivots_high) < 2 or len(pivots_low) < 2:
        return "ranging", None

    hh = pivots_high[-1].price > pivots_high[-2].price
    hl = pivots_low[-1].price > pivots_low[-2].price
    lh = pivots_high[-1].price < pivots_high[-2].price
    ll = pivots_low[-1].price < pivots_low[-2].price

    if hh and hl:
        trend = "bullish"
    elif lh and ll:
        trend = "bearish"
    else:
        trend = "ranging"

    closes = df["close"].to_numpy()
    n = len(closes)
    last_event: Optional[StructureEvent] = None

    # BOS: last close exceeds most recent prior pivot in trend direction
    if trend == "bullish":
        ref = pivots_high[-2].price
        if closes[-1] > ref:
            last_event = StructureEvent("BOS", "bull", float(ref), n - 1)
    elif trend == "bearish":
        ref = pivots_low[-2].price
        if closes[-1] < ref:
            last_event = StructureEvent("BOS", "bear", float(ref), n - 1)

    # CHOCH: structural break against previous trend
    # If we were bearish (LH/LL) and now broke previous high → bullish CHOCH
    if lh and ll and closes[-1] > pivots_high[-1].price:
        last_event = StructureEvent("CHOCH", "bull", float(pivots_high[-1].price), n - 1)
    if hh and hl and closes[-1] < pivots_low[-1].price:
        last_event = StructureEvent("CHOCH", "bear", float(pivots_low[-1].price), n - 1)

    return trend, last_event


# --------------------------------------------------------------------- #
# Order blocks
# --------------------------------------------------------------------- #
def detect_order_blocks(df: pd.DataFrame, lookback: int = 80) -> List[OrderBlock]:
    """
    Identify the last opposite-coloured candle preceding a strong displacement
    move (>= 1.5x ATR). Recent order blocks only.
    """
    closes = df["close"].to_numpy()
    opens = df["open"].to_numpy()
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    n = len(df)
    if n < 30:
        return []
    tr = (df["high"] - df["low"]).rolling(14).mean().to_numpy()
    obs: List[OrderBlock] = []
    start = max(2, n - lookback)
    for i in range(start, n - 2):
        rng = tr[i] if not np.isnan(tr[i]) else 0
        if rng == 0:
            continue
        # Bullish OB: bearish candle then displacement up over next 1-3 candles
        if opens[i] > closes[i]:
            disp = closes[i + 1] - closes[i]
            if disp > 1.5 * rng and closes[i + 1] > highs[i]:
                obs.append(OrderBlock(idx=i, top=float(opens[i]), bottom=float(closes[i]), direction="bull"))
        # Bearish OB: bullish candle then displacement down
        if closes[i] > opens[i]:
            disp = closes[i] - closes[i + 1]
            if disp > 1.5 * rng and closes[i + 1] < lows[i]:
                obs.append(OrderBlock(idx=i, top=float(closes[i]), bottom=float(opens[i]), direction="bear"))
    # Keep at most 12 most recent unique-ish OBs
    return obs[-12:]


# --------------------------------------------------------------------- #
# Fair Value Gaps (3-candle imbalance)
# --------------------------------------------------------------------- #
def detect_fvgs(df: pd.DataFrame, lookback: int = 80) -> List[FVG]:
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    n = len(df)
    fvgs: List[FVG] = []
    start = max(2, n - lookback)
    for i in range(start, n):
        # Bullish FVG: low[i] > high[i-2]
        if lows[i] > highs[i - 2]:
            fvgs.append(FVG(idx=i, top=float(lows[i]), bottom=float(highs[i - 2]), direction="bull"))
        # Bearish FVG: high[i] < low[i-2]
        if highs[i] < lows[i - 2]:
            fvgs.append(FVG(idx=i, top=float(lows[i - 2]), bottom=float(highs[i]), direction="bear"))
    return fvgs[-10:]


# --------------------------------------------------------------------- #
# Liquidity sweeps
# --------------------------------------------------------------------- #
def detect_liquidity_sweep(df: pd.DataFrame, pivots_high: List[Pivot], pivots_low: List[Pivot]) -> Optional[str]:
    """
    A sweep occurs when the most recent candle wicks beyond a prior swing
    pivot but closes back inside, indicating stop-hunt / liquidity grab.
    """
    if len(df) < 5:
        return None
    last = df.iloc[-1]
    # Sweep of recent high (bearish reversal cue)
    if pivots_high:
        ref = pivots_high[-1].price
        if last["high"] > ref and last["close"] < ref:
            return "bear"
    if pivots_low:
        ref = pivots_low[-1].price
        if last["low"] < ref and last["close"] > ref:
            return "bull"
    return None


# --------------------------------------------------------------------- #
# Supply / Demand zones
# --------------------------------------------------------------------- #
def detect_zones(df: pd.DataFrame, lookback: int = 100) -> tuple[List[Zone], List[Zone]]:
    """
    Find compression candles immediately followed by displacement. Compression
    body < 50% of 14-bar avg range; displacement body > 1.5x avg range.
    """
    if len(df) < 30:
        return [], []
    tr = (df["high"] - df["low"]).rolling(14).mean().to_numpy()
    closes = df["close"].to_numpy()
    opens = df["open"].to_numpy()
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    n = len(df)
    demands: List[Zone] = []
    supplies: List[Zone] = []
    start = max(2, n - lookback)
    for i in range(start, n - 1):
        rng = tr[i] if not np.isnan(tr[i]) else 0
        if rng == 0:
            continue
        body = abs(closes[i] - opens[i])
        next_body = abs(closes[i + 1] - opens[i + 1])
        if body < 0.5 * rng and next_body > 1.5 * rng:
            top = max(highs[i], opens[i], closes[i])
            bot = min(lows[i], opens[i], closes[i])
            if closes[i + 1] > opens[i + 1]:  # demand (up move)
                demands.append(Zone(top=float(top), bottom=float(bot), kind="demand"))
            else:
                supplies.append(Zone(top=float(top), bottom=float(bot), kind="supply"))
    return demands[-5:], supplies[-5:]


# --------------------------------------------------------------------- #
# Support / Resistance from pivot clustering
# --------------------------------------------------------------------- #
def cluster_levels(pivots: List[Pivot], price: float, tolerance_pct: float = 0.4) -> List[float]:
    if not pivots:
        return []
    levels = sorted({p.price for p in pivots})
    tol = price * tolerance_pct / 100.0
    clusters: List[List[float]] = []
    for lv in levels:
        if not clusters or lv - clusters[-1][-1] > tol:
            clusters.append([lv])
        else:
            clusters[-1].append(lv)
    # Mean of each cluster, ordered by recency (use last-pivot index)
    centers = [round(sum(c) / len(c), 8) for c in clusters]
    # Sort by distance to current price
    centers.sort(key=lambda x: abs(x - price))
    return centers


# --------------------------------------------------------------------- #
# Aggregate
# --------------------------------------------------------------------- #
def compute_smc(df: pd.DataFrame) -> SMCSnapshot:
    pivots_high, pivots_low = find_pivots(df, left=3, right=3)
    trend, last_event = detect_structure(df, pivots_high, pivots_low)
    obs = detect_order_blocks(df)
    fvgs = detect_fvgs(df)
    demand, supply = detect_zones(df)
    sweep = detect_liquidity_sweep(df, pivots_high, pivots_low)
    last_price = float(df["close"].iloc[-1])
    res = [l for l in cluster_levels(pivots_high, last_price) if l >= last_price]
    sup = [l for l in cluster_levels(pivots_low, last_price) if l <= last_price]
    return SMCSnapshot(
        pivots_high=pivots_high,
        pivots_low=pivots_low,
        trend=trend,
        last_structure=last_event,
        order_blocks=obs,
        fvgs=fvgs,
        demand_zones=demand,
        supply_zones=supply,
        liquidity_sweep=sweep,
        support=sup,
        resistance=res,
    )
