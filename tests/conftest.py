from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from sie.clock import FixedClock
from sie.config import load_settings
from sie.db import connect
from sie.migrations import apply_migrations
from sie.repositories import sources as sources_repo
from sie.sources.service import add_source

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc))


@pytest.fixture
def settings(tmp_path: Path):
    db_path = tmp_path / "sie.db"
    return load_settings(
        env={
            "SIE_DATASET": "test",
            "SIE_DB_PATH": str(db_path),
            "SIE_BACKUP_DIR": str(tmp_path / "backup"),
            "SIE_CONFIG_DIR": str(REPO_ROOT / "config"),
            "SIE_RULES_DIR": str(REPO_ROOT / "rules"),
            "SIE_PROMPTS_DIR": str(REPO_ROOT / "prompts"),
            "SIE_PROMPT_VERSION": "v2",
            "DEEPSEEK_API_KEY": "sk-test-not-a-real-key",
            "SIE_MODEL_NAME": "deepseek-chat",
            "SIE_MODEL_BASE_URL": "https://api.deepseek.com",
            "SIE_DAILY_CALL_LIMIT": "1000",
            "SIE_MONTHLY_USD_LIMIT": "100.0",
        },
        root=REPO_ROOT,
    )


@pytest.fixture
def conn(settings, clock):
    apply_migrations(settings.db_path, REPO_ROOT / "migrations")
    connection = connect(settings.db_path)
    try:
        yield connection
    finally:
        connection.close()


def make_source(
    conn,
    clock,
    *,
    key: str = "hn",
    kind: str = "api",
    enabled: bool = True,
    display_name: str | None = None,
    config: dict | None = None,
    schedule: dict | None = None,
    route: str | None = None,
    content_daily_job_limit: int | None = None,
):
    data = {
        "source_key": key,
        "display_name": display_name or key.upper(),
        "kind": kind,
        "enabled": enabled,
        "schedule": schedule or {"kind": "interval", "minutes": 60},
        "quota_limit": 500,
        "quota_window_sec": 3600,
        "terms_url": "https://example.test/terms",
        "verified_at": "2026-12-17",
        "allows_automation": True,
        "allows_llm": True,
        "config": config or {},
    }
    if route is not None:
        data["route"] = route
    if content_daily_job_limit is not None:
        data["content_daily_job_limit"] = content_daily_job_limit
    return add_source(conn, clock, data=data)


def insert_hn_raw(
    conn,
    clock,
    source_id: int,
    *,
    external_id: str = "1",
    body: str = "We are a small team and we would pay $400 a month for an alternative to manual proofreading. It is too slow and frustrating.",
    author: str = "alice",
    title: str = "Need proofreading tool",
    published_at: str | None = "2026-12-17T10:00:00Z",
    url: str | None = "https://news.ycombinator.com/item?id=1",
    payload_extra: dict | None = None,
):
    payload = {
        "objectID": external_id,
        "title": title,
        "comment_text": body,
        "author": author,
        "created_at": published_at,
        "url": url,
    }
    if payload_extra:
        payload.update(payload_extra)
    import hashlib

    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    record = {
        "source_id": source_id,
        "external_id": external_id,
        "url": url,
        "published_at": published_at,
        "fetched_at": clock.now_iso(),
        "http_status": 200,
        "content_hash": hashlib.sha256(payload_json.encode()).hexdigest(),
        "payload_json": payload_json,
    }
    inserted = sources_repo.insert_raw_signal(conn, record)
    row = conn.execute(
        "SELECT id FROM raw_signals WHERE source_id = ? AND external_id = ?",
        (source_id, external_id),
    ).fetchone()
    return int(row["id"]) if inserted and row else None


def valid_model_output(signal_id: int, *, quote: str | None = None, **overrides):
    quote = quote or "we would pay $400 a month for an alternative to manual proofreading"
    output = {
        "bundle_id": "1",
        "finding_summary": "Small teams pay for manual proofreading",
        "buyer_segments": [
            {
                "segment": "small SaaS team",
                "evidence": [
                    {
                        "signal_id": signal_id,
                        "field_path": "buyer_segments[0]",
                        "type": "buyer",
                        "quote": "We are a small team and we would pay $400 a month",
                    }
                ],
            }
        ],
        "facts": [
            {
                "statement": "Teams pay for an alternative",
                "evidence": [
                    {
                        "signal_id": signal_id,
                        "field_path": "facts[0]",
                        "type": "fact",
                        "quote": quote,
                    }
                ],
            }
        ],
        "inferences": [
            {"statement": "Teams want an alternative tool", "basis_signal_ids": [signal_id], "confidence": "medium"}
        ],
        "commercial_evidence": {
            "spending": [
                {
                    "signal_id": signal_id,
                    "field_path": "commercial_evidence.spending",
                    "type": "spending",
                    "quote": "we would pay $400 a month for an alternative",
                }
            ],
            "budget": [],
            "purchase_intent": [],
            "supplier_seeking": [],
            "workaround": [],
        },
        "existing_solutions": ["Grammarly"],
        "opportunity_hypotheses": [
            {
                "hypothesis": "Proofreading API for small SaaS teams",
                "buyer": "small SaaS team",
                "why_now": "manual proofreading costs money every month",
                "key_unknowns": ["willingness to switch"],
            }
        ],
        "unknowns": ["price sensitivity"],
        "recommended_validation": ["interview 3 teams"],
        "analysis_confidence": "medium",
    }
    output.update(overrides)
    return output
