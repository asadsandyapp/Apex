"""
Volume Profile (advanced).

Builds an N-bin volume distribution over a lookback window and extracts:

  * POC (point of control), VAH, VAL (already exposed by `indicators.volume_profile`,
    but here we also keep the per-bin profile).
  * HVNs (high volume nodes — local maxima in the distribution).
  * LVNs (low volume nodes — local minima; "vacuum zones" where price moves fast).
  * Naked POCs from prior session windows that price hasn't revisited.

These levels make natural take-profit / liquidity targets and entry timing
references.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, List, Tuple

import numpy as np
import pandas as pd


@dataclass
class VPNode:
    price: float
    volume_share: float

    def as_dict(self) -> Dict:
        return asdict(self)


@dataclass
class AdvancedVolumeProfile:
    poc: float
    vah: float
    val: float
    hvns: List[VPNode]
    lvns: List[VPNode]
    naked_pocs: List[float]

    def as_dict(self) -> Dict:
        return {
            "poc": self.poc,
            "vah": self.vah,
            "val": self.val,
            "hvns": [n.as_dict() for n in self.hvns],
            "lvns": [n.as_dict() for n in self.lvns],
            "naked_pocs": self.naked_pocs,
        }


def _profile(df: pd.DataFrame, bins: int) -> Tuple[np.ndarray, np.ndarray]:
    lo, hi = float(df["low"].min()), float(df["high"].max())
    if hi <= lo:
        return np.array([lo]), np.array([0.0])
    edges = np.linspace(lo, hi, bins + 1)
    centers = (edges[:-1] + edges[1:]) / 2.0
    tp = ((df["high"] + df["low"] + df["close"]) / 3.0).to_numpy()
    vol = df["volume"].to_numpy()
    idx = np.clip(np.digitize(tp, edges) - 1, 0, bins - 1)
    prof = np.zeros(bins)
    for i, v in zip(idx, vol):
        prof[i] += v
    return centers, prof


def _local_extrema(profile: np.ndarray) -> Tuple[List[int], List[int]]:
    highs: List[int] = []
    lows: List[int] = []
    for i in range(1, len(profile) - 1):
        if profile[i] > profile[i - 1] and profile[i] > profile[i + 1]:
            highs.append(i)
        if profile[i] < profile[i - 1] and profile[i] < profile[i + 1]:
            lows.append(i)
    return highs, lows


def compute_advanced_volume_profile(
    df: pd.DataFrame, bins: int = 32, lookback: int = 200, session_bars: int = 24
) -> AdvancedVolumeProfile:
    seg = df.tail(lookback)
    if len(seg) < 20:
        last = float(df["close"].iloc[-1])
        return AdvancedVolumeProfile(last, last, last, [], [], [])

    centers, prof = _profile(seg, bins)
    total = float(prof.sum()) or 1.0

    poc_idx = int(np.argmax(prof))
    poc = float(centers[poc_idx])

    # 70% value area expansion around POC
    target = total * 0.70
    acc = prof[poc_idx]
    left, right = poc_idx, poc_idx
    while acc < target and (left > 0 or right < len(prof) - 1):
        lv = prof[left - 1] if left > 0 else -1
        rv = prof[right + 1] if right < len(prof) - 1 else -1
        if rv >= lv and right < len(prof) - 1:
            right += 1
            acc += prof[right]
        elif left > 0:
            left -= 1
            acc += prof[left]
        else:
            break
    vah, val = float(centers[right]), float(centers[left])

    highs, lows = _local_extrema(prof)
    hvns = sorted(
        [VPNode(price=float(centers[i]), volume_share=round(float(prof[i] / total), 4)) for i in highs],
        key=lambda n: n.volume_share,
        reverse=True,
    )[:5]
    lvns = sorted(
        [VPNode(price=float(centers[i]), volume_share=round(float(prof[i] / total), 4)) for i in lows],
        key=lambda n: n.volume_share,
    )[:5]

    # Naked POCs: rolling session POCs not yet revisited by later price range
    naked: List[float] = []
    if len(df) > session_bars * 2:
        starts = list(range(0, len(df) - session_bars, session_bars))
        for start in starts[:-1]:
            stop = start + session_bars
            w = df.iloc[start:stop]
            if len(w) < 5:
                continue
            c, p = _profile(w, bins)
            wp = float(c[int(np.argmax(p))])
            future = df.iloc[stop:]
            if len(future) > 0:
                fmin, fmax = float(future["low"].min()), float(future["high"].max())
                if wp < fmin or wp > fmax:
                    naked.append(round(wp, 8))
        naked = naked[-5:]

    return AdvancedVolumeProfile(
        poc=round(poc, 8),
        vah=round(vah, 8),
        val=round(val, 8),
        hvns=hvns,
        lvns=lvns,
        naked_pocs=naked,
    )
