"""
Technical indicator library.

Implemented from first principles with NumPy/Pandas so the project has no
heavy native dependency (no TA-Lib build). The implementations match the
canonical formulae used on TradingView / professional charting platforms.

All functions accept a DataFrame with columns: open, high, low, close, volume
(indexed by timestamp), and return numpy arrays or floats. The aggregate
`compute_indicators` function returns the latest snapshot used by the signal
engine.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

import numpy as np
import pandas as pd


# --------------------------------------------------------------------- #
# Core moving averages
# --------------------------------------------------------------------- #
def ema(series: pd.Series, length: int) -> pd.Series:
    return series.ewm(span=length, adjust=False).mean()


def sma(series: pd.Series, length: int) -> pd.Series:
    return series.rolling(length, min_periods=length).mean()


# --------------------------------------------------------------------- #
# RSI (Wilder's smoothing)
# --------------------------------------------------------------------- #
def rsi(close: pd.Series, length: int = 14) -> pd.Series:
    delta = close.diff()
    up = delta.clip(lower=0.0)
    down = -delta.clip(upper=0.0)
    roll_up = up.ewm(alpha=1.0 / length, adjust=False).mean()
    roll_down = down.ewm(alpha=1.0 / length, adjust=False).mean()
    rs = roll_up / roll_down.replace(0, np.nan)
    out = 100.0 - (100.0 / (1.0 + rs))
    return out.fillna(50.0)


# --------------------------------------------------------------------- #
# MACD
# --------------------------------------------------------------------- #
def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> Dict[str, pd.Series]:
    fast_ema = ema(close, fast)
    slow_ema = ema(close, slow)
    macd_line = fast_ema - slow_ema
    signal_line = ema(macd_line, signal)
    hist = macd_line - signal_line
    return {"macd": macd_line, "signal": signal_line, "hist": hist}


# --------------------------------------------------------------------- #
# Bollinger Bands
# --------------------------------------------------------------------- #
def bollinger(close: pd.Series, length: int = 20, mult: float = 2.0) -> Dict[str, pd.Series]:
    mid = sma(close, length)
    std = close.rolling(length, min_periods=length).std(ddof=0)
    upper = mid + mult * std
    lower = mid - mult * std
    width = (upper - lower) / mid
    return {"mid": mid, "upper": upper, "lower": lower, "width": width}


# --------------------------------------------------------------------- #
# ATR (Wilder)
# --------------------------------------------------------------------- #
def atr(df: pd.DataFrame, length: int = 14) -> pd.Series:
    high = df["high"]
    low = df["low"]
    close_prev = df["close"].shift(1)
    tr = pd.concat(
        [(high - low).abs(), (high - close_prev).abs(), (low - close_prev).abs()],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / length, adjust=False).mean()


# --------------------------------------------------------------------- #
# VWAP (rolling, session-less)
# --------------------------------------------------------------------- #
def vwap(df: pd.DataFrame) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    cum_vp = (tp * df["volume"]).cumsum()
    cum_v = df["volume"].cumsum().replace(0, np.nan)
    return (cum_vp / cum_v).bfill()


# --------------------------------------------------------------------- #
# Volume Profile (POC + Value Area)
# --------------------------------------------------------------------- #
def volume_profile(df: pd.DataFrame, bins: int = 24) -> Dict[str, float]:
    if len(df) < 20:
        return {"poc": float(df["close"].iloc[-1]), "vah": float(df["high"].max()), "val": float(df["low"].min())}
    lo, hi = float(df["low"].min()), float(df["high"].max())
    if hi <= lo:
        return {"poc": float(df["close"].iloc[-1]), "vah": hi, "val": lo}
    edges = np.linspace(lo, hi, bins + 1)
    centers = (edges[:-1] + edges[1:]) / 2.0
    tp = ((df["high"] + df["low"] + df["close"]) / 3.0).to_numpy()
    vol = df["volume"].to_numpy()
    idx = np.clip(np.digitize(tp, edges) - 1, 0, bins - 1)
    profile = np.zeros(bins)
    for i, v in zip(idx, vol):
        profile[i] += v
    poc_idx = int(np.argmax(profile))
    poc = float(centers[poc_idx])

    # 70% value area expansion around POC
    total = profile.sum()
    target = total * 0.70
    acc = profile[poc_idx]
    left, right = poc_idx, poc_idx
    while acc < target and (left > 0 or right < bins - 1):
        left_val = profile[left - 1] if left > 0 else -1
        right_val = profile[right + 1] if right < bins - 1 else -1
        if right_val >= left_val and right < bins - 1:
            right += 1
            acc += profile[right]
        elif left > 0:
            left -= 1
            acc += profile[left]
        else:
            break
    return {"poc": poc, "vah": float(centers[right]), "val": float(centers[left])}


# --------------------------------------------------------------------- #
# Fibonacci retracement on most recent swing
# --------------------------------------------------------------------- #
def fib_levels(df: pd.DataFrame, lookback: int = 100) -> Dict[str, float]:
    seg = df.tail(lookback)
    hi = float(seg["high"].max())
    lo = float(seg["low"].min())
    diff = hi - lo
    if diff <= 0:
        return {}
    # Determine direction based on whether last bar is closer to hi or lo
    last_close = float(seg["close"].iloc[-1])
    bullish = last_close > (lo + diff / 2)
    if bullish:
        return {
            "0.0": hi,
            "0.236": hi - 0.236 * diff,
            "0.382": hi - 0.382 * diff,
            "0.5": hi - 0.5 * diff,
            "0.618": hi - 0.618 * diff,
            "0.786": hi - 0.786 * diff,
            "1.0": lo,
            "1.272": hi + 0.272 * diff,
            "1.618": hi + 0.618 * diff,
        }
    return {
        "0.0": lo,
        "0.236": lo + 0.236 * diff,
        "0.382": lo + 0.382 * diff,
        "0.5": lo + 0.5 * diff,
        "0.618": lo + 0.618 * diff,
        "0.786": lo + 0.786 * diff,
        "1.0": hi,
        "1.272": lo - 0.272 * diff,
        "1.618": lo - 0.618 * diff,
    }


# --------------------------------------------------------------------- #
# Divergence (regular bullish/bearish RSI divergence on last 50 bars)
# --------------------------------------------------------------------- #
def detect_rsi_divergence(close: pd.Series, rsi_series: pd.Series, lookback: int = 50) -> Optional[str]:
    if len(close) < lookback:
        return None
    c = close.tail(lookback).to_numpy()
    r = rsi_series.tail(lookback).to_numpy()
    # Locate two most recent local extrema using a simple 3-bar swing rule
    swing_lows = []
    swing_highs = []
    for i in range(2, len(c) - 2):
        if c[i] < c[i - 1] and c[i] < c[i - 2] and c[i] < c[i + 1] and c[i] < c[i + 2]:
            swing_lows.append(i)
        if c[i] > c[i - 1] and c[i] > c[i - 2] and c[i] > c[i + 1] and c[i] > c[i + 2]:
            swing_highs.append(i)
    if len(swing_lows) >= 2:
        i1, i2 = swing_lows[-2], swing_lows[-1]
        if c[i2] < c[i1] and r[i2] > r[i1]:
            return "bullish"
    if len(swing_highs) >= 2:
        i1, i2 = swing_highs[-2], swing_highs[-1]
        if c[i2] > c[i1] and r[i2] < r[i1]:
            return "bearish"
    return None


# --------------------------------------------------------------------- #
# Snapshot aggregator
# --------------------------------------------------------------------- #
@dataclass
class IndicatorSnapshot:
    timeframe: str
    last_close: float
    rsi: float
    rsi_div: Optional[str]
    macd: float
    macd_signal: float
    macd_hist: float
    macd_cross: Optional[str]  # 'bull' | 'bear' | None
    ema_fast: float
    ema_slow: float
    ema_trend: str  # 'up' | 'down' | 'flat'
    ema_cross: Optional[str]  # 'bull' | 'bear' | None
    bb_upper: float
    bb_lower: float
    bb_mid: float
    bb_width: float
    bb_squeeze: bool
    atr: float
    atr_pct: float
    vwap: float
    vwap_side: str  # 'above' | 'below'
    poc: float
    vah: float
    val: float
    volume_zscore: float
    fib: Dict[str, float]

    def as_dict(self) -> Dict[str, object]:
        return {
            "timeframe": self.timeframe,
            "last_close": self.last_close,
            "rsi": round(self.rsi, 2),
            "rsi_div": self.rsi_div,
            "macd": self.macd,
            "macd_signal": self.macd_signal,
            "macd_hist": self.macd_hist,
            "macd_cross": self.macd_cross,
            "ema_fast": self.ema_fast,
            "ema_slow": self.ema_slow,
            "ema_trend": self.ema_trend,
            "ema_cross": self.ema_cross,
            "bb_upper": self.bb_upper,
            "bb_lower": self.bb_lower,
            "bb_mid": self.bb_mid,
            "bb_width": round(self.bb_width, 4),
            "bb_squeeze": self.bb_squeeze,
            "atr": self.atr,
            "atr_pct": round(self.atr_pct, 3),
            "vwap": self.vwap,
            "vwap_side": self.vwap_side,
            "poc": self.poc,
            "vah": self.vah,
            "val": self.val,
            "volume_zscore": round(self.volume_zscore, 2),
            "fib": {k: round(v, 6) for k, v in self.fib.items()},
        }


def compute_indicators(df: pd.DataFrame, timeframe: str) -> IndicatorSnapshot:
    close = df["close"]
    last_close = float(close.iloc[-1])

    rsi_series = rsi(close, 14)
    rsi_val = float(rsi_series.iloc[-1])
    rsi_div = detect_rsi_divergence(close, rsi_series)

    m = macd(close)
    macd_v = float(m["macd"].iloc[-1])
    sig_v = float(m["signal"].iloc[-1])
    hist_v = float(m["hist"].iloc[-1])
    macd_cross: Optional[str] = None
    if len(m["macd"]) >= 2:
        prev_diff = m["macd"].iloc[-2] - m["signal"].iloc[-2]
        cur_diff = macd_v - sig_v
        if prev_diff <= 0 < cur_diff:
            macd_cross = "bull"
        elif prev_diff >= 0 > cur_diff:
            macd_cross = "bear"

    ema_fast = ema(close, 21)
    ema_slow = ema(close, 55)
    ef = float(ema_fast.iloc[-1])
    es = float(ema_slow.iloc[-1])
    trend = "up" if ef > es else "down" if ef < es else "flat"
    ema_cross: Optional[str] = None
    if len(ema_fast) >= 2:
        prev = ema_fast.iloc[-2] - ema_slow.iloc[-2]
        cur = ef - es
        if prev <= 0 < cur:
            ema_cross = "bull"
        elif prev >= 0 > cur:
            ema_cross = "bear"

    bb = bollinger(close)
    bb_upper = float(bb["upper"].iloc[-1])
    bb_lower = float(bb["lower"].iloc[-1])
    bb_mid = float(bb["mid"].iloc[-1])
    bb_width = float(bb["width"].iloc[-1]) if pd.notna(bb["width"].iloc[-1]) else 0.0
    # Squeeze if width is in the bottom 20th percentile of last 60 bars
    width_hist = bb["width"].tail(60).dropna()
    bb_squeeze = bool(len(width_hist) > 20 and bb_width <= np.percentile(width_hist, 20))

    atr_series = atr(df, 14)
    atr_val = float(atr_series.iloc[-1])
    atr_pct = (atr_val / last_close * 100.0) if last_close else 0.0

    vwap_series = vwap(df)
    vwap_v = float(vwap_series.iloc[-1])

    vp = volume_profile(df)

    vol = df["volume"].tail(50)
    v_mean = float(vol.mean())
    v_std = float(vol.std(ddof=0)) or 1.0
    last_vol = float(vol.iloc[-1])
    vol_z = (last_vol - v_mean) / v_std

    fib = fib_levels(df)

    return IndicatorSnapshot(
        timeframe=timeframe,
        last_close=last_close,
        rsi=rsi_val,
        rsi_div=rsi_div,
        macd=macd_v,
        macd_signal=sig_v,
        macd_hist=hist_v,
        macd_cross=macd_cross,
        ema_fast=ef,
        ema_slow=es,
        ema_trend=trend,
        ema_cross=ema_cross,
        bb_upper=bb_upper,
        bb_lower=bb_lower,
        bb_mid=bb_mid,
        bb_width=bb_width,
        bb_squeeze=bb_squeeze,
        atr=atr_val,
        atr_pct=atr_pct,
        vwap=vwap_v,
        vwap_side="above" if last_close > vwap_v else "below",
        poc=vp["poc"],
        vah=vp["vah"],
        val=vp["val"],
        volume_zscore=vol_z,
        fib=fib,
    )
