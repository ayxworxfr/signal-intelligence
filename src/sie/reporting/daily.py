"""Brief daily operational report."""

from __future__ import annotations

from datetime import timedelta

from ..clock import Clock, to_iso
from ..repositories import reporting as reporting_repo
from .health import check_health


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
        "",
        "## 健康状态",
        "",
    ]
    if health.ok:
        lines.append("正常")
    else:
        for issue in health.issues:
            lines.append(f"- {issue.message}")
    lines.append("")
    return "\n".join(lines)


daily_report = generate_daily_report
