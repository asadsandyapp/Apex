"""
Order Flow / Delta Engine — OHLCV-only approximation.

Without L2 order book we cannot compute true CVD. Instead we approximate per-bar
delta via the classical *body proxy*:

    bar_delta ≈ volume * sign(close - open) * |close - open| / (high - low)

This is the standard volume-imbalance estimator used when only candles are
available. From those per-bar deltas we derive:

  * ``cvd``                  Cumulative Volume Delta (synthetic).
  * ``cvd_divergence``       Bullish/bearish divergence vs price over a swing.
  * ``absorption``           High volume bars with small bodies — buyers/sellers absorbed.
  * ``exhaustion``           Climactic volume followed by failed continuation.
  * ``aggression``           Last bar buy/sell aggression ratio.

The output feeds the signal engine's confluence list and can veto trades when
order-flow contradicts the proposed direction.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, Optional

import numpy as np
import pandas as pd


@dataclass
class OrderFlowSnapshot:
    cvd: float
    cvd_change: float
    cvd_divergence: Optional[str]      # 'bullish' | 'bearish'
    absorption: Optional[str]          # 'bull' | 'bear'
    exhaustion: Optional[str]          # 'bull' | 'bear'
    aggression: str                    # 'buyers' | 'sellers' | 'balanced'
    delta_last: float

    def as_dict(self) -> Dict:
        return asdict(self)


def _per_bar_delta(df: pd.DataFrame) -> pd.Series:
    body = df["close"] - df["open"]
    rng = (df["high"] - df["low"]).replace(0, np.nan)
    proxy = (body.abs() / rng).clip(lower=0.0, upper=1.0).fillna(0.0)
    return df["volume"] * np.sign(body) * proxy


def detect_order_flow(df: pd.DataFrame) -> OrderFlowSnapshot:
    if len(df) < 30:
        return OrderFlowSnapshot(0.0, 0.0, None, None, None, "balanced", 0.0)

    delta = _per_bar_delta(df)
    cvd = delta.cumsum()
    last_cvd = float(cvd.iloc[-1])
    cvd_change = float(cvd.iloc[-1] - cvd.iloc[-10])

    # --- CVD divergence vs price on the most recent two swing extrema ---
    cvd_div: Optional[str] = None
    closes = df["close"].tail(50).to_numpy()
    cvd_arr = cvd.tail(50).to_numpy()
    swing_highs = []
    swing_lows = []
    for i in range(2, len(closes) - 2):
        if closes[i] > max(closes[i - 1], closes[i - 2], closes[i + 1], closes[i + 2]):
            swing_highs.append(i)
        if closes[i] < min(closes[i - 1], closes[i - 2], closes[i + 1], closes[i + 2]):
            swing_lows.append(i)
    if len(swing_highs) >= 2:
        a, b = swing_highs[-2], swing_highs[-1]
        if closes[b] > closes[a] and cvd_arr[b] < cvd_arr[a]:
            cvd_div = "bearish"
    if len(swing_lows) >= 2:
        a, b = swing_lows[-2], swing_lows[-1]
        if closes[b] < closes[a] and cvd_arr[b] > cvd_arr[a]:
            cvd_div = "bullish"

    # --- Absorption: high volume + small body in last 3 bars ---
    absorption: Optional[str] = None
    recent = df.tail(3)
    avg_vol = float(df["volume"].tail(50).mean())
    for _, row in recent.iterrows():
        rng = max(float(row["high"]) - float(row["low"]), 1e-12)
        body = abs(float(row["close"]) - float(row["open"]))
        if float(row["volume"]) > 1.8 * avg_vol and (body / rng) < 0.35:
            # absorbed seller pressure if close is in upper third → bull
            mid = float(row["low"]) + rng / 2
            absorption = "bull" if float(row["close"]) > mid else "bear"

    # --- Exhaustion: climactic volume bar followed by smaller opposite bar ---
    exhaustion: Optional[str] = None
    if len(df) >= 3:
        a_, b_ = df.iloc[-2], df.iloc[-1]
        if float(a_["volume"]) > 2.0 * avg_vol:
            if float(a_["close"]) > float(a_["open"]) and float(b_["close"]) < float(b_["open"]):
                exhaustion = "bear"
            elif float(a_["close"]) < float(a_["open"]) and float(b_["close"]) > float(b_["open"]):
                exhaustion = "bull"

    # --- Last bar aggression ---
    last_delta = float(delta.iloc[-1])
    last_vol = float(df["volume"].iloc[-1]) or 1e-9
    ratio = last_delta / last_vol
    if ratio > 0.4:
        agg = "buyers"
    elif ratio < -0.4:
        agg = "sellers"
    else:
        agg = "balanced"

    return OrderFlowSnapshot(
        cvd=round(last_cvd, 2),
        cvd_change=round(cvd_change, 2),
        cvd_divergence=cvd_div,
        absorption=absorption,
        exhaustion=exhaustion,
        aggression=agg,
        delta_last=round(last_delta, 2),
    )
