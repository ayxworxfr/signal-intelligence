from __future__ import annotations

import json

import pytest

from conftest import valid_model_output
from sie.analysis.runner import run_analysis_queue
from sie.bundling import build_bundles
from sie.errors import BusinessError, ConfigError
from sie.opportunities.scoring import DIMENSIONS, SCORE_VERSION, score_opportunity
from sie.opportunities.service import (
    add_opportunity_event,
    get_opportunity_detail,
    match_analysis_to_opportunities,
    merge_duplicate_opportunities,
    merge_opportunities,
    normalize_problem_statement,
    opportunity_key,
)
from sie.repositories import opportunities as opp_repo
from sie.repositories import analyses as analyses_repo
from sie.repositories import bundles as bundles_repo
from sie.repositories import jobs as jobs_repo
from sie.analysis.runner import RunnerStats
from sie.process import run_process
from conftest import insert_hn_raw, make_source
from sie.gateway.client import GatewayResult


def test_opportunity_statement_key_and_scoring():
    assert normalize_problem_statement("  Proofreading API  for Teams ") == "proofreading api for teams"
    assert opportunity_key("Proofreading API for Teams") == opportunity_key("proofreading api for teams")
    empty = {
        "buyer_segments": [],
        "facts": [],
        "inferences": [],
        "commercial_evidence": {"spending": [], "budget": [], "purchase_intent": [], "supplier_seeking": [], "workaround": []},
        "opportunity_hypotheses": [],
        "recommended_validation": [],
    }
    empty_score = score_opportunity(empty)
    assert empty_score.opportunity_score == 0
    assert empty_score.scored_dims == 0
    assert set(empty_score.dimensions) == set(DIMENSIONS)
    assert empty_score.score_version == SCORE_VERSION

    rich = {
        "buyer_segments": [
            {"segment": "Small SaaS team", "evidence": []},
            {"segment": "Independent agency", "evidence": []},
        ],
        "facts": [{"statement": "x", "evidence": []}],
        "inferences": [],
        "commercial_evidence": {
            "spending": [{"signal_id": 1}],
            "budget": [{"signal_id": 1}],
            "purchase_intent": [],
            "supplier_seeking": [],
            "workaround": [],
        },
        "opportunity_hypotheses": [
            {"hypothesis": "h1", "buyer": "b", "why_now": "w", "key_unknowns": ["u"]},
            {"hypothesis": "h2", "buyer": "b", "why_now": "w", "key_unknowns": []},
            {"hypothesis": "h3", "buyer": "b", "why_now": "w", "key_unknowns": []},
        ],
        "recommended_validation": ["interview"],
    }
    evidence = [
        {"signal_id": 1, "evidence_type": "buyer"},
        {"signal_id": 2, "evidence_type": "buyer"},
        {"signal_id": 1, "evidence_type": "spending"},
        {"signal_id": 2, "evidence_type": "budget"},
        {"signal_id": 3, "evidence_type": "spending"},
    ]
    tags = {"buyer_identifiable": "true", "spending_signal": "true", "budget_evidence": "true"}
    rich_score = score_opportunity(rich, evidence_items=evidence, tags=tags)
    assert 0 <= rich_score.opportunity_score <= 100
    assert rich_score.scored_dims == 4
    total = sum(d.score for d in rich_score.dimensions.values())
    assert rich_score.opportunity_score == round(total / 20 * 100)


def _prepare_job(conn, clock, settings, *, external_id="1", author="alice"):
    source = make_source(conn, clock, key="hn", display_name="HN")
    existing = conn.execute("SELECT 1 FROM sources WHERE source_key='hn'").fetchone()
    if existing and not conn.execute("SELECT 1 FROM raw_signals WHERE external_id=?", (external_id,)).fetchone():
        pass
    insert_hn_raw(conn, clock, source["id"], external_id=external_id, author=author, url=f"https://news.ycombinator.com/item?id={external_id}")
    run_process(conn, clock=clock, settings=settings, limit=50)
    build_bundles(conn, clock=clock, settings=settings)
    pending = [j for j in jobs_repo.list_jobs(conn, "pending")]
    return pending[-1], conn.execute("SELECT id FROM normalized_signals ORDER BY id DESC LIMIT 1").fetchone()[0]


