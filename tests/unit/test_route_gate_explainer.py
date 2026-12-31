from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
import yaml

from conftest import insert_hn_raw, make_source, valid_model_output
from sie.analysis.runner import run_analysis_queue
from sie.bundling import build_bundles
from sie.errors import ConfigError
from sie.gateway.client import GatewayResult
from sie.process import run_process
from sie.repositories import analyses as analyses_repo
from sie.repositories import bundles as bundles_repo
from sie.repositories import jobs as jobs_repo
from sie.repositories import opportunities as opp_repo
from sie.repositories import signals as signals_repo
from sie.repositories import sources as sources_repo
from sie.reporting.explainer import generate_explainer_report, sort_explainer_items

ROOT = Path(__file__).resolve().parents[2]
COMMERCIAL_BODY = (
    "Our team pays $400 a month for a spreadsheet subscription to track customer orders every week, "
    "and the entries are often wrong."
)


class _FakeGateway:
    def __init__(self, output: dict) -> None:
        self.output = output

    def complete_json(self, **kwargs):
        return GatewayResult(ok=True, content=json.dumps(self.output), cached=False)

    def close(self):
        pass


def _output_for(signal_id: int, body: str, bundle_id: int, *, summary: str) -> dict:
    quote = body[: min(120, len(body))]
    output = valid_model_output(signal_id, quote=quote)
    output["bundle_id"] = str(bundle_id)
    output["finding_summary"] = summary
    output["buyer_segments"][0]["evidence"][0]["quote"] = quote
    output["facts"][0]["evidence"][0]["quote"] = quote
    output["commercial_evidence"]["spending"][0]["quote"] = quote
    return output


def _run_single(conn, clock, settings, *, key: str, kind: str, route: str, summary: str):
    source = make_source(conn, clock, key=key, kind=kind, route=route)
    insert_hn_raw(conn, clock, source["id"], external_id="1", body=COMMERCIAL_BODY)
    run_process(conn, clock=clock, settings=settings, limit=10)
    build_bundles(conn, clock=clock, settings=settings)
    job = jobs_repo.list_jobs(conn, "pending")[0]
    signal_id = conn.execute("SELECT id FROM normalized_signals ORDER BY id LIMIT 1").fetchone()[0]
    output = _output_for(int(signal_id), COMMERCIAL_BODY, int(job["bundle_id"]), summary=summary)
    stats = run_analysis_queue(
        conn,
        settings=settings,
        clock=clock,
        limit=5,
        gateway=_FakeGateway(output),
    )
    return stats, signal_id, job


def test_content_only_bundle_creates_explainer_not_opportunity(conn, clock, settings):
    stats, _, _ = _run_single(
        conn, clock, settings, key="huxiu_rss", kind="feed", route="content", summary="Explain why now"
    )
    assert stats.succeeded == 1
    assert opp_repo.list_opportunities(conn) == []
    analysis = analyses_repo.list_analyses(conn)[0]
    assert analysis["review_status"] == "verified"
    assert analysis["review_reason"] == "explainer"
    assert len(analyses_repo.list_evidence_for_analysis(conn, analysis["id"])) == 3

    report = generate_explainer_report(conn, clock=clock, settings=settings)
    assert "Explain why now" in report
    assert "Need proofreading tool" in report
    assert "https://news.ycombinator.com/item?id=1" in report
    assert "今日 explainer 1 条，展开 1 条" in report
    assert "其余折叠" not in report


def test_pure_demand_bundle_creates_opportunity(conn, clock, settings):
    stats, _, _ = _run_single(
        conn, clock, settings, key="hn", kind="api", route="demand", summary="Demand summary"
    )
    assert stats.succeeded == 1
    assert len(opp_repo.list_opportunities(conn)) == 1
    analysis = analyses_repo.list_analyses(conn)[0]
    assert analysis["review_reason"] is None


def test_mixed_content_and_demand_bundle_creates_opportunity(conn, clock, settings):
    demand = make_source(conn, clock, key="hn", kind="api", route="demand")
    content = make_source(conn, clock, key="huxiu_rss", kind="feed", route="content")
    body_a = (
        "Our accounting team wastes hours every week manually reconciling invoices in spreadsheets "
        "and retyping payment records."
    )
    body_b = (
        "Our accounting team wastes hours every week manually reconciling invoices in spreadsheets "
        "and retyping payment records daily."
    )
    insert_hn_raw(
        conn,
        clock,
        demand["id"],
        external_id="mixed-a",
        body=body_a,
        author="alice",
        title="Invoice pain",
        url="https://news.ycombinator.com/item?id=101",
    )
    insert_hn_raw(
        conn,
        clock,
        content["id"],
        external_id="mixed-b",
        body=body_b,
        author="bob",
        title="Invoice pain duplicated",
        url="https://www.huxiu.com/article/101",
    )
    run_process(conn, clock=clock, settings=settings, limit=10)
    stats = build_bundles(conn, clock=clock, settings=settings, window="14d", min_members=2)
    assert stats.clusters_created == 1
    job = jobs_repo.list_jobs(conn, "pending")[0]
    member_ids = conn.execute(
        "SELECT signal_id FROM bundle_members WHERE bundle_id = ? ORDER BY signal_id",
        (job["bundle_id"],),
    ).fetchall()
    assert len(member_ids) == 2
    signal_id = int(member_ids[0]["signal_id"])
    output = _output_for(signal_id, body_a, int(job["bundle_id"]), summary="Mixed summary")
    result = run_analysis_queue(
        conn,
        settings=settings,
        clock=clock,
        limit=5,
        gateway=_FakeGateway(output),
    )
    assert result.succeeded == 1
    assert len(opp_repo.list_opportunities(conn)) == 1
    analysis = analyses_repo.list_analyses(conn)[0]
    assert analysis["review_reason"] is None


