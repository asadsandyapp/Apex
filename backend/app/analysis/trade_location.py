"""
Trade Location Intelligence + Asymmetric Opportunity Engine.

Two related ideas a discretionary trader cares about most:

1. **Location**: is the entry actually *at* an HTF structure
   (order block, FVG, demand/supply, liquidity pool, premium/discount
   extreme, equilibrium boundary), or floating in the middle of nowhere
   where the trade has no defined invalidation? Mid-range entries are
   penalized; entries glued to a real level are rewarded.

2. **Asymmetry**: how far is the *nearest meaningful liquidity in the
   trade direction* versus the *risk* (entry → stop)? A clean liquidity
   void / unfilled FVG / pool beyond is a "runway", and short runway with
   far stop is the textbook bad trade.

Both produce 0..1 scores plus human-readable reasons that get folded into
the Execution Quality Score and into confluences. They never crash on
sparse data — empty / weak inputs simply lower the score.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict, field
from typing import Dict, List, Optional

from .indicators import IndicatorSnapshot
from .liquidity import LiquiditySnapshot
from .pd_zones import PDZones
from .smc import SMCSnapshot
from .volume_profile_advanced import AdvancedVolumeProfile


@dataclass
class TradeLocationResult:
    score: float                      # 0..1 — quality of *where* the trade lives
    on_htf_structure: bool            # entry is glued to a real level
    structure_label: str              # e.g. "demand_zone", "bull_OB", "FVG", "BSL_reclaim", "discount"
    midrange: bool                    # mid of equilibrium / no level near = bad
    distance_to_anchor_atr: Optional[float]  # how far the nearest anchor is (in ATR units)
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict:
        return asdict(self)


@dataclass
class AsymmetryResult:
    score: float                      # 0..1 — bigger void / pool ahead = higher
    runway_atr: Optional[float]       # distance to nearest opposing target in ATR
    risk_atr: Optional[float]         # entry → stop in ATR
    ratio: Optional[float]            # runway / risk — informal "true RR potential"
    clean_void: bool                  # there is a clear liquidity void or unfilled FVG along the path
    crowded_path: bool                # opposing levels stacked within ~1R — bad
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict:
        return asdict(self)


def _atr_units(value: float, atr: float) -> Optional[float]:
    if atr <= 0:
        return None
    return abs(value) / atr


def evaluate_trade_location(
    direction: str,
    indicators: IndicatorSnapshot,
    smc: SMCSnapshot,
    liquidity: Optional[LiquiditySnapshot],
    pd_zones: Optional[PDZones],
) -> TradeLocationResult:
    price = float(indicators.last_close)
    atr = float(indicators.atr) or max(price * 0.0008, 1e-9)
    nearest_anchor: Optional[float] = None
    label = "floating"
    notes: List[str] = []

    if direction == "LONG":
        if smc.demand_zones:
            zone = smc.demand_zones[-1]
            if zone.bottom - atr * 0.5 <= price <= zone.top + atr * 0.5:
                nearest_anchor = (zone.top + zone.bottom) / 2.0
                label = "demand_zone"
        if nearest_anchor is None:
            for ob in reversed(smc.order_blocks):
                if ob.direction != "bull":
                    continue
                if ob.bottom - atr * 0.5 <= price <= ob.top + atr * 0.5:
                    nearest_anchor = (ob.top + ob.bottom) / 2.0
                    label = "bull_OB"
                    break
        if nearest_anchor is None:
            for fvg in reversed(smc.fvgs):
                if fvg.direction != "bull":
                    continue
                if fvg.bottom - atr * 0.5 <= price <= fvg.top + atr * 0.5:
                    nearest_anchor = (fvg.top + fvg.bottom) / 2.0
                    label = "bull_FVG"
                    break
        if nearest_anchor is None and liquidity is not None:
            for pool in liquidity.sell_side_pools:
                if abs(pool.price - price) <= atr * 0.5:
                    nearest_anchor = pool.price
                    label = "SSL_reclaim"
                    break
        if nearest_anchor is None and pd_zones is not None and pd_zones.location in {"deep_discount", "discount"}:
            nearest_anchor = price
            label = pd_zones.location

    elif direction == "SHORT":
        if smc.supply_zones:
            zone = smc.supply_zones[-1]
            if zone.bottom - atr * 0.5 <= price <= zone.top + atr * 0.5:
                nearest_anchor = (zone.top + zone.bottom) / 2.0
                label = "supply_zone"
        if nearest_anchor is None:
            for ob in reversed(smc.order_blocks):
                if ob.direction != "bear":
                    continue
                if ob.bottom - atr * 0.5 <= price <= ob.top + atr * 0.5:
                    nearest_anchor = (ob.top + ob.bottom) / 2.0
                    label = "bear_OB"
                    break
        if nearest_anchor is None:
            for fvg in reversed(smc.fvgs):
                if fvg.direction != "bear":
                    continue
                if fvg.bottom - atr * 0.5 <= price <= fvg.top + atr * 0.5:
                    nearest_anchor = (fvg.top + fvg.bottom) / 2.0
                    label = "bear_FVG"
                    break
        if nearest_anchor is None and liquidity is not None:
            for pool in liquidity.buy_side_pools:
                if abs(pool.price - price) <= atr * 0.5:
                    nearest_anchor = pool.price
                    label = "BSL_reclaim"
                    break
        if nearest_anchor is None and pd_zones is not None and pd_zones.location in {"deep_premium", "premium"}:
            nearest_anchor = price
            label = pd_zones.location

    midrange = False
    if pd_zones is not None and pd_zones.location == "equilibrium" and label == "floating":
        midrange = True
        notes.append("entry sits at equilibrium with no nearby level")
    if indicators.poc and abs(price - indicators.poc) < atr * 0.3 and label == "floating":
        midrange = True
        notes.append("entry pinned to POC mid-range")

    distance_atr = _atr_units(price - nearest_anchor, atr) if nearest_anchor is not None else None

    score = 0.0
    if nearest_anchor is not None:
        if distance_atr is not None:
            proximity = max(0.0, 1.0 - distance_atr / 1.0)
            score = 0.4 + 0.5 * proximity
        else:
            score = 0.6
        notes.append(f"on {label}")
    if midrange:
        score = min(score, 0.25)

    return TradeLocationResult(
        score=round(max(0.0, min(1.0, score)), 3),
        on_htf_structure=nearest_anchor is not None and not midrange,
        structure_label=label,
        midrange=midrange,
        distance_to_anchor_atr=round(distance_atr, 3) if distance_atr is not None else None,
        notes=notes,
    )


def _nearest_in_direction(price: float, levels: List[float], direction: str) -> Optional[float]:
    if direction == "LONG":
        ups = [lv for lv in levels if lv > price]
        return min(ups) if ups else None
    downs = [lv for lv in levels if lv < price]
    return max(downs) if downs else None


def evaluate_asymmetry(
    direction: str,
    indicators: IndicatorSnapshot,
    smc: SMCSnapshot,
    liquidity: Optional[LiquiditySnapshot],
    vp: Optional[AdvancedVolumeProfile],
    sl_price: Optional[float],
) -> AsymmetryResult:
    price = float(indicators.last_close)
    atr = float(indicators.atr) or max(price * 0.0008, 1e-9)

    if direction == "LONG":
        targets: List[float] = []
        if liquidity is not None:
            targets += [p.price for p in liquidity.buy_side_pools]
        targets += [lv for lv in smc.resistance if lv > price]
        if vp is not None:
            targets += [n.price for n in vp.hvns if n.price > price]
            targets += [p for p in vp.naked_pocs if p > price]
    elif direction == "SHORT":
        targets = []
        if liquidity is not None:
            targets += [p.price for p in liquidity.sell_side_pools]
        targets += [lv for lv in smc.support if lv < price]
        if vp is not None:
            targets += [n.price for n in vp.hvns if n.price < price]
            targets += [p for p in vp.naked_pocs if p < price]
    else:
        return AsymmetryResult(0.0, None, None, None, False, False, ["no direction"])

    runway_price = _nearest_in_direction(price, targets, direction)
    runway = abs(runway_price - price) if runway_price is not None else None

    risk = abs(price - sl_price) if sl_price is not None else None
    ratio = (runway / risk) if runway and risk else None

    # Crowded path: at least 2 opposing levels within ~1.5x risk
    opposing: List[float] = []
    if direction == "LONG":
        if liquidity is not None:
            opposing += [p.price for p in liquidity.buy_side_pools if p.price > price]
        opposing += [lv for lv in smc.resistance if lv > price]
    else:
        if liquidity is not None:
            opposing += [p.price for p in liquidity.sell_side_pools if p.price < price]
        opposing += [lv for lv in smc.support if lv < price]

    risk_units = risk or atr
    near = [lv for lv in opposing if abs(lv - price) <= 1.5 * risk_units]
    crowded_path = len(near) >= 2 and (runway is None or runway <= 1.5 * risk_units)

    clean_void = False
    if liquidity is not None and liquidity.voids:
        for v in liquidity.voids[-5:]:
            mid = (v.top + v.bottom) / 2.0
            if direction == "LONG" and mid > price and (runway is None or mid <= runway_price):
                clean_void = True
                break
            if direction == "SHORT" and mid < price and (runway is None or mid >= runway_price):
                clean_void = True
                break

    notes: List[str] = []
    if runway is not None:
        notes.append(f"runway ≈ {runway / atr:.2f} ATR")
    if ratio is not None:
        notes.append(f"runway/risk ≈ {ratio:.2f}")
    if crowded_path:
        notes.append("opposing levels stacked within 1.5R")
    if clean_void:
        notes.append("clean liquidity void in trade direction")

    if ratio is None:
        score = 0.3 if runway is not None else 0.1
    else:
        score = min(1.0, max(0.0, (ratio - 1.0) / 4.0))
        if clean_void:
            score = min(1.0, score + 0.15)
        if crowded_path:
            score = max(0.0, score - 0.2)

    return AsymmetryResult(
        score=round(score, 3),
        runway_atr=round(runway / atr, 3) if runway is not None else None,
        risk_atr=round(risk / atr, 3) if risk is not None else None,
        ratio=round(ratio, 3) if ratio is not None else None,
        clean_void=clean_void,
        crowded_path=crowded_path,
        notes=notes,
    )
