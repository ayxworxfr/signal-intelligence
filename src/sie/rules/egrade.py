"""Deterministic E0–E3 evidence grade derivation from tags."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

LEVEL_TAGS: dict[int, tuple[str, ...]] = {
    3: ("budget_evidence", "supplier_seeking"),
    2: ("spending_signal", "workaround_signal"),
    1: ("pain_signal",),
}
GRADE_NAMES = {0: "E0", 1: "E1", 2: "E2", 3: "E3"}


@dataclass
class EGradeResult:
    e_grade: str
    e_grade_reason: str
    needs_review: bool = False
    unknown_tags: list[str] = field(default_factory=list)


def derive_egrade(tags: list[dict[str, Any]]) -> EGradeResult:
    values = {row["tag"]: row["value"] for row in tags}
    confirmed_level = 0
    hit_tags: list[str] = []
    for level in (3, 2, 1):
        hits = [tag for tag in LEVEL_TAGS[level] if values.get(tag) == "true"]
        if hits:
            confirmed_level = level
            hit_tags = hits
            break
    unknown_higher: list[str] = []
    for level in range(3, confirmed_level, -1):
        for tag in LEVEL_TAGS[level]:
            if values.get(tag) == "unknown":
                unknown_higher.append(tag)
    if hit_tags:
        reason = "命中标签: " + ", ".join(sorted(hit_tags))
    else:
        reason = "未命中升级标签"
    if unknown_higher:
        unknown_higher = sorted(set(unknown_higher))
        reason = f"{reason}; 高等级标签无法判断: {', '.join(unknown_higher)}"
        return EGradeResult(
            e_grade=GRADE_NAMES[confirmed_level],
            e_grade_reason=reason,
            needs_review=True,
            unknown_tags=unknown_higher,
        )
    return EGradeResult(e_grade=GRADE_NAMES[confirmed_level], e_grade_reason=reason)


e_grade_from_tags = derive_egrade
derive_e_grade = derive_egrade


def max_e_grade(grades: list[str]) -> str:
    numeric = [int(g[-1]) if g and g.startswith("E") else 0 for g in grades]
    return f"E{max(numeric) if numeric else 0}"