def test_source_route_validation_and_config_yaml_routes(conn, clock):
    source = make_source(conn, clock, key="route_src", kind="feed", route="content")
    assert source["route"] == "content"
    assert "route" not in source["config"]
    with pytest.raises(ConfigError):
        make_source(conn, clock, key="bad_route_src", kind="feed", route="news")

    entries = yaml.safe_load((ROOT / "config" / "sources.yaml").read_text(encoding="utf-8"))
    assert len(entries) == 12
    for entry in entries:
        assert entry["route"] in {"demand", "content"}, entry["source_key"]
    routes = {entry["source_key"]: entry["route"] for entry in entries}
    for key in ("hn", "stackexchange", "appstore_cn", "jd_csv", "github"):
        assert routes[key] == "demand"
    for key in (
        "kr36_rss",
        "saastr_rss",
        "lenny_rss",
        "woshipm_rss",
        "latent_space_rss",
        "simon_willison_rss",
        "pragmatic_engineer_rss",
    ):
        assert routes[key] == "content"
    assert "nichepursuits_rss" not in routes
    assert "huxiu_rss" not in routes
    for key in ("latent_space_rss", "simon_willison_rss", "pragmatic_engineer_rss"):
        entry = next(item for item in entries if item["source_key"] == key)
        assert entry["schedule"] == {"kind": "interval", "minutes": 360}
        assert entry["enabled"] is True
    limits = {entry["source_key"]: entry.get("content_daily_job_limit") for entry in entries}
    assert limits["simon_willison_rss"] == 10
    assert limits["latent_space_rss"] == 8
    assert limits["pragmatic_engineer_rss"] == 8
    assert limits["woshipm_rss"] == 5
    assert limits["lenny_rss"] == 4
    for entry in entries:
        if entry["route"] == "content":
            assert entry["content_daily_job_limit"] is not None
        else:
            assert entry.get("content_daily_job_limit") is None
    enabled_content_caps = [
        entry["content_daily_job_limit"]
        for entry in entries
        if entry["route"] == "content" and entry["enabled"] is True
    ]
    assert sum(enabled_content_caps) > 15
    jd_csv = next(item for item in entries if item["source_key"] == "jd_csv")
    assert jd_csv["enabled"] is False
    saastr = next(entry for entry in entries if entry["source_key"] == "saastr_rss")
    assert saastr["enabled"] is False


def _insert_explainer_analysis(
    conn,
    clock,
    *,
    label: str,
    source_ids: list[int],
    body_lengths: list[int],
    e_grade: str,
    create_time: str,
    summary: str,
) -> int:
    signal_ids: list[int] = []
    for index, (source_id, body_length) in enumerate(zip(source_ids, body_lengths)):
        external_id = f"{label}-{index}"
        body = "x" * body_length
        content_hash = hashlib.sha256(f"{label}-{index}-{body_length}".encode()).hexdigest()
        sources_repo.insert_raw_signal(
            conn,
            {
                "source_id": source_id,
                "external_id": external_id,
                "url": f"https://example.test/{label}/{index}",
                "published_at": "2026-12-17T10:00:00Z",
                "fetched_at": clock.now_iso(),
                "http_status": 200,
                "content_hash": content_hash,
                "payload_json": "{}",
            },
        )
        raw_row = conn.execute(
            "SELECT id FROM raw_signals WHERE source_id = ? AND external_id = ?",
            (source_id, external_id),
        ).fetchone()
        assert raw_row is not None
        normalized_id = signals_repo.insert_normalized(
            conn,
            {
                "raw_id": int(raw_row["id"]),
                "normalization_version": "norm-v1",
                "external_id": external_id,
                "title": f"标题{label}",
                "body": body,
                "author_id": "author",
                "author_name": "alice",
                "published_at": "2026-12-17T10:00:00Z",
                "collected_at": clock.now_iso(),
                "source_url": f"https://example.test/{label}/{index}",
                "lang": "en",
                "content_type": "post",
                "content_hash": content_hash,
                "metadata_json": "{}",
                "create_time": clock.now_iso(),
            },
        )
        assert normalized_id is not None
        signal_ids.append(int(normalized_id))
    bundle_id = bundles_repo.insert_bundle(
        conn,
        bundle_key=f"bundle-{label}",
        bundle_type="cluster" if len(signal_ids) > 1 else "single",
        cluster_key=None,
        algorithm_version="bundle-v1",
        input_hash=f"bundle-input-{label}",
        window_start="2026-12-16T00:00:00Z",
        window_end="2026-12-17T12:00:00Z",
        member_ids=signal_ids,
        author_count=1,
        source_count=len(set(source_ids)),
        max_e_grade=e_grade,
        priority_key=1,
        create_time=clock.now_iso(),
    )
    job_id = jobs_repo.create_job(
        conn,
        bundle_id=bundle_id,
        prompt_version="v1",
        schema_version="v1",
        model_name="deepseek-chat",
        input_hash=f"job-input-{label}",
        task_type="full",
        priority_key=1,
        create_time=clock.now_iso(),
    )
    assert job_id is not None
    analyses_repo.insert_analysis(
        conn,
        job_id=int(job_id),
        bundle_id=bundle_id,
        prompt_version="v1",
        schema_version="v1",
        model_name="deepseek-chat",
        input_hash=f"analysis-input-{label}",
        output_json=json.dumps({"finding_summary": summary}, ensure_ascii=False),
        analysis_confidence="medium",
        review_status="verified",
        review_reason="explainer",
        create_time=create_time,
    )
    return bundle_id


