"""Deterministic signal filtering."""

from __future__ import annotations

from dataclasses import dataclass

from .engine import RuleSet, first_match


@dataclass
class FilterResult:
    status: str
    reason: str | None = None
    rule_id: str | None = None


def filter_signal(text: str, ruleset: RuleSet) -> FilterResult:
    body = (text or "").strip()
    min_length = int(ruleset.meta.get("min_body_length", 10))
    if not body:
        return FilterResult(status="rejected", reason="empty_body", rule_id="empty_body")
    if len(body) < min_length:
        return FilterResult(status="rejected", reason="body_too_short", rule_id="body_too_short")
    has_word = any(ch.isalnum() for ch in body)
    if not has_word:
        return FilterResult(status="rejected", reason="pure_noise", rule_id="pure_noise")
    applicable = ruleset.applicable(None)
    match = first_match(applicable, body)
    if match is not None:
        rule, _, _ = match
        return FilterResult(status="rejected", reason=rule.reason or rule.id, rule_id=rule.id)
    return FilterResult(status="accepted")


apply_filters = filter_signal
