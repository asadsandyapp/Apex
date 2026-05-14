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

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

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


# --------------------------------------------------------------------- #
# Hard gates (return reason string when veto, else None)
# --------------------------------------------------------------------- #
def _regime_gate(analysis: SymbolAnalysis, direction: str) -> Optional[str]:
    primary = analysis.primary_tf()
    if primary is None:
        return "no primary timeframe"
    regime = primary.regime
    if "low_liquidity" in regime.labels:
        return f"regime={regime.label} (low liquidity)"
    if "choppy" in regime.labels:
        return f"regime={regime.label} (choppy — reject breakouts)"
    # Allow trades only when regime supports a directional move
    if not (regime.allow_breakout or regime.allow_reversion):
        return f"regime={regime.label} (no breakout / no reversion edge)"
    return None


def _pd_gate(analysis: SymbolAnalysis, direction: str) -> Optional[str]:
    primary = analysis.primary_tf()
    if primary is None or primary.pd_zones is None:
        return None
    pd_ = primary.pd_zones
    if direction == "LONG" and not pd_.long_allowed:
        return f"LONG rejected — price in {pd_.location}"
    if direction == "SHORT" and not pd_.short_allowed:
        return f"SHORT rejected — price in {pd_.location}"
    return None


def _false_breakout_gate(analysis: SymbolAnalysis, direction: str) -> Optional[str]:
    primary = analysis.primary_tf()
    if primary is None:
        return None
    fb = primary.fake_breakout
    if not fb.is_fake or fb.direction is None:
        return None
    # If we're proposing the same direction as the failed breakout — veto.
    if fb.direction == "up" and direction == "LONG":
        return f"likely fake breakout up (risk {fb.risk_score:.2f}): {', '.join(fb.reasons[:2])}"
    if fb.direction == "down" and direction == "SHORT":
        return f"likely fake breakdown (risk {fb.risk_score:.2f}): {', '.join(fb.reasons[:2])}"
    return None


def _order_flow_gate(analysis: SymbolAnalysis, direction: str) -> Optional[str]:
    primary = analysis.primary_tf()
    if primary is None:
        return None
    of = primary.order_flow
    if direction == "LONG" and (of.cvd_divergence == "bearish" or of.aggression == "sellers"):
        return f"order-flow contradicts LONG (cvd={of.cvd_divergence}, agg={of.aggression})"
    if direction == "SHORT" and (of.cvd_divergence == "bullish" or of.aggression == "buyers"):
        return f"order-flow contradicts SHORT (cvd={of.cvd_divergence}, agg={of.aggression})"
    return None


# --------------------------------------------------------------------- #
# Confluence checklist
# --------------------------------------------------------------------- #
def _confluences(analysis: SymbolAnalysis, direction: str) -> List[str]:
    primary = analysis.primary_tf()
    htf = analysis.htf()
    out: List[str] = []
    if primary is None or htf is None:
        return out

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
    return out


