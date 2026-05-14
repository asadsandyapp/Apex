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

from dataclasses import dataclass, field
from typing import Dict, List, Optional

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
# Anchored VWAP (institutional cost basis)
# --------------------------------------------------------------------- #
def anchored_vwap(df: pd.DataFrame, anchor_idx: int) -> float:
    """
    Volume-weighted average price starting from ``anchor_idx`` (positional)
    through the end of ``df``. ``anchor_idx`` is a positional index, not a
    label index. Returns NaN-safe last AVWAP value.
    """
    n = len(df)
    if anchor_idx < 0 or anchor_idx >= n:
        return float("nan")
    seg = df.iloc[anchor_idx:]
    tp = (seg["high"] + seg["low"] + seg["close"]) / 3.0
    cum_vp = (tp * seg["volume"]).sum()
    cum_v = float(seg["volume"].sum()) or np.nan
    return float(cum_vp / cum_v) if cum_v and not np.isnan(cum_v) else float("nan")


def find_anchors(df: pd.DataFrame, lookback: int = 200, swing_window: int = 3) -> Dict[str, int]:
    """
    Locate practical AVWAP anchors over the last ``lookback`` bars:

      * ``swing_high``: most recent N-bar swing high.
      * ``swing_low``: most recent N-bar swing low.
      * ``high_volume``: highest-volume bar in the window.

    Returns positional indices (relative to the full df). Missing keys =
    no eligible anchor (window too short).
    """
    n = len(df)
    if n == 0:
        return {}
    start = max(0, n - lookback)
    closes = df["close"].to_numpy()
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    vols = df["volume"].to_numpy()

    anchors: Dict[str, int] = {}
    w = swing_window
    last_high_idx: Optional[int] = None
    last_low_idx: Optional[int] = None
    for i in range(start + w, n - w):
        win_h = highs[i - w : i + w + 1]
        win_l = lows[i - w : i + w + 1]
        if highs[i] == win_h.max():
            last_high_idx = i
        if lows[i] == win_l.min():
            last_low_idx = i
    if last_high_idx is not None:
        anchors["swing_high"] = last_high_idx
    if last_low_idx is not None:
        anchors["swing_low"] = last_low_idx
    if n > start:
        hv_rel = int(np.argmax(vols[start:n]))
        anchors["high_volume"] = start + hv_rel
    # closes is computed for parity with debug tooling; not used directly
    _ = closes
    return anchors


def compute_avwap_levels(df: pd.DataFrame, lookback: int = 200, swing_window: int = 3) -> Dict[str, float]:
    """Return AVWAP price for each anchor we can find."""
    anchors = find_anchors(df, lookback=lookback, swing_window=swing_window)
    out: Dict[str, float] = {}
    for key, idx in anchors.items():
        v = anchored_vwap(df, idx)
        if np.isfinite(v):
            out[key] = float(v)
    return out


# --------------------------------------------------------------------- #
# VWAP standard-deviation bands (premium / discount tiers)
# --------------------------------------------------------------------- #
def vwap_with_bands(df: pd.DataFrame) -> Dict[str, pd.Series]:
    """
    Rolling cumulative VWAP with ±1σ and ±2σ deviation bands. σ is the
    volume-weighted std of typical price around VWAP (CME-style).
    """
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    vol = df["volume"]
    cum_v = vol.cumsum().replace(0, np.nan)
    vwap_line = (tp * vol).cumsum() / cum_v
    var = ((tp - vwap_line) ** 2 * vol).cumsum() / cum_v
    sigma = np.sqrt(var.clip(lower=0.0))
    return {
        "vwap": vwap_line.bfill(),
        "upper1": (vwap_line + sigma).bfill(),
        "upper2": (vwap_line + 2.0 * sigma).bfill(),
        "lower1": (vwap_line - sigma).bfill(),
        "lower2": (vwap_line - 2.0 * sigma).bfill(),
        "sigma": sigma.bfill(),
    }


def vwap_band_position(price: float, bands: Dict[str, float]) -> str:
    """Plain-English band bucket. ``bands`` is the latest values from
    :func:`vwap_with_bands`."""
    if not bands:
        return "unknown"
    u2, u1, mid, l1, l2 = bands["upper2"], bands["upper1"], bands["vwap"], bands["lower1"], bands["lower2"]
    if price >= u2:
        return "above +2σ (extreme premium)"
    if price >= u1:
        return "between +1σ and +2σ (premium)"
    if price >= mid:
        return "between VWAP and +1σ"
    if price >= l1:
        return "between -1σ and VWAP"
    if price >= l2:
        return "between -1σ and -2σ (discount)"
    return "below -2σ (extreme discount)"


# --------------------------------------------------------------------- #
# Keltner Channel + Bollinger-in-Keltner squeeze
# --------------------------------------------------------------------- #
def keltner(df: pd.DataFrame, length: int = 20, atr_mult: float = 1.5) -> Dict[str, pd.Series]:
    mid = ema(df["close"], length)
    a = atr(df, length)
    return {
        "mid": mid,
        "upper": mid + atr_mult * a,
        "lower": mid - atr_mult * a,
    }


