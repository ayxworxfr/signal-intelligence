"""Fast-track routing rules (five deterministic signal classes)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .rules.engine import RuleSet, load_rules, split_sentences


@dataclass
class FastTrackResult:
    rule_id: str
    kind: str
    sentence: str


def load_routing_rules(path: Path | str | None = None) -> RuleSet:
    if path is None:
        path = Path(__file__).resolve().parents[2] / "rules" / "routing.yaml"
    return load_rules(path)


def match_fast_track(
    body: str,
    lang: str,
    ruleset: RuleSet | None = None,
) -> FastTrackResult | None:
    rules = ruleset or load_routing_rules()
    sentences = split_sentences(body or "")
    if not sentences:
        return None
    for rule in rules.applicable(lang, kind=None):
        if rule.kind is None:
            continue
        for sentence in sentences:
            if rule.compiled and all(compiled.search(sentence) for compiled in rule.compiled):
                return FastTrackResult(rule_id=rule.id, kind=str(rule.kind), sentence=sentence)
    return None


def is_fast_track(body: str, lang: str, ruleset: RuleSet | None = None) -> bool:
    return match_fast_track(body, lang, ruleset) is not None


fast_track_match = match_fast_track
detect_fast_track = match_fast_track
