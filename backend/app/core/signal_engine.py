"""
Signal generation engine.

Pipeline for one symbol:
  1. Multi-timeframe analysis (`SymbolAnalysis`).
  2. Hard gates — market regime, premium/discount, false-breakout, BTC
     correlation, news/volatility filter.
  3. Direction proposal (LONG / SHORT / NO_TRADE) — must respect HTF bias.
  4. Confluence checklist + count.
  5. Trade plan construction (entry / SL / TP1 / TP2) with min RR enforced.
  6. AI analyst grade + sanity check + confidence nudge.
  7. Final confidence calculation + setup-grade gating.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..ai.ai_analyst import AIResult, ai_analyst, grade_rank
from ..analysis.behavior import evaluate_retail_trap, evaluate_time_behavior
from ..analysis.correlation import correlation
from ..analysis.derivatives import interpret_derivatives
from ..analysis.entry_refinement import evaluate_entry_refinement
from ..analysis.liquidation_map import build_liquidation_map
from ..analysis.multi_tf import SymbolAnalysis
from ..analysis.news_filter import evaluate as evaluate_news_filter
from ..analysis.session import session_for
from ..analysis.trade_location import evaluate_asymmetry, evaluate_trade_location
from ..config import settings
from ..models.signal import SignalDirection
from ..utils.logger import get_logger
from .execution_quality import compute_execution_quality, smart_skip_check
from .guards import news_window_guard, session_open_guard
from .risk_manager import TradePlan, build_trade_plan

log = get_logger("apex.signal")


@dataclass
class GeneratedSignal:
    symbol: str
    timeframe: str
    direction: SignalDirection
    plan: TradePlan
    confidence: float
    setup_reason: str
    confluences: List[str]
    ai: Optional[AIResult]
    indicators: Dict[str, Any]
    timeframes: Dict[str, Any]
    extras: Dict[str, Any]
    setup_grade: str
    market_regime: str
    session: str
    pd_location: str
    btc_alignment: str
    fakeout_risk: str
    execution_quality: float = 0.0
    location_score: float = 0.0
    asymmetry_ratio: float = 0.0
    delivery_phase: str = ""
    trend_stage: str = ""
    # Apex Section 5 — new fields surfaced on every published signal
    rvol: float = 1.0
    mfi: float = 50.0
    mfi_divergence: Optional[str] = None
    squeeze_state: Dict[str, str] = field(default_factory=dict)
    avwap_levels: Dict[str, float] = field(default_factory=dict)
    vwap_band_position: str = ""
    oi_roc_fast: Optional[float] = None
    oi_roc_slow: Optional[float] = None
    btc_correlation_24h: Optional[float] = None
    regime_vote_score: float = 0.0
    confluence_breakdown: Dict[str, int] = field(default_factory=dict)
    rr_at_tp1: float = 0.0
    rr_at_tp2: float = 0.0
    rr_at_tp3: Optional[float] = None
    session_pnl_guard: float = 0.0
    flags: List[str] = field(default_factory=list)


# --------------------------------------------------------------------- #
# Hard gates (return reason string when veto, else None)
# --------------------------------------------------------------------- #
_REGIME_LABEL_SCORE = {
    "trending": 2,
    "expansion": 3,
    "range_bound": 0,
    "choppy": -1,
    "compression": 1,
    "low_liquidity": -3,
    "high_volatility": -1,
    "unknown": 0,
}


def _tf_regime_weight(tf: str) -> int:
    """Three buckets so the vote is robust across ladder sizes."""
    tf = tf.lower()
    if tf in {"1m", "3m", "5m", "15m"}:
        return 1
    if tf in {"30m", "1h", "2h"}:
        return 2
    return 3


def _regime_vote_breakdown(analysis: SymbolAnalysis) -> Dict[str, Any]:
    """Weighted regime vote across all loaded TFs (Fix B in master prompt)."""
    per_tf: List[Dict[str, Any]] = []
    total = 0.0
    for tf, ta in analysis.timeframes.items():
        weight = _tf_regime_weight(tf)
        label_score = max(
            (_REGIME_LABEL_SCORE.get(lb, 0) for lb in ta.regime.labels),
            default=0,
        )
        # If labels include low_liquidity it dominates the bucket.
        if "low_liquidity" in ta.regime.labels:
            label_score = _REGIME_LABEL_SCORE["low_liquidity"]
        contribution = label_score * weight
        total += contribution
        per_tf.append(
            {
                "timeframe": tf,
                "labels": list(ta.regime.labels),
                "score": label_score,
                "weight": weight,
                "contribution": contribution,
            }
        )
    return {"total": round(total, 2), "breakdown": per_tf}


def _regime_gate(analysis: SymbolAnalysis, direction: str) -> Tuple[Optional[str], Dict[str, Any]]:
    """
    Weighted multi-TF regime vote. Returns ``(veto_or_None, vote_payload)``.

    Veto only when the *weighted sum* across the whole ladder falls below
    ``settings.min_regime_vote`` (default −2). This lets HTF chop coexist
    with a clean LTF setup (and vice-versa).
    """
    if not analysis.timeframes:
        return "no timeframes loaded", {"total": 0.0, "breakdown": []}
    vote = _regime_vote_breakdown(analysis)
    if vote["total"] < settings.min_regime_vote:
        return (
            f"weighted regime vote {vote['total']:+.1f} < MIN_REGIME_VOTE {settings.min_regime_vote:+.1f}",
            vote,
        )
    return None, vote


def _pd_gate(analysis: SymbolAnalysis, direction: str) -> Optional[str]:
    """
    Premium/discount + VWAP σ-band combined gate.

    Hard block when:
      * Existing PD zone says "no longs in premium" / "no shorts in discount".
      * Price is **above +2σ** (extreme premium) and we're proposing LONG.
      * Price is **below −2σ** (extreme discount) and we're proposing SHORT.
    """
    primary = analysis.primary_tf()
    if primary is None:
        return None
    pd_ = primary.pd_zones
    if pd_ is not None:
        if direction == "LONG" and not pd_.long_allowed:
            return f"LONG rejected — price in {pd_.location}"
        if direction == "SHORT" and not pd_.short_allowed:
            return f"SHORT rejected — price in {pd_.location}"

    inds = primary.indicators
    price = inds.last_close
    upper2 = inds.vwap_upper2
    lower2 = inds.vwap_lower2
    if direction == "LONG" and upper2 and price >= upper2:
        return f"LONG rejected — price ≥ +2σ VWAP band ({inds.vwap_band_position})"
    if direction == "SHORT" and lower2 and price <= lower2:
        return f"SHORT rejected — price ≤ −2σ VWAP band ({inds.vwap_band_position})"
    return None


def _false_breakout_gate(analysis: SymbolAnalysis, direction: str) -> Optional[str]:
    """
    Veto direct fade-into-failed-breakout, **and** classic breakout/expansion
    moves running on thin volume (RVOL < BREAKOUT_MIN_RVOL).
    """
    primary = analysis.primary_tf()
    if primary is None:
        return None
    fb = primary.fake_breakout
    if fb.is_fake and fb.direction is not None:
        if fb.direction == "up" and direction == "LONG":
            return f"likely fake breakout up (risk {fb.risk_score:.2f}): {', '.join(fb.reasons[:2])}"
        if fb.direction == "down" and direction == "SHORT":
            return f"likely fake breakdown (risk {fb.risk_score:.2f}): {', '.join(fb.reasons[:2])}"
    # Low-volume breakout filter (Section 1 #5).
    inds = primary.indicators
    regime_labels = set(primary.regime.labels)
    breakout_like = bool(regime_labels & {"expansion", "trending"})
    if breakout_like and inds.rvol and inds.rvol < settings.breakout_min_rvol:
        return (
            f"breakout/expansion on thin volume — RVOL {inds.rvol:.2f} "
            f"< BREAKOUT_MIN_RVOL {settings.breakout_min_rvol:.2f}"
        )
    return None


def _mfi_extreme_gate(analysis: SymbolAnalysis, direction: str) -> Optional[str]:
    """Block fresh longs at MFI > OB / shorts at MFI < OS unless we're in
    expansion regime (volatility breakouts can ride extremes legitimately)."""
    primary = analysis.primary_tf()
    if primary is None:
        return None
    mfi_val = primary.indicators.mfi
    if "expansion" in set(primary.regime.labels):
        return None
    if direction == "LONG" and mfi_val >= settings.mfi_overbought:
        return f"MFI {mfi_val:.1f} ≥ overbought {settings.mfi_overbought:.0f} — no fresh long"
    if direction == "SHORT" and mfi_val <= settings.mfi_oversold:
        return f"MFI {mfi_val:.1f} ≤ oversold {settings.mfi_oversold:.0f} — no fresh short"
    return None


def _entry_tf_squeeze_gate(analysis: SymbolAnalysis, direction: str) -> Optional[str]:
    """Suppress new signals while the entry TF is *inside* a BB-in-KC squeeze."""
    if not settings.block_on_entry_tf_squeeze:
        return None
    primary = analysis.primary_tf()
    if primary is None:
        return None
    if primary.indicators.squeeze_on and primary.indicators.squeeze_released is None:
        return f"{primary.timeframe} inside BB-in-KC squeeze — wait for release"
    return None


def _order_flow_modifier(analysis: SymbolAnalysis, direction: str) -> Tuple[int, Optional[str]]:
    """Synthetic CVD/aggression demoted to ±5 confidence (Fix D)."""
    primary = analysis.primary_tf()
    if primary is None:
        return 0, None
    of = primary.order_flow
    if direction == "LONG":
        if of.cvd_divergence == "bearish" or of.aggression == "sellers":
            return -5, f"synthetic flow opposes LONG (cvd={of.cvd_divergence}, agg={of.aggression})"
        if of.cvd_divergence == "bullish" or of.aggression == "buyers":
            return +5, "synthetic flow agrees with LONG"
    else:
        if of.cvd_divergence == "bullish" or of.aggression == "buyers":
            return -5, f"synthetic flow opposes SHORT (cvd={of.cvd_divergence}, agg={of.aggression})"
        if of.cvd_divergence == "bearish" or of.aggression == "sellers":
            return +5, "synthetic flow agrees with SHORT"
    return 0, None


# --------------------------------------------------------------------- #
# Confluence tier classification (Fix A in master prompt)
# --------------------------------------------------------------------- #
TIER1_TOKENS = (
    "AVWAP reclaim",
    "AVWAP rejection",
    "MFI divergence",
    "MFI+RSI divergence",
    "Squeeze release",
    "Sweep + reclaim",
    "Volume-confirmed sweep",
    "Failed-move reclaim",
    "Displacement candle",
    "Order block reclaim",
    "FVG return",
)
TIER2_TOKENS = (
    "Supertrend agreement",
    "OI expansion",
    "MACD bullish cross",
    "MACD bearish cross",
    "EMA 21/55",
    "Structure: BOS",
    "Structure: CHOCH",
    "Asymmetric runway",
    "Clean liquidity void",
    "Trade location:",
    "Trend stage:",
    "Time behaviour:",
    "Delivery phase:",
    "Liquidation cluster",
)
TIER3_TOKENS = (
    "Session:",
    "Funding:",
    "VWAP band: discount",
    "VWAP band: premium",
    "BTC alignment",
    "RSI non-extreme",
    "Volume divergence",
    "Momentum",
)


def _tier_for(line: str) -> int:
    for tok in TIER1_TOKENS:
        if tok in line:
            return 1
    for tok in TIER2_TOKENS:
        if tok in line:
            return 2
    for tok in TIER3_TOKENS:
        if tok in line:
            return 3
    return 3


def _confluence_breakdown(lines: List[str]) -> Dict[str, int]:
    pts = {1: 0, 2: 0, 3: 0}
    for ln in lines:
        pts[_tier_for(ln)] += 1
    return {
        "tier1_count": pts[1],
        "tier2_count": pts[2],
        "tier3_count": pts[3],
        "tier1_pts": pts[1] * settings.confluence_tier1_pts,
        "tier2_pts": pts[2] * settings.confluence_tier2_pts,
        "tier3_pts": pts[3] * settings.confluence_tier3_pts,
        "total_pts": (
            pts[1] * settings.confluence_tier1_pts
            + pts[2] * settings.confluence_tier2_pts
            + pts[3] * settings.confluence_tier3_pts
        ),
    }


# --------------------------------------------------------------------- #
# Confluence checklist
# --------------------------------------------------------------------- #
def _confluences(analysis: SymbolAnalysis, direction: str) -> List[str]:
    primary = analysis.primary_tf()
    htf = analysis.htf()
    out: List[str] = []
    if primary is None or htf is None:
        return out

    price = float(primary.indicators.last_close)
    atr = float(primary.indicators.atr) or max(price * 0.0008, 1e-9)

    # ------- HTF / structure / SMC ------- #
    if direction == "LONG":
        if analysis.htf_bias == "bullish":
            out.append(f"{htf.timeframe} HTF bias is bullish")
        if primary.smc.last_structure and primary.smc.last_structure.direction == "bull":
            out.append(f"{primary.timeframe} {primary.smc.last_structure.kind} (bullish)")
        if primary.smc.liquidity_sweep == "bull":
            out.append(f"{primary.timeframe} bullish liquidity sweep")
        if primary.indicators.ema_trend == "up":
            out.append("EMA 21/55 trend is up")
        if primary.indicators.ema_cross == "bull":
            out.append("EMA bullish cross")
        if primary.indicators.macd_cross == "bull":
            out.append("MACD bullish cross")
        if primary.indicators.rsi_div == "bullish":
            out.append("RSI bullish divergence")
        if primary.divergences.macd == "bullish":
            out.append("MACD bullish divergence")
        if primary.divergences.volume == "bullish":
            out.append("Volume divergence (bull)")
        if primary.divergences.momentum == "bullish":
            out.append("Momentum bullish divergence")
        if primary.order_flow.cvd_divergence == "bullish":
            out.append("Synthetic CVD bullish divergence")
        if primary.order_flow.absorption == "bull":
            out.append("Seller absorption (bullish reversal)")
        if primary.order_flow.exhaustion == "bull":
            out.append("Bearish exhaustion bar")
        if primary.indicators.rsi < 35:
            out.append(f"RSI oversold at {primary.indicators.rsi:.1f}")
        if primary.indicators.vwap_side == "above":
            out.append("Price reclaimed VWAP")
        if primary.smc.demand_zones:
            zone = primary.smc.demand_zones[-1]
            if zone.bottom - atr * 0.5 <= price <= zone.top + atr * 0.5:
                out.append(f"Retest of demand zone {zone.bottom:.4f}-{zone.top:.4f}")
        if any(o.direction == "bull" for o in primary.smc.order_blocks[-3:]):
            out.append("Recent bullish order block in play")
        bull_fvgs = [f for f in primary.smc.fvgs if f.direction == "bull"]
        if bull_fvgs:
            out.append("Bullish fair value gap unfilled")
        if primary.indicators.bb_squeeze:
            out.append("Bollinger squeeze — volatility expansion likely")
        for p in primary.patterns:
            if p.direction == "bull" and p.strength >= 0.55:
                out.append(f"Pattern: {p.name}")
        if primary.indicators.volume_zscore > 1.5:
            out.append(f"Volume spike (z={primary.indicators.volume_zscore:+.1f})")
        if primary.liquidity.engineered_sweep == "bull":
            out.append("Engineered sweep — equal lows taken & reclaimed")
        elif primary.liquidity.inducement == "bull":
            out.append("Inducement run below liquidity reclaimed")
        if primary.pd_zones and primary.pd_zones.location in {"deep_discount", "discount"}:
            out.append(f"Price in {primary.pd_zones.location} zone")
    elif direction == "SHORT":
        if analysis.htf_bias == "bearish":
            out.append(f"{htf.timeframe} HTF bias is bearish")
        if primary.smc.last_structure and primary.smc.last_structure.direction == "bear":
            out.append(f"{primary.timeframe} {primary.smc.last_structure.kind} (bearish)")
        if primary.smc.liquidity_sweep == "bear":
            out.append(f"{primary.timeframe} bearish liquidity sweep")
        if primary.indicators.ema_trend == "down":
            out.append("EMA 21/55 trend is down")
        if primary.indicators.ema_cross == "bear":
            out.append("EMA bearish cross")
        if primary.indicators.macd_cross == "bear":
            out.append("MACD bearish cross")
        if primary.indicators.rsi_div == "bearish":
            out.append("RSI bearish divergence")
        if primary.divergences.macd == "bearish":
            out.append("MACD bearish divergence")
        if primary.divergences.volume == "bearish":
            out.append("Volume divergence (bear)")
        if primary.divergences.momentum == "bearish":
            out.append("Momentum bearish divergence")
        if primary.order_flow.cvd_divergence == "bearish":
            out.append("Synthetic CVD bearish divergence")
        if primary.order_flow.absorption == "bear":
            out.append("Buyer absorption (bearish reversal)")
        if primary.order_flow.exhaustion == "bear":
            out.append("Bullish exhaustion bar")
        if primary.indicators.rsi > 65:
            out.append(f"RSI overbought at {primary.indicators.rsi:.1f}")
        if primary.indicators.vwap_side == "below":
            out.append("Price lost VWAP")
        if primary.smc.supply_zones:
            zone = primary.smc.supply_zones[-1]
            if zone.bottom - atr * 0.5 <= price <= zone.top + atr * 0.5:
                out.append(f"Retest of supply zone {zone.bottom:.4f}-{zone.top:.4f}")
        if any(o.direction == "bear" for o in primary.smc.order_blocks[-3:]):
            out.append("Recent bearish order block in play")
        bear_fvgs = [f for f in primary.smc.fvgs if f.direction == "bear"]
        if bear_fvgs:
            out.append("Bearish fair value gap unfilled")
        if primary.indicators.bb_squeeze:
            out.append("Bollinger squeeze — volatility expansion likely")
        for p in primary.patterns:
            if p.direction == "bear" and p.strength >= 0.55:
                out.append(f"Pattern: {p.name}")
        if primary.indicators.volume_zscore > 1.5:
            out.append(f"Volume spike (z={primary.indicators.volume_zscore:+.1f})")
        if primary.liquidity.engineered_sweep == "bear":
            out.append("Engineered sweep — equal highs taken & reclaimed")
        elif primary.liquidity.inducement == "bear":
            out.append("Inducement run above liquidity reclaimed")
        if primary.pd_zones and primary.pd_zones.location in {"deep_premium", "premium"}:
            out.append(f"Price in {primary.pd_zones.location} zone")

    # ------- Regime / session common confluences ------- #
    regime = primary.regime
    if "expansion" in regime.labels:
        out.append("Regime: volatility expansion")
    if "trending" in regime.labels:
        out.append("Regime: trending market")
    if "compression" in regime.labels and direction in {"LONG", "SHORT"}:
        out.append("Regime: compression (breakout buildup)")
    sess = session_for()
    if sess.session in {"london", "london_ny_overlap", "new_york"}:
        out.append(f"Session: {sess.session}")

    # ------- Apex futures additions (tier-aware) ------- #
    inds = primary.indicators

    # AVWAP reclaim / rejection (tier 1)
    for label, level in (inds.avwap_levels or {}).items():
        if level <= 0:
            continue
        dist_atr = abs(price - level) / atr
        if dist_atr > 0.8:
            continue
        if direction == "LONG" and price > level:
            out.append(f"AVWAP reclaim ({label}) at {level:.6f}")
        elif direction == "SHORT" and price < level:
            out.append(f"AVWAP rejection ({label}) at {level:.6f}")

    # VWAP σ-bands tier-3 confluence
    if direction == "LONG" and inds.vwap_lower1 and inds.vwap_lower2 and inds.vwap_lower2 <= price <= inds.vwap_lower1:
        out.append("VWAP band: discount (-1σ to -2σ)")
    if direction == "SHORT" and inds.vwap_upper1 and inds.vwap_upper2 and inds.vwap_upper1 <= price <= inds.vwap_upper2:
        out.append("VWAP band: premium (+1σ to +2σ)")

    # Squeeze release in signal direction (tier 1)
    if inds.squeeze_released == "bull" and direction == "LONG":
        out.append("Squeeze release (BB-in-KC) bullish")
    elif inds.squeeze_released == "bear" and direction == "SHORT":
        out.append("Squeeze release (BB-in-KC) bearish")

    # Supertrend agreement (tier 2)
    if inds.supertrend_direction == "bull" and direction == "LONG":
        out.append("Supertrend agreement (bull)")
    elif inds.supertrend_direction == "bear" and direction == "SHORT":
        out.append("Supertrend agreement (bear)")

    # Supertrend flip after sweep = elevated to tier 1 textually
    if inds.supertrend_flip and primary.smc.liquidity_sweep is not None:
        if (direction == "LONG" and primary.smc.liquidity_sweep == "bull") or (
            direction == "SHORT" and primary.smc.liquidity_sweep == "bear"
        ):
            out.append("Sweep + reclaim with Supertrend flip")

    # MFI divergence (tier 1) and MFI+RSI agreement bonus
    if inds.mfi_divergence == "bullish" and direction == "LONG":
        if inds.rsi_div == "bullish":
            out.append("MFI+RSI divergence (bull)")
        else:
            out.append("MFI divergence (bull)")
    if inds.mfi_divergence == "bearish" and direction == "SHORT":
        if inds.rsi_div == "bearish":
            out.append("MFI+RSI divergence (bear)")
        else:
            out.append("MFI divergence (bear)")

    # Volume-confirmed sweep (tier 1)
    if inds.rvol >= settings.sweep_rvol_confirm and primary.smc.liquidity_sweep is not None:
        if (direction == "LONG" and primary.smc.liquidity_sweep == "bull") or (
            direction == "SHORT" and primary.smc.liquidity_sweep == "bear"
        ):
            out.append(f"Volume-confirmed sweep (RVOL {inds.rvol:.2f})")
    return out


# --------------------------------------------------------------------- #
# Direction proposal
# --------------------------------------------------------------------- #
def _propose_direction_with_note(
    analysis: SymbolAnalysis, *, relax_htf: bool = False, relax_edge: bool = False
) -> tuple[Optional[str], str]:
    """Return (direction or None, human note — empty when direction is set)."""
    primary = analysis.primary_tf()
    if primary is None:
        return None, "No primary timeframe (check selected timeframes / data availability)."

    score = analysis.weighted_score
    htf_bias = analysis.htf_bias
    edge = 0.22 if relax_edge else 0.35

    if score >= edge:
        if settings.htf_trend_required and not relax_htf and htf_bias not in {"bullish", "neutral"}:
            return None, (
                f"Edge favors LONG (weighted score {score:+.3f}) but HTF bias is {htf_bias}; "
                "HTF_TREND_REQUIRED=true blocks counter-trend longs."
            )
        return "LONG", ""
    if score <= -edge:
        if settings.htf_trend_required and not relax_htf and htf_bias not in {"bearish", "neutral"}:
            return None, (
                f"Edge favors SHORT (weighted score {score:+.3f}) but HTF bias is {htf_bias}; "
                "HTF_TREND_REQUIRED=true blocks counter-trend shorts."
            )
        return "SHORT", ""
    return None, (
        f"Weighted score {score:+.3f} is inside the flat band "
        f"(need ≥ +{edge} for LONG or ≤ −{edge} for SHORT)."
    )


def _propose_direction(analysis: SymbolAnalysis) -> Optional[str]:
    d, _ = _propose_direction_with_note(analysis)
    return d


def _audit_append(
    audit: Optional[List[Dict[str, Any]]],
    *,
    stage: str,
    ok: bool,
    detail: str = "",
    **kwargs: Any,
) -> None:
    if audit is None:
        return
    row: Dict[str, Any] = {"stage": stage, "ok": ok, "detail": detail}
    for k, v in kwargs.items():
        if v is not None:
            row[k] = v
    audit.append(row)


def _trade_plan_failure_note(analysis: SymbolAnalysis, direction: str) -> str:
    """Best-effort reason when build_trade_plan returns None (no extra exchange calls)."""
    primary = analysis.primary_tf()
    if primary is None:
        return "No primary timeframe."
    p = primary.indicators
    if p.atr <= 0 or p.last_close <= 0:
        return "Invalid ATR or last close — cannot size risk."
    if p.atr_pct > settings.max_atr_pct:
        return (
            f"ATR% {p.atr_pct:.2f} exceeds MAX_ATR_PCT={settings.max_atr_pct} "
            "(volatility too high for sized stops)."
        )
    return (
        f"Could not place TP1 at ≥ {settings.min_rr:.2f}:1 vs structured stop "
        "(liquidity/SMC geometry or risk ≤ 0). Try a higher timeframe or looser MIN_RR."
    )


# --------------------------------------------------------------------- #
# Setup grading (deterministic fallback used when AI isn't strong)
# --------------------------------------------------------------------- #
def _deterministic_grade(confluences: List[str], confidence: float, plan: TradePlan) -> str:
    n = len(confluences)
    if confidence >= 90 and n >= 8 and plan.rr >= 5:
        return "S"
    if confidence >= 80 and n >= 6 and plan.rr >= 3:
        return "A+"
    if confidence >= 70 and n >= 5:
        return "A"
    if confidence >= 60:
        return "B"
    return "IGNORE"


# --------------------------------------------------------------------- #
# Confidence score
# --------------------------------------------------------------------- #
def _confidence_score(
    analysis: SymbolAnalysis,
    direction: str,
    plan: TradePlan,
    confluences: List[str],
    ai_result: Optional[AIResult],
    correlation_adjust: int,
    session_adjust: float,
    derivatives_adjust: int,
    news_adjust: int,
) -> float:
    primary = analysis.primary_tf()
    score = 0.0

    weighted = abs(analysis.weighted_score)
    score += min(30.0, weighted * 60.0)

    htf_match = (
        (direction == "LONG" and analysis.htf_bias == "bullish")
        or (direction == "SHORT" and analysis.htf_bias == "bearish")
    )
    if htf_match:
        score += 15.0
    elif analysis.htf_bias != "neutral":
        score -= 10.0

    score += min(25.0, len(confluences) * 2.5)

    upside = max(0.0, plan.rr - settings.min_rr)
    score += min(10.0, upside * 3.0)

    if primary and primary.indicators.atr_pct > settings.max_atr_pct * 0.75:
        score -= 8.0

    # Regime adjustments
    if primary:
        if "expansion" in primary.regime.labels:
            score += 4.0
        if "compression" in primary.regime.labels:
            score += 2.0
        if "high_volatility" in primary.regime.labels:
            score -= 5.0
        if "choppy" in primary.regime.labels:
            score -= 8.0

    score += session_adjust
    score += correlation_adjust
    score += derivatives_adjust
    score += news_adjust

    if ai_result is not None:
        if ai_result.verdict == "NO_TRADE":
            score -= 20.0
        elif ai_result.verdict != direction:
            score -= 15.0
        score += ai_result.confidence_adjust
        if ai_result.fakeout_risk == "high":
            score -= 10.0
        elif ai_result.fakeout_risk == "low":
            score += 5.0

    return max(0.0, min(100.0, score))


# --------------------------------------------------------------------- #
# Public entry
# --------------------------------------------------------------------- #
async def generate_signal(
    analysis: SymbolAnalysis,
    extras: Optional[Dict[str, Any]] = None,
    use_ai: bool = True,
    *,
    audit: Optional[List[Dict[str, Any]]] = None,
    as_of: Optional[datetime] = None,
) -> Optional[GeneratedSignal]:
    primary = analysis.primary_tf()
    x = extras or {}
    apex_bt = bool(x.get("apex_backtest"))
    if primary is None:
        _audit_append(
            audit,
            stage="primary_timeframe",
            ok=False,
            detail="No primary timeframe in the ladder (lowest TF missing or failed to load).",
        )
        return None
    _audit_append(
        audit,
        stage="primary_timeframe",
        ok=True,
        detail=f"Primary TF = {primary.timeframe}",
        timeframe=primary.timeframe,
    )

    direction, dir_note = _propose_direction_with_note(analysis, relax_htf=apex_bt, relax_edge=apex_bt)
    if direction is None:
        _audit_append(
            audit,
            stage="direction",
            ok=False,
            detail=dir_note,
            weighted_score=round(analysis.weighted_score, 4),
            htf_bias=analysis.htf_bias,
        )
        return None
    _audit_append(
        audit,
        stage="direction",
        ok=True,
        detail=f"Proposed {direction}",
        direction=direction,
        weighted_score=round(analysis.weighted_score, 4),
        htf_bias=analysis.htf_bias,
    )

    # Weighted multi-TF regime vote (replaces single-TF veto, Fix B)
    regime_veto, regime_vote = _regime_gate(analysis, direction)
    if regime_veto:
        if apex_bt:
            _audit_append(
                audit,
                stage="regime",
                ok=True,
                detail=f"bypassed for replay — would veto: {regime_veto}",
                regime_vote=regime_vote,
            )
        else:
            log.debug("Reject %s %s — %s", analysis.symbol, direction, regime_veto)
            _audit_append(
                audit,
                stage="regime",
                ok=False,
                detail=regime_veto,
                regime_vote=regime_vote,
            )
            return None
    else:
        _audit_append(
            audit,
            stage="regime",
            ok=True,
            detail=f"weighted vote {regime_vote['total']:+.1f} ≥ MIN_REGIME_VOTE {settings.min_regime_vote:+.1f}",
            regime_vote=regime_vote,
        )

    simple_gates: List[tuple[str, Any]] = [("premium_discount", _pd_gate)]
    if apex_bt:
        _audit_append(
            audit,
            stage="false_breakout",
            ok=True,
            detail="skipped (apex_backtest replay — thin-volume / fake-breakout gate not applied)",
        )
        _audit_append(
            audit,
            stage="mfi_extreme",
            ok=True,
            detail="skipped (apex_backtest replay — live still enforces MFI extremes)",
        )
        _audit_append(
            audit,
            stage="entry_tf_squeeze",
            ok=True,
            detail="skipped (apex_backtest replay)",
        )
    else:
        simple_gates.extend(
            [
                ("false_breakout", _false_breakout_gate),
                ("mfi_extreme", _mfi_extreme_gate),
                ("entry_tf_squeeze", _entry_tf_squeeze_gate),
            ]
        )
    for gate_name, gate_fn in simple_gates:
        veto = gate_fn(analysis, direction)
        if veto:
            log.debug("Reject %s %s — %s", analysis.symbol, direction, veto)
            _audit_append(audit, stage=gate_name, ok=False, detail=veto)
            return None
        _audit_append(audit, stage=gate_name, ok=True, detail="passed")

    # Session / news clock guards (RR-4/5) — skipped in apex_backtest replay so
    # historical bars are not vetoed by *current* session logic noise.
    if not apex_bt:
        sog = session_open_guard(as_of)
        if sog.blocked:
            log.debug("Reject %s %s — %s", analysis.symbol, direction, sog.reason)
            _audit_append(audit, stage="session_open_guard", ok=False, detail=sog.reason, flag=sog.flag)
            return None
        _audit_append(audit, stage="session_open_guard", ok=True, detail=sog.reason)

        nwg = news_window_guard(as_of)
        if nwg.blocked:
            log.debug("Reject %s %s — %s", analysis.symbol, direction, nwg.reason)
            _audit_append(audit, stage="news_window_guard", ok=False, detail=nwg.reason, flag=nwg.flag)
            return None
        _audit_append(audit, stage="news_window_guard", ok=True, detail=nwg.reason)
    else:
        _audit_append(
            audit,
            stage="session_news_guards",
            ok=True,
            detail="skipped (apex_backtest replay — use live mode for RR-4/RR-5 gates)",
        )

    fng = x.get("fear_greed")
    news = evaluate_news_filter(primary.df, fear_greed_value=fng)
    if news.paused and not apex_bt:
        log.debug("Reject %s %s — news filter: %s", analysis.symbol, direction, news.reason)
        _audit_append(audit, stage="news_filter", ok=False, detail=news.reason)
        return None
    if news.paused and apex_bt:
        _audit_append(
            audit,
            stage="news_filter",
            ok=True,
            detail=f"ATR-spike pause relaxed for replay — {news.reason}",
            confidence_adjust=news.confidence_adjust,
        )
    else:
        _audit_append(
            audit,
            stage="news_filter",
            ok=True,
            detail="passed",
            confidence_adjust=news.confidence_adjust,
        )

    corr = correlation.alignment_for(analysis.symbol, direction)
    # Fix C: BTC is never a hard veto; we treat it as a confidence modifier.
    _audit_append(
        audit,
        stage="btc_correlation",
        ok=True,
        detail=str(corr.get("reason", "n/a")),
        rho=corr.get("rho"),
        alignment=corr.get("alignment"),
        confidence_adjust=corr.get("confidence_adjust"),
        confidence_multiplier=corr.get("confidence_multiplier"),
    )

    plan = build_trade_plan(
        direction,
        primary.indicators,
        primary.smc,
        liquidity=primary.liquidity,
        vp_advanced=primary.vp_advanced,
    )
    if plan is None:
        note = _trade_plan_failure_note(analysis, direction)
        _audit_append(
            audit,
            stage="trade_plan",
            ok=False,
            detail=note,
            min_rr=settings.min_rr,
            max_atr_pct=settings.max_atr_pct,
            atr_pct=round(primary.indicators.atr_pct, 4),
        )
        return None
    _audit_append(
        audit,
        stage="trade_plan",
        ok=True,
        detail=f"Entry/SL/TP1/TP2 sized — RR ≈ {plan.rr}:1 vs MIN_RR {settings.min_rr}",
        rr=plan.rr,
        entry=plan.entry,
        stop_loss=plan.stop_loss,
        take_profit_1=plan.take_profit_1,
        tp_sources=getattr(plan, "tp_sources", []),
    )

    confluences = _confluences(analysis, direction)
    # Soft order-flow modifier (Fix D) — captured here so its line appears
    # alongside the tier-3 lines for transparency before grading.
    of_delta, of_note = _order_flow_modifier(analysis, direction)
    if of_note:
        confluences.append(f"Order flow note: {of_note}")
    breakdown = _confluence_breakdown(confluences)
    min_pts = settings.min_confluence_points
    min_t1 = settings.min_confluence_tier1
    if apex_bt:
        min_pts = max(6, settings.min_confluence_points - 4)
        min_t1 = max(1, settings.min_confluence_tier1 - 1)
    if breakdown["total_pts"] < min_pts or breakdown["tier1_count"] < min_t1:
        _audit_append(
            audit,
            stage="confluence_stacking",
            ok=False,
            detail=(
                f"Weighted confluence {breakdown['total_pts']} pts "
                f"(tier1={breakdown['tier1_count']}, tier2={breakdown['tier2_count']}, "
                f"tier3={breakdown['tier3_count']}) below "
                f"required {min_pts} pts / tier1≥{min_t1} "
                f"(live MIN_CONFLUENCE_POINTS={settings.min_confluence_points}, "
                f"MIN_CONFLUENCE_TIER1={settings.min_confluence_tier1})."
            ),
            breakdown=breakdown,
            confluences=confluences[:30],
        )
        return None
    _audit_append(
        audit,
        stage="confluence_stacking",
        ok=True,
        detail=(
            f"Weighted confluence {breakdown['total_pts']} pts "
            f"(t1={breakdown['tier1_count']}, t2={breakdown['tier2_count']}, "
            f"t3={breakdown['tier3_count']}) — meets gates."
        ),
        breakdown=breakdown,
        confluences=confluences[:30],
    )

    fr = x.get("funding_rate")
    oi = x.get("open_interest")
    prev_oi = x.get("prev_open_interest")

    location = evaluate_trade_location(
        direction,
        primary.indicators,
        primary.smc,
        primary.liquidity,
        primary.pd_zones,
    )
    asymmetry = evaluate_asymmetry(
        direction,
        primary.indicators,
        primary.smc,
        primary.liquidity,
        primary.vp_advanced,
        plan.stop_loss,
    )
    refinement = evaluate_entry_refinement(
        primary.df,
        direction,
        primary.smc,
        primary.liquidity,
    )
    time_behavior = evaluate_time_behavior(primary.df, primary.smc, direction)
    retail_trap = evaluate_retail_trap(
        primary.df,
        direction,
        primary.smc,
        funding_rate=fr,
        open_interest=oi,
        prev_open_interest=prev_oi,
        trend_extension_score=primary.trend_maturity.extension_score,
    )
    nearest_target = plan.take_profit_1
    lmap = build_liquidation_map(
        primary.df,
        primary.smc,
        primary.liquidity,
        funding_rate=fr,
        direction=direction,
        nearest_target_price=nearest_target,
    )

    # Manipulation veto (Fix E in master prompt). Requires all three:
    # phase=manipulation w/ confidence ≥ hard-veto threshold, NO sweep reclaim,
    # AND a retail-trap pattern co-confirmed. Anything weaker is just a flag.
    manip_conf = (
        primary.delivery_phase.confidence
        if primary.delivery_phase.phase == "manipulation"
        else 0.0
    )
    has_reclaim = bool(getattr(refinement, "reclaim", False))
    trap_present = (
        retail_trap.breakout_chase or retail_trap.panic_spike or retail_trap.late_entry
    )
    if (
        not apex_bt
        and manip_conf >= settings.manipulation_hard_veto_confidence
        and not has_reclaim
        and trap_present
    ):
        veto = (
            f"manipulation veto: confidence {manip_conf:.2f} ≥ "
            f"{settings.manipulation_hard_veto_confidence:.2f}, no sweep reclaim, "
            "retail-trap confirmed"
        )
        log.debug("Reject %s %s — %s", analysis.symbol, direction, veto)
        _audit_append(audit, stage="manipulation_veto", ok=False, detail=veto)
        return None
    _audit_append(
        audit,
        stage="manipulation_veto",
        ok=True,
        detail=(
            f"manip_conf={manip_conf:.2f} (veto needs ≥{settings.manipulation_hard_veto_confidence:.2f} "
            f"+ no reclaim + trap)"
        ),
    )

    skip, skip_reason = smart_skip_check(
        direction,
        location,
        asymmetry,
        refinement,
        primary.delivery_phase,
        primary.trend_maturity,
        time_behavior,
        retail_trap,
        lmap,
        min_runway_atr=settings.min_runway_atr,
        require_refinement=settings.require_entry_refinement,
    )
    if skip and not apex_bt:
        log.debug("Reject %s %s — %s", analysis.symbol, direction, skip_reason)
        _audit_append(
            audit,
            stage="smart_skip",
            ok=False,
            detail=str(skip_reason or "smart skip veto"),
        )
        return None
    if skip and apex_bt:
        _audit_append(
            audit,
            stage="smart_skip",
            ok=True,
            detail=f"bypassed for replay — would skip: {skip_reason}",
        )
    else:
        _audit_append(audit, stage="smart_skip", ok=True, detail="passed")

    eq = compute_execution_quality(
        direction,
        location,
        asymmetry,
        refinement,
        primary.delivery_phase,
        primary.trend_maturity,
        time_behavior,
        retail_trap,
        lmap,
    )
    min_eq = float(settings.min_execution_quality)
    if apex_bt:
        min_eq = min(48.0, settings.min_execution_quality * 0.72)
    if eq.score < min_eq:
        log.debug(
            "Reject %s %s — execution quality %.1f < %.1f",
            analysis.symbol, direction, eq.score, min_eq,
        )
        _audit_append(
            audit,
            stage="execution_quality",
            ok=False,
            detail=f"Composite execution score {eq.score:.1f} < gate {min_eq:.1f} (live MIN_EXECUTION_QUALITY={settings.min_execution_quality})",
            score=round(eq.score, 2),
            min_execution_quality=min_eq,
        )
        return None
    _audit_append(
        audit,
        stage="execution_quality",
        ok=True,
        detail=f"Execution context score {eq.score:.1f} (location, refinement, traps, runway).",
        score=round(eq.score, 2),
    )

    # Promote strong execution context into confluences (visible on signal card).
    if location.on_htf_structure:
        confluences.append(f"Trade location: on {location.structure_label}")
    if asymmetry.ratio and asymmetry.ratio >= 2.5:
        confluences.append(f"Asymmetric runway ≈ {asymmetry.ratio:.2f}R")
    if asymmetry.clean_void:
        confluences.append("Clean liquidity void in trade direction")
    if refinement.reclaim:
        confluences.append("Failed-move reclaim (liquidity sweep)")
    if refinement.displacement.present and refinement.displacement.direction in {"bull", "bear"}:
        confluences.append(f"Displacement candle {refinement.displacement.body_atr:.2f} ATR")
    if primary.delivery_phase.phase == "expansion" and primary.delivery_phase.confidence >= 0.6:
        confluences.append("Delivery phase: expansion")
    if primary.trend_maturity.stage in {"young", "mature"}:
        confluences.append(f"Trend stage: {primary.trend_maturity.stage}")
    if time_behavior.label in {"fast_rejection", "compression_release", "acceptance"}:
        confluences.append(f"Time behaviour: {time_behavior.label}")
    if lmap.squeeze_potential:
        confluences.append("Liquidation cluster in trade direction")

    # Session multiplier
    sess = session_for()
    session_adjust = sess.confidence_multiplier

    # Derivatives interpretation (funding / OI)
    price_delta_pct = (extras or {}).get("price_delta_pct")
    deriv = interpret_derivatives(fr, oi, prev_oi, price_delta_pct)
    deriv_adjust = 0
    if direction == "LONG":
        if deriv.funding_bias == "fade_longs":
            deriv_adjust -= 6
        elif deriv.funding_bias == "fade_shorts":
            deriv_adjust += 4
        if deriv.oi_signal == "confirm_up":
            deriv_adjust += 4
        elif deriv.oi_signal == "weak_up":
            deriv_adjust -= 3
    else:
        if deriv.funding_bias == "fade_shorts":
            deriv_adjust -= 6
        elif deriv.funding_bias == "fade_longs":
            deriv_adjust += 4
        if deriv.oi_signal == "confirm_down":
            deriv_adjust += 4
        elif deriv.oi_signal == "weak_down":
            deriv_adjust -= 3

    if deriv.funding_label != "neutral":
        confluences.append(f"Funding: {deriv.funding_label} ({deriv.funding_bias})")
    if deriv.oi_signal != "neutral":
        confluences.append(f"OI: {deriv.oi_signal}")

    # OI rate-of-change confluences + flags (Section 1 #6)
    oi_roc_fast = (extras or {}).get("oi_roc_fast")
    oi_roc_slow = (extras or {}).get("oi_roc_slow")
    flags: List[str] = []
    if oi_roc_fast is not None and price_delta_pct is not None:
        if direction == "LONG" and price_delta_pct > 0 and oi_roc_fast > 2.0:
            confluences.append(f"OI expansion (bull) +{oi_roc_fast:.2f}%")
        elif direction == "SHORT" and price_delta_pct < 0 and oi_roc_fast > 2.0:
            confluences.append(f"OI expansion (bear) +{oi_roc_fast:.2f}%")
        elif direction == "LONG" and price_delta_pct > 0 and oi_roc_fast < -2.0:
            flags.append("short_cover_rally")
            deriv_adjust -= 8  # -8 confidence pts on short-cover rally
        elif direction == "SHORT" and price_delta_pct < 0 and oi_roc_fast < -2.0:
            flags.append("long_liquidation_move")
    if oi_roc_fast is not None and oi_roc_fast > 5.0:
        flags.append("oi_spike")

    # BTC alignment tier-3 line + rho-based confidence multiplier
    if corr.get("alignment") == "aligned_high_rho":
        confluences.append(f"BTC alignment ρ={corr.get('rho', 0):.2f}")
    if corr.get("alignment") == "opposed_high_rho":
        flags.append("btc_opposes_high_rho")
    elif corr.get("alignment") == "opposed_mid_rho":
        flags.append("btc_opposes_mid_rho")

    # Apex thin-volume / squeeze / supertrend conflict flags
    if primary.indicators.rvol and primary.indicators.rvol < settings.thin_volume_rvol:
        flags.append("thin_volume_caution")
    if primary.indicators.squeeze_on:
        flags.append("entry_tf_in_squeeze")
    if direction == "LONG" and primary.indicators.supertrend_direction == "bear":
        flags.append("supertrend_conflict")
    if direction == "SHORT" and primary.indicators.supertrend_direction == "bull":
        flags.append("supertrend_conflict")
    if manip_conf > 0.75:
        flags.append("manipulation_phase_caution")

    # ----------------- AI verdict ----------------- #
    ai_result: Optional[AIResult] = None
    if use_ai and ai_analyst.has_budget():
        payload: Dict[str, Any] = {
            "symbol": analysis.symbol,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "proposed_direction": direction,
            "weighted_score": round(analysis.weighted_score, 3),
            "htf_bias": analysis.htf_bias,
            "htf_score": round(analysis.htf_score, 3),
            "last_price": plan.entry,
            "rr": plan.rr,
            "atr_pct": round(primary.indicators.atr_pct, 3),
            "regime": primary.regime.as_dict(),
            "liquidity": primary.liquidity.as_dict(),
            "pd_zones": primary.pd_zones.as_dict() if primary.pd_zones else None,
            "order_flow": primary.order_flow.as_dict(),
            "divergences": primary.divergences.as_dict(),
            "fake_breakout": primary.fake_breakout.as_dict(),
            "session": sess.as_dict(),
            "correlation": corr,
            "derivatives": deriv.as_dict(),
            "indicators": primary.indicators.as_dict(),
            "smc": primary.smc.as_dict(),
            "patterns": [p.as_dict() for p in primary.patterns],
            "trade_plan": {
                "entry": plan.entry,
                "stop_loss": plan.stop_loss,
                "take_profit_1": plan.take_profit_1,
                "take_profit_2": plan.take_profit_2,
                "rr": plan.rr,
            },
            "confluences": confluences,
            "execution_quality": eq.as_dict(),
            "trade_location": location.as_dict(),
            "asymmetry": asymmetry.as_dict(),
            "entry_refinement": refinement.as_dict(),
            "delivery_phase": primary.delivery_phase.as_dict(),
            "trend_maturity": primary.trend_maturity.as_dict(),
            "time_behavior": time_behavior.as_dict(),
            "retail_trap": retail_trap.as_dict(),
            "liquidation_map": lmap.as_dict(),
            "extras": extras or {},
        }
        try:
            ai_result = await ai_analyst.analyse(payload)
        except Exception as exc:
            log.warning("AI analyst error: %s", exc)
            ai_result = None
            _audit_append(
                audit,
                stage="ai_analyst",
                ok=True,
                detail=f"call failed (heuristic path only): {exc}",
            )
        if ai_result is not None:
            _audit_append(
                audit,
                stage="ai_analyst",
                ok=True,
                detail="model returned verdict",
                verdict=ai_result.verdict,
                grade=ai_result.grade,
                confidence_adjust=ai_result.confidence_adjust,
            )
    else:
        reason = "AI disabled for this request" if not use_ai else "no AI budget / keys configured"
        _audit_append(audit, stage="ai_analyst", ok=True, detail=reason)

    raw_confidence = _confidence_score(
        analysis,
        direction,
        plan,
        confluences,
        ai_result,
        correlation_adjust=int(corr.get("confidence_adjust") or 0),
        session_adjust=session_adjust,
        derivatives_adjust=deriv_adjust,
        news_adjust=news.confidence_adjust,
    )
    raw_confidence += of_delta  # soft order-flow ±5 (Fix D)
    if "thin_volume_caution" in flags:
        eq.score = max(0.0, eq.score - 15.0)  # RVOL < 0.7 entry haircut
    if "supertrend_conflict" in flags:
        raw_confidence *= 0.90  # 10% directional haircut
    # Soft VWAP-band premium/discount modifier (replaces hard binary)
    price_now = primary.indicators.last_close
    if direction == "LONG" and primary.indicators.vwap_upper1 and primary.indicators.vwap_upper2:
        if primary.indicators.vwap_upper1 <= price_now < primary.indicators.vwap_upper2:
            raw_confidence *= 0.88  # -12% premium haircut
    if direction == "SHORT" and primary.indicators.vwap_lower1 and primary.indicators.vwap_lower2:
        if primary.indicators.vwap_lower2 < price_now <= primary.indicators.vwap_lower1:
            raw_confidence *= 0.88
    # Rho-aware BTC multiplier
    mult = float(corr.get("confidence_multiplier") or 1.0)
    raw_confidence *= mult
    confidence = max(0.0, min(100.0, 0.65 * raw_confidence + 0.35 * eq.score))

    min_conf = float(settings.min_confidence)
    if apex_bt:
        min_conf = min(68.0, settings.min_confidence - 15.0)
    if confidence < min_conf:
        log.debug("Reject %s %s — confidence %.1f < %.1f", analysis.symbol, direction, confidence, min_conf)
        _audit_append(
            audit,
            stage="confidence",
            ok=False,
            detail=(
                f"Blended confidence {confidence:.1f}% < gate {min_conf:.1f}% (live MIN_CONFIDENCE={settings.min_confidence}%) "
                f"(heuristic {raw_confidence:.1f}% ×0.65 + execution {eq.score:.1f}% ×0.35)."
            ),
            confidence=round(confidence, 2),
            raw_confidence=round(raw_confidence, 2),
            min_confidence=min_conf,
            execution_quality=round(eq.score, 2),
        )
        return None
    _audit_append(
        audit,
        stage="confidence",
        ok=True,
        detail=(
            f"Blended {confidence:.1f}% (heuristic {raw_confidence:.1f}% + execution quality); "
            f"gate ≥ {min_conf:.1f}%."
        ),
        confidence=round(confidence, 2),
        raw_confidence=round(raw_confidence, 2),
        execution_quality=round(eq.score, 2),
    )

    if ai_result is not None and ai_result.verdict == "NO_TRADE":
        _audit_append(
            audit,
            stage="ai_verdict_gate",
            ok=False,
            detail="AI verdict is NO_TRADE — setup rejected at model gate.",
            verdict=ai_result.verdict,
        )
        return None
    if ai_result is not None and ai_result.verdict not in {direction, "NO_TRADE"} and ai_result.confidence_adjust < 0:
        _audit_append(
            audit,
            stage="ai_verdict_gate",
            ok=False,
            detail=(
                f"AI favors {ai_result.verdict} vs proposed {direction} "
                f"with negative confidence_adjust ({ai_result.confidence_adjust})."
            ),
            verdict=ai_result.verdict,
        )
        return None
    if ai_result is not None:
        _audit_append(
            audit,
            stage="ai_verdict_gate",
            ok=True,
            detail=f"AI verdict compatible ({ai_result.verdict}).",
            verdict=ai_result.verdict,
        )

    # ----------------- Grade ----------------- #
    deterministic = _deterministic_grade(confluences, confidence, plan)
    ai_grade = ai_result.grade if ai_result else None
    # Final grade = better of AI grade vs deterministic, but AI override IGNORE wins
    if ai_grade == "IGNORE":
        grade = "IGNORE"
    elif ai_grade is None:
        grade = deterministic
    else:
        grade = ai_grade if grade_rank(ai_grade) >= grade_rank(deterministic) else deterministic

    # Hard grade gate — publish only S / A+ (configurable); replay uses "B" floor.
    min_grade = settings.min_setup_grade.upper().strip()
    if apex_bt:
        min_grade = "B"
    if grade_rank(grade) < grade_rank(min_grade):
        log.debug("Reject %s %s — grade %s < %s", analysis.symbol, direction, grade, min_grade)
        _audit_append(
            audit,
            stage="setup_grade",
            ok=False,
            detail=f"Final grade {grade} below MIN_SETUP_GRADE {min_grade}.",
            grade=grade,
            deterministic_grade=deterministic,
            ai_grade=ai_grade,
            min_setup_grade=min_grade,
        )
        return None
    _audit_append(
        audit,
        stage="setup_grade",
        ok=True,
        detail=f"Grade {grade} meets MIN_SETUP_GRADE {min_grade} (deterministic={deterministic}, ai={ai_grade}).",
        grade=grade,
        deterministic_grade=deterministic,
        ai_grade=ai_grade,
    )

    _audit_append(
        audit,
        stage="accepted",
        ok=True,
        detail=(
            f"All gates passed — setup grade {grade}, RR {plan.rr:.2f}:1 vs MIN_RR {settings.min_rr}, "
            f"confidence {confidence:.1f}%, {len(confluences)} confluence tags (incl. execution context)."
        ),
        grade=grade,
        rr=plan.rr,
        confidence=round(confidence, 2),
        confluence_count=len(confluences),
        execution_quality=round(eq.score, 2),
    )

    setup_reason = " · ".join(confluences[:6])
    if ai_result and ai_result.summary:
        setup_reason = f"[{grade}] {setup_reason}  ||  AI: {ai_result.summary[:280]}"
    else:
        setup_reason = f"[{grade}] {setup_reason}"

    pd_loc = primary.pd_zones.location if primary.pd_zones else ""
    fakeout_risk = ai_result.fakeout_risk if ai_result else ("medium" if primary.fake_breakout.risk_score > 0.4 else "low")

    extras_out = {
        **(extras or {}),
        "derivatives": deriv.as_dict(),
        "session": sess.as_dict(),
        "correlation": corr,
        "news_filter": news.as_dict(),
        "execution_quality": eq.as_dict(),
        "trade_location": location.as_dict(),
        "asymmetry": asymmetry.as_dict(),
        "entry_refinement": refinement.as_dict(),
        "delivery_phase": primary.delivery_phase.as_dict(),
        "trend_maturity": primary.trend_maturity.as_dict(),
        "time_behavior": time_behavior.as_dict(),
        "retail_trap": retail_trap.as_dict(),
        "liquidation_map": lmap.as_dict(),
    }

    squeeze_state: Dict[str, str] = {}
    for tf, ta in analysis.timeframes.items():
        i = ta.indicators
        if i.squeeze_released:
            squeeze_state[tf] = f"releasing_{i.squeeze_released}"
        elif i.squeeze_on:
            squeeze_state[tf] = "on"
        else:
            squeeze_state[tf] = "off"

    avwap_for_signal: Dict[str, float] = dict(primary.indicators.avwap_levels or {})

    return GeneratedSignal(
        symbol=analysis.symbol,
        timeframe=primary.timeframe,
        direction=SignalDirection.LONG if direction == "LONG" else SignalDirection.SHORT,
        plan=plan,
        confidence=round(confidence, 2),
        setup_reason=setup_reason,
        confluences=confluences,
        ai=ai_result,
        indicators=primary.indicators.as_dict(),
        timeframes={tf: ta.as_dict() for tf, ta in analysis.timeframes.items()},
        extras=extras_out,
        setup_grade=grade,
        market_regime=primary.regime.label,
        session=sess.session,
        pd_location=pd_loc,
        btc_alignment=corr["reason"],
        fakeout_risk=fakeout_risk,
        execution_quality=round(eq.score, 2),
        location_score=round(location.score, 3),
        asymmetry_ratio=round(asymmetry.ratio, 3) if asymmetry.ratio is not None else 0.0,
        delivery_phase=primary.delivery_phase.phase,
        trend_stage=primary.trend_maturity.stage,
        rvol=round(float(primary.indicators.rvol), 3),
        mfi=round(float(primary.indicators.mfi), 2),
        mfi_divergence=primary.indicators.mfi_divergence,
        squeeze_state=squeeze_state,
        avwap_levels=avwap_for_signal,
        vwap_band_position=primary.indicators.vwap_band_position,
        oi_roc_fast=oi_roc_fast,
        oi_roc_slow=oi_roc_slow,
        btc_correlation_24h=corr.get("rho"),
        regime_vote_score=float(regime_vote.get("total", 0.0)),
        confluence_breakdown=breakdown,
        rr_at_tp1=plan.rr_tp1,
        rr_at_tp2=plan.rr_tp2,
        rr_at_tp3=plan.rr_tp3,
        session_pnl_guard=float((extras or {}).get("session_pnl_pct", 0.0)),
        flags=flags,
    )
