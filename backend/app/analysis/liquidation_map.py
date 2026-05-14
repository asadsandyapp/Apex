"""
Approximate Liquidation Cluster Map.

True liquidation heatmaps require leverage / open-positions data that not
all exchanges expose. We approximate the *behavioural effect* of clustered
liquidation pools using public data we already have:

  * recent swing highs / lows (popular obvious stop locations),
  * equal H/L clusters from the Liquidity engine,
  * round-number levels and POC mids,
  * funding rate sign (which side is loaded),
  * recent ATR (typical liquidation distance for popular leverages).

Output: a ranked list of *cluster* prices each with an estimated "weight"
and the **dominant side** (long-stops below price, short-stops above), plus
two convenience flags:

  * ``squeeze_potential`` — a cluster sits within ~3 ATR in the direction
    we are likely to deliver,
  * ``wall_in_way``       — a cluster sits *between* current price and the
    nearest target on the trade side (entering directly into pain).

This is intentionally heuristic but it is enough to gate "don't enter into
a wall" and to score "trade has a magnet toward liquidations".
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
class LiquidationCluster:
    price: float
    side: str        # 'long_stops' (below price typically) | 'short_stops' (above)
    weight: int      # 1..5
    distance_pct: float

    def as_dict(self) -> Dict:
        return asdict(self)


@dataclass
class LiquidationMap:
    clusters: List[LiquidationCluster]
    squeeze_potential: bool
    wall_in_way: bool
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict:
        return {
            "clusters": [c.as_dict() for c in self.clusters[:6]],
            "squeeze_potential": self.squeeze_potential,
            "wall_in_way": self.wall_in_way,
            "notes": self.notes,
        }


def _round_number_levels(price: float) -> List[float]:
    if price <= 0:
        return []
    mag = 10 ** np.floor(np.log10(price))
    step = mag / 5.0
    base = np.floor(price / step) * step
    out: List[float] = []
    for k in range(-3, 4):
        lv = float(base + k * step)
        if lv > 0:
            out.append(lv)
    return out


def build_liquidation_map(
    df: pd.DataFrame,
    smc: SMCSnapshot,
    liquidity: Optional[LiquiditySnapshot],
    funding_rate: Optional[float],
    direction: Optional[str],
    nearest_target_price: Optional[float] = None,
) -> LiquidationMap:
    if len(df) < 30:
        return LiquidationMap([], False, False, ["insufficient history"])

    last_close = float(df["close"].iloc[-1])
    a = atr(df, 14)
    last_atr = float(a.iloc[-1]) or last_close * 0.005

    raw: List[Dict[str, float]] = []

    for p in smc.pivots_high[-15:]:
        raw.append({"price": float(p.price), "tag": "swing_high", "weight": 2})
    for p in smc.pivots_low[-15:]:
        raw.append({"price": float(p.price), "tag": "swing_low", "weight": 2})

    if liquidity is not None:
        for lv in liquidity.equal_highs:
            raw.append({"price": float(lv), "tag": "EH", "weight": 3})
        for lv in liquidity.equal_lows:
            raw.append({"price": float(lv), "tag": "EL", "weight": 3})

    for rn in _round_number_levels(last_close):
        raw.append({"price": float(rn), "tag": "round", "weight": 1})

    tolerance = max(0.6 * last_atr, last_close * 0.0015)
    raw.sort(key=lambda x: x["price"])
    clustered: List[Dict[str, float]] = []
    cur: List[Dict[str, float]] = []
    cur_w = 0
    cur_anchor: Optional[float] = None
    for r in raw:
        if cur_anchor is None or abs(r["price"] - cur_anchor) <= tolerance:
            cur.append(r)
            cur_w += int(r["weight"])
            cur_anchor = float(np.mean([x["price"] for x in cur]))
        else:
            clustered.append({"price": cur_anchor, "weight": float(cur_w)})
            cur = [r]
            cur_w = int(r["weight"])
            cur_anchor = float(r["price"])
    if cur:
        clustered.append({"price": cur_anchor, "weight": float(cur_w)})

    # Funding tilts which side has the stops: positive funding ⇒ longs loaded ⇒ long_stops below.
    funding_bias_long_stops = funding_rate is not None and float(funding_rate) > 0.0001
    funding_bias_short_stops = funding_rate is not None and float(funding_rate) < -0.0001

    clusters: List[LiquidationCluster] = []
    for c in clustered:
        below = c["price"] < last_close
        side = "long_stops" if below else "short_stops"
        weight = min(5, max(1, int(round(c["weight"] / 2.0))))
        if funding_bias_long_stops and below:
            weight = min(5, weight + 1)
        if funding_bias_short_stops and not below:
            weight = min(5, weight + 1)
        clusters.append(
            LiquidationCluster(
                price=round(float(c["price"]), 8),
                side=side,
                weight=weight,
                distance_pct=round((c["price"] - last_close) / last_close * 100.0, 3),
            )
        )

    clusters.sort(key=lambda c: abs(c.price - last_close))

    squeeze_potential = False
    wall_in_way = False
    notes: List[str] = []
    if direction in {"LONG", "SHORT"}:
        for c in clusters:
            dist_atr = abs(c.price - last_close) / max(1e-9, last_atr)
            in_dir = (direction == "LONG" and c.price > last_close) or (direction == "SHORT" and c.price < last_close)
            if in_dir and dist_atr <= 3.5 and c.weight >= 3:
                squeeze_potential = True
                notes.append(f"liquidation cluster at {c.price:.6g} (~{dist_atr:.2f} ATR) in trade dir")
                break
        if nearest_target_price is not None:
            lo, hi = sorted([last_close, nearest_target_price])
            for c in clusters:
                if lo < c.price < hi and c.weight >= 3:
                    in_dir = (direction == "LONG" and c.price > last_close) or (direction == "SHORT" and c.price < last_close)
                    if in_dir:
                        wall_in_way = True
                        notes.append(f"cluster wall in path at {c.price:.6g}")
                        break

    return LiquidationMap(
        clusters=clusters,
        squeeze_potential=bool(squeeze_potential),
        wall_in_way=bool(wall_in_way),
        notes=notes,
    )
