"""
Multi-timeframe orchestrator.

Pulls OHLCV across the configured ladder (e.g. 5m, 15m, 1h, 4h, 1d), runs the
indicator + SMC + pattern engines on each, and produces a structured snapshot
the signal engine and AI analyst consume.

Higher timeframes carry more weight in determining the directional bias —
that bias acts as a *filter* for entries on lower timeframes (no longs into
a higher-timeframe downtrend, etc).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Dict, List, Optional

import pandas as pd

from ..data.exchange import market_data
from ..utils.logger import get_logger
from .divergence import DivergenceSnapshot, detect_divergences
from .false_breakout import FalseBreakoutResult, detect_false_breakout
from .indicators import IndicatorSnapshot, compute_indicators
from .liquidity import LiquiditySnapshot, detect_liquidity
from .market_phase import DeliveryPhase, TrendMaturity, detect_delivery_phase, detect_trend_maturity
from .order_flow import OrderFlowSnapshot, detect_order_flow
from .patterns import PatternHit, detect_patterns, pattern_bias
from .pd_zones import PDZones, detect_pd
from .regime import RegimeSnapshot, detect_regime
from .smc import SMCSnapshot, compute_smc
from .volume_profile_advanced import AdvancedVolumeProfile, compute_advanced_volume_profile

log = get_logger("apex.multi_tf")


# Higher weight = more authority over directional bias
TF_WEIGHTS: Dict[str, float] = {
    "1m": 0.4,
    "3m": 0.5,
    "5m": 0.6,
    "15m": 0.8,
    "30m": 0.9,
    "1h": 1.0,
    "2h": 1.1,
    "4h": 1.3,
    "6h": 1.4,
    "12h": 1.5,
    "1d": 1.6,
    "1w": 1.7,
}


@dataclass
class TFAnalysis:
    timeframe: str
    df: pd.DataFrame
    indicators: IndicatorSnapshot
    smc: SMCSnapshot
    patterns: List[PatternHit]
    regime: RegimeSnapshot
    liquidity: LiquiditySnapshot
    pd_zones: Optional[PDZones]
    order_flow: OrderFlowSnapshot
    divergences: DivergenceSnapshot
    fake_breakout: FalseBreakoutResult
    vp_advanced: AdvancedVolumeProfile
    delivery_phase: DeliveryPhase
    trend_maturity: TrendMaturity

    def directional_score(self) -> float:
        """
        Composite directional score in [-1, 1] for this single timeframe.
        Positive = bullish, negative = bearish.
        """
        score = 0.0

        # SMC structure
        if self.smc.trend == "bullish":
            score += 0.30
        elif self.smc.trend == "bearish":
            score -= 0.30

        if self.smc.last_structure is not None:
            if self.smc.last_structure.direction == "bull":
                score += 0.20 if self.smc.last_structure.kind == "BOS" else 0.25
            else:
                score -= 0.20 if self.smc.last_structure.kind == "BOS" else 0.25

        # Liquidity sweep contra moves
        if self.smc.liquidity_sweep == "bull":
            score += 0.10
        elif self.smc.liquidity_sweep == "bear":
            score -= 0.10

        # EMA trend
        if self.indicators.ema_trend == "up":
            score += 0.10
        elif self.indicators.ema_trend == "down":
            score -= 0.10

        if self.indicators.ema_cross == "bull":
            score += 0.08
        elif self.indicators.ema_cross == "bear":
            score -= 0.08

        # MACD
        if self.indicators.macd_cross == "bull":
            score += 0.07
        elif self.indicators.macd_cross == "bear":
            score -= 0.07

        # RSI extremes / divergence
        if self.indicators.rsi_div == "bullish":
            score += 0.08
        elif self.indicators.rsi_div == "bearish":
            score -= 0.08
        if self.indicators.rsi < 30:
            score += 0.05
        elif self.indicators.rsi > 70:
            score -= 0.05

        # VWAP location
        if self.indicators.vwap_side == "above":
            score += 0.05
        else:
            score -= 0.05

        # Patterns
        score += 0.25 * pattern_bias(self.patterns)

        return max(-1.0, min(1.0, score))

    def as_dict(self) -> dict:
        return {
            "timeframe": self.timeframe,
            "directional_score": round(self.directional_score(), 3),
            "indicators": self.indicators.as_dict(),
            "smc": self.smc.as_dict(),
            "patterns": [p.as_dict() for p in self.patterns],
            "regime": self.regime.as_dict(),
            "liquidity": self.liquidity.as_dict(),
            "pd_zones": self.pd_zones.as_dict() if self.pd_zones else None,
            "order_flow": self.order_flow.as_dict(),
            "divergences": self.divergences.as_dict(),
            "fake_breakout": self.fake_breakout.as_dict(),
            "vp_advanced": self.vp_advanced.as_dict(),
            "delivery_phase": self.delivery_phase.as_dict(),
            "trend_maturity": self.trend_maturity.as_dict(),
        }


@dataclass
class SymbolAnalysis:
    symbol: str
    timeframes: Dict[str, TFAnalysis]
    htf_bias: str  # 'bullish' | 'bearish' | 'neutral'
    htf_score: float
    weighted_score: float  # full ladder
    last_price: float
    atr_pct: float

    def primary_tf(self) -> Optional[TFAnalysis]:
        # Lowest TF analysed is the "entry" TF
        order = sorted(self.timeframes.keys(), key=lambda tf: TF_WEIGHTS.get(tf, 1.0))
        return self.timeframes[order[0]] if order else None

    def htf(self) -> Optional[TFAnalysis]:
        order = sorted(self.timeframes.keys(), key=lambda tf: TF_WEIGHTS.get(tf, 1.0))
        return self.timeframes[order[-1]] if order else None

    def regime_gate_tf(self) -> Optional[TFAnalysis]:
        """
        Timeframe for regime / liquidity hard-gate.

        Prefers **higher** TFs (4h → 1h → …) so volume-based ``low_liquidity`` and
        regime labels reflect broader participation, not only the entry chart.
        Falls back to :meth:`primary_tf` if the ladder is short (e.g. 5m+15m only).
        """
        pref = ("4h", "1h", "2h", "6h", "12h", "1d", "1w", "30m", "15m", "5m", "3m", "1m")
        for tf in pref:
            if tf in self.timeframes:
                return self.timeframes[tf]
        return self.primary_tf()

    def as_dict(self) -> dict:
        gate_tf = self.regime_gate_tf()
        return {
            "symbol": self.symbol,
            "htf_bias": self.htf_bias,
            "htf_score": round(self.htf_score, 3),
            "weighted_score": round(self.weighted_score, 3),
            "last_price": self.last_price,
            "atr_pct": round(self.atr_pct, 3),
            "regime_gate_timeframe": gate_tf.timeframe if gate_tf else None,
            "timeframes": {tf: ta.as_dict() for tf, ta in self.timeframes.items()},
        }


async def analyze_timeframe(symbol: str, timeframe: str, limit: int = 300) -> Optional[TFAnalysis]:
    df = await market_data.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
    if df is None or len(df) < 50:
        return None
    inds = compute_indicators(df, timeframe)
    smc = compute_smc(df)
    pats = detect_patterns(df)
    regime = detect_regime(df)
    liquidity = detect_liquidity(df)
    pd_zones = detect_pd(df)
    order_flow = detect_order_flow(df)
    divergences = detect_divergences(df)
    fake_breakout = detect_false_breakout(df)
    vp_advanced = compute_advanced_volume_profile(df)
    delivery_phase = detect_delivery_phase(df, regime, smc, liquidity)
    trend_maturity = detect_trend_maturity(df, smc)
    return TFAnalysis(
        timeframe=timeframe,
        df=df,
        indicators=inds,
        smc=smc,
        patterns=pats,
        regime=regime,
        liquidity=liquidity,
        pd_zones=pd_zones,
        order_flow=order_flow,
        divergences=divergences,
        fake_breakout=fake_breakout,
        vp_advanced=vp_advanced,
        delivery_phase=delivery_phase,
        trend_maturity=trend_maturity,
    )


async def analyze_symbol(symbol: str, timeframes: List[str]) -> Optional[SymbolAnalysis]:
    tasks = [analyze_timeframe(symbol, tf) for tf in timeframes]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    tf_map: Dict[str, TFAnalysis] = {}
    for tf, res in zip(timeframes, results):
        if isinstance(res, TFAnalysis):
            tf_map[tf] = res
    if not tf_map:
        return None

    # Higher-TF bias from the top half of the configured ladder
    order = sorted(tf_map.keys(), key=lambda tf: TF_WEIGHTS.get(tf, 1.0))
    htf_keys = order[len(order) // 2:] if len(order) > 1 else order
    htf_scores = []
    htf_weights = []
    for tf in htf_keys:
        w = TF_WEIGHTS.get(tf, 1.0)
        htf_scores.append(tf_map[tf].directional_score() * w)
        htf_weights.append(w)
    htf_score = sum(htf_scores) / max(1e-9, sum(htf_weights))

    if htf_score > 0.15:
        htf_bias = "bullish"
    elif htf_score < -0.15:
        htf_bias = "bearish"
    else:
        htf_bias = "neutral"

    # Full ladder weighted score (drives final confidence)
    weighted = 0.0
    total_w = 0.0
    for tf, ta in tf_map.items():
        w = TF_WEIGHTS.get(tf, 1.0)
        weighted += ta.directional_score() * w
        total_w += w
    weighted_score = weighted / max(1e-9, total_w)

    primary = tf_map[order[0]]
    return SymbolAnalysis(
        symbol=symbol,
        timeframes=tf_map,
        htf_bias=htf_bias,
        htf_score=htf_score,
        weighted_score=weighted_score,
        last_price=primary.indicators.last_close,
        atr_pct=primary.indicators.atr_pct,
    )
