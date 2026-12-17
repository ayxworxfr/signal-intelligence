"""Structured JSON logging with field filtering and secret redaction."""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from typing import Any, TextIO

SENSITIVE_KEY_PARTS = (
    "token",
    "secret",
    "password",
    "api_key",
    "apikey",
    "authorization",
    "credential",
)
BODY_KEY_PARTS = (
    "body",
    "content",
    "payload",
    "prompt",
    "quote",
    "message",
    "text",
)
MAX_FIELD_LEN = 500

_SECRET_VALUE_RE = re.compile(
    r"(?i)(bearer\s+[a-z0-9._\-]+|bot\d+:[a-z0-9_\-]+|sk-[a-z0-9]+|[a-f0-9]{32,})"
)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    if lowered in {"ts", "level", "event", "run_id", "job_id", "source_key"}:
        return False
    if any(part in lowered for part in SENSITIVE_KEY_PARTS):
        return True
    if any(part in lowered for part in BODY_KEY_PARTS):
        return True
    return False


def sanitize_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = str(value)
    text = _SECRET_VALUE_RE.sub("[redacted]", text)
    if len(text) > MAX_FIELD_LEN:
        text = text[:MAX_FIELD_LEN] + "…"
    return text


def sanitize_fields(fields: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key, value in fields.items():
        if not key or _is_sensitive_key(key):
            continue
        clean[key] = sanitize_value(value)
    return clean


def sanitize_error(error: BaseException | str, max_len: int = 200) -> str:
    text = str(error)
    text = _SECRET_VALUE_RE.sub("[redacted]", text)
    text = " ".join(text.split())
    if len(text) > max_len:
        return text[:max_len] + "…"
    return text


class JsonLogger:
    """Emit single-line JSON log records to stderr (or an injected stream)."""

    def __init__(
        self,
        stream: TextIO | None = None,
        *,
        level: str = "INFO",
        context: dict[str, Any] | None = None,
    ) -> None:
        self._stream = stream
        self.level = level.upper()
        self.context = dict(context or {})

    @property
    def stream(self) -> TextIO:
        return self._stream if self._stream is not None else sys.stderr

    def bind(self, **fields: Any) -> "JsonLogger":
        merged = dict(self.context)
        merged.update(fields)
        return JsonLogger(self._stream, level=self.level, context=merged)

    def _emit(self, level: str, event: str, fields: dict[str, Any]) -> None:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "level": level,
            "event": event,
        }
        merged = dict(self.context)
        merged.update(fields)
        clean = sanitize_fields(merged)
        for key in ("run_id", "job_id", "source_key"):
            if key in clean:
                payload[key] = clean.pop(key)
        payload.update(clean)
        line = json.dumps(payload, ensure_ascii=False, sort_keys=False)
        self.stream.write(line + "\n")
        self.stream.flush()

    def debug(self, event: str, **fields: Any) -> None:
        if self.level in {"DEBUG"}:
            self._emit("INFO", event, fields)

    def info(self, event: str, **fields: Any) -> None:
        if self.level in {"DEBUG", "INFO"}:
            self._emit("INFO", event, fields)

    def warning(self, event: str, **fields: Any) -> None:
        if self.level in {"DEBUG", "INFO", "WARNING"}:
            self._emit("WARNING", event, fields)

    def error(self, event: str, **fields: Any) -> None:
        self._emit("ERROR", event, fields)


_default_logger = JsonLogger()


def get_logger(context: dict[str, Any] | None = None) -> JsonLogger:
    if context:
        return _default_logger.bind(**context)
    return _default_logger


def configure_logging(level: str = "INFO", stream: TextIO | None = None) -> None:
    global _default_logger
    _default_logger = JsonLogger(stream, level=level)
