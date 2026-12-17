"""Six-item evidence verification."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..normalize import detect_language
from .schema import AnalysisOutput, Evidence, output_as_dict, parse_output

COMMERCIAL_KEYS = ("spending", "budget", "purchase_intent", "supplier_seeking", "workaround")
MIN_QUOTE_LEN = 15
MAX_QUOTE_LEN = 200


@dataclass
class VerifyResult:
    ok: bool
    reason: str | None = None
    evidence_items: list[dict[str, Any]] = field(default_factory=list)


def _normalize_with_map(text: str) -> tuple[str, list[int]]:
    """Collapse whitespace to single spaces and map normalized chars to original offsets."""
    out: list[str] = []
    mapping: list[int] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            start = i
            while i < n and text[i].isspace():
                i += 1
            if out:  # strip leading whitespace
                out.append(" ")
                mapping.append(start)
            continue
        out.append(ch)
        mapping.append(i)
        i += 1
    while out and out[-1] == " ":
        out.pop()
        mapping.pop()
    return "".join(out), mapping


def find_quote_offset(body: str, quote: str) -> int | None:
    if not body or not quote:
        return None
    norm_body, mapping = _normalize_with_map(body)
    norm_quote, _ = _normalize_with_map(quote)
    if not norm_quote:
        return None
    index = norm_body.find(norm_quote)
    if index < 0:
        return None
    return mapping[index] if index < len(mapping) else 0


def expected_evidence_type(field_path: str) -> str | None:
    if not field_path:
        return None
    if field_path.startswith("buyer_segments"):
        return "buyer"
    if field_path.startswith("facts"):
        return "fact"
    if field_path.startswith("commercial_evidence."):
        key = field_path[len("commercial_evidence.") :].split(".")[0].split("[")[0]
        if key in COMMERCIAL_KEYS:
            return key
    return None


def _iter_evidence(output: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    items: list[tuple[str, dict[str, Any]]] = []
    for segment in output.get("buyer_segments") or []:
        for evidence in segment.get("evidence") or []:
            items.append((str(evidence.get("field_path") or ""), evidence))
    for fact in output.get("facts") or []:
        for evidence in fact.get("evidence") or []:
            items.append((str(evidence.get("field_path") or ""), evidence))
    commercial = output.get("commercial_evidence") or {}
    for key in COMMERCIAL_KEYS:
        for evidence in commercial.get(key) or []:
            items.append((str(evidence.get("field_path") or ""), evidence))
    return items


def verify_output(
    conn,
    output: AnalysisOutput | dict | str,
    bundle_id: int,
    *,
    analysis_id: int | None = None,
) -> VerifyResult:
    if isinstance(output, str):
        output = parse_output(output)
    data = output_as_dict(output)
    bundle_members = {
        int(row["signal_id"])
        for row in conn.execute(
            "SELECT signal_id FROM bundle_members WHERE bundle_id = ?", (bundle_id,)
        ).fetchall()
    }
    verified: list[dict[str, Any]] = []
    for field_path, evidence in _iter_evidence(data):
        signal_id_raw = evidence.get("signal_id")
        if not isinstance(signal_id_raw, int) or isinstance(signal_id_raw, bool):
            return VerifyResult(False, f"invalid signal_id in evidence at {field_path}")
        signal_id = signal_id_raw
        quote = evidence.get("quote")
        evidence_type = evidence.get("type")
        declared_path = evidence.get("field_path") or field_path
        if not isinstance(quote, str) or not isinstance(evidence_type, str) or not isinstance(declared_path, str):
            return VerifyResult(False, f"evidence missing required fields at {field_path}")
        # 1. signal_id exists
        row = conn.execute(
            "SELECT id, body, lang FROM normalized_signals WHERE id = ?", (signal_id,)
        ).fetchone()
        if row is None:
            return VerifyResult(False, f"signal_id does not exist: {signal_id}")
        # 2. signal belongs to this bundle
        if signal_id not in bundle_members:
            return VerifyResult(False, f"signal {signal_id} does not belong to bundle {bundle_id}")
        body = str(row["body"] or "")
        signal_lang = row["lang"] or detect_language(body)
        # 3. quote is a contiguous substring after whitespace normalization
        offset = find_quote_offset(body, quote)
        if offset is None:
            return VerifyResult(False, f"quote is not a substring of signal {signal_id}")
        # 4. length 15-200, or original body length when shorter
        quote_length = len(quote.strip())
        body_length = len(body.strip())
        min_required = min(MIN_QUOTE_LEN, body_length)
        if quote_length < min_required:
            return VerifyResult(
                False,
                f"quote too short ({quote_length} < {min_required}) for signal {signal_id}",
            )
        if quote_length > MAX_QUOTE_LEN:
            return VerifyResult(
                False,
                f"quote too long ({quote_length} > {MAX_QUOTE_LEN}) for signal {signal_id}",
            )
        # 5. type matches field_path
        expected_type = expected_evidence_type(declared_path)
        if expected_type is None:
            return VerifyResult(False, f"unsupported field_path: {declared_path}")
        if evidence_type != expected_type:
            return VerifyResult(
                False,
                f"evidence type {evidence_type!r} does not match field_path {declared_path!r}",
            )
        # 6. quote preserves original language
        quote_lang = detect_language(quote)
        if signal_lang in {"en", "zh"} and quote_lang != signal_lang:
            return VerifyResult(
                False,
                f"quote language {quote_lang!r} does not match signal language {signal_lang!r}",
            )
        verified.append(
            {
                "analysis_id": analysis_id,
                "signal_id": signal_id,
                "field_path": declared_path,
                "evidence_type": evidence_type,
                "quote": quote,
                "quote_offset": offset,
                "source_body": body,
            }
        )
    return VerifyResult(True, None, verified)


def verify_analysis(conn, analysis_id: int) -> VerifyResult:
    row = conn.execute("SELECT output_json, bundle_id FROM analyses WHERE id = ?", (analysis_id,)).fetchone()
    if row is None:
        return VerifyResult(False, f"analysis not found: {analysis_id}")
    return verify_output(conn, row["output_json"], int(row["bundle_id"]), analysis_id=analysis_id)


def verify_quote(body: str, quote: str, signal_lang: str | None = None) -> tuple[bool, str | None, int | None]:
    """Convenience helper used by tests for quote-level checks."""
    offset = find_quote_offset(body, quote)
    if offset is None:
        return False, "quote_not_substring", None
    length = len(quote.strip())
    min_required = min(MIN_QUOTE_LEN, len(body.strip()))
    if length < min_required:
        return False, "quote_too_short", offset
    if length > MAX_QUOTE_LEN:
        return False, "quote_too_long", offset
    if signal_lang in {"en", "zh"} and detect_language(quote) != signal_lang:
        return False, "language_mismatch", offset
    return True, None, offset


# Compatibility aliases.
verify_evidence = verify_output