# --------------------------------------------------------------------- #
# Direction proposal
# --------------------------------------------------------------------- #
def _propose_direction_with_note(analysis: SymbolAnalysis) -> tuple[Optional[str], str]:
    """Return (direction or None, human note — empty when direction is set)."""
    primary = analysis.primary_tf()
    if primary is None:
        return None, "No primary timeframe (check selected timeframes / data availability)."

    score = analysis.weighted_score
    htf_bias = analysis.htf_bias
    edge = 0.35

    if score >= edge:
        if settings.htf_trend_required and htf_bias not in {"bullish", "neutral"}:
            return None, (
                f"Edge favors LONG (weighted score {score:+.3f}) but HTF bias is {htf_bias}; "
                "HTF_TREND_REQUIRED=true blocks counter-trend longs."
            )
        return "LONG", ""
    if score <= -edge:
        if settings.htf_trend_required and htf_bias not in {"bearish", "neutral"}:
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
) -> Optional[GeneratedSignal]:
    primary = analysis.primary_tf()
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

    direction, dir_note = _propose_direction_with_note(analysis)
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

    hard_gates: tuple[tuple[str, Any], ...] = (
        ("regime", _regime_gate),
        ("premium_discount", _pd_gate),
        ("false_breakout", _false_breakout_gate),
        ("order_flow", _order_flow_gate),
    )
    for gate_name, gate_fn in hard_gates:
        veto = gate_fn(analysis, direction)
        if veto:
            log.debug("Reject %s %s — %s", analysis.symbol, direction, veto)
            _audit_append(audit, stage=gate_name, ok=False, detail=veto)
            return None
        _audit_append(audit, stage=gate_name, ok=True, detail="passed")

    fng = (extras or {}).get("fear_greed") if extras else None
    news = evaluate_news_filter(primary.df, fear_greed_value=fng)
    if news.paused:
        log.debug("Reject %s %s — news filter: %s", analysis.symbol, direction, news.reason)
        _audit_append(audit, stage="news_filter", ok=False, detail=news.reason)
        return None
    _audit_append(
        audit,
        stage="news_filter",
        ok=True,
        detail="passed",
        confidence_adjust=news.confidence_adjust,
    )

    corr = correlation.alignment_for(analysis.symbol, direction)
    if not corr["allowed"]:
        log.debug("Reject %s %s — %s", analysis.symbol, direction, corr["reason"])
        _audit_append(
            audit,
            stage="btc_eth_alignment",
            ok=False,
            detail=str(corr.get("reason", "blocked")),
            confidence_adjust=corr.get("confidence_adjust"),
        )
        return None
    _audit_append(
        audit,
        stage="btc_eth_alignment",
        ok=True,
        detail=str(corr.get("reason", "aligned")),
        confidence_adjust=corr.get("confidence_adjust"),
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
    n_conf = len(confluences)
    if n_conf < 4:
        _audit_append(
            audit,
            stage="confluence_stacking",
            ok=False,
            detail=f"Need ≥ 4 independent checklist hits; got {n_conf}.",
            count=n_conf,
            confluences=confluences[:30],
        )
        return None
    _audit_append(
        audit,
        stage="confluence_stacking",
        ok=True,
        detail=f"{n_conf} checklist items before execution extras.",
        count=n_conf,
        confluences=confluences[:30],
    )

    fr = (extras or {}).get("funding_rate")
    oi = (extras or {}).get("open_interest")
    prev_oi = (extras or {}).get("prev_open_interest")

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
    if skip:
        log.debug("Reject %s %s — %s", analysis.symbol, direction, skip_reason)
        _audit_append(
            audit,
            stage="smart_skip",
            ok=False,
            detail=str(skip_reason or "smart skip veto"),
        )
        return None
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
    if eq.score < settings.min_execution_quality:
        log.debug(
            "Reject %s %s — execution quality %.1f < %.1f",
            analysis.symbol, direction, eq.score, settings.min_execution_quality,
        )
        _audit_append(
            audit,
            stage="execution_quality",
            ok=False,
            detail=f"Composite execution score {eq.score:.1f} < MIN_EXECUTION_QUALITY {settings.min_execution_quality}",
            score=round(eq.score, 2),
            min_execution_quality=settings.min_execution_quality,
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
        correlation_adjust=corr["confidence_adjust"],
        session_adjust=session_adjust,
        derivatives_adjust=deriv_adjust,
        news_adjust=news.confidence_adjust,
    )
    confidence = max(0.0, min(100.0, 0.65 * raw_confidence + 0.35 * eq.score))

    if confidence < settings.min_confidence:
        log.debug("Reject %s %s — confidence %.1f < %.1f", analysis.symbol, direction, confidence, settings.min_confidence)
        _audit_append(
            audit,
            stage="confidence",
            ok=False,
            detail=(
                f"Blended confidence {confidence:.1f}% < MIN_CONFIDENCE {settings.min_confidence}% "
                f"(heuristic {raw_confidence:.1f}% ×0.65 + execution {eq.score:.1f}% ×0.35)."
            ),
            confidence=round(confidence, 2),
            raw_confidence=round(raw_confidence, 2),
            min_confidence=settings.min_confidence,
            execution_quality=round(eq.score, 2),
        )
        return None
    _audit_append(
        audit,
        stage="confidence",
        ok=True,
        detail=(
            f"Blended {confidence:.1f}% (heuristic {raw_confidence:.1f}% + execution quality); "
            f"gate ≥ {settings.min_confidence}%."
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

    # Hard grade gate — publish only S / A+ (configurable)
    min_grade = settings.min_setup_grade.upper().strip()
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
    )
