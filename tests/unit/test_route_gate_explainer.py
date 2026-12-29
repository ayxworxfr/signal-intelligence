from __future__ import annotations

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
from sie.repositories import jobs as jobs_repo
from sie.repositories import opportunities as opp_repo
from sie.reporting.explainer import generate_explainer_report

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
    assert source["config"]["route"] == "content"
    with pytest.raises(ConfigError):
        make_source(conn, clock, key="bad_route_src", kind="feed", route="news")

    entries = yaml.safe_load((ROOT / "config" / "sources.yaml").read_text(encoding="utf-8"))
    assert len(entries) == 11
    for entry in entries:
        assert entry["route"] in {"demand", "content"}, entry["source_key"]
    routes = {entry["source_key"]: entry["route"] for entry in entries}
    for key in ("hn", "stackexchange", "appstore_cn", "jd_csv", "github"):
        assert routes[key] == "demand"
    for key in ("kr36_rss", "saastr_rss", "nichepursuits_rss", "lenny_rss", "woshipm_rss", "huxiu_rss"):
        assert routes[key] == "content"
    saastr = next(entry for entry in entries if entry["source_key"] == "saastr_rss")
    assert saastr["enabled"] is False
