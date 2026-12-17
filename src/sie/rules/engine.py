"""YAML rule loading and regex matching."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

from ..errors import ConfigError


@dataclass
class Rule:
    id: str
    pattern: str
    lang: str = "any"
    tag: str | None = None
    value: str = "true"
    reason: str | None = None
    categories: list[str] = field(default_factory=list)
    kind: str | None = None
    patterns: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    compiled: list[re.Pattern[str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        patterns = self.patterns or ([self.pattern] if self.pattern else [])
        flags = re.IGNORECASE if self.lang == "en" else 0
        try:
            self.compiled = [re.compile(p, flags) for p in patterns]
        except re.error as exc:
            raise ConfigError(f"invalid regex in rule {self.id!r}: {exc}") from exc


@dataclass
class RuleSet:
    version: str
    rules: list[Rule]
    path: Path | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def applicable(self, lang: str | None, *, tag: str | None = None, kind: str | None = None) -> list[Rule]:
        result: list[Rule] = []
        effective_lang = lang or "und"
        for rule in self.rules:
            if tag is not None and rule.tag != tag:
                continue
            if kind is not None and rule.kind != kind:
                continue
            if rule.lang in {effective_lang, "any"}:
                result.append(rule)
        return result


_CACHE: dict[Path, tuple[int, int, RuleSet]] = {}


def load_yaml(path: Path | str, *, force: bool = False) -> Any:
    file_path = Path(path)
    if not file_path.exists():
        raise ConfigError(f"rules file not found: {file_path}")
    try:
        return yaml.safe_load(file_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {file_path}: {exc}") from exc


def load_rules(path: Path | str, *, force: bool = False) -> RuleSet:
    file_path = Path(path).resolve()
    stat = file_path.stat() if file_path.exists() else None
    cache_key = (stat.st_mtime_ns, stat.st_size) if stat is not None else (0, 0)
    if not force and file_path in _CACHE:
        cached_stat, cached_size, cached_rules = _CACHE[file_path]
        if (cached_stat, cached_size) == cache_key:
            return cached_rules
    data = load_yaml(file_path)
    if isinstance(data, list):
        version = file_path.stem
        rules_data = data
        meta: dict[str, Any] = {}
    elif isinstance(data, dict):
        version = str(data.get("version") or file_path.stem)
        rules_data = data.get("rules") or []
        meta = {k: v for k, v in data.items() if k not in {"version", "rules"}}
    else:
        raise ConfigError(f"rules file {file_path} must contain a list or mapping")
    rules: list[Rule] = []
    for index, item in enumerate(rules_data):
        if not isinstance(item, dict):
            raise ConfigError(f"rule #{index} in {file_path} must be a mapping")
        rule_id = str(item.get("id") or f"{file_path.stem}-{index}")
        pattern = item.get("pattern")
        patterns = item.get("patterns") or []
        if not pattern and not patterns:
            raise ConfigError(f"rule {rule_id!r} is missing pattern/patterns")
        rules.append(
            Rule(
                id=rule_id,
                pattern=str(pattern) if pattern is not None else "",
                lang=str(item.get("lang") or "any"),
                tag=item.get("tag"),
                value=str(item.get("value") or "true"),
                reason=item.get("reason"),
                categories=list(item.get("categories") or []),
                kind=item.get("kind"),
                patterns=[str(p) for p in patterns] if isinstance(patterns, list) else [str(patterns)],
                raw=item,
            )
        )
    ruleset = RuleSet(version=version, rules=rules, path=file_path, meta=meta)
    if stat is not None:
        _CACHE[file_path] = (stat.st_mtime_ns, stat.st_size, ruleset)
    return ruleset


def first_match(rules: Iterable[Rule], text: str) -> tuple[Rule, int, str] | None:
    for rule in rules:
        for compiled in rule.compiled:
            match = compiled.search(text)
            if match:
                return rule, match.start(), text[match.start() : match.end()]
    return None


def split_sentences(text: str) -> list[str]:
    parts: list[str] = []
    for line in (text or "").splitlines():
        for part in re.split(r"(?<=[.!?。！？])\s*", line):
            if part.strip():
                parts.append(part)
    return parts