def test_explainer_report_sorts_expands_top_five_and_folds_rest(conn, clock, settings):
    source_a = make_source(conn, clock, key="src_a", kind="feed", route="content")
    source_b = make_source(conn, clock, key="src_b", kind="feed", route="content")
    specs = [
        ("A", [source_a["id"], source_b["id"]], [2500, 2500], "E0", "2026-12-17T09:00:00Z"),
        ("B", [source_a["id"], source_b["id"]], [500, 500], "E3", "2026-12-17T08:00:00Z"),
        ("C", [source_a["id"], source_b["id"]], [7500, 7500], "E2", "2026-12-17T07:00:00Z"),
        ("D", [source_a["id"]], [3000], "E3", "2026-12-17T12:00:00Z"),
        ("E", [source_a["id"]], [4000], "E2", "2026-12-17T11:00:00Z"),
        ("F", [source_a["id"]], [5000], "E2", "2026-12-17T13:00:00Z"),
        ("G", [source_a["id"]], [6000], "E1", "2026-12-17T06:00:00Z"),
        ("H", [source_a["id"]], [2499], "E3", "2026-12-17T05:00:00Z"),
        ("J", [source_a["id"]], [100], "E2", "2026-12-17T04:00:00Z"),
        ("I", [source_a["id"]], [12001], "E0", "2026-12-17T03:00:00Z"),
    ]
    for label, source_ids, body_lengths, e_grade, create_time in specs:
        summary = f"摘要{label} " + ("长摘要内容" * 30) + f"\n折行{label}"
        _insert_explainer_analysis(
            conn,
            clock,
            label=label,
            source_ids=source_ids,
            body_lengths=body_lengths,
            e_grade=e_grade,
            create_time=create_time,
            summary=summary,
        )

    assert [
        item["analysis_id"]
        for item in sort_explainer_items(
            [
                {"analysis_id": 1, "source_count": 1, "body_length": 3000, "e_grade": "E1", "create_time": "2026-12-17T08:00:00Z"},
                {"analysis_id": 2, "source_count": 2, "body_length": 100, "e_grade": "E0", "create_time": "2026-12-17T09:00:00Z"},
            ]
        )
    ] == [2, 1]

    report = generate_explainer_report(conn, clock=clock, settings=settings)
    assert "今日 explainer 10 条，展开 5 条，其余折叠" in report
    headings = [
        line for line in report.splitlines() if line.startswith("## ") and ". " in line
    ]
    assert len(headings) == 5
    for index, label in enumerate("ABCDE", start=1):
        assert headings[index - 1].startswith(f"## {index}. 摘要{label} ")
        assert headings[index - 1].endswith("…")
        assert "折行" not in headings[index - 1]
    assert [report.index(f"摘要{label}") for label in "ABCDE"] == sorted(
        report.index(f"摘要{label}") for label in "ABCDE"
    )

    folded_section = report.split("## 其余折叠", 1)[1]
    expected_folded = "FGHJI"
    assert [folded_section.index(f"标题{label}") for label in expected_folded] == sorted(
        folded_section.index(f"标题{label}") for label in expected_folded
    )
    for label in expected_folded:
        assert f"摘要{label}" not in folded_section
        assert f"摘要{label}" not in report
    assert "- [标题F](https://example.test/F/0)（src_a）" in folded_section
    assert "- [标题G](https://example.test/G/0)（src_a）" in folded_section


def test_explainer_report_empty_has_no_fold_section(conn, clock, settings):
    report = generate_explainer_report(conn, clock=clock, settings=settings)
    assert report.startswith("# SIE Explainer 摘要 2026-12-17")
    assert "今日暂无 explainer 类分析。" in report
    assert "折叠" not in report