def detect_squeeze(
    df: pd.DataFrame,
    bb_length: int = 20,
    bb_mult: float = 2.0,
    kc_length: int = 20,
    kc_atr_mult: float = 1.5,
) -> Dict[str, object]:
    """
    BB inside KC = volatility squeeze. We expose state for the **current**
    bar and **previous** bar so the engine can detect a *release* tick.

    Momentum proxy = close - midline of high/low range over ``kc_length``
    bars (Linda Raschke / TTM Squeeze style).
    """
    if len(df) < max(bb_length, kc_length) + 5:
        return {
            "on": False,
            "released": None,
            "momentum": 0.0,
            "bb_upper": float("nan"),
            "bb_lower": float("nan"),
            "kc_upper": float("nan"),
            "kc_lower": float("nan"),
        }
    bb = bollinger(df["close"], bb_length, bb_mult)
    kc = keltner(df, kc_length, kc_atr_mult)
    on_series = (bb["upper"] < kc["upper"]) & (bb["lower"] > kc["lower"])
    on_now = bool(on_series.iloc[-1])
    on_prev = bool(on_series.iloc[-2]) if len(on_series) >= 2 else False

    hh = df["high"].rolling(kc_length, min_periods=kc_length).max()
    ll = df["low"].rolling(kc_length, min_periods=kc_length).min()
    midline = (hh + ll) / 2.0
    sma_close = sma(df["close"], kc_length)
    momentum = float((df["close"].iloc[-1]) - ((midline.iloc[-1] + sma_close.iloc[-1]) / 2.0))

    released: Optional[str] = None
    if on_prev and not on_now:
        released = "bull" if momentum > 0 else "bear"

    return {
        "on": on_now,
        "released": released,
        "momentum": momentum,
        "bb_upper": float(bb["upper"].iloc[-1]),
        "bb_lower": float(bb["lower"].iloc[-1]),
        "kc_upper": float(kc["upper"].iloc[-1]),
        "kc_lower": float(kc["lower"].iloc[-1]),
    }


# --------------------------------------------------------------------- #
# Supertrend (ATR-trailed direction filter)
# --------------------------------------------------------------------- #
def supertrend(df: pd.DataFrame, period: int = 10, multiplier: float = 3.0) -> Dict[str, pd.Series]:
    """
    Classical Supertrend with median-price basis and ATR-trailed bands.

    Returns:
      * ``line``: trailing stop level
      * ``direction``: 'bull' / 'bear' as a string series
      * ``flip``: boolean series, True where direction changed this bar
    """
    high = df["high"]
    low = df["low"]
    close = df["close"]
    a = atr(df, period)
    hl2 = (high + low) / 2.0
    upper_band = hl2 + multiplier * a
    lower_band = hl2 - multiplier * a

    n = len(df)
    line = np.zeros(n)
    direction = np.empty(n, dtype=object)
    flip = np.zeros(n, dtype=bool)

    upper = upper_band.to_numpy()
    lower = lower_band.to_numpy()
    closes = close.to_numpy()

    for i in range(n):
        if i == 0:
            line[i] = lower[i]
            direction[i] = "bull"
            continue
        prev_line = line[i - 1]
        prev_dir = direction[i - 1]
        if prev_dir == "bull":
            line[i] = max(lower[i], prev_line)
            if closes[i] < line[i]:
                direction[i] = "bear"
                line[i] = upper[i]
                flip[i] = True
            else:
                direction[i] = "bull"
        else:
            line[i] = min(upper[i], prev_line)
            if closes[i] > line[i]:
                direction[i] = "bull"
                line[i] = lower[i]
                flip[i] = True
            else:
                direction[i] = "bear"

    return {
        "line": pd.Series(line, index=df.index),
        "direction": pd.Series(direction, index=df.index),
        "flip": pd.Series(flip, index=df.index),
    }


# --------------------------------------------------------------------- #
# Relative Volume (RVOL) — breakout legitimacy gate
# --------------------------------------------------------------------- #
def relative_volume(df: pd.DataFrame, length: int = 20) -> float:
    """Most recent (closed-bar-preferred) volume / SMA(length) of volume.

    We use ``iloc[-2]`` (last closed bar) when available because the live
    bar fetched via REST is usually still forming.
    """
    if len(df) < length + 2:
        return 1.0
    vol = df["volume"]
    avg = float(vol.iloc[-(length + 1) : -1].mean()) or 1e-9
    last = float(vol.iloc[-2]) if len(vol) >= 2 else float(vol.iloc[-1])
    return last / avg


