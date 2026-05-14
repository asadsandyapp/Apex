"""
Market correlation snapshot.

Holds the most recently computed BTC/ETH directional bias and exposes a
helper that asks: *should this alt-coin trade in this direction be allowed
given how the leader is behaving?*

The scanner refreshes the snapshot once per tick. Until it's populated the
helper allows everything.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone
from typing import Dict, Optional


@dataclass
class CorrelationSnapshot:
    btc_bias: Optional[str] = None        # 'bullish' | 'bearish' | 'neutral'
    btc_score: float = 0.0
    btc_atr_pct: float = 0.0
    eth_bias: Optional[str] = None
    eth_score: float = 0.0
    updated_at: Optional[datetime] = None
    notes: list = field(default_factory=list)
    symbol_rho: Dict[str, float] = field(default_factory=dict)  # rolling 24h Pearson by symbol

    def as_dict(self) -> Dict:
        d = asdict(self)
        d["updated_at"] = self.updated_at.isoformat() if self.updated_at else None
        return d

    def stale(self) -> bool:
        if self.updated_at is None:
            return True
        return (datetime.now(timezone.utc) - self.updated_at).total_seconds() > 1800

    def rho_for(self, symbol: str) -> Optional[float]:
        return self.symbol_rho.get(symbol)

    def alignment_for(self, symbol: str, direction: str) -> Dict:
        """
        Correlation-adjusted BTC alignment (Fix C in master prompt).

        Never hard-vetoes on BTC alone. We modulate confidence by the
        rolling 24h Pearson correlation between the alt and BTC:

          ρ > 0.75 & BTC opposes  → −15% confidence multiplier
          0.4 ≤ ρ ≤ 0.75 & BTC opposes → −7%
          ρ < 0.4                 → ignore BTC for this symbol
          ρ > 0.75 & BTC agrees   → +5 confidence (tier-3 alignment line)
        """
        out: Dict = {
            "allowed": True,
            "confidence_adjust": 0,
            "confidence_multiplier": 1.0,
            "rho": None,
            "reason": "leader snapshot unavailable",
            "alignment": "unknown",
        }
        if self.btc_bias is None or self.stale():
            return out

        base = symbol.split("/")[0]
        if base == "BTC":
            return {**out, "reason": "trade is on BTC", "alignment": "self"}

        rho = self.rho_for(symbol)
        out["rho"] = rho
        if rho is None or abs(rho) < 0.4:
            return {
                **out,
                "reason": f"ρ={rho if rho is not None else 'NA'} — BTC ignored for this symbol",
                "alignment": "decoupled",
            }

        opposes = (
            (direction == "LONG" and self.btc_bias == "bearish")
            or (direction == "SHORT" and self.btc_bias == "bullish")
        )
        agrees = (
            (direction == "LONG" and self.btc_bias == "bullish")
            or (direction == "SHORT" and self.btc_bias == "bearish")
        )

        if opposes and rho >= 0.75:
            return {
                **out,
                "confidence_multiplier": 0.85,
                "reason": f"BTC opposes ({self.btc_bias}, ρ={rho:.2f}) — -15% confidence",
                "alignment": "opposed_high_rho",
            }
        if opposes:
            return {
                **out,
                "confidence_multiplier": 0.93,
                "reason": f"BTC opposes ({self.btc_bias}, ρ={rho:.2f}) — -7% confidence",
                "alignment": "opposed_mid_rho",
            }
        if agrees and rho >= 0.75:
            return {
                **out,
                "confidence_adjust": 5,
                "reason": f"BTC aligned ({self.btc_bias}, ρ={rho:.2f})",
                "alignment": "aligned_high_rho",
            }
        return {**out, "reason": "BTC neutral vs proposed direction", "alignment": "neutral"}


# Process-wide singleton
correlation = CorrelationSnapshot()
