"""Per-source quality metrics and Markdown rendering."""

from __future__ import annotations

from typing import Any

from ..repositories import reporting as reporting_repo


def build_source_quality(conn) -> list[dict[str, Any]]:
    return reporting_repo.source_quality_rows(conn)


def render_source_quality_markdown(rows: list[dict[str, Any]]) -> str:
    lines = [
        "## 来源质量",
        "",
        "| 来源 | 运行 | 成功率 | 拉取 | 新增 | 重复 | 有效信号 | E0/E1/E2/E3 | 有效商业信号比例 | E2+ 占比 |",
        "|---|---:|---:|---:|---:|---:|---:|---|---:|---:|",
    ]
    for row in rows:
        grades = row["grade_distribution"]
        lines.append(
            "| {key} | {runs} | {rate:.0%} | {fetched} | {inserted} | {duplicate} | {accepted} | "
            "{e0}/{e1}/{e2}/{e3} | {ratio:.0%} | {e2_ratio:.0%} |".format(
                key=row["source_key"],
                runs=row["runs"],
                rate=row["success_rate"],
                fetched=row["fetched"],
                inserted=row["inserted"],
                duplicate=row["duplicate"],
                accepted=row["accepted_signals"],
                e0=grades.get("E0", 0),
                e1=grades.get("E1", 0),
                e2=grades.get("E2", 0),
                e3=grades.get("E3", 0),
                ratio=row["effective_commercial_ratio"],
                e2_ratio=row["e2_plus_ratio"],
            )
        )
    if not rows:
        lines.append("| （无来源） | 0 | 0% | 0 | 0 | 0 | 0 | 0/0/0/0 | 0% | 0% |")
    return "\n".join(lines)


source_quality = build_source_quality
