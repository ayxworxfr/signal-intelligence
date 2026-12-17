"""Deterministic signal filtering."""

from __future__ import annotations

from dataclasses import dataclass

from .engine import RuleSet, first_match


@dataclass
class FilterResult:
    status: str
    reason: str | None = None
    rule_id: str | None = None


def _combo_satisfied(values: dict[str, str], tag: str, combos: dict) -> bool:
    required = combos.get(tag)
    if not required:
        return True
    if isinstance(required, str):
        required = [required]
    if not isinstance(required, list):
        return True
    return any(values.get(str(other)) == "true" for other in required)


def filter_signal(
    text: str,
    ruleset: RuleSet,
    *,
    title: str | None = None,
    lang: str | None = None,
    tags: list[dict] | None = None,
    source_key: str | None = None,
) -> FilterResult:
    body = (text or "").strip()
    source = str(source_key or "").strip()
    tag_gate = ruleset.meta.get("tag_gate")
    source_overrides = (
        tag_gate.get("source_overrides")
        if isinstance(tag_gate, dict) and isinstance(tag_gate.get("source_overrides"), dict)
        else {}
    )
    source_override = source_overrides.get(source)
    by_lang = ruleset.meta.get("min_body_length_by_lang") or {}
    if isinstance(source_override, dict) and "min_body_length" in source_override:
        try:
            min_length = int(source_override["min_body_length"])
        except (TypeError, ValueError):
            min_length = int(ruleset.meta.get("min_body_length", 10))
    elif lang and isinstance(by_lang, dict) and lang in by_lang:
        min_length = int(by_lang[lang])
    else:
        min_length = int(ruleset.meta.get("min_body_length", 10))
    if not body:
        return FilterResult(status="rejected", reason="empty_body", rule_id="empty_body")
    if len(body) < min_length:
        return FilterResult(status="rejected", reason="body_too_short", rule_id="body_too_short")
    has_word = any(ch.isalnum() for ch in body)
    if not has_word:
        return FilterResult(status="rejected", reason="pure_noise", rule_id="pure_noise")
    applicable = ruleset.applicable(None)
    title_text = (title or "").strip()
    for rules_for_field, field_text in (
        ([rule for rule in applicable if rule.target == "title"], title_text),
        ([rule for rule in applicable if rule.target != "title"], body),
    ):
        if not field_text:
            continue
        match = first_match(rules_for_field, field_text)
        if match is not None:
            rule, _, _ = match
            return FilterResult(status="rejected", reason=rule.reason or rule.id, rule_id=rule.id)
    required_tags = [str(tag) for tag in (ruleset.meta.get("require_any_true_tag") or [])]
    if tags is None or not required_tags:
        return FilterResult(status="accepted")
    values = {str(row.get("tag")): str(row.get("value")) for row in tags}
    if not isinstance(tag_gate, dict):
        # Legacy rule sets without tag_gate keep the original any-true-tag gate.
        known = [values.get(tag) for tag in required_tags if values.get(tag) in {"true", "false"}]
        if known and not any(values.get(tag) == "true" for tag in required_tags):
            return FilterResult(
                status="rejected",
                reason="no_commercial_signal",
                rule_id="no_commercial_signal",
            )
        return FilterResult(status="accepted")
    overrides = tag_gate.get("overrides") if isinstance(tag_gate.get("overrides"), dict) else {}
    configured_min = overrides.get(source, tag_gate.get("default_min_true_tags", 1))
    required_all: list[str] = []
    if isinstance(source_override, dict):
        if "min_true_tags" in source_override:
            configured_min = source_override["min_true_tags"]
        elif "tag_gate" in source_override:
            configured_min = source_override["tag_gate"]
        raw_required = source_override.get("require_all", source_override.get("require_combo"))
        if isinstance(raw_required, str):
            raw_required = [raw_required]
        if isinstance(raw_required, list):
            required_all = [str(tag) for tag in raw_required]
    try:
        min_true_tags = int(configured_min)
    except (TypeError, ValueError):
        min_true_tags = 1
    if required_all and any(values.get(tag) != "true" for tag in required_all):
        return FilterResult(
            status="rejected",
            reason="weak_commercial_signal",
            rule_id="weak_commercial_signal",
        )
    if min_true_tags <= 0:
        return FilterResult(status="accepted")
    combos = tag_gate.get("require_combo") if isinstance(tag_gate.get("require_combo"), dict) else {}
    if isinstance(source_override, dict) and isinstance(source_override.get("require_combo_override"), dict):
        combos = source_override["require_combo_override"]
    true_count = 0
    for tag in required_tags:
        if values.get(tag) != "true":
            continue
        if not _combo_satisfied(values, tag, combos):
            continue
        true_count += 1
    if true_count < min_true_tags:
        return FilterResult(
            status="rejected",
            reason="weak_commercial_signal",
            rule_id="weak_commercial_signal",
        )
    return FilterResult(status="accepted")


apply_filters = filter_signal
