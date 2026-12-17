"""Weekly evidence-backed opportunity report."""

from __future__ import annotations

import json
import re
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ..clock import Clock, parse_iso, to_iso
from ..errors import ConfigError
from ..repositories import bundles as bundles_repo
from ..repositories import reporting as reporting_repo
from ..repositories import signals as signals_repo
from ..scoring import compute_display_score
from .source_quality import build_source_quality, render_source_quality_markdown

_WEEK_RE = re.compile(r"^(\d{4})-W(\d{2})$")


def week_window(week: str | None, clock: Clock, tz_name: str = "Asia/Shanghai") -> tuple[str, str, str]:
    tz = ZoneInfo(tz_name)
    if week:
        match = _WEEK_RE.match(week)
        if not match:
            raise ConfigError("week must look like YYYY-Www")
        iso_year, iso_week = int(match.group(1)), int(match.group(2))
        try:
            monday = datetime.fromisocalendar(iso_year, iso_week, 1).date()
        except ValueError as exc:
            raise ConfigError(f"invalid ISO week: {week}") from exc
    else:
        local_now = clock.now().astimezone(tz)
        iso = local_now.date().isocalendar()
        monday = datetime.fromisocalendar(iso.year, iso.week, 1).date()
        week = f"{iso.year}-W{iso.week:02d}"
    start_local = datetime.combine(monday, time.min, tzinfo=tz)
    end_local = start_local + timedelta(days=7)
    start_iso = to_iso(start_local)
    end_iso = to_iso(end_local)
    return start_iso, end_iso, week or ""


def _bundle_missing_flags(conn, bundle_id: int) -> tuple[bool, bool]:
    member_ids = bundles_repo.get_members(conn, bundle_id)
    missing_time = False
    missing_link = False
    for sid in member_ids:
        row = conn.execute(
            "SELECT published_at, source_url FROM normalized_signals WHERE id = ?", (sid,)
        ).fetchone()
        if row is None:
            continue
        if not row["published_at"]:
            missing_time = True
        if not row["source_url"]:
            missing_link = True
    return missing_time, missing_link


def _signal_links(conn, bundle_id: int) -> dict[int, dict[str, Any]]:
    links: dict[int, dict[str, Any]] = {}
    for sid in bundles_repo.get_members(conn, bundle_id):
        signal = signals_repo.get_normalized(conn, sid)
        if signal:
            links[sid] = {
                "url": signal.get("source_url"),
                "title": signal.get("title"),
                "source_key": signal.get("source_key"),
            }
    return links


def _render_candidate(
    conn,
    candidate: dict[str, Any],
    display_score_value: int,
    index: int,
) -> str:
    output = candidate.get("output") or {}
    lines: list[str] = []
    title = candidate.get("title") or "未命名机会"
    lines.append(f"### {index}. {title}")
    summary = candidate.get("summary") or output.get("finding_summary") or ""
    if summary:
        lines.append("")
        lines.append(summary)
    opp_score = candidate.get("opportunity_score")
    scored_dims = candidate.get("scored_dims")
    lines.append("")
    lines.append(
        f"- 展示分：{display_score_value}；机会分：{opp_score if opp_score is not None else '未评分'}"
        f"（4 项中 {scored_dims if scored_dims is not None else 0} 项有依据）"
    )
    lines.append(f"- 状态：{candidate.get('status')}；V 等级：{candidate.get('v_grade')}")

    segments = candidate.get("buyer_segments") or []
    if segments:
        lines.append(f"- 买家线索：{', '.join(str(s) for s in segments)}")
    elif output.get("buyer_segments"):
        names = [str(seg.get("segment")) for seg in output["buyer_segments"] if isinstance(seg, dict) and seg.get("segment")]
        if names:
            lines.append(f"- 买家线索：{', '.join(names)}")

    links = _signal_links(conn, int(candidate["bundle_id"]))
    facts = output.get("facts") or []
    if facts:
        lines.append("")
        lines.append("**事实与证据**")
        for fact in facts:
            if not isinstance(fact, dict):
                continue
            lines.append("")
            lines.append(f"- {fact.get('statement', '')}")
            for evidence in fact.get("evidence") or []:
                if not isinstance(evidence, dict):
                    continue
                sid = evidence.get("signal_id")
                quote = str(evidence.get("quote") or "")
                link = links.get(int(sid)) if isinstance(sid, int) else None
                url = link.get("url") if link else None
                source_key = link.get("source_key") if link else None
                if url:
                    ref = f"[{source_key or '原文'}]({url})"
                else:
                    ref = f"signal {sid}"
                lines.append(f"  - 引用：\"{quote}\"（signal {sid}，{ref}）")

    unknowns = output.get("unknowns") or []
    if unknowns:
        lines.append("")
        lines.append("**未知项**")
        for item in unknowns:
            lines.append(f"- {item}")

    validations = output.get("recommended_validation") or []
    if validations:
        lines.append("")
        lines.append("**建议验证**")
        for item in validations:
            lines.append(f"- {item}")
    return "\n".join(lines)


def generate_weekly_report(
    conn,
    *,
    clock: Clock,
    settings: Any = None,
    week: str | None = None,
) -> str:
    tz_name = getattr(settings, "display_tz", "Asia/Shanghai") if settings is not None else "Asia/Shanghai"
    start_iso, end_iso, resolved_week = week_window(week, clock, tz_name)
    rows = reporting_repo.weekly_candidate_rows(conn, start_iso, end_iso)
    scored: list[tuple[int, int, int, dict[str, Any]]] = []
    for row in rows:
        missing_time, missing_link = _bundle_missing_flags(conn, int(row["bundle_id"]))
        display = compute_display_score(
            str(row.get("max_e_grade") or "E0"),
            int(row.get("author_count") or 0),
            int(row.get("source_count") or 0),
            missing_time=missing_time,
            missing_link=missing_link,
        )
        opp_score = row.get("opportunity_score")
        scored.append((display, int(opp_score) if opp_score is not None else -1, int(row["opportunity_id"]), row))
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
    selected = scored[:8]

    lines: list[str] = [f"# SIE 周报 {resolved_week}", ""]
    lines.append(f"时间窗（UTC）：{start_iso} 至 {end_iso}")
    lines.append("")
    if not selected:
        lines.append("本周暂无满足证据标准的候选机会。")
    else:
        for index, (display, _, _, row) in enumerate(selected, start=1):
            lines.append(_render_candidate(conn, row, display, index))
            lines.append("")

    quality_rows = build_source_quality(conn)
    lines.append(render_source_quality_markdown(quality_rows))
    lines.append("")
    usage = reporting_repo.usage_summary_between(conn, start_iso, end_iso)
    ops = reporting_repo.operations_summary_between(conn, start_iso, end_iso)
    lines.extend(
        [
            "## 本周运转",
            "",
            f"- 待分析包：{ops['pending_jobs']} 个",
            f"- 回验未通过：{ops['needs_review']} 个",
            f"- 模型调用：{usage['calls']} 次，费用 ${float(usage['cost_usd']):.4f}",
            "",
        ]
    )
    lines.extend(
        [
            "## 成本摘要",
            "",
            f"- 模型调用：{usage['calls']} 次（计费 {usage['billable_calls']} 次，缓存命中 {usage['cache_hits']} 次）",
            f"- Token：输入 {usage['prompt_tokens']}，输出 {usage['completion_tokens']}",
            f"- 估算费用：${float(usage['cost_usd']):.4f}",
            "",
        ]
    )
    return "\n".join(lines)


weekly_report = generate_weekly_report
