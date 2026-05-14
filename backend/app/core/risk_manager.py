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
from typing import List, Optional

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


def _swing_low(smc: SMCSnapshot, price: float) -> Optional[float]:
    candidates = [p.price for p in smc.pivots_low if p.price < price]
    return max(candidates) if candidates else None


def _swing_high(smc: SMCSnapshot, price: float) -> Optional[float]:
    candidates = [p.price for p in smc.pivots_high if p.price > price]
    return min(candidates) if candidates else None


def _collect_long_targets(
    price: float,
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
    out.sort(key=lambda t: t[0])
    return out


def _collect_short_targets(
    price: float,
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
    out.sort(key=lambda t: t[0], reverse=True)
    return out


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
    atr = indicators.atr
    buffer_ = settings.atr_sl_multiplier * atr
    if atr <= 0 or price <= 0:
        return None
    if indicators.atr_pct > settings.max_atr_pct:
        return None

    if direction == "LONG":
        anchor = _swing_low(smc, price)
        if anchor is not None:
            sl = min(anchor - 0.25 * atr, price - buffer_)
        else:
            sl = price - buffer_
        if smc.demand_zones:
            zone = smc.demand_zones[-1]
            if zone.bottom < price and zone.bottom < sl + 0.25 * atr:
                sl = zone.bottom - 0.25 * atr
        risk = price - sl
        if risk <= 0:
            return None

        candidates = _collect_long_targets(price, smc, liquidity, vp_advanced)
        min_tp1 = price + risk * min_rr
        # TP1: first candidate >= min RR, otherwise pure RR multiple
        tp1: float = min_tp1
        tp1_src = f"{min_rr:.1f}R floor"
        for lv, lbl in candidates:
            if lv >= min_tp1:
                tp1, tp1_src = lv, lbl
                break

        # TP2: first candidate >= tp1 + 2R, otherwise 5R
        min_tp2 = max(tp1 + risk * 2.0, price + risk * 5.0)
        tp2: float = min_tp2
        tp2_src = "5R floor"
        for lv, lbl in candidates:
            if lv >= min_tp2:
                tp2, tp2_src = lv, lbl
                break

        rr = (tp1 - price) / risk

    elif direction == "SHORT":
        anchor = _swing_high(smc, price)
        if anchor is not None:
            sl = max(anchor + 0.25 * atr, price + buffer_)
        else:
            sl = price + buffer_
        if smc.supply_zones:
            zone = smc.supply_zones[-1]
            if zone.top > price and zone.top > sl - 0.25 * atr:
                sl = zone.top + 0.25 * atr
        risk = sl - price
        if risk <= 0:
            return None

        candidates = _collect_short_targets(price, smc, liquidity, vp_advanced)
        min_tp1 = price - risk * min_rr
        tp1: float = min_tp1
        tp1_src = f"{min_rr:.1f}R floor"
        for lv, lbl in candidates:
            if lv <= min_tp1:
                tp1, tp1_src = lv, lbl
                break

        min_tp2 = min(tp1 - risk * 2.0, price - risk * 5.0)
        tp2: float = min_tp2
        tp2_src = "5R floor"
        for lv, lbl in candidates:
            if lv <= min_tp2:
                tp2, tp2_src = lv, lbl
                break

        rr = (price - tp1) / risk
    else:
        return None

    if rr < min_rr * 0.95:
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
        rr=round(rr, 3),
        risk_per_unit=round(risk_per_unit, 8),
        position_size=round(position_size, 6),
        notional=round(notional, 2),
        tp_sources=[f"TP1={tp1_src}", f"TP2={tp2_src}"],
    )
