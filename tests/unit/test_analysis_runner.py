from __future__ import annotations

import json

from conftest import insert_hn_raw, make_source, valid_model_output
from sie.analysis.runner import run_analysis_queue
from sie.bundling import build_bundles
from sie.gateway.client import GatewayResult
from sie.process import run_process
from sie.repositories import analyses as analyses_repo
from sie.repositories import jobs as jobs_repo


class FakeGateway:
    def __init__(self, outputs=None, *, result=None):
        self.outputs = list(outputs or [])
        self.result = result
        self.calls = []

    def complete_json(self, **kwargs):
        self.calls.append(kwargs)
        if self.result is not None:
            return self.result
        if self.outputs:
            output = self.outputs.pop(0)
            if isinstance(output, GatewayResult):
                return output
            return GatewayResult(ok=True, content=json.dumps(output), cached=False, prompt_tokens=200, completion_tokens=100, cost_usd=0.001)
        raise AssertionError("no scripted output")

    def close(self):
        pass


def prepare_one_job(conn, clock, settings, *, body=None, author="alice", external_id="1"):
    source = make_source(conn, clock, key="hn", display_name="HN")
    if body is None:
        body = "We are a small team and we would pay $400 a month for an alternative to manual proofreading. It is too slow and frustrating."
    insert_hn_raw(conn, clock, source["id"], external_id=external_id, body=body, author=author)
    run_process(conn, clock=clock, settings=settings, limit=10)
    build_bundles(conn, clock=clock, settings=settings)
    job = jobs_repo.list_jobs(conn)[0]
    signal_id = conn.execute("SELECT id FROM normalized_signals ORDER BY id LIMIT 1").fetchone()[0]
    return job, int(signal_id)


def test_runner_verified_path_writes_analysis_evidence_and_opportunity(conn, clock, settings):
    job, signal_id = prepare_one_job(conn, clock, settings)
    output = valid_model_output(signal_id)
    gw = FakeGateway([output])
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.succeeded == 1
    job_row = jobs_repo.get_job(conn, job["id"])
    assert job_row["status"] == "succeeded"
    assert job_row["attempts"] == 1
    analysis = analyses_repo.list_analyses(conn)[0]
    assert analysis["review_status"] == "verified"
    assert len(analyses_repo.list_evidence_for_analysis(conn, analysis["id"])) == 3
    assert conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM opportunity_signals").fetchone()[0] == 1
    # default opportunities candidate V0
    opp = conn.execute("SELECT * FROM opportunities").fetchone()
    assert opp["status"] == "candidate" and opp["v_grade"] == "V0"


def test_runner_validation_failure_retries_three_times_then_needs_review(conn, clock, settings):
    job, signal_id = prepare_one_job(conn, clock, settings)
    bad = valid_model_output(signal_id)
    bad["evidence_grade"] = "E3"
    gw = FakeGateway([bad, bad, bad])
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.needs_review == 1
    assert len(gw.calls) == 3
    row = jobs_repo.get_job(conn, job["id"])
    assert row["status"] == "needs_review"
    assert row["attempts"] == 3
    analysis = analyses_repo.list_analyses(conn)[0]
    assert analysis["review_status"] == "needs_review"
    assert analysis["review_reason"]
    assert conn.execute("SELECT COUNT(*) FROM evidence_items").fetchone()[0] == 0


def test_runner_evidence_failure_becomes_needs_review(conn, clock, settings):
    job, signal_id = prepare_one_job(conn, clock, settings)
    bad = valid_model_output(signal_id, quote="fabricated quote that is definitely not in the original body")
    gw = FakeGateway([bad, bad, bad])
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.needs_review == 1
    assert conn.execute("SELECT COUNT(*) FROM evidence_items").fetchone()[0] == 0
    assert jobs_repo.get_job(conn, job["id"])["status"] == "needs_review"


def test_runner_inference_amount_and_single_author_high_confidence_fail(conn, clock, settings):
    job, signal_id = prepare_one_job(conn, clock, settings)
    bad_amount = valid_model_output(signal_id)
    bad_amount["inferences"] = [{"statement": "Their budget is $5000", "basis_signal_ids": [signal_id], "confidence": "medium"}]
    gw = FakeGateway([bad_amount, bad_amount, bad_amount])
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.needs_review == 1
    assert "amount" in (analyses_repo.list_analyses(conn)[0]["review_reason"] or "") or "budget" in (analyses_repo.list_analyses(conn)[0]["review_reason"] or "")


def test_runner_permanent_4xx_fails_without_retry(conn, clock, settings):
    job, signal_id = prepare_one_job(conn, clock, settings)
    gw = FakeGateway(result=GatewayResult(ok=False, retryable=False, error_code="http_401", http_status=401))
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.failed == 1
    assert len(gw.calls) == 1
    row = jobs_repo.get_job(conn, job["id"])
    assert row["status"] == "failed"
    assert row["attempts"] == 1
    assert row["last_error"] == "http_401"


def test_runner_dry_run_does_not_claim(conn, clock, settings):
    job, _ = prepare_one_job(conn, clock, settings)
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=FakeGateway(), dry_run=True)
    assert stats.dry_run
    assert stats.claimable == 1
    row = jobs_repo.get_job(conn, job["id"])
    assert row["status"] == "pending"
    assert row["attempts"] == 0


def test_runner_cache_hit_path(conn, clock, settings):
    job, signal_id = prepare_one_job(conn, clock, settings)
    output = valid_model_output(signal_id)
    gw = FakeGateway([GatewayResult(ok=True, content=json.dumps(output), cached=True)])
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.succeeded == 1
    assert stats.cache_hits == 1
    assert analyses_repo.list_analyses(conn)[0]["review_status"] == "verified"
