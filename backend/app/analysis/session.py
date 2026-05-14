"""
Session-based smart-money engine.

Maps the current UTC time to the dominant trading session and exposes:

  * ``session``: one of ``asian | london | london_ny_overlap | new_york | quiet``.
  * ``confidence_multiplier``: a number added to the engine's confidence score.
    London and the London/NY overlap carry the most institutional flow.
  * ``allow_breakout``: False during quiet / late-Asian dead zones.

Session windows (UTC):
  Asian            00:00 – 07:00
  London           07:00 – 13:00
  London/NY overlap 13:00 – 16:00
  New York         16:00 – 21:00
  Quiet            21:00 – 24:00
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Dict, Optional


@dataclass
class SessionInfo:
    session: str
    confidence_multiplier: float
    allow_breakout: bool
    notes: str

    def as_dict(self) -> Dict:
        return asdict(self)


def session_for(now: Optional[datetime] = None) -> SessionInfo:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    h = now.hour
    if 0 <= h < 7:
        return SessionInfo("asian", 0.0, False, "Asian session — low institutional flow")
    if 7 <= h < 13:
        return SessionInfo("london", 5.0, True, "London open — strong institutional flow")
    if 13 <= h < 16:
        return SessionInfo("london_ny_overlap", 7.0, True, "London/NY overlap — peak liquidity")
    if 16 <= h < 21:
        return SessionInfo("new_york", 5.0, True, "New York — continuation/reversal window")
    return SessionInfo("quiet", -3.0, False, "Late NY / pre-Asian — avoid breakouts")