def test_matching_two_analyses_same_opportunity_and_event_progression(conn, clock, settings):
    source = make_source(conn, clock, key="hn", display_name="HN")
    for eid, author in (("1", "alice"), ("2", "bob")):
        insert_hn_raw(conn, clock, source["id"], external_id=eid, author=author, body=f"Unique body number {eid}: We are a small team and we would pay $400 a month for an alternative to manual proofreading. It is too slow and frustrating.")
    run_process(conn, clock=clock, settings=settings, limit=50)
    build_bundles(conn, clock=clock, settings=settings)
    jobs = jobs_repo.list_jobs(conn, "pending")
    signal_ids = [r[0] for r in conn.execute("SELECT id FROM normalized_signals ORDER BY id")]
    outputs = []
    for job, sid in zip(jobs, signal_ids):
        out = valid_model_output(sid)
        out["bundle_id"] = str(job["bundle_id"])
        out["opportunity_hypotheses"] = [
            {"hypothesis": "Proofreading API for small SaaS teams", "buyer": "small SaaS team", "why_now": "manual work is slow", "key_unknowns": ["price"]}
        ]
        outputs.append(GatewayResult(ok=True, content=json.dumps(out), cached=False))

    class Fake:
        def __init__(self):
            self.outputs = list(outputs)

        def complete_json(self, **kwargs):
            return self.outputs.pop(0)

        def close(self): pass

    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=10, gateway=Fake())
    assert stats.succeeded == 2
    opps = opp_repo.list_opportunities(conn)
    assert len(opps) == 1
    opp = opps[0]
    assert opp["status"] == "candidate" and opp["v_grade"] == "V0"
    assert len(opp_repo.signal_ids_for_opportunity(conn, opp["id"])) == 2
    assert opp["last_evidence_at"] is not None
    assert opp["opportunity_score"] is not None

    # Events: quote missing amount rejected without writing.
    with pytest.raises(BusinessError):
        add_opportunity_event(conn, clock=clock, opportunity_id=opp["id"], event_type="quote")
    assert opp_repo.list_events(conn, opp["id"]) == []
    dry = add_opportunity_event(conn, clock=clock, opportunity_id=opp["id"], event_type="interview", dry_run=True)
    assert dry.v_after == "V1" and dry.event_id is None
    assert opp_repo.get_opportunity(conn, opp["id"])["v_grade"] == "V0"

    r1 = add_opportunity_event(conn, clock=clock, opportunity_id=opp["id"], event_type="interview", note="talked")
    assert r1.v_before == "V0" and r1.v_after == "V1"
    r2 = add_opportunity_event(conn, clock=clock, opportunity_id=opp["id"], event_type="quote", amount=500, currency="USD")
    assert r2.v_after == "V2"
    r3 = add_opportunity_event(conn, clock=clock, opportunity_id=opp["id"], event_type="pilot", amount=1000, currency="USD")
    assert r3.v_after == "V3" and r3.to_status == "pilot"
    r4 = add_opportunity_event(conn, clock=clock, opportunity_id=opp["id"], event_type="payment", amount=2000, currency="USD")
    assert r4.v_after == "V4" and r4.to_status == "active"
    r5 = add_opportunity_event(conn, clock=clock, opportunity_id=opp["id"], event_type="note", note="just a note")
    assert r5.v_after == "V4"
    r6 = add_opportunity_event(conn, clock=clock, opportunity_id=opp["id"], event_type="status_change", to_status="paused")
    assert r6.from_status == "active" and r6.to_status == "paused" and r6.v_after == "V4"
    events = opp_repo.list_events(conn, opp["id"])
    assert len(events) == 6
    detail = get_opportunity_detail(conn, opp["id"])
    assert detail["v_grade"] == "V4" and detail["status"] == "paused"
    assert len(detail["events"]) == 6


