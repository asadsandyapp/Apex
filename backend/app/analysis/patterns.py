"""
Candlestick pattern recognition.

The detectors operate on the last 1-5 closed candles and return a list of
hits, each tagged with direction ('bull' | 'bear' | 'neutral') and a strength
score on [0, 1]. Strength is used by the signal engine to weight patterns
inside the broader confluence calculation — a textbook engulfing on high
volume is worth more than a marginal one.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List

import pandas as pd


@dataclass
class PatternHit:
    name: str
    direction: str  # 'bull' | 'bear' | 'neutral'
    strength: float

    def as_dict(self) -> dict:
        return {"name": self.name, "direction": self.direction, "strength": round(self.strength, 2)}


def _body(c) -> float:
    return abs(c["close"] - c["open"])


def _upper_wick(c) -> float:
    return c["high"] - max(c["open"], c["close"])


def _lower_wick(c) -> float:
    return min(c["open"], c["close"]) - c["low"]


def _range(c) -> float:
    return max(c["high"] - c["low"], 1e-12)


def _is_bull(c) -> bool:
    return c["close"] > c["open"]


def _is_bear(c) -> bool:
    return c["close"] < c["open"]


def detect_patterns(df: pd.DataFrame) -> List[PatternHit]:
    hits: List[PatternHit] = []
    if len(df) < 5:
        return hits

    c1 = df.iloc[-1]  # latest closed
    c2 = df.iloc[-2]
    c3 = df.iloc[-3]
    c4 = df.iloc[-4]
    c5 = df.iloc[-5]

    body1 = _body(c1)
    rng1 = _range(c1)
    uw1 = _upper_wick(c1)
    lw1 = _lower_wick(c1)
    avg_body = float(df["close"].sub(df["open"]).abs().tail(20).mean()) or 1e-9

    # --- Doji ---
    if body1 <= 0.1 * rng1:
        hits.append(PatternHit("doji", "neutral", 0.4))

    # --- Hammer / Hanging Man (long lower wick) ---
    if lw1 >= 2 * body1 and uw1 <= 0.3 * body1 and body1 > 0:
        direction = "bull" if _is_bull(c1) else "bear"  # hanging man if at top of trend
        # Stronger if at a swing low
        recent_low = df["low"].tail(15).min()
        at_low = c1["low"] <= recent_low * 1.002
        hits.append(PatternHit("hammer" if direction == "bull" else "hanging_man",
                               "bull" if direction == "bull" else "bear",
                               0.75 if at_low else 0.5))

    # --- Shooting Star / Inverted Hammer ---
    if uw1 >= 2 * body1 and lw1 <= 0.3 * body1 and body1 > 0:
        recent_high = df["high"].tail(15).max()
        at_high = c1["high"] >= recent_high * 0.998
        hits.append(PatternHit("shooting_star", "bear" if at_high else "neutral",
                               0.75 if at_high else 0.45))

    # --- Pin bar (very long opposing wick) ---
    if lw1 >= 0.66 * rng1:
        hits.append(PatternHit("bullish_pin_bar", "bull", 0.7))
    if uw1 >= 0.66 * rng1:
        hits.append(PatternHit("bearish_pin_bar", "bear", 0.7))

    # --- Engulfing ---
    if _is_bull(c1) and _is_bear(c2) and c1["open"] <= c2["close"] and c1["close"] >= c2["open"]:
        hits.append(PatternHit("bullish_engulfing", "bull", 0.85))
    if _is_bear(c1) and _is_bull(c2) and c1["open"] >= c2["close"] and c1["close"] <= c2["open"]:
        hits.append(PatternHit("bearish_engulfing", "bear", 0.85))

    # --- Inside / Outside bars ---
    if c1["high"] < c2["high"] and c1["low"] > c2["low"]:
        hits.append(PatternHit("inside_bar", "neutral", 0.4))
    if c1["high"] > c2["high"] and c1["low"] < c2["low"]:
        direction = "bull" if _is_bull(c1) else "bear"
        hits.append(PatternHit("outside_bar", direction, 0.6))

    # --- Morning Star (bull reversal, 3 candles) ---
    if (_is_bear(c3) and _body(c3) > 0.5 * avg_body
            and _body(c2) < 0.5 * _body(c3)
            and _is_bull(c1) and c1["close"] > (c3["open"] + c3["close"]) / 2):
        hits.append(PatternHit("morning_star", "bull", 0.85))

    # --- Evening Star (bear reversal) ---
    if (_is_bull(c3) and _body(c3) > 0.5 * avg_body
            and _body(c2) < 0.5 * _body(c3)
            and _is_bear(c1) and c1["close"] < (c3["open"] + c3["close"]) / 2):
        hits.append(PatternHit("evening_star", "bear", 0.85))

    # --- Three White Soldiers ---
    if (_is_bull(c1) and _is_bull(c2) and _is_bull(c3)
            and c1["close"] > c2["close"] > c3["close"]
            and _body(c1) > 0.6 * avg_body
            and _body(c2) > 0.6 * avg_body
            and _body(c3) > 0.6 * avg_body
            and uw1 < 0.4 * _body(c1)):
        hits.append(PatternHit("three_white_soldiers", "bull", 0.9))

    # --- Three Black Crows ---
    if (_is_bear(c1) and _is_bear(c2) and _is_bear(c3)
            and c1["close"] < c2["close"] < c3["close"]
            and _body(c1) > 0.6 * avg_body
            and _body(c2) > 0.6 * avg_body
            and _body(c3) > 0.6 * avg_body
            and lw1 < 0.4 * _body(c1)):
        hits.append(PatternHit("three_black_crows", "bear", 0.9))

    # --- Fake breakout / Rejection candle ---
    recent_high = float(df["high"].iloc[-15:-1].max())
    recent_low = float(df["low"].iloc[-15:-1].min())
    if c1["high"] > recent_high and c1["close"] < recent_high:
        hits.append(PatternHit("fake_breakout_up", "bear", 0.75))
    if c1["low"] < recent_low and c1["close"] > recent_low:
        hits.append(PatternHit("fake_breakout_down", "bull", 0.75))

    # --- Bullish/Bearish rejection (close opposite of large wick) ---
    if lw1 > 0.5 * rng1 and _is_bull(c1):
        hits.append(PatternHit("bullish_rejection", "bull", 0.55))
    if uw1 > 0.5 * rng1 and _is_bear(c1):
        hits.append(PatternHit("bearish_rejection", "bear", 0.55))

    return hits


def pattern_bias(hits: List[PatternHit]) -> float:
    """
    Sum of (strength * direction sign) over hits, normalised by count.
    Returns a value in roughly [-1, 1]. Positive = bullish bias.
    """
    if not hits:
        return 0.0
    total = 0.0
    for h in hits:
        if h.direction == "bull":
            total += h.strength
        elif h.direction == "bear":
            total -= h.strength
    return max(-1.0, min(1.0, total / max(1, len(hits))))
