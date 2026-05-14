"""
Multi-indicator divergence detection.

Looks at the last `lookback` bars and reports whether the most recent
swing-extreme shows divergence between price and:

  * MACD line
  * Volume (price made a new high/low but volume contracted)
  * Momentum (rate-of-change)

(RSI divergence is already computed inside `indicators.compute_indicators`.)

Each detector returns ``'bullish' | 'bearish' | None`` — bullish = positive
divergence (lower price low + higher indicator low → bull reversal cue).
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from .indicators import ema, macd


def _swings(values: np.ndarray) -> Tuple[List[int], List[int]]:
    highs: List[int] = []
    lows: List[int] = []
    for i in range(2, len(values) - 2):
        if values[i] > max(values[i - 1], values[i - 2], values[i + 1], values[i + 2]):
            highs.append(i)
        if values[i] < min(values[i - 1], values[i - 2], values[i + 1], values[i + 2]):
            lows.append(i)
    return highs, lows


def _divergence(price: np.ndarray, indicator: np.ndarray) -> Optional[str]:
    highs, lows = _swings(price)
    if len(highs) >= 2:
        a, b = highs[-2], highs[-1]
        if price[b] > price[a] and indicator[b] < indicator[a]:
            return "bearish"
    if len(lows) >= 2:
        a, b = lows[-2], lows[-1]
        if price[b] < price[a] and indicator[b] > indicator[a]:
            return "bullish"
    return None


@dataclass
class DivergenceSnapshot:
    macd: Optional[str]
    volume: Optional[str]
    momentum: Optional[str]

    def as_dict(self) -> Dict:
        return asdict(self)

    def bullish_count(self) -> int:
        return sum(1 for v in [self.macd, self.volume, self.momentum] if v == "bullish")

    def bearish_count(self) -> int:
        return sum(1 for v in [self.macd, self.volume, self.momentum] if v == "bearish")


def detect_divergences(df: pd.DataFrame, lookback: int = 60) -> DivergenceSnapshot:
    if len(df) < lookback:
        return DivergenceSnapshot(None, None, None)

    seg = df.tail(lookback)
    close = seg["close"].to_numpy()

    m = macd(seg["close"])
    macd_div = _divergence(close, m["macd"].to_numpy())

    # Volume divergence: compare price swing with rolling volume average
    vol_avg = seg["volume"].rolling(5).mean().bfill().to_numpy()
    vol_div = _divergence(close, vol_avg)

    # Momentum (10-bar rate of change)
    mom = pd.Series(close).pct_change(10).fillna(0.0).to_numpy()
    mom_div = _divergence(close, mom)

    return DivergenceSnapshot(macd=macd_div, volume=vol_div, momentum=mom_div)
