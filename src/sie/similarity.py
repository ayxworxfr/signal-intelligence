"""Character/word n-gram similarity and candidate generation."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

from .clock import parse_iso
from .normalize import detect_language

SIMILARITY_VERSION = "sim-v1"
SIMILARITY_THRESHOLD = 0.43
WINDOW_DAYS = 14

_URL_RE = re.compile(r"(?i)\b(?:https?://|www\.)\S+")
_EMAIL_RE = re.compile(r"(?i)\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b")
_WORD_RE = re.compile(r"[a-z0-9']+")
_CJK_RE = re.compile(r"[一-鿿]")


def normalize_for_similarity(text: str | None) -> str:
    if not text:
        return ""
    lines = []
    for line in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.lstrip().startswith(">"):
            continue
        lines.append(line)
    value = "\n".join(lines)
    value = _URL_RE.sub(" ", value)
    value = _EMAIL_RE.sub(" ", value)
    value = value.lower()
    value = re.sub(r"\s+", " ", value).strip()
    return value


# Plain aliases for callers/tests.
normalize_text_similarity = normalize_for_similarity
normalize_text = normalize_for_similarity


def word_trigrams(text: str | None) -> set[Any]:
    words = _WORD_RE.findall(normalize_for_similarity(text))
    if not words:
        return set()
    if len(words) < 3:
        return set(words)
    return {tuple(words[i : i + 3]) for i in range(len(words) - 2)}


def char_bigrams(text: str | None) -> set[Any]:
    chars = _CJK_RE.findall(normalize_for_similarity(text))
    if not chars:
        return set()
    if len(chars) < 2:
        return set(chars)
    return {tuple(chars[i : i + 2]) for i in range(len(chars) - 1)}


def ngrams(text: str | None, lang: str | None = None) -> set[Any]:
    lang = lang or detect_language(text)
    if lang == "en":
        return word_trigrams(text)
    if lang == "zh":
        return char_bigrams(text)
    return set()


def jaccard(a: set[Any], b: set[Any]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    if union == 0:
        return 0.0
    return len(a & b) / union


def similarity(a: str, b: str, lang: str | None = None) -> float:
    if not a or not b:
        return 0.0
    if lang is None:
        lang_a = detect_language(a)
        lang_b = detect_language(b)
        if lang_a != lang_b or lang_a == "und":
            return 0.0
        lang = lang_a
    if lang == "und":
        return 0.0
    return jaccard(ngrams(a, lang), ngrams(b, lang))


def keyword_fingerprint(text: str | None) -> str:
    normalized = normalize_for_similarity(text)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@dataclass
class SimilarityDoc:
    signal_id: int
    text: str
    lang: str
    categories: list[str]
    source_id: int
    timestamp: datetime | None


@dataclass
class SimilarPair:
    from_signal_id: int
    to_signal_id: int
    score: float
    lang: str
    category: str


def _doc_timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        try:
            return parse_iso(value)
        except ValueError:
            return None
    return None


def make_doc(record: dict[str, Any]) -> SimilarityDoc:
    categories = record.get("categories")
    if categories is None:
        raw = record.get("category_json")
        if raw:
            import json

            try:
                categories = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                categories = []
        else:
            categories = []
    if isinstance(categories, str):
        categories = [categories]
    if not categories:
        categories = ["other"]
    text = record.get("body") or record.get("text") or ""
    lang = record.get("lang") or detect_language(text)
    ts = _doc_timestamp(record.get("published_at") or record.get("timestamp") or record.get("create_time"))
    return SimilarityDoc(
        signal_id=int(record["id"] if "id" in record else record["signal_id"]),
        text=text,
        lang=lang,
        categories=list(categories),
        source_id=int(record.get("source_id") or 0),
        timestamp=ts,
    )


def _docs_for_category(docs: list[SimilarityDoc], category: str) -> list[SimilarityDoc]:
    selected = [d for d in docs if category in d.categories and d.lang in {"en", "zh"}]
    selected.sort(key=lambda d: (d.timestamp.timestamp() if d.timestamp else 0.0, d.signal_id))
    return selected


def find_similar_pairs(
    docs: Iterable[SimilarityDoc | dict[str, Any]],
    *,
    threshold: float = SIMILARITY_THRESHOLD,
    window_days: int = WINDOW_DAYS,
    bucket_cap: int = 500,
    top_hits: int = 20,
) -> list[SimilarPair]:
    doc_list = [d if isinstance(d, SimilarityDoc) else make_doc(d) for d in docs]
    categories: set[str] = set()
    for doc in doc_list:
        categories.update(doc.categories)
    pairs: dict[tuple[int, int], SimilarPair] = {}
    window_seconds = window_days * 86400
    gram_cache: dict[int, set[Any]] = {}

    def grams(doc: SimilarityDoc) -> set[Any]:
        if doc.signal_id not in gram_cache:
            gram_cache[doc.signal_id] = ngrams(doc.text, doc.lang)
        return gram_cache[doc.signal_id]

    for category in sorted(categories):
        ordered = _docs_for_category(doc_list, category)
        category_exceeds_bucket = len(ordered) > bucket_cap
        # Sliding 14-day window of preceding signals. This always respects the
        # time delta even when records cross a fixed calendar bucket boundary.
        for index, current in enumerate(ordered):
            current_ts = current.timestamp.timestamp() if current.timestamp else None
            window: list[SimilarityDoc] = []
            for previous in reversed(ordered[:index]):
                prev_ts = previous.timestamp.timestamp() if previous.timestamp else None
                if current_ts is not None and prev_ts is not None and abs(current_ts - prev_ts) > window_seconds:
                    break
                if previous.lang != current.lang:
                    continue
                window.append(previous)
            if not window:
                continue
            current_grams = grams(current)
            if not current_grams:
                continue
            if len(window) > bucket_cap or (category_exceeds_bucket and len(window) > top_hits):
                scored_candidates: list[tuple[int, int]] = []
                for previous in window:
                    shared = len(current_grams & grams(previous))
                    if shared > 0:
                        scored_candidates.append((shared, previous.signal_id))
                scored_candidates.sort(key=lambda item: (-item[0], item[1]))
                candidate_docs = {d.signal_id: d for d in window}
                chosen = [candidate_docs[sid] for _, sid in scored_candidates[:top_hits]]
            else:
                chosen = window
            for previous in chosen:
                score = jaccard(current_grams, grams(previous))
                if score + 1e-12 < threshold:
                    continue
                a, b = sorted((current.signal_id, previous.signal_id))
                if a == b:
                    continue
                pairs[(a, b)] = SimilarPair(
                    from_signal_id=a,
                    to_signal_id=b,
                    score=score,
                    lang=current.lang,
                    category=category,
                )
    return sorted(pairs.values(), key=lambda p: (p.from_signal_id, p.to_signal_id))


def candidate_pairs(
    signal_ids: list[int],
    bodies: dict[int, str],
    langs: dict[int, str],
    **kwargs: Any,
) -> list[tuple[int, int]]:
    """Small compatibility helper for pure candidate tests."""
    docs = [
        {
            "id": sid,
            "body": bodies.get(sid, ""),
            "lang": langs.get(sid, detect_language(bodies.get(sid, ""))),
            "categories": ["all"],
            "source_id": 1,
            "published_at": None,
        }
        for sid in signal_ids
    ]
    return [(p.from_signal_id, p.to_signal_id) for p in find_similar_pairs(docs, **kwargs)]
