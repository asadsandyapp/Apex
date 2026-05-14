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

    def as_dict(self) -> Dict:
        d = asdict(self)
        d["updated_at"] = self.updated_at.isoformat() if self.updated_at else None
        return d

    def stale(self) -> bool:
        if self.updated_at is None:
            return True
        return (datetime.now(timezone.utc) - self.updated_at).total_seconds() > 1800

    def alignment_for(self, symbol: str, direction: str) -> Dict:
        """
        Returns:
            allowed: bool
            confidence_adjust: int (added later by signal_engine)
            reason: str
        """
        if self.btc_bias is None or self.stale():
            return {"allowed": True, "confidence_adjust": 0, "reason": "leader snapshot unavailable"}

        base = symbol.split("/")[0]
        if base == "BTC":
            return {"allowed": True, "confidence_adjust": 0, "reason": "trade is on BTC"}

        # Strong contradiction → veto
        if direction == "LONG" and self.btc_bias == "bearish" and self.btc_score < -0.4:
            return {
                "allowed": False,
                "confidence_adjust": -20,
                "reason": f"BTC strongly bearish (score {self.btc_score:+.2f}) — reject alt LONG",
            }
        if direction == "SHORT" and self.btc_bias == "bullish" and self.btc_score > 0.4:
            return {
                "allowed": False,
                "confidence_adjust": -20,
                "reason": f"BTC strongly bullish (score {self.btc_score:+.2f}) — reject alt SHORT",
            }

        # Mild contradiction → confidence haircut
        if direction == "LONG" and self.btc_bias == "bearish":
            return {
                "allowed": True,
                "confidence_adjust": -8,
                "reason": "BTC mildly bearish — reduce alt LONG confidence",
            }
        if direction == "SHORT" and self.btc_bias == "bullish":
            return {
                "allowed": True,
                "confidence_adjust": -8,
                "reason": "BTC mildly bullish — reduce alt SHORT confidence",
            }

        # Aligned with leader → small bonus
        if (direction == "LONG" and self.btc_bias == "bullish") or (
            direction == "SHORT" and self.btc_bias == "bearish"
        ):
            return {
                "allowed": True,
                "confidence_adjust": 5,
                "reason": f"BTC {self.btc_bias} (score {self.btc_score:+.2f}) — aligned",
            }
        return {"allowed": True, "confidence_adjust": 0, "reason": "neutral leader"}


# Process-wide singleton
correlation = CorrelationSnapshot()
