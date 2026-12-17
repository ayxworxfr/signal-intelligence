"""Normalization of raw source payloads into the 13 common fields."""

from __future__ import annotations

import hashlib
import html
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .clock import parse_iso, to_iso

NORMALIZATION_VERSION = "norm-v1"

_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"(?is)<(script|style)[^>]*>.*?</\1>")
_BLOCK_RE = re.compile(r"(?i)</?(?:p|div|li|ul|ol|h[1-6]|blockquote|pre|tr|table|section|article)[^>]*>")
_BR_RE = re.compile(r"(?i)<br\s*/?>")
_HTML_HINT_RE = re.compile(r"(?is)<(?:p|a|div|br|ul|li|blockquote|code|pre)\b|&[a-z#0-9]+;")


def strip_html(value: str | None) -> str:
    if not value:
        return ""
    text = _SCRIPT_RE.sub(" ", value)
    text = _BR_RE.sub("\n", text)
    text = _BLOCK_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    text = html.unescape(text)
    # Keep line structure but trim trailing spaces and excess blank lines.
    lines = [line.strip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(line for line in lines if line != "")


def normalize_text(value: str | None) -> str:
    if not value:
        return ""
    text = unicodedata.normalize("NFC", str(value))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.strip()


def detect_language(text: str | None) -> str:
    if not text:
        return "und"
    cjk = 0
    cjk_letters = 0
    latin = 0
    for ch in text:
        code = ord(ch)
        if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF:
            cjk += 1
            cjk_letters += 1
        elif ("a" <= ch <= "z") or ("A" <= ch <= "Z"):
            latin += 1
    if cjk_letters == 0 and latin == 0:
        return "und"
    if cjk_letters > 0 and cjk_letters >= max(1, int(latin * 0.25)):
        return "zh"
    if latin > 0:
        return "en"
    return "und"


def content_hash(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _label(value: Any) -> str | None:
    if isinstance(value, dict):
        label = value.get("label")
        return str(label) if label is not None else None
    if value is None:
        return None
    return str(value)


def _parse_payload(raw_payload: str | Any) -> Any:
    if isinstance(raw_payload, (dict, list)):
        return raw_payload
    if raw_payload is None:
        return {}
    try:
        return json.loads(raw_payload)
    except (json.JSONDecodeError, TypeError):
        return {"body": str(raw_payload)}


def _extract_generic(payload: dict[str, Any], source_key: str) -> dict[str, Any]:
    base = {
        "external_id": payload.get("external_id") or payload.get("id"),
        "title": payload.get("title"),
        "body": payload.get("body") or payload.get("text") or payload.get("content"),
        "author_id": payload.get("author_id"),
        "author_name": payload.get("author_name") or payload.get("author"),
        "published_at": payload.get("published_at"),
        "source_url": payload.get("source_url") or payload.get("url") or payload.get("link"),
        "lang": payload.get("lang"),
        "content_type": payload.get("content_type"),
        "metadata": payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {},
        "is_html": False,
    }
    # Stack Exchange question shape.
    if payload.get("question_id") is not None:
        owner = payload.get("owner") if isinstance(payload.get("owner"), dict) else {}
        base.update(
            external_id=payload.get("question_id"),
            title=payload.get("title"),
            body=payload.get("body"),
            author_id=owner.get("user_id"),
            author_name=owner.get("display_name"),
            published_at=payload.get("creation_date"),
            source_url=payload.get("link"),
            content_type="post",
            is_html=True,
        )
        return base
    # Hacker News Algolia hit shape.
    if payload.get("objectID") is not None:
        body = payload.get("comment_text")
        if body is None:
            body = payload.get("story_text")
        if body is None:
            body = payload.get("title")
        base.update(
            external_id=payload.get("objectID"),
            title=payload.get("title") or payload.get("story_title"),
            body=body,
            author_id=payload.get("author"),
            author_name=payload.get("author"),
            published_at=payload.get("created_at") or payload.get("created_at_i"),
            source_url=payload.get("url") or f"https://news.ycombinator.com/item?id={payload.get('objectID')}",
            content_type="comment" if payload.get("comment_text") is not None else "post",
            metadata={"points": payload.get("points"), "num_comments": payload.get("num_comments"), "_tags": payload.get("_tags")},
            is_html=True,
        )
        return base
    # App Store review entry shape.
    if "im:rating" in payload or "content" in payload and isinstance(payload.get("content"), dict):
        author = payload.get("author") if isinstance(payload.get("author"), dict) else {}
        author_name = author.get("name") if isinstance(author.get("name"), dict) else author.get("name")
        link = payload.get("link") if isinstance(payload.get("link"), dict) else {}
        link_attrs = link.get("attributes") if isinstance(link.get("attributes"), dict) else {}
        base.update(
            external_id=_label(payload.get("id")),
            title=_label(payload.get("title")),
            body=_label(payload.get("content")),
            author_name=_label(author_name),
            published_at=_label(payload.get("updated")),
            source_url=link_attrs.get("href") or _label(link),
            content_type="review",
            metadata={"rating": _label(payload.get("im:rating"))},
            is_html=False,
        )
        return base
    # GitHub issue shape.
    if payload.get("html_url") and (payload.get("number") is not None or payload.get("id") is not None):
        user = payload.get("user") if isinstance(payload.get("user"), dict) else {}
        base.update(
            external_id=payload.get("id") or payload.get("number"),
            title=payload.get("title"),
            body=payload.get("body"),
            author_id=user.get("id"),
            author_name=user.get("login"),
            published_at=payload.get("created_at"),
            source_url=payload.get("html_url"),
            content_type="issue",
            is_html=False,
        )
        return base
    # CSV / explicit public fields.
    if payload.get("fields") is not None:
        fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
        base["metadata"] = {**base.get("metadata", {}), "fields": fields}
    if source_key == "jd_csv" or payload.get("fields") is not None:
        base["is_html"] = False
    return base


def _coerce_public(raw_row: dict[str, Any], source_row: dict[str, Any]) -> dict[str, Any]:
    payload = _parse_payload(raw_row.get("payload_json"))
    source_key = str(source_row.get("source_key") or "")
    if not isinstance(payload, dict):
        payload = {"body": str(payload)}
    extracted = _extract_generic(payload, source_key)
    is_html = bool(extracted.get("is_html"))
    if not is_html and source_key in {"hn", "hackernews", "hacker_news"} or source_key.startswith("se") or source_key.startswith("stackexchange"):
        is_html = True
    body = extracted.get("body")
    if body is None:
        body = ""
    if not isinstance(body, str):
        body = str(body)
    if is_html:
        body = strip_html(body)
    body = normalize_text(body)
    title = extracted.get("title")
    if title is not None:
        title = normalize_text(str(title))
    lang = extracted.get("lang")
    if lang not in {"en", "zh", "und"}:
        lang = detect_language(body)
    content_type = extracted.get("content_type")
    if content_type not in {"post", "comment", "review", "issue", "jd"}:
        if source_row.get("kind") == "csv" or source_key == "jd_csv":
            content_type = "jd"
        else:
            content_type = "post"
    published_at = extracted.get("published_at")
    if isinstance(published_at, (int, float)):
        published_at = (
            datetime.fromtimestamp(published_at, tz=timezone.utc)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )
    elif isinstance(published_at, str):
        parsed = parse_iso(published_at) if "T" in published_at or published_at.endswith("Z") else None
        if parsed is not None:
            published_at = to_iso(parsed)
    external_id = extracted.get("external_id") or raw_row.get("external_id")
    source_url = extracted.get("source_url") or raw_row.get("url")
    metadata = extracted.get("metadata") if isinstance(extracted.get("metadata"), dict) else {}
    metadata = {
        **metadata,
        "source_key": source_key,
        "source_id": raw_row.get("source_id"),
    }
    if raw_row.get("http_status") is not None:
        metadata["http_status"] = raw_row.get("http_status")
    return {
        "external_id": str(external_id) if external_id is not None else "",
        "title": title,
        "body": body,
        "author_id": str(extracted["author_id"]) if extracted.get("author_id") is not None else None,
        "author_name": extracted.get("author_name"),
        "published_at": published_at,
        "collected_at": raw_row.get("fetched_at"),
        "source_url": source_url,
        "lang": lang,
        "content_type": content_type,
        "content_hash": content_hash(body),
        "metadata_json": json.dumps(metadata, ensure_ascii=False, sort_keys=True),
    }


def normalize_record(
    raw_row: dict[str, Any],
    source_row: dict[str, Any],
    *,
    version: str = NORMALIZATION_VERSION,
    create_time: str | None = None,
) -> dict[str, Any]:
    fields = _coerce_public(raw_row, source_row)
    return {
        "raw_id": raw_row["id"],
        "normalization_version": version,
        **fields,
        "create_time": create_time or raw_row.get("fetched_at") or "",
    }


# Common alias names used by callers/tests.
normalize_raw = normalize_record
normalize_payload = _coerce_public