def test_event_validation_errors(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    insert_hn_raw(conn, clock, source["id"], external_id="1")
    run_process(conn, clock=clock, settings=settings, limit=10)
    build_bundles(conn, clock=clock, settings=settings)
    job = jobs_repo.list_jobs(conn)[0]
    sid = conn.execute("SELECT id FROM normalized_signals").fetchone()[0]
    out = valid_model_output(sid)
    out["bundle_id"] = str(job["bundle_id"])

    class Fake:
        def complete_json(self, **kwargs):
            return GatewayResult(ok=True, content=json.dumps(out), cached=False)
        def close(self): pass

    run_analysis_queue(conn, settings=settings, clock=clock, limit=2, gateway=Fake())
    opp_id = opp_repo.list_opportunities(conn)[0]["id"]
    with pytest.raises(ConfigError):
        add_opportunity_event(conn, clock=clock, opportunity_id=opp_id, event_type="interview", to_status="bogus")
    with pytest.raises(ConfigError):
        add_opportunity_event(conn, clock=clock, opportunity_id=opp_id, event_type="status_change")
    with pytest.raises(BusinessError):
        add_opportunity_event(conn, clock=clock, opportunity_id=9999, event_type="note")
    with pytest.raises(BusinessError):
        add_opportunity_event(conn, clock=clock, opportunity_id=opp_id, event_type="status_change", to_status="pilot")
    assert opp_repo.list_events(conn, opp_id) == []


def test_opportunity_secondary_merge_keeps_highest_score_and_sets_parent(conn, clock):
    first_id = opp_repo.insert_opportunity(
        conn,
        opp_key=opportunity_key("面向平台商家的售后纠纷举证与申诉辅助工具"),
        title="面向平台商家的售后纠纷举证与申诉辅助工具",
        summary="商家售后纠纷需要申诉",
        problem_statement="面向平台商家的售后纠纷举证与申诉辅助工具",
        buyer_segments=["平台中小商家"],
        hypothesis="面向平台商家的售后纠纷举证与申诉辅助工具",
        opportunity_score=65,
        scored_dims=3,
        score_version="opp-v1",
        status="candidate",
        v_grade="V0",
        first_seen_at=clock.now_iso(),
        last_evidence_at=clock.now_iso(),
        create_time=clock.now_iso(),
        update_time=clock.now_iso(),
    )
    second_id = opp_repo.insert_opportunity(
        conn,
        opp_key=opportunity_key("面向外卖平台商家的订单争议取证与申诉辅助工具"),
        title="面向外卖平台商家的订单争议取证与申诉辅助工具",
        summary="外卖商家订单争议需要取证申诉",
        problem_statement="面向外卖平台商家的订单争议取证与申诉辅助工具",
        buyer_segments=["美团外卖平台入驻商家"],
        hypothesis="面向外卖平台商家的订单争议取证与申诉辅助工具",
        opportunity_score=70,
        scored_dims=4,
        score_version="opp-v1",
        status="candidate",
        v_grade="V0",
        first_seen_at=clock.now_iso(),
        last_evidence_at=clock.now_iso(),
        create_time=clock.now_iso(),
        update_time=clock.now_iso(),
    )
    distinct_id = opp_repo.insert_opportunity(
        conn,
        opp_key=opportunity_key("商家客服绩效看板与当天聊天记录"),
        title="商家客服绩效看板与当天聊天记录",
        summary="商家客服团队绩效",
        problem_statement="商家客服绩效看板与当天聊天记录",
        buyer_segments=["平台中小商家"],
        hypothesis="商家客服绩效看板与当天聊天记录",
        opportunity_score=60,
        scored_dims=3,
        score_version="opp-v1",
        status="candidate",
        v_grade="V0",
        first_seen_at=clock.now_iso(),
        last_evidence_at=clock.now_iso(),
        create_time=clock.now_iso(),
        update_time=clock.now_iso(),
    )
    dry = merge_duplicate_opportunities(conn, clock=clock, dry_run=True)
    assert len(dry) == 1 and dry[0].into_id == second_id and dry[0].merged_ids == [first_id]
    assert opp_repo.get_opportunity(conn, first_id)["status"] == "candidate"

    results = merge_duplicate_opportunities(conn, clock=clock)
    assert len(results) == 1
    assert results[0].into_id == second_id
    assert results[0].merged_ids == [first_id]
    merged = opp_repo.get_opportunity(conn, first_id)
    assert merged["status"] == "merged"
    assert merged["parent_id"] == second_id
    assert opp_repo.get_opportunity(conn, second_id)["status"] == "candidate"
    assert opp_repo.get_opportunity(conn, distinct_id)["status"] == "candidate"

    # Explicit merge validates missing ids and is a no-op under dry-run.
    with pytest.raises(BusinessError):
        merge_opportunities(conn, into_id=second_id, ids=[9999], clock=clock)
    with pytest.raises(ConfigError):
        merge_opportunities(conn, into_id=second_id, ids=[second_id], clock=clock)
