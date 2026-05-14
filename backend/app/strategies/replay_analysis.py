"""
Walk-forward replay helpers — build ``SymbolAnalysis`` from sliced OHLCV ladders.

Used by ``backtest.py`` and ``portfolio_scanner_backtest.py`` so bar-replay logic
stays identical to the scanner’s multi-TF ladder without hitting live ``analyze_symbol``.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import pandas as pd

from ..analysis.divergence import detect_divergences
from ..analysis.false_breakout import detect_false_breakout
from ..analysis.indicators import compute_indicators
from ..analysis.liquidity import detect_liquidity
from ..analysis.market_phase import detect_delivery_phase, detect_trend_maturity
from ..analysis.multi_tf import SymbolAnalysis, TFAnalysis, TF_WEIGHTS
from ..analysis.order_flow import detect_order_flow
from ..analysis.patterns import detect_patterns
from ..analysis.pd_zones import detect_pd
from ..analysis.regime import detect_regime
from ..analysis.smc import compute_smc
from ..analysis.volume_profile_advanced import compute_advanced_volume_profile
from ..data.exchange import market_data


def slice_to(df: pd.DataFrame, ts) -> pd.DataFrame:
    return df.loc[df.index <= ts]


async def fetch_ohlcv_ladder(
    symbol: str,
    timeframes: List[str],
    limit: int,
    min_bars: int = 50,
) -> Tuple[Dict[str, pd.DataFrame], Optional[str]]:
    """
    Load all ``timeframes`` for ``symbol``. Returns ``({}, failed_tf)`` on first
    series shorter than ``min_bars``.
    """
    sym = market_data._format_symbol(symbol)
    out: Dict[str, pd.DataFrame] = {}
    for tf in timeframes:
        df = await market_data.fetch_ohlcv(sym, timeframe=tf, limit=limit)
        if df is None or len(df) < min_bars:
            return {}, tf
        out[tf] = df
    return out, None


def build_tf_map_at_cutoff(
    dataframes: Dict[str, pd.DataFrame],
    timeframes: List[str],
    cutoff,
) -> Dict[str, TFAnalysis]:
    tf_map: Dict[str, TFAnalysis] = {}
    for tf in timeframes:
        if tf not in dataframes:
            continue
        sliced = slice_to(dataframes[tf], cutoff)
        if len(sliced) < 50:
            continue
        inds = compute_indicators(sliced, tf)
        smc = compute_smc(sliced)
        regime = detect_regime(sliced)
        liquidity = detect_liquidity(sliced)
        tf_map[tf] = TFAnalysis(
            timeframe=tf,
            df=sliced,
            indicators=inds,
            smc=smc,
            patterns=detect_patterns(sliced),
            regime=regime,
            liquidity=liquidity,
            pd_zones=detect_pd(sliced),
            order_flow=detect_order_flow(sliced),
            divergences=detect_divergences(sliced),
            fake_breakout=detect_false_breakout(sliced),
            vp_advanced=compute_advanced_volume_profile(sliced),
            delivery_phase=detect_delivery_phase(sliced, regime, smc, liquidity),
            trend_maturity=detect_trend_maturity(sliced, smc),
        )
    return tf_map


def symbol_analysis_from_tf_map(symbol: str, tf_map: Dict[str, TFAnalysis]) -> Optional[SymbolAnalysis]:
    if not tf_map:
        return None
    order = sorted(tf_map.keys(), key=lambda tf: TF_WEIGHTS.get(tf, 1.0))
    htf_keys = order[len(order) // 2 :] if len(order) > 1 else order
    ws, tw = 0.0, 0.0
    hs, hw = 0.0, 0.0
    for tf, ta in tf_map.items():
        w = TF_WEIGHTS.get(tf, 1.0)
        ws += ta.directional_score() * w
        tw += w
        if tf in htf_keys:
            hs += ta.directional_score() * w
            hw += w
    weighted = ws / max(tw, 1e-9)
    htf_score = hs / max(hw, 1e-9)
    htf_bias = "bullish" if htf_score > 0.15 else "bearish" if htf_score < -0.15 else "neutral"
    primary = tf_map[order[0]]
    return SymbolAnalysis(
        symbol=symbol,
        timeframes=tf_map,
        htf_bias=htf_bias,
        htf_score=htf_score,
        weighted_score=weighted,
        last_price=primary.indicators.last_close,
        atr_pct=primary.indicators.atr_pct,
    )


def primary_timeframe(timeframes: List[str]) -> str:
    return min(timeframes, key=lambda tf: TF_WEIGHTS.get(tf, 1.0))
