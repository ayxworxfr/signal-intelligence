"""Pydantic output contract for §6.3."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

Confidence = Literal["low", "medium", "high"]


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Evidence(ContractModel):
    signal_id: int
    field_path: str = Field(min_length=1)
    type: str = Field(min_length=1)
    quote: str


class BuyerSegment(ContractModel):
    segment: str
    evidence: list[Evidence]


class Fact(ContractModel):
    statement: str
    evidence: list[Evidence]


class Inference(ContractModel):
    statement: str
    basis_signal_ids: list[int]
    confidence: Confidence


class CommercialEvidence(ContractModel):
    spending: list[Evidence]
    budget: list[Evidence]
    purchase_intent: list[Evidence]
    supplier_seeking: list[Evidence]
    workaround: list[Evidence]


class OpportunityHypothesis(ContractModel):
    hypothesis: str
    buyer: str
    why_now: str
    key_unknowns: list[str]


class AnalysisOutput(ContractModel):
    bundle_id: str
    finding_summary: str
    buyer_segments: list[BuyerSegment]
    facts: list[Fact]
    inferences: list[Inference]
    commercial_evidence: CommercialEvidence
    existing_solutions: list[str]
    opportunity_hypotheses: list[OpportunityHypothesis]
    unknowns: list[str]
    recommended_validation: list[str]
    analysis_confidence: Confidence


class SchemaValidationError(ValueError):
    """Raised when model output does not satisfy the structured contract."""


def parse_output(raw: str | dict) -> AnalysisOutput:
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SchemaValidationError(f"output is not valid JSON: {exc.msg}") from exc
    elif isinstance(raw, dict):
        data = raw
    else:
        raise SchemaValidationError("output must be a JSON object")
    if not isinstance(data, dict):
        raise SchemaValidationError("output must be a JSON object")
    try:
        return AnalysisOutput.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first.get("loc", ()))
        raise SchemaValidationError(f"{location}: {first.get('msg')}") from exc


def output_as_dict(output: AnalysisOutput | dict) -> dict:
    if isinstance(output, AnalysisOutput):
        return output.model_dump()
    return dict(output)


validate_output = parse_output
