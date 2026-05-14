"""
News / event filter.

We don't have a paid news feed — instead this module uses two **free signals**
to detect "unstable" market windows that should pause signal generation:

  * Fear & Greed extremes (alternative.me — already wired in `MarketData`).
  * Abnormal ATR spike on the chosen symbol's timeframe (ATR > 2.5x median).

The signal engine queries `should_pause()` before approving anything.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, Optional

import pandas as pd

from .indicators import atr


@dataclass
class NewsFilterResult:
    paused: bool
    confidence_adjust: int
    reason: str

    def as_dict(self) -> Dict:
        return asdict(self)


def evaluate(
    df: pd.DataFrame,
    fear_greed_value: Optional[int] = None,
) -> NewsFilterResult:
    confidence_adjust = 0
    reasons = []
    paused = False

    if fear_greed_value is not None:
        if fear_greed_value <= 10:
            confidence_adjust -= 5
            reasons.append(f"extreme fear ({fear_greed_value}) — caution")
        elif fear_greed_value >= 90:
            confidence_adjust -= 5
            reasons.append(f"extreme greed ({fear_greed_value}) — caution")

    if len(df) >= 50:
        a = atr(df, 14).tail(50)
        median_atr = float(a.median()) or 1e-9
        last_atr = float(a.iloc[-1])
        if last_atr > 2.5 * median_atr:
            paused = True
            reasons.append(f"abnormal ATR spike ({last_atr / median_atr:.1f}x median)")

    return NewsFilterResult(
        paused=paused,
        confidence_adjust=confidence_adjust,
        reason=" · ".join(reasons) if reasons else "no abnormal conditions",
    )
