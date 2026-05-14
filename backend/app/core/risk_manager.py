"""
Risk manager.

Responsibilities:
  * ATR-aware stop loss placement that sits *beyond* the relevant invalidation
    structure (recent swing or order block edge) plus a noise buffer.
  * Dynamic take-profit ladder. Candidates are pulled from:
      - liquidity pools (buy/sell-side)
      - HVNs / naked POCs from the advanced volume profile
      - swing highs / lows (SMC support / resistance)
      - FVG mid-points
      - pure RR multiples as a floor
  * Position sizing from configured account equity and per-trade risk %.
  * Volatility filter — vetoes trades when ATR % exceeds the configured cap.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from ..analysis.indicators import IndicatorSnapshot
from ..analysis.liquidity import LiquiditySnapshot
from ..analysis.smc import SMCSnapshot
from ..analysis.volume_profile_advanced import AdvancedVolumeProfile
from ..config import settings


@dataclass
class TradePlan:
    direction: str  # 'LONG' | 'SHORT'
    entry: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    rr: float
    risk_per_unit: float
    position_size: float
    notional: float
    tp_sources: List[str]  # human-readable origin of each TP (for the signal card)
    take_profit_3: Optional[float] = None
    rr_tp1: float = 0.0
    rr_tp2: float = 0.0
    rr_tp3: Optional[float] = None
    sl_source: str = ""


def _swing_low(smc: SMCSnapshot, price: float) -> Optional[float]:
    candidates = [p.price for p in smc.pivots_low if p.price < price]
    return max(candidates) if candidates else None


def _swing_high(smc: SMCSnapshot, price: float) -> Optional[float]:
    candidates = [p.price for p in smc.pivots_high if p.price > price]
    return min(candidates) if candidates else None


def _collect_long_targets(
    price: float,
    indicators: IndicatorSnapshot,
    smc: SMCSnapshot,
    liquidity: Optional[LiquiditySnapshot],
    vp: Optional[AdvancedVolumeProfile],
) -> List[tuple]:
    """Return list of (price, label) above current price, sorted ascending."""
    out: List[tuple] = []
    for lv in smc.resistance:
        if lv > price:
            out.append((float(lv), "resistance"))
    for fvg in smc.fvgs:
        if fvg.direction == "bear" and fvg.bottom > price:
            out.append(((fvg.top + fvg.bottom) / 2.0, "FVG mid"))
    if liquidity is not None:
        for pool in liquidity.buy_side_pools:
            if pool.price > price:
                out.append((pool.price, f"BSL x{pool.strength}"))
    if vp is not None:
        for n in vp.hvns:
            if n.price > price:
                out.append((n.price, "HVN"))
        for p in vp.naked_pocs:
            if p > price:
                out.append((p, "naked POC"))
    for label, level in (indicators.avwap_levels or {}).items():
        if level > price:
            out.append((float(level), f"AVWAP({label})"))
    out.sort(key=lambda t: t[0])
    return out


def _collect_short_targets(
    price: float,
    indicators: IndicatorSnapshot,
    smc: SMCSnapshot,
    liquidity: Optional[LiquiditySnapshot],
    vp: Optional[AdvancedVolumeProfile],
) -> List[tuple]:
    out: List[tuple] = []
    for lv in smc.support:
        if lv < price:
            out.append((float(lv), "support"))
    for fvg in smc.fvgs:
        if fvg.direction == "bull" and fvg.top < price:
            out.append(((fvg.top + fvg.bottom) / 2.0, "FVG mid"))
    if liquidity is not None:
        for pool in liquidity.sell_side_pools:
            if pool.price < price:
                out.append((pool.price, f"SSL x{pool.strength}"))
    if vp is not None:
        for n in vp.hvns:
            if n.price < price:
                out.append((n.price, "HVN"))
        for p in vp.naked_pocs:
            if p < price:
                out.append((p, "naked POC"))
    for label, level in (indicators.avwap_levels or {}).items():
        if level < price:
            out.append((float(level), f"AVWAP({label})"))
    out.sort(key=lambda t: t[0], reverse=True)
    return out


def _structural_sl_long(
    price: float, atr_val: float, smc: SMCSnapshot, indicators: IndicatorSnapshot
) -> Tuple[float, str]:
    """Pick the deepest structurally valid stop below price for a LONG."""
    candidates: List[Tuple[float, str]] = []
    anchor = _swing_low(smc, price)
    if anchor is not None:
        candidates.append((anchor - 0.25 * atr_val, "below swing low"))
    if smc.demand_zones:
        zone = smc.demand_zones[-1]
        if zone.bottom < price:
            candidates.append((zone.bottom - 0.25 * atr_val, "below demand zone"))
    for ob in reversed(smc.order_blocks):
        if ob.direction == "bull" and ob.bottom < price:
            candidates.append((ob.bottom - 0.25 * atr_val, "below bullish OB"))
            break
    if (
        settings.use_supertrend_sl
        and indicators.supertrend_direction == "bull"
        and 0 < indicators.supertrend < price
    ):
        candidates.append((indicators.supertrend - 0.1 * atr_val, "Supertrend trailing"))
    if not candidates:
        return price - settings.atr_sl_multiplier * atr_val, "ATR fallback"
    candidates.sort(key=lambda t: t[0])  # deepest first
    return candidates[0]


def _structural_sl_short(
    price: float, atr_val: float, smc: SMCSnapshot, indicators: IndicatorSnapshot
) -> Tuple[float, str]:
    candidates: List[Tuple[float, str]] = []
    anchor = _swing_high(smc, price)
    if anchor is not None:
        candidates.append((anchor + 0.25 * atr_val, "above swing high"))
    if smc.supply_zones:
        zone = smc.supply_zones[-1]
        if zone.top > price:
            candidates.append((zone.top + 0.25 * atr_val, "above supply zone"))
    for ob in reversed(smc.order_blocks):
        if ob.direction == "bear" and ob.top > price:
            candidates.append((ob.top + 0.25 * atr_val, "above bearish OB"))
            break
    if (
        settings.use_supertrend_sl
        and indicators.supertrend_direction == "bear"
        and indicators.supertrend > price > 0
    ):
        candidates.append((indicators.supertrend + 0.1 * atr_val, "Supertrend trailing"))
    if not candidates:
        return price + settings.atr_sl_multiplier * atr_val, "ATR fallback"
    candidates.sort(key=lambda t: t[0], reverse=True)
    return candidates[0]


def _next_above(targets: List[tuple], anchor: float) -> Optional[tuple]:
    for lv, lbl in targets:
        if lv >= anchor:
            return lv, lbl
    return None


def _next_below(targets: List[tuple], anchor: float) -> Optional[tuple]:
    for lv, lbl in targets:
        if lv <= anchor:
            return lv, lbl
    return None


def build_trade_plan(
    direction: str,
    indicators: IndicatorSnapshot,
    smc: SMCSnapshot,
    min_rr: Optional[float] = None,
    liquidity: Optional[LiquiditySnapshot] = None,
    vp_advanced: Optional[AdvancedVolumeProfile] = None,
) -> Optional[TradePlan]:
    min_rr = min_rr if min_rr is not None else settings.min_rr
    price = indicators.last_close
    atr_val = indicators.atr
    if atr_val <= 0 or price <= 0:
        return None
    if indicators.atr_pct > settings.max_atr_pct:
        return None
    min_sl_floor = settings.min_sl_atr_units * atr_val  # RR-3: too-tight stop guard

    if direction == "LONG":
        sl, sl_src = _structural_sl_long(price, atr_val, smc, indicators)
        sl = min(sl, price - min_sl_floor)
        risk = price - sl
        if risk <= 0:
            return None
        candidates = _collect_long_targets(price, indicators, smc, liquidity, vp_advanced)

        # RR-2 ladder
        tp1_target = price + risk * settings.rr_tp1
        tp1_pair = _next_above(candidates, tp1_target) or (tp1_target, f"{settings.rr_tp1:.1f}R floor")
        tp1, tp1_src = tp1_pair
        tp2_target = max(price + risk * settings.rr_tp2, tp1 + risk * 1.0)
        tp2_pair = _next_above(candidates, tp2_target) or (tp2_target, f"{settings.rr_tp2:.1f}R floor")
        tp2, tp2_src = tp2_pair
        tp3_target = max(price + risk * settings.rr_tp3, tp2 + risk * 1.0)
        tp3_pair = _next_above(candidates, tp3_target) or (tp3_target, f"{settings.rr_tp3:.1f}R floor")
        tp3, tp3_src = tp3_pair
        rr_tp1 = (tp1 - price) / risk
        rr_tp2 = (tp2 - price) / risk
        rr_tp3 = (tp3 - price) / risk
    elif direction == "SHORT":
        sl, sl_src = _structural_sl_short(price, atr_val, smc, indicators)
        sl = max(sl, price + min_sl_floor)
        risk = sl - price
        if risk <= 0:
            return None
        candidates = _collect_short_targets(price, indicators, smc, liquidity, vp_advanced)
        tp1_target = price - risk * settings.rr_tp1
        tp1_pair = _next_below(candidates, tp1_target) or (tp1_target, f"{settings.rr_tp1:.1f}R floor")
        tp1, tp1_src = tp1_pair
        tp2_target = min(price - risk * settings.rr_tp2, tp1 - risk * 1.0)
        tp2_pair = _next_below(candidates, tp2_target) or (tp2_target, f"{settings.rr_tp2:.1f}R floor")
        tp2, tp2_src = tp2_pair
        tp3_target = min(price - risk * settings.rr_tp3, tp2 - risk * 1.0)
        tp3_pair = _next_below(candidates, tp3_target) or (tp3_target, f"{settings.rr_tp3:.1f}R floor")
        tp3, tp3_src = tp3_pair
        rr_tp1 = (price - tp1) / risk
        rr_tp2 = (price - tp2) / risk
        rr_tp3 = (price - tp3) / risk
    else:
        return None

    # RR-1: hard 1:3 minimum (slack 5% tolerance retained for live tick noise)
    if rr_tp1 < min_rr * 0.95:
        return None

    risk_per_unit = abs(price - sl)
    if risk_per_unit <= 0:
        return None
    risk_budget = settings.account_equity_usd * (settings.risk_per_trade_pct / 100.0)
    position_size = risk_budget / risk_per_unit
    notional = position_size * price

    return TradePlan(
        direction=direction,
        entry=round(price, 8),
        stop_loss=round(sl, 8),
        take_profit_1=round(tp1, 8),
        take_profit_2=round(tp2, 8),
        take_profit_3=round(tp3, 8),
        rr=round(rr_tp1, 3),
        rr_tp1=round(rr_tp1, 3),
        rr_tp2=round(rr_tp2, 3),
        rr_tp3=round(rr_tp3, 3),
        risk_per_unit=round(risk_per_unit, 8),
        position_size=round(position_size, 6),
        notional=round(notional, 2),
        tp_sources=[f"TP1={tp1_src}", f"TP2={tp2_src}", f"TP3={tp3_src}"],
        sl_source=sl_src,
    )
