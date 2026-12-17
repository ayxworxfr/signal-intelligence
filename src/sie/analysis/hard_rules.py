"""Non-negotiable output rules that run before evidence verification."""

from __future__ import annotations

import json
import re
from typing import Any

from .schema import AnalysisOutput, SchemaValidationError, output_as_dict, parse_output

FORBIDDEN_FIELDS = frozenset({"evidence_grade", "opportunity_score", "validation_grade"})

_CURRENCY_RE = re.compile(r"[$€£¥￥]\s?\d[\d,.]*")
_UNIT_AMOUNT_RE = re.compile(
    r"(?i)\b\d[\d,.]*\s*(?:usd|dollars?|eur|euros?|gbp|rmb|cny|yuan|元|万元|美元|人民币|块)\b"
)
_BUDGET_WORD_NUM_RE = re.compile(
    r"(?i)(?:预算|budget|spend(?:ing)?|spent|cost|pay|paid|price|金额|费用|报价)"
    r"[^。.!?\n]{0,16}\d[\d,.]*"
    r"|\d[\d,.]*[^。.!?\n]{0,16}(?:预算|budget|金额|费用)"
)


class HardRuleError(ValueError):
    """Raised when an output violates a hard rule."""


def find_forbidden_fields(value: Any, path: str = "$") -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}"
            if key in FORBIDDEN_FIELDS:
                found.append(child_path)
            found.extend(find_forbidden_fields(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.extend(find_forbidden_fields(child, f"{path}[{index}]"))
    return found


def contains_money_or_budget_number(text: str) -> bool:
    if not text:
        return False
    return bool(
        _CURRENCY_RE.search(text)
        or _UNIT_AMOUNT_RE.search(text)
        or _BUDGET_WORD_NUM_RE.search(text)
    )


def check_hard_rules(
    raw_or_model: str | dict | AnalysisOutput,
    *,
    author_count: int | None = None,
    parsed: AnalysisOutput | None = None,
) -> list[str]:
    """Return a list of hard-rule violations (empty when valid)."""
    violations: list[str] = []
    raw_dict: Any
    if isinstance(raw_or_model, str):
        try:
            raw_dict = json.loads(raw_or_model)
        except json.JSONDecodeError as exc:
            return [f"output is not valid JSON: {exc.msg}"]
    elif isinstance(raw_or_model, AnalysisOutput):
        raw_dict = raw_or_model.model_dump()
    else:
        raw_dict = raw_or_model
    for path in find_forbidden_fields(raw_dict):
        violations.append(f"forbidden field present: {path}")

    try:
        output = parsed or (raw_or_model if isinstance(raw_or_model, AnalysisOutput) else parse_output(raw_dict))
    except SchemaValidationError as exc:
        violations.append(str(exc))
        return violations

    for index, inference in enumerate(output.inferences):
        if contains_money_or_budget_number(inference.statement):
            violations.append(f"inferences[{index}] contains an amount or budget number")

    if author_count is not None and author_count < 2 and output.analysis_confidence == "high":
        violations.append("analysis_confidence cannot be high with fewer than 2 independent authors")
    return violations


def enforce_hard_rules(
    raw_or_model: str | dict | AnalysisOutput,
    *,
    author_count: int | None = None,
    parsed: AnalysisOutput | None = None,
) -> AnalysisOutput:
    violations = check_hard_rules(raw_or_model, author_count=author_count, parsed=parsed)
    if violations:
        raise HardRuleError("; ".join(violations[:3]))
    if parsed is not None:
        return parsed
    if isinstance(raw_or_model, AnalysisOutput):
        return raw_or_model
    return parse_output(output_as_dict(raw_or_model) if isinstance(raw_or_model, dict) else raw_or_model)


validate_hard_rules = enforce_hard_rules
