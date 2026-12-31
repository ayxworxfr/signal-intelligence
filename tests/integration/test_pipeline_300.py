from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

from sie.analysis.runner import run_analysis_queue
from sie.bundling import build_bundles
from sie.clock import FixedClock
from sie.config import load_settings
from sie.db import connect
from sie.gateway.client import AiGateway
from sie.migrations import apply_migrations
from sie.process import run_process
from sie.reporting.weekly import generate_weekly_report
from sie.sources.appstore import AppStoreAdapter
from sie.sources.csv_import import import_csv
from sie.sources.hn import HNAdapter
from sie.sources.http import HttpClient
from sie.sources.ingest import collect_source
from sie.sources.service import add_source
from sie.sources.stackexchange import StackExchangeAdapter

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "tests" / "fixtures" / "pipeline_300"
BUNDLE_RE = re.compile(r"Bundle:\n(\{.*?\})\nPrevious verified analysis", re.S)
TABLES = [
    "sources", "source_runs", "raw_signals", "normalized_signals",
    "processing_results", "signal_tags", "signal_relations", "signal_bundles",
    "bundle_members", "analysis_jobs", "analyses", "evidence_items", "ai_usage",
    "opportunities", "opportunity_signals",
]


def _settings(tmp_path: Path):
    return load_settings(
        env={
            "SIE_DATASET": "test",
            "SIE_DB_PATH": str(tmp_path / "sie.db"),
            "SIE_BACKUP_DIR": str(tmp_path / "backup"),
            "SIE_CONFIG_DIR": str(ROOT / "config"),
            "SIE_RULES_DIR": str(ROOT / "rules"),
            "SIE_PROMPTS_DIR": str(ROOT / "prompts"),
            "SIE_PROMPT_VERSION": "v2",
            "DEEPSEEK_API_KEY": "sk-test-fixture",
            "SIE_MODEL_BASE_URL": "https://mock.local",
            "SIE_DAILY_CALL_LIMIT": "1000",
            "SIE_MONTHLY_USD_LIMIT": "100.0",
        },
        root=ROOT,
    )


def _mock_gateway(conn, clock, settings):
    def make_output(content: str) -> dict:
        match = BUNDLE_RE.search(content)
        assert match, "bundle JSON missing from prompt"
        bundle = json.loads(match.group(1))
        signal = next(s for s in bundle["signals"] if (s.get("body") or "").strip())
        signal_id = signal["signal_id"]
        body = str(signal["body"]).strip()
        quote = body[: min(180, len(body))]
        return {
            "bundle_id": str(bundle["bundle_id"]),
            "finding_summary": f"Summary for bundle {bundle['bundle_id']}",
            "buyer_segments": [
                {
                    "segment": "small team",
                    "evidence": [{"signal_id": signal_id, "field_path": "buyer_segments[0]", "type": "buyer", "quote": quote}],
                }
            ],
            "facts": [
                {
                    "statement": "Observed signal",
                    "evidence": [{"signal_id": signal_id, "field_path": "facts[0]", "type": "fact", "quote": quote}],
                }
            ],
            "inferences": [{"statement": "Possible opportunity", "basis_signal_ids": [signal_id], "confidence": "medium"}],
            "commercial_evidence": {
                "spending": [{"signal_id": signal_id, "field_path": "commercial_evidence.spending", "type": "spending", "quote": quote}],
                "budget": [], "purchase_intent": [], "supplier_seeking": [], "workaround": [],
            },
            "existing_solutions": [],
            "opportunity_hypotheses": [
                {
                    "hypothesis": f"Opportunity for bundle {bundle['bundle_id']}",
                    "buyer": "small team",
                    "why_now": "observed need",
                    "key_unknowns": [],
                }
            ],
            "unknowns": ["willingness to pay"],
            "recommended_validation": ["interview teams"],
            "analysis_confidence": "medium",
        }

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        output = make_output(payload["messages"][1]["content"])
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(output)}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
        )

    return AiGateway(
        conn,
        settings=settings,
        clock=clock,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _: None,
        monotonic=lambda: 1.0,
    )


def _dist(conn, table: str, column: str) -> dict[str, int]:
    return {
        str(row[0]): int(row[1])
        for row in conn.execute(f"SELECT {column}, COUNT(*) FROM {table} GROUP BY {column} ORDER BY {column}")
    }


def _snapshot(conn) -> dict:
    return {
        "table_counts": {t: int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in TABLES},
        "processing_status": _dist(conn, "processing_results", "filter_status"),
        "e_grades": _dist(conn, "processing_results", "e_grade"),
        "relation_types": _dist(conn, "signal_relations", "rel_type"),
        "bundle_types": _dist(conn, "signal_bundles", "bundle_type"),
        "bundle_status": _dist(conn, "signal_bundles", "status"),
        "job_status": _dist(conn, "analysis_jobs", "status"),
        "analysis_review": _dist(conn, "analyses", "review_status"),
        "evidence_types": _dist(conn, "evidence_items", "evidence_type"),
    }


