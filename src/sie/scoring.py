"""Priority, display, and bundle-window score formulas."""

from __future__ import annotations

from .rules.egrade import max_e_grade

DISPLAY_SCORE_VERSION = "display-v1"
BUNDLE_ALGORITHM_VERSION = "bundle-v1"
BASE_GRADE_SCORE = {"E0": 20, "E1": 40, "E2": 60, "E3": 80}


def grade_number(e_grade: str) -> int:
    try:
        return int(str(e_grade).upper().lstrip("E"))
    except ValueError:
        return 0


def compute_priority_key(
    e_grade: str,
    bundle_type: str | bool,
    author_count: int,
    days_since: int,
) -> int:
    single = bundle_type is True or str(bundle_type).lower() == "single"
    try:
        authors = int(author_count)
    except (TypeError, ValueError):
        authors = 0
    try:
        days = int(days_since)
    except (TypeError, ValueError):
        days = 0
    days = max(0, min(days, 999))
    return (
        grade_number(e_grade) * 1_000_000
        + (100_000 if single else 0)
        + min(max(authors, 0), 99) * 1_000
        + (999 - days)
    )


priority_key = compute_priority_key


def compute_display_score(
    e_grade: str,
    author_count: int,
    source_count: int,
    missing_time: bool = False,
    missing_link: bool = False,
) -> int:
    base = BASE_GRADE_SCORE.get(str(e_grade).upper(), BASE_GRADE_SCORE["E0"])
    authors = max(0, int(author_count or 0))
    sources = max(0, int(source_count or 0))
    score = base + min(20, 2 * authors)
    if sources >= 2:
        score += 5
    if missing_time or missing_link:
        score -= 10
    return max(0, min(100, score))


display_score = compute_display_score
max_bundle_grade = max_e_grade


def grade_from_rank(rank: int) -> str:
    return f"E{max(0, min(3, int(rank)))}"
