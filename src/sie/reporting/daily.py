"""Brief daily operational report."""

from __future__ import annotations

from datetime import timedelta

from ..clock import Clock, to_iso
from ..repositories import reporting as reporting_repo
from ..scoring import compute_display_score
from .health import check_health
from .weekly import _bundle_missing_flags, _signal_links


def _clip_summary(text: str, limit: int = 80) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _first_citation_url(conn, candidate: dict) -> str | None:
    output = candidate.get("output") or {}
    links = _signal_links(conn, int(candidate["bundle_id"]))
    for fact in output.get("facts") or []:
        if not isinstance(fact, dict):
            continue
        for evidence in fact.get("evidence") or []:
            if not isinstance(evidence, dict):
                continue
            sid = evidence.get("signal_id")
            if isinstance(sid, int) and not isinstance(sid, bool):
                url = (links.get(sid) or {}).get("url")
                if url:
                    return str(url)
    for link in links.values():
        url = link.get("url")
        if url:
            return str(url)
    return None


def _top_opportunity_lines(conn, *, clock: Clock, pending_jobs: int) -> list[str]:
    now = clock.now()
    since = to_iso(now - timedelta(hours=24))
    end = to_iso(now + timedelta(seconds=1))
    rows = reporting_repo.weekly_candidate_rows(conn, since, end)
    scored: list[tuple[int, int, int, dict]] = []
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
        scored.append(
            (
                display,
                int(opp_score) if opp_score is not None else -1,
                int(row["opportunity_id"]),
                row,
            )
        )
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
    lines = ["## 今日机会 Top 3", ""]
    selected = scored[:3]
    if not selected:
        lines.append(f"今日暂无通过回验的机会（待分析 {pending_jobs} 个包）")
        return lines
    for index, (display, _, _, row) in enumerate(selected, start=1):
        output = row.get("output") or {}
        title = " ".join(str(row.get("title") or "未命名机会").split())
        summary = _clip_summary(row.get("summary") or output.get("finding_summary") or "")
        summary = summary or "（无摘要）"
        url = _first_citation_url(conn, row)
        citation = f"[原文]({url})" if url else "无引用链接"
        lines.append(f"{index}. **{title}**（展示分 {display}）")
        lines.append(f"   {summary}；{citation}")
    return lines


def generate_daily_report(conn, *, clock: Clock, settings=None) -> str:
    since = to_iso(clock.now() - timedelta(hours=24))
    counts = reporting_repo.daily_counts(conn, since)
    usage = reporting_repo.usage_summary_between(conn, since, to_iso(clock.now()))
    health = check_health(conn, clock)
    lines = [
        f"# SIE 日报 {clock.today_cst()}",
        "",
        f"- 新增原始信号：{counts['raw_signals']}",
        f"- 新增标准化信号：{counts['normalized_signals']}",
        f"- 新增处理结果：{counts['processing_results']}",
        f"- 新增分析包：{counts['signal_bundles']}",
        f"- 新增分析：{counts['analyses']}",
        f"- 待分析任务：{counts['pending_jobs']}",
        f"- 模型调用：{usage['calls']} 次，费用 ${float(usage['cost_usd']):.4f}",
    ]
    lines.append("")
    lines.extend(_top_opportunity_lines(conn, clock=clock, pending_jobs=int(counts["pending_jobs"])))
    lines.extend(["", "## 健康状态", ""])
    if health.ok:
        lines.append("正常")
    else:
        for issue in health.issues:
            lines.append(f"- {issue.message}")
    lines.append("")
    return "\n".join(lines)


daily_report = generate_daily_report
