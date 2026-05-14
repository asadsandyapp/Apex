"""
Open Interest / Funding Rate interpretation.

Receives the raw values fetched by the data layer and turns them into
trade-relevant flags.

Funding rules (per-funding-period fraction, e.g. 0.0001 = 0.01% per 8h):
  * |funding| >= 0.0010  → extreme — squeeze risk on the crowded side
  * |funding| >= 0.0005  → elevated — caution flag

OI rules (vs a baseline OI passed in, or simply the value alone):
  * Rising OI with price rising  → trend confirmation
  * Rising OI with price falling → bears in control (continuation down)
  * Falling OI with price rising → weak rally (caution)
  * Falling OI with price falling → exhaustion (caution)
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, Optional


@dataclass
class DerivativesSnapshot:
    funding_rate: Optional[float]
    funding_label: str          # 'extreme_long' | 'extreme_short' | 'elevated_long' | 'elevated_short' | 'neutral'
    funding_bias: str           # 'fade_longs' | 'fade_shorts' | 'neutral'
    open_interest: Optional[float]
    oi_delta_pct: Optional[float]
    oi_signal: str              # 'confirm_up' | 'confirm_down' | 'weak_up' | 'weak_down' | 'neutral'
    notes: str

    def as_dict(self) -> Dict:
        return asdict(self)


def interpret_derivatives(
    funding_rate: Optional[float],
    open_interest: Optional[float],
    prev_open_interest: Optional[float] = None,
    price_delta_pct: Optional[float] = None,
) -> DerivativesSnapshot:
    funding_label = "neutral"
    funding_bias = "neutral"
    if funding_rate is not None:
        f = float(funding_rate)
        if f >= 0.0010:
            funding_label, funding_bias = "extreme_long", "fade_longs"
        elif f >= 0.0005:
            funding_label = "elevated_long"
        elif f <= -0.0010:
            funding_label, funding_bias = "extreme_short", "fade_shorts"
        elif f <= -0.0005:
            funding_label = "elevated_short"

    oi_delta_pct: Optional[float] = None
    if open_interest is not None and prev_open_interest:
        oi_delta_pct = (open_interest - prev_open_interest) / prev_open_interest * 100.0

    oi_signal = "neutral"
    if oi_delta_pct is not None and price_delta_pct is not None:
        rising_oi = oi_delta_pct > 0.5
        falling_oi = oi_delta_pct < -0.5
        rising_px = price_delta_pct > 0.1
        falling_px = price_delta_pct < -0.1
        if rising_oi and rising_px:
            oi_signal = "confirm_up"
        elif rising_oi and falling_px:
            oi_signal = "confirm_down"
        elif falling_oi and rising_px:
            oi_signal = "weak_up"
        elif falling_oi and falling_px:
            oi_signal = "weak_down"

    notes_bits = []
    if funding_label != "neutral":
        notes_bits.append(f"funding={funding_label}")
    if oi_signal != "neutral":
        notes_bits.append(f"oi={oi_signal}")
    return DerivativesSnapshot(
        funding_rate=funding_rate,
        funding_label=funding_label,
        funding_bias=funding_bias,
        open_interest=open_interest,
        oi_delta_pct=round(oi_delta_pct, 3) if oi_delta_pct is not None else None,
        oi_signal=oi_signal,
        notes=" · ".join(notes_bits) if notes_bits else "",
    )
