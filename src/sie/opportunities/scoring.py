"""Deterministic four-dimension opportunity scoring (opp-v1)."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

SCORE_VERSION = "opp-v1"
DIMENSIONS = (
    "buyer_identifiable",
    "spending_budget_evidence",
    "reachability",
    "deliverability",
)


@dataclass
class DimensionScore:
    score: int
    has_basis: bool
    reason: str


@dataclass
class OpportunityScore:
    opportunity_score: int
    scored_dims: int
    score_version: str = SCORE_VERSION
    dimensions: dict[str, DimensionScore] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "opportunity_score": self.opportunity_score,
            "scored_dims": self.scored_dims,
            "score_version": self.score_version,
            "dimensions": {
                key: {"score": value.score, "has_basis": value.has_basis, "reason": value.reason}
                for key, value in self.dimensions.items()
            },
        }


def _as_output_dict(output: Any) -> dict[str, Any]:
    if hasattr(output, "model_dump"):
        return output.model_dump()
    return dict(output or {})


def _evidence_types(evidence_items: list[dict[str, Any]] | None) -> list[str]:
    return [str(item.get("evidence_type") or item.get("type") or "") for item in (evidence_items or [])]


def _truthy_tags(tags: Any) -> dict[str, str]:
    if isinstance(tags, dict):
        result: dict[str, str] = {}
        for key, value in tags.items():
            if isinstance(value, dict):
                result[str(key)] = str(value.get("value") or "")
            else:
                result[str(key)] = str(value)
        return result
    if isinstance(tags, list):
        return {str(item.get("tag")): str(item.get("value")) for item in tags if isinstance(item, dict)}
    return {}


def _clamp_dim(value: int) -> int:
    return max(0, min(5, int(value)))


def score_opportunity(
    output: Any,
    *,
    evidence_items: list[dict[str, Any]] | None = None,
    tags: Any = None,
) -> OpportunityScore:
    data = _as_output_dict(output)
    evidence_items = evidence_items or []
    evidence_types = _evidence_types(evidence_items)
    tag_map = _truthy_tags(tags)
    dimensions: dict[str, DimensionScore] = {}

    # 1. Buyer identifiability.
    buyer_segments = [
        str(seg.get("segment") or "").strip()
        for seg in (data.get("buyer_segments") or [])
        if isinstance(seg, dict)
    ]
    buyer_segments = [s for s in buyer_segments if s]
    buyer_evidence = [t for t in evidence_types if t == "buyer"]
    if not buyer_segments and not buyer_evidence:
        dimensions["buyer_identifiable"] = DimensionScore(0, False, "no buyer segment or buyer evidence")
    else:
        score = 1 + min(2, len(buyer_evidence))
        if len(buyer_segments) >= 2:
            score += 1
        if any(len(segment) >= 8 for segment in buyer_segments):
            score += 1
        if tag_map.get("buyer_identifiable") == "true":
            score += 1
        dimensions["buyer_identifiable"] = DimensionScore(
            _clamp_dim(score), True, "buyer segment/evidence present"
        )

    # 2. Spending / budget evidence.
    commercial = data.get("commercial_evidence") or {}
    spending_items = list(commercial.get("spending") or []) + list(commercial.get("budget") or [])
    spending_evidence = [t for t in evidence_types if t in {"spending", "budget"}]
    spending_tag = tag_map.get("spending_signal") == "true" or tag_map.get("budget_evidence") == "true"
    if not spending_items and not spending_evidence and not spending_tag:
        dimensions["spending_budget_evidence"] = DimensionScore(0, False, "no spending/budget evidence")
    else:
        score = 1 + min(3, len(spending_evidence))
        if commercial.get("spending"):
            score += 1
        if commercial.get("budget") or tag_map.get("budget_evidence") == "true":
            score += 1
        dimensions["spending_budget_evidence"] = DimensionScore(
            _clamp_dim(score), True, "spending or budget evidence present"
        )

    # 3. Reachability: identifiable buyers and accessible supporting signals.
    distinct_signals = {item.get("signal_id") for item in evidence_items if item.get("signal_id") is not None}
    if not evidence_items and not buyer_segments:
        dimensions["reachability"] = DimensionScore(0, False, "no reachable evidence or buyer")
    else:
        score = 0
        if evidence_items:
            score += 1
        if distinct_signals:
            score += 1
        if len(evidence_items) >= 2:
            score += 1
        if buyer_segments:
            score += 1
        if len(distinct_signals) >= 2:
            score += 1
        dimensions["reachability"] = DimensionScore(_clamp_dim(score), True, "evidence or buyer reachable")

    # 4. Deliverability: explicit hypotheses and validation path.
    hypotheses = [h for h in (data.get("opportunity_hypotheses") or []) if isinstance(h, dict)]
    validation = [v for v in (data.get("recommended_validation") or []) if str(v).strip()]
    if not hypotheses and not validation:
        dimensions["deliverability"] = DimensionScore(0, False, "no hypothesis or validation plan")
    else:
        score = 1 + min(2, len(hypotheses))
        if validation:
            score += 1
        if any(h.get("key_unknowns") for h in hypotheses):
            score += 1
        dimensions["deliverability"] = DimensionScore(_clamp_dim(score), True, "hypothesis/validation present")

    total_points = sum(dim.score for dim in dimensions.values())
    raw_score = Decimal(total_points) / Decimal(20) * Decimal(100)
    opportunity_score = int(raw_score.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    scored_dims = sum(1 for dim in dimensions.values() if dim.has_basis)
    return OpportunityScore(
        opportunity_score=opportunity_score,
        scored_dims=scored_dims,
        score_version=SCORE_VERSION,
        dimensions=dimensions,
    )


compute_opportunity_score = score_opportunity