def _add_source(conn, clock, key, kind, config):
    return add_source(
        conn,
        clock,
        data={
            "source_key": key,
            "display_name": key,
            "kind": kind,
            "schedule": {"kind": "interval", "minutes": 60},
            "quota_limit": 500,
            "quota_window_sec": 3600,
            "terms_url": "https://example.test/terms",
            "verified_at": "2026-12-17",
            "allows_automation": True,
            "allows_llm": True,
            "config": config,
        },
    )


def _client_for(payload):
    return HttpClient(client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload))))


def run_pipeline(conn, clock, settings) -> None:
    hn = _add_source(conn, clock, "hn", "api", {"queries": ["fixture"], "tags": ["comment", "story"], "hits_per_page": 100})
    se = _add_source(conn, clock, "stackexchange", "api", {"sites": ["stackoverflow"], "queries": ["fixture"], "pagesize": 100})
    app = _add_source(conn, clock, "appstore_cn", "feed", {"country": "cn", "sortby": "mostrecent", "app_ids": ["fixture"], "max_pages": 1})
    _add_source(conn, clock, "jd_csv", "csv", {})
    collect_source(conn, source=hn, adapter=HNAdapter(), clock=clock, settings=settings, http_client=_client_for(json.loads((FIX / "hn.json").read_text())), limit=200)
    collect_source(conn, source=se, adapter=StackExchangeAdapter(), clock=clock, settings=settings, http_client=_client_for(json.loads((FIX / "stackexchange.json").read_text())), limit=200)
    collect_source(conn, source=app, adapter=AppStoreAdapter(), clock=clock, settings=settings, http_client=_client_for(json.loads((FIX / "appstore.json").read_text())), limit=200)
    import_csv(conn, clock=clock, source_key="jd_csv", path=FIX / "jd.csv", settings=settings)
    run_process(conn, clock=clock, settings=settings, limit=1000)
    build_bundles(conn, clock=clock, settings=settings, window="14d", min_members=3)
    gateway = _mock_gateway(conn, clock, settings)
    try:
        run_analysis_queue(conn, settings=settings, clock=clock, limit=200, gateway=gateway)
    finally:
        gateway.close()


def test_pipeline_300_matches_baseline_and_is_idempotent(tmp_path):
    settings = _settings(tmp_path)
    apply_migrations(settings.db_path, ROOT / "migrations")
    conn = connect(settings.db_path)
    clock = FixedClock(datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc))
    try:
        run_pipeline(conn, clock, settings)
        actual = _snapshot(conn)
        baseline = json.loads((FIX / "baseline.json").read_text(encoding="utf-8"))
        expected = {k: baseline[k] for k in actual}
        if actual != expected:
            diffs = {}
            for key in expected:
                if actual[key] != expected[key]:
                    if isinstance(expected[key], dict):
                        sub = {
                            item: (expected[key].get(item, 0), actual[key].get(item, 0))
                            for item in sorted(set(expected[key]) | set(actual[key]))
                            if expected[key].get(item, 0) != actual[key].get(item, 0)
                        }
                        diffs[key] = sub
                    else:
                        diffs[key] = (expected[key], actual[key])
            raise AssertionError(f"baseline diff (expected, actual): {json.dumps(diffs, ensure_ascii=False, indent=2)}")
        report = generate_weekly_report(conn, clock=clock, settings=settings)
        assert baseline["report_has_empty"] is ("暂无满足证据标准" in report)
        assert report.count("### ") == baseline["report_candidates"]

        # Complete re-run must not add raw, normalized, relation, bundle, analysis, or opportunity rows.
        before = _snapshot(conn)
        # sources already exist; reuse existing rows and re-run collection/import/process/build/analyze
        from sie.repositories import sources as sources_repo

        hn = sources_repo.get_source(conn, "hn")
        se = sources_repo.get_source(conn, "stackexchange")
        app = sources_repo.get_source(conn, "appstore_cn")
        collect_source(conn, source=hn, adapter=HNAdapter(), clock=clock, settings=settings, http_client=_client_for(json.loads((FIX / "hn.json").read_text())), limit=200)
        collect_source(conn, source=se, adapter=StackExchangeAdapter(), clock=clock, settings=settings, http_client=_client_for(json.loads((FIX / "stackexchange.json").read_text())), limit=200)
        collect_source(conn, source=app, adapter=AppStoreAdapter(), clock=clock, settings=settings, http_client=_client_for(json.loads((FIX / "appstore.json").read_text())), limit=200)
        import_csv(conn, clock=clock, source_key="jd_csv", path=FIX / "jd.csv", settings=settings)
        run_process(conn, clock=clock, settings=settings, limit=1000)
        build_bundles(conn, clock=clock, settings=settings, window="14d", min_members=3)
        gateway = _mock_gateway(conn, clock, settings)
        try:
            run_analysis_queue(conn, settings=settings, clock=clock, limit=200, gateway=gateway)
        finally:
            gateway.close()
        after = _snapshot(conn)
        # source_runs grows by 4 by design (one row per run), all other pipeline counts stay stable.
        for key in ("table_counts",):
            for table in TABLES:
                if table == "source_runs":
                    assert after[key][table] >= before[key][table]
                else:
                    assert after[key][table] == before[key][table], table
        for key in ("processing_status", "e_grades", "relation_types", "bundle_types", "job_status", "analysis_review", "evidence_types"):
            assert after[key] == before[key], key
    finally:
        conn.close()