# --------------------------------------------------------------------- #
# Money Flow Index (volume-weighted RSI)
# --------------------------------------------------------------------- #
def mfi(df: pd.DataFrame, length: int = 14) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    flow = tp * df["volume"]
    delta = tp.diff()
    pos = flow.where(delta > 0, 0.0)
    neg = flow.where(delta < 0, 0.0)
    pos_sum = pos.rolling(length, min_periods=length).sum()
    neg_sum = neg.rolling(length, min_periods=length).sum().replace(0, np.nan)
    ratio = pos_sum / neg_sum
    out = 100.0 - (100.0 / (1.0 + ratio))
    return out.fillna(50.0)


def detect_mfi_divergence(close: pd.Series, mfi_series: pd.Series, lookback: int = 50) -> Optional[str]:
    """Same swing-extrema logic as :func:`detect_rsi_divergence` but on MFI."""
    if len(close) < lookback:
        return None
    c = close.tail(lookback).to_numpy()
    m = mfi_series.tail(lookback).to_numpy()
    swing_lows: List[int] = []
    swing_highs: List[int] = []
    for i in range(2, len(c) - 2):
        if c[i] < c[i - 1] and c[i] < c[i - 2] and c[i] < c[i + 1] and c[i] < c[i + 2]:
            swing_lows.append(i)
        if c[i] > c[i - 1] and c[i] > c[i - 2] and c[i] > c[i + 1] and c[i] > c[i + 2]:
            swing_highs.append(i)
    if len(swing_lows) >= 2:
        i1, i2 = swing_lows[-2], swing_lows[-1]
        if c[i2] < c[i1] and m[i2] > m[i1]:
            return "bullish"
    if len(swing_highs) >= 2:
        i1, i2 = swing_highs[-2], swing_highs[-1]
        if c[i2] > c[i1] and m[i2] < m[i1]:
            return "bearish"
    return None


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
    # --- Apex futures additions ---
    avwap_levels: Dict[str, float] = field(default_factory=dict)
    vwap_upper1: float = 0.0
    vwap_upper2: float = 0.0
    vwap_lower1: float = 0.0
    vwap_lower2: float = 0.0
    vwap_band_position: str = ""
    squeeze_on: bool = False
    squeeze_released: Optional[str] = None  # 'bull' | 'bear' | None
    squeeze_momentum: float = 0.0
    supertrend: float = 0.0
    supertrend_direction: str = ""
    supertrend_flip: bool = False
    rvol: float = 1.0
    mfi: float = 50.0
    mfi_divergence: Optional[str] = None  # 'bullish' | 'bearish' | None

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
            "avwap_levels": {k: round(v, 8) for k, v in self.avwap_levels.items()},
            "vwap_upper1": self.vwap_upper1,
            "vwap_upper2": self.vwap_upper2,
            "vwap_lower1": self.vwap_lower1,
            "vwap_lower2": self.vwap_lower2,
            "vwap_band_position": self.vwap_band_position,
            "squeeze_on": self.squeeze_on,
            "squeeze_released": self.squeeze_released,
            "squeeze_momentum": round(self.squeeze_momentum, 6),
            "supertrend": self.supertrend,
            "supertrend_direction": self.supertrend_direction,
            "supertrend_flip": self.supertrend_flip,
            "rvol": round(self.rvol, 3),
            "mfi": round(self.mfi, 2),
            "mfi_divergence": self.mfi_divergence,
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

    avwap_levels = compute_avwap_levels(df, lookback=min(len(df), 250))

    bands = vwap_with_bands(df)
    band_latest = {
        "vwap": float(bands["vwap"].iloc[-1]),
        "upper1": float(bands["upper1"].iloc[-1]),
        "upper2": float(bands["upper2"].iloc[-1]),
        "lower1": float(bands["lower1"].iloc[-1]),
        "lower2": float(bands["lower2"].iloc[-1]),
    }
    band_pos = vwap_band_position(last_close, band_latest)

    sq = detect_squeeze(df)
    st = supertrend(df, period=10, multiplier=3.0)
    st_dir = str(st["direction"].iloc[-1]) if len(st["direction"]) else ""
    st_line = float(st["line"].iloc[-1]) if len(st["line"]) else 0.0
    st_flip = bool(st["flip"].iloc[-1]) if len(st["flip"]) else False

    rvol_val = relative_volume(df, length=20)
    mfi_series = mfi(df, length=14)
    mfi_val = float(mfi_series.iloc[-1])
    mfi_div = detect_mfi_divergence(close, mfi_series)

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
        avwap_levels=avwap_levels,
        vwap_upper1=band_latest["upper1"],
        vwap_upper2=band_latest["upper2"],
        vwap_lower1=band_latest["lower1"],
        vwap_lower2=band_latest["lower2"],
        vwap_band_position=band_pos,
        squeeze_on=bool(sq["on"]),
        squeeze_released=sq["released"],
        squeeze_momentum=float(sq["momentum"]),
        supertrend=st_line,
        supertrend_direction=st_dir,
        supertrend_flip=st_flip,
        rvol=rvol_val,
        mfi=mfi_val,
        mfi_divergence=mfi_div,
    )
