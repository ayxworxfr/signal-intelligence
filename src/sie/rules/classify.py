"""Versioned multi-label classification."""

from __future__ import annotations

from .engine import RuleSet


def classify_signal(text: str, lang: str, ruleset: RuleSet) -> list[str]:
    categories: set[str] = set()
    for rule in ruleset.applicable(lang):
        if not rule.categories:
            continue
        if any(compiled.search(text or "") for compiled in rule.compiled):
            categories.update(str(c) for c in rule.categories if c)
    if not categories:
        return ["other"]
    return sorted(categories)


classify = classify_signal
