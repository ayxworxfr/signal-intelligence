"""Daily explainer digest for content-only (route=content) analyses."""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from ..clock import Clock, to_iso
from ..repositories import bundles as bundles_repo
from ..repositories import signals as signals_repo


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


def generate_explainer_report(conn, *, clock: Clock, settings=None) -> str:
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
    for index, row in enumerate(rows, start=1):
        summary = _finding_summary(row["output_json"])
        lines.append(f"## {index}. {summary}")
        lines.append("")
        source_lines = _member_sources(conn, int(row["bundle_id"]))
        if source_lines:
            lines.extend(source_lines)
        else:
            lines.append("- 原文：未找到关联信号")
        lines.append("")
    return "\n".join(lines)


explainer_report = generate_explainer_report
