"""
Execution Quality Score + Smart Trade Skip aggregator.

The Execution Quality Score (EQ) is the *single number* an institutional
trader would use to decide "is this a clean trade?" — distinct from the
directional confidence. A trade can be "very confident long" but have
poor execution (mid-range entry, crowded path, slow grind). EQ catches
that.

It is a weighted composite of:
  * trade location quality,
  * asymmetric runway,
  * delivery phase (expansion good, manipulation bad),
  * trend maturity (young/mature good, exhausted bad on continuation),
  * entry refinement (reclaim / displacement / impulse),
  * time behaviour at the nearest opposing level,
  * absence of retail traps,
  * absence of liquidation walls in the path.

The **Smart Skip** function returns ``(skip, reason)`` and is the final
guard before the AI is even asked — keeps the engine quiet during
ambiguity, manipulation, exhaustion, and obvious crowd traps.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict, field
from typing import Dict, List, Optional, Tuple

from ..analysis.behavior import RetailTrap, TimeBehavior
from ..analysis.entry_refinement import EntryRefinement
from ..analysis.liquidation_map import LiquidationMap
from ..analysis.market_phase import DeliveryPhase, TrendMaturity
from ..analysis.trade_location import AsymmetryResult, TradeLocationResult


@dataclass
class ExecutionQuality:
    score: float                 # 0..100
    location: float              # contributors (already 0..1)
    asymmetry: float
    refinement: float
    phase: float
    maturity: float
    behavior: float
    psychology: float
    liquidation: float
    reasons: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict:
        return asdict(self)


def _phase_score(phase: DeliveryPhase, direction: str) -> float:
    if phase.phase == "expansion":
        return 0.90
    if phase.phase == "accumulation":
        return 0.60 if direction == "LONG" else 0.45
    if phase.phase == "distribution":
        return 0.60 if direction == "SHORT" else 0.40
    if phase.phase == "manipulation":
        return 0.20
    return 0.45


def _maturity_score(maturity: TrendMaturity, intent: str) -> float:
    """``intent`` = 'continuation' | 'reversal' (we treat reversal when entry
    refinement carries a clear reclaim/sweep against the broader trend)."""
    stage = maturity.stage
    if intent == "continuation":
        if stage == "young":
            return 0.85
        if stage == "mature":
            return 0.65
        if stage == "late":
            return 0.30
        if stage == "exhausted":
            return 0.15
        return 0.50
    if stage == "exhausted":
        return 0.85
    if stage == "late":
        return 0.65
    if stage == "mature":
        return 0.45
    if stage == "young":
        return 0.20
    return 0.40


def _liquidation_score(lmap: LiquidationMap) -> float:
    s = 0.50
    if lmap.squeeze_potential:
        s += 0.30
    if lmap.wall_in_way:
        s -= 0.45
    return max(0.0, min(1.0, s))


def _psychology_score(trap: RetailTrap) -> float:
    s = 0.85
    if trap.breakout_chase:
        s -= 0.45
    if trap.late_entry:
        s -= 0.25
    if trap.panic_spike:
        s -= 0.15
    if trap.crowded:
        s -= 0.20
    return max(0.0, min(1.0, s))


def compute_execution_quality(
    direction: str,
    location: TradeLocationResult,
    asymmetry: AsymmetryResult,
    refinement: EntryRefinement,
    phase: DeliveryPhase,
    maturity: TrendMaturity,
    time_behavior: TimeBehavior,
    trap: RetailTrap,
    lmap: LiquidationMap,
) -> ExecutionQuality:
    # Treat reversal intent when reclaim of swept liquidity exists (against the recent move).
    intent = "reversal" if refinement.reclaim in {"bull", "bear"} else "continuation"

    contrib = {
        "location": location.score,
        "asymmetry": asymmetry.score,
        "refinement": refinement.score,
        "phase": _phase_score(phase, direction),
        "maturity": _maturity_score(maturity, intent),
        "behavior": time_behavior.score,
        "psychology": _psychology_score(trap),
        "liquidation": _liquidation_score(lmap),
    }
    weights = {
        "location": 0.18,
        "asymmetry": 0.18,
        "refinement": 0.16,
        "phase": 0.10,
        "maturity": 0.10,
        "behavior": 0.10,
        "psychology": 0.10,
        "liquidation": 0.08,
    }
    raw = sum(contrib[k] * weights[k] for k in contrib)
    score = max(0.0, min(100.0, raw * 100.0))

    reasons: List[str] = []
    for k, v in contrib.items():
        if v >= 0.75:
            reasons.append(f"{k} strong ({v:.2f})")
        elif v <= 0.30:
            reasons.append(f"{k} weak ({v:.2f})")

    return ExecutionQuality(
        score=round(score, 2),
        location=round(contrib["location"], 3),
        asymmetry=round(contrib["asymmetry"], 3),
        refinement=round(contrib["refinement"], 3),
        phase=round(contrib["phase"], 3),
        maturity=round(contrib["maturity"], 3),
        behavior=round(contrib["behavior"], 3),
        psychology=round(contrib["psychology"], 3),
        liquidation=round(contrib["liquidation"], 3),
        reasons=reasons[:8],
    )


# --------------------------------------------------------------------- #
# Smart Trade Skip Engine
# --------------------------------------------------------------------- #
def smart_skip_check(
    direction: str,
    location: TradeLocationResult,
    asymmetry: AsymmetryResult,
    refinement: EntryRefinement,
    phase: DeliveryPhase,
    maturity: TrendMaturity,
    time_behavior: TimeBehavior,
    trap: RetailTrap,
    lmap: LiquidationMap,
    min_runway_atr: float = 1.5,
    require_refinement: bool = True,
) -> Tuple[bool, Optional[str]]:
    """Return ``(skip, reason)``. ``skip=True`` ⇒ engine vetoes the trade."""
    if location.midrange:
        return True, "skip: mid-range entry without structure"
    if asymmetry.crowded_path:
        return True, "skip: opposing levels stacked within 1.5R"
    if asymmetry.runway_atr is not None and asymmetry.runway_atr < min_runway_atr:
        return True, f"skip: runway only {asymmetry.runway_atr:.2f} ATR (< {min_runway_atr:.1f})"
    if lmap.wall_in_way:
        return True, "skip: liquidation wall between entry and target"
    if phase.phase == "manipulation" and phase.confidence >= 0.66:
        return True, "skip: market in manipulation phase"
    if maturity.exhaustion and refinement.reclaim is None:
        return True, "skip: trend exhausted without reclaim"
    if trap.breakout_chase:
        return True, "skip: retail breakout chase into resistance/support"
    if trap.late_entry and refinement.score < 0.45:
        return True, "skip: late-stage entry without refinement"
    if time_behavior.label == "slow_grind":
        return True, "skip: slow grind into level"
    if require_refinement and refinement.score < 0.30 and not (
        phase.phase == "expansion" and phase.confidence >= 0.66
    ):
        return True, "skip: no entry refinement (reclaim/displacement/impulse missing)"
    return False, None
