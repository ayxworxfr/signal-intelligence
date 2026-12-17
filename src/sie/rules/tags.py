"""Ten business-behaviour tag evaluation."""

from __future__ import annotations

from typing import Any

from .engine import RuleSet, first_match

TAG_NAMES: tuple[str, ...] = (
    "pain_signal",
    "spending_signal",
    "purchase_intent",
    "supplier_seeking",
    "budget_evidence",
    "workaround_signal",
    "recurring_signal",
    "buyer_identifiable",
    "urgency_signal",
    "alternative_signal",
)


def evaluate_tags(text: str, lang: str, ruleset: RuleSet) -> list[dict[str, Any]]:
    """Return one row for each of the 10 tags, with evidence offsets where matched."""
    results: list[dict[str, Any]] = []
    for tag in TAG_NAMES:
        applicable = ruleset.applicable(lang, tag=tag)
        if not applicable:
            results.append(
                {
                    "tag": tag,
                    "value": "unknown",
                    "rule_id": "unavailable",
                    "evidence_offset": None,
                    "evidence_quote": None,
                }
            )
            continue
        match = first_match(applicable, text or "")
        if match is None:
            results.append(
                {
                    "tag": tag,
                    "value": "false",
                    "rule_id": "none",
                    "evidence_offset": None,
                    "evidence_quote": None,
                }
            )
            continue
        rule, offset, quote = match
        results.append(
            {
                "tag": tag,
                "value": "true" if rule.value != "false" else "false",
                "rule_id": rule.id,
                "evidence_offset": offset,
                "evidence_quote": quote,
            }
        )
    return results


def tags_by_name(tags: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {row["tag"]: row for row in tags}


extract_tags = evaluate_tags
