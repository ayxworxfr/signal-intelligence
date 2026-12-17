from __future__ import annotations

import io
import json

from sie.logging import JsonLogger, sanitize_error, sanitize_fields


def test_logger_emits_json_and_filters_sensitive_fields():
    stream = io.StringIO()
    logger = JsonLogger(stream, context={"run_id": "run-1"})
    logger.info(
        "collected",
        source_key="hn",
        count=3,
        api_key="sk-secret",
        token="bot-token",
        body="private message body",
        message="private message",
        error="Authorization: Bearer sk-abcdef123456",
    )
    line = stream.getvalue().strip()
    record = json.loads(line)
    assert record["event"] == "collected"
    assert record["run_id"] == "run-1"
    assert record["source_key"] == "hn"
    assert record["count"] == 3
    assert "api_key" not in record
    assert "token" not in record
    assert "body" not in record
    assert "message" not in record
    assert "sk-secret" not in line
    assert "private" not in line
    assert "sk-abcdef" not in line


def test_sanitize_error_truncates_and_redacts():
    text = sanitize_error("Authorization: Bearer abcdef " + "x" * 500, max_len=60)
    assert "abcdef" not in text
    assert len(text) <= 61
    cleaned = sanitize_fields({"source_key": "hn", "prompt": "secret text", "ok": 1})
    assert cleaned == {"source_key": "hn", "ok": 1}
