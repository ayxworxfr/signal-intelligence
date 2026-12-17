"""Rule file loading helpers keyed to the project's rules directory."""

from __future__ import annotations

from pathlib import Path

from .engine import RuleSet, load_rules


def load_all_rules(rules_dir: Path | str) -> dict[str, RuleSet]:
    base = Path(rules_dir)
    return {
        "tags": load_rules(base / "tags.yaml"),
        "filters": load_rules(base / "filters.yaml"),
        "classification": load_rules(base / "classification.yaml"),
        "routing": load_rules(base / "routing.yaml"),
    }
