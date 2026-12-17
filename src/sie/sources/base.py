"""Adapter protocol and shared fetch types."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class RawCandidate:
    external_id: str
    url: str | None = None
    published_at: str | None = None
    payload: Any = None
    http_status: int | None = 200
    content_hash: str | None = None
    title: str | None = None
    body: str | None = None
    author_id: str | None = None
    author_name: str | None = None
    content_type: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class FetchResult:
    candidates: list[RawCandidate] = field(default_factory=list)
    cursor: dict[str, Any] | None = None
    partial_reason: str | None = None
    error_excerpt: str | None = None
    error_count: int = 0


class RequestLimitError(Exception):
    """Raised when the per-run request budget is exhausted."""

    def __init__(self, reason: str = "quota_exhausted") -> None:
        super().__init__(reason)
        self.reason = reason


class DeadlineExceeded(Exception):
    """Raised when the collection wall-clock deadline is reached."""


class Adapter(Protocol):
    def fetch(self, ctx: "FetchContext") -> FetchResult: ...

    def probe(self, ctx: "FetchContext") -> None: ...


@dataclass
class FetchContext:
    source: dict[str, Any]
    cursor: dict[str, Any]
    limit: int
    since: str | None
    http: Any
    budget: Any
    deadline_monotonic: float
    monotonic: Any
    sleep: Any
    github_token: str | None = None


def canonical_payload_json(payload: Any) -> str:
    if isinstance(payload, str):
        return payload
    return json.dumps(payload if payload is not None else {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def payload_hash(payload_json: str) -> str:
    return hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
