"""
Market Regime Detection.

Classifies the current state of a market into one of:

    trending        Strong, expanding directional move.
    range_bound     Mean-reverting between visible levels.
    choppy          High noise, low directional energy. Avoid breakouts.
    compression     Volatility bottoming out. Squeeze precondition.
    expansion       Volatility leaving compression; breakouts allowed.
    high_volatility ATR percentile extreme; reduce confidence.
    low_liquidity   Recent *closed* bar volume weak vs trailing mean; reject signals.

The classifier is deterministic and uses only OHLCV. It returns multi-label
flags too, because reality is rarely a single regime — a market can be both
``expansion`` and ``trending`` at the same time.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, List

import pandas as pd

from .indicators import atr, bollinger


@dataclass
class RegimeSnapshot:
    label: str                 # primary label (one of the canonical names above)
    labels: List[str]          # all matching labels
    atr_pct: float
    atr_percentile: float      # 0..100 percentile of current ATR vs last 200 bars
    bb_width: float
    bb_width_percentile: float
    range_efficiency: float    # |close[-1]-close[-N]| / sum(|close.diff|) — directional purity
    volume_ratio: float        # recent closed-bar vol vs trailing mean (see _volume_ratio_vs_mean)
    allow_breakout: bool       # convenience flag for the signal engine
    allow_reversion: bool
    notes: List[str]

    def as_dict(self) -> Dict:
        return asdict(self)


def _percentile(series: pd.Series, value: float) -> float:
    s = series.dropna()
    if len(s) < 5:
        return 50.0
    return float((s <= value).mean() * 100.0)


def _volume_ratio_vs_mean(vol: pd.Series) -> tuple[float, str]:
    """
    Compare recent *closed* bar volume to the trailing mean.

    The last row from REST ``fetchOHLCV`` is often still forming; using it as
    ``last_vol`` produced false ``low_liquidity`` (tiny partial bar vs full bars).
    We exclude the final row and use the median of the last 3 closed bars as
    the "current" liquidity proxy vs mean of all closed rows in the window.
    """
    if len(vol) < 2:
        last_v = float(vol.iloc[-1])
        mean_v = float(vol.mean()) or 1e-9
        return last_v / mean_v, f"partial window vol {last_v / mean_v:.2f}x mean (n={len(vol)})"

    closed = vol.iloc[:-1]
    mean_v = float(closed.mean()) or 1e-9
    tail = closed.iloc[-3:] if len(closed) >= 3 else closed
    last_v = float(tail.median())
    ratio = last_v / mean_v
    note = f"closed-bar median(last {len(tail)}) vol {ratio:.2f}x mean of prior closed bars"
    return ratio, note


def detect_regime(df: pd.DataFrame, lookback_eff: int = 20) -> RegimeSnapshot:
    """Classify the latest bar of ``df``."""
    if len(df) < 50:
        return RegimeSnapshot(
            label="unknown",
            labels=["unknown"],
            atr_pct=0.0,
            atr_percentile=50.0,
            bb_width=0.0,
            bb_width_percentile=50.0,
            range_efficiency=0.0,
            volume_ratio=1.0,
            allow_breakout=False,
            allow_reversion=False,
            notes=["insufficient history"],
        )

    close = df["close"]
    a = atr(df, 14)
    last_atr = float(a.iloc[-1])
    last_close = float(close.iloc[-1])
    atr_pct = (last_atr / last_close) * 100.0 if last_close else 0.0
    atr_percentile = _percentile(a.tail(200), last_atr)

    bb = bollinger(close, 20, 2.0)
    bw = float(bb["width"].iloc[-1]) if not pd.isna(bb["width"].iloc[-1]) else 0.0
    bw_percentile = _percentile(bb["width"].tail(200), bw)

    # Range efficiency = directional purity over the last N closes (0..1)
    seg = close.tail(lookback_eff)
    net_move = abs(float(seg.iloc[-1]) - float(seg.iloc[0]))
    sum_move = float(seg.diff().abs().sum()) or 1e-9
    range_eff = net_move / sum_move

    vol = df["volume"].tail(50)
    volume_ratio, vol_note = _volume_ratio_vs_mean(vol)

    labels: List[str] = []
    notes: List[str] = []

    if atr_percentile >= 85:
        labels.append("high_volatility")
        notes.append(f"ATR in {atr_percentile:.0f}th percentile")
    if atr_percentile <= 20 or bw_percentile <= 15:
        labels.append("compression")
        notes.append(f"ATR pct {atr_percentile:.0f} / BB-width pct {bw_percentile:.0f}")
    # Expansion: BB-width or ATR is rising fast vs recent
    bw_now = bb["width"].tail(5).mean()
    bw_prev = bb["width"].iloc[-25:-5].mean() if len(bb["width"]) >= 25 else bw_now
    if pd.notna(bw_now) and pd.notna(bw_prev) and bw_prev > 0 and bw_now > 1.4 * bw_prev:
        labels.append("expansion")
        notes.append("BB width expanding > 40% vs prior window")

    if range_eff >= 0.55 and atr_percentile >= 40:
        labels.append("trending")
    elif range_eff <= 0.20:
        labels.append("range_bound")

    if range_eff < 0.30 and atr_percentile < 60 and "compression" not in labels:
        labels.append("choppy")

    if volume_ratio < 0.4:
        labels.append("low_liquidity")
        notes.append(vol_note)

    if not labels:
        labels.append("range_bound")

    # Primary label priority — what the engine should react to first
    priority = [
        "low_liquidity",
        "high_volatility",
        "compression",
        "expansion",
        "trending",
        "range_bound",
        "choppy",
    ]
    label = next((l for l in priority if l in labels), labels[0])

    allow_breakout = ("expansion" in labels or "trending" in labels) and "choppy" not in labels and "low_liquidity" not in labels
    allow_reversion = ("range_bound" in labels or "compression" in labels) and "high_volatility" not in labels

    return RegimeSnapshot(
        label=label,
        labels=labels,
        atr_pct=round(atr_pct, 4),
        atr_percentile=round(atr_percentile, 1),
        bb_width=round(bw, 5),
        bb_width_percentile=round(bw_percentile, 1),
        range_efficiency=round(range_eff, 3),
        volume_ratio=round(volume_ratio, 3),
        allow_breakout=allow_breakout,
        allow_reversion=allow_reversion,
        notes=notes,
    )
