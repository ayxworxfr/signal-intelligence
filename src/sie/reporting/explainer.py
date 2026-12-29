"""Daily explainer digest for content-only (route=content) analyses."""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from ..clock import Clock, to_iso
from ..errors import ConfigError
from ..repositories import bundles as bundles_repo
from ..repositories import signals as signals_repo
from ..scoring import grade_number

DEFAULT_EXPLAINER_LIMIT = 5
SUMMARY_LIMIT = 120
PREFERRED_BODY_MIN = 2500
PREFERRED_BODY_MAX = 12000


def _day_window(clock: Clock, settings) -> tuple[str, str]:
    tz_name = str(getattr(settings, "display_tz", "Asia/Shanghai") or "Asia/Shanghai")
    tz = ZoneInfo(tz_name)
    local_now = clock.now().astimezone(tz)
    start_local = datetime.combine(local_now.date(), time.min, tzinfo=tz)
    end_local = start_local + timedelta(days=1)
    return to_iso(start_local), to_iso(end_local)


def _finding_summary(output_json: str) -> str:
    try:
        output = json.loads(output_json or "{}")
    except (json.JSONDecodeError, TypeError):
        output = {}
    if not isinstance(output, dict):
        output = {}
    summary = " ".join(str(output.get("finding_summary") or "").split())
    return summary or "（无摘要）"


def _clip_summary(text: str, limit: int = SUMMARY_LIMIT) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[:limit].rstrip() + "…"


def _member_sources(conn, bundle_id: int) -> list[str]:
    lines: list[str] = []
    seen: set[str] = set()
    for signal_id in bundles_repo.get_members(conn, int(bundle_id)):
        signal = signals_repo.get_normalized(conn, signal_id)
        if not signal:
            continue
        title = " ".join(str(signal.get("title") or "").split()) or "未命名原文"
        url = str(signal.get("source_url") or "").strip()
        key = url or title
        if key in seen:
            continue
        seen.add(key)
        source_key = str(signal.get("source_key") or "")
        if url:
            lines.append(f"- 原文：[{title}]({url})" + (f"（{source_key}）" if source_key else ""))
        else:
            lines.append(f"- 原文：{title}" + (f"（{source_key}）" if source_key else ""))
    return lines


def _folded_line(conn, bundle_id: int) -> str:
    for signal_id in bundles_repo.get_members(conn, int(bundle_id)):
        signal = signals_repo.get_normalized(conn, signal_id)
        if not signal:
            continue
        title = " ".join(str(signal.get("title") or "").split()) or "未命名原文"
        url = str(signal.get("source_url") or "").strip()
        source_key = str(signal.get("source_key") or "")
        suffix = f"（{source_key}）" if source_key else ""
        if url:
            return f"- [{title}]({url}){suffix}"
        return f"- {title}{suffix}"
    return "- 未命名原文"


def _bundle_metrics(conn, bundle_id: int) -> dict[str, object]:
    row = conn.execute(
        """
        SELECT COALESCE(b.max_e_grade, 'E0') AS e_grade,
               COUNT(DISTINCT r.source_id) AS source_count,
               COALESCE(SUM(LENGTH(COALESCE(n.body, ''))), 0) AS body_length
        FROM signal_bundles b
        LEFT JOIN bundle_members bm ON bm.bundle_id = b.id
        LEFT JOIN normalized_signals n ON n.id = bm.signal_id
        LEFT JOIN raw_signals r ON r.id = n.raw_id
        WHERE b.id = ?
        GROUP BY b.id
        """,
        (int(bundle_id),),
    ).fetchone()
    if row is None:
        return {"e_grade": "E0", "source_count": 0, "body_length": 0}
    return {
        "e_grade": str(row["e_grade"] or "E0"),
        "source_count": int(row["source_count"] or 0),
        "body_length": int(row["body_length"] or 0),
    }


def sort_explainer_items(items: list[dict]) -> list[dict]:
    """Deterministic explainer ordering without extra DB or model calls."""

    def sort_key(item: dict) -> tuple:
        body_length = int(item.get("body_length") or 0)
        preferred_length = (
            0 if PREFERRED_BODY_MIN <= body_length <= PREFERRED_BODY_MAX else 1
        )
        return (
            -int(item.get("source_count") or 0),
            preferred_length,
            -grade_number(str(item.get("e_grade") or "E0")),
            str(item.get("create_time") or ""),
            int(item.get("analysis_id") or item.get("id") or 0),
        )

    return sorted(items, key=sort_key)


def generate_explainer_report(
    conn,
    *,
    clock: Clock,
    settings=None,
    limit: int = DEFAULT_EXPLAINER_LIMIT,
) -> str:
    if limit < 0:
        raise ConfigError("limit must be >= 0")
    start_iso, end_iso = _day_window(clock, settings)
    rows = conn.execute(
        """
        SELECT id, bundle_id, output_json, create_time
        FROM analyses
        WHERE review_status = 'verified'
          AND review_reason = 'explainer'
          AND create_time >= ? AND create_time < ?
        ORDER BY create_time, id
        """,
        (start_iso, end_iso),
    ).fetchall()
    local_now = clock.now().astimezone(
        ZoneInfo(str(getattr(settings, "display_tz", "Asia/Shanghai") or "Asia/Shanghai"))
    )
    lines = [f"# SIE Explainer 摘要 {local_now.date().isoformat()}", ""]
    if not rows:
        lines.append("今日暂无 explainer 类分析。")
        lines.append("")
        return "\n".join(lines)

    items: list[dict] = []
    for row in rows:
        bundle_id = int(row["bundle_id"])
        items.append(
            {
                "analysis_id": int(row["id"]),
                "bundle_id": bundle_id,
                "summary": _finding_summary(row["output_json"]),
                "create_time": str(row["create_time"] or ""),
                **_bundle_metrics(conn, bundle_id),
            }
        )
    items = sort_explainer_items(items)
    expanded = items[:limit]
    folded = items[limit:]

    if folded:
        lines.append(f"今日 explainer {len(items)} 条，展开 {len(expanded)} 条，其余折叠")
    else:
        lines.append(f"今日 explainer {len(items)} 条，展开 {len(expanded)} 条")
    lines.append("")

    for index, item in enumerate(expanded, start=1):
        lines.append(f"## {index}. {_clip_summary(item['summary'])}")
        lines.append("")
        source_lines = _member_sources(conn, int(item["bundle_id"]))
        if source_lines:
            lines.extend(source_lines)
        else:
            lines.append("- 原文：未找到关联信号")
        lines.append("")

    if folded:
        lines.append("## 其余折叠")
        lines.append("")
        for item in folded:
            lines.append(_folded_line(conn, int(item["bundle_id"])))
        lines.append("")
    return "\n".join(lines)


explainer_report = generate_explainer_report
