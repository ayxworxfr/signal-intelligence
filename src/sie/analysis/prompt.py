"""Prompt loading and bundle rendering."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..errors import ConfigError
from ..repositories import analyses as analyses_repo
from ..repositories import bundles as bundles_repo
from ..repositories import rules as rules_repo
from ..repositories import signals as signals_repo


MAX_SIGNAL_BODY_CHARS = 12000


def template_path(settings: Any, prompt_version: str | None = None) -> Path:
    prompts_dir = Path(getattr(settings, "prompts_dir", "prompts"))
    version = prompt_version or getattr(settings, "prompt_version", "v2")
    return prompts_dir / f"analysis_{version}.txt"


def load_template(settings: Any, prompt_version: str | None = None) -> str:
    path = template_path(settings, prompt_version=prompt_version)
    if not path.exists():
        raise ConfigError(f"prompt template not found: {path}")
    return path.read_text(encoding="utf-8")


def _signal_payload(conn, signal_id: int) -> dict[str, Any]:
    signal = signals_repo.get_normalized(conn, signal_id)
    if signal is None:
        return {"signal_id": signal_id, "missing": True}
    processing = rules_repo.get_latest_processing(conn, signal_id) or {}
    tags = rules_repo.get_tags(conn, int(processing["id"])) if processing.get("id") else []
    body = signal.get("body")
    if isinstance(body, str) and len(body) > MAX_SIGNAL_BODY_CHARS:
        # Long-form pieces must still fit the input budget instead of blocking
        # the whole queue at the gateway gate.
        body = body[:MAX_SIGNAL_BODY_CHARS] + "\n\n[正文已截断，仅保留前 12000 字符]"
    return {
        "signal_id": signal_id,
        "source_key": signal.get("source_key"),
        "source_url": signal.get("source_url"),
        "title": signal.get("title"),
        "body": body,
        "lang": signal.get("lang"),
        "content_type": signal.get("content_type"),
        "author_id": signal.get("author_id"),
        "author_name": signal.get("author_name"),
        "published_at": signal.get("published_at"),
        "category": processing.get("categories", []),
        "e_grade": processing.get("e_grade"),
        "tags": {row["tag"]: row["value"] for row in tags},
        "tag_evidence": [
            {
                "tag": row["tag"],
                "rule_id": row["rule_id"],
                "offset": row["evidence_offset"],
                "quote": row["evidence_quote"],
            }
            for row in tags
            if row["value"] == "true"
        ],
    }


def previous_verified_analysis(conn, bundle: dict[str, Any]) -> tuple[str | None, int | None]:
    """Return the latest verified previous cluster analysis and its bundle id."""
    cluster_key = bundle.get("cluster_key")
    if not cluster_key:
        return None, None
    row = conn.execute(
        """
        SELECT a.output_json, a.bundle_id FROM analyses a
        JOIN signal_bundles b ON b.id = a.bundle_id
        WHERE b.cluster_key = ? AND b.id != ? AND a.review_status = 'verified'
        ORDER BY a.id DESC LIMIT 1
        """,
        (cluster_key, bundle["id"]),
    ).fetchone()
    if not row:
        return None, None
    return str(row["output_json"]), int(row["bundle_id"])


def previous_verified_output(conn, bundle: dict[str, Any]) -> str | None:
    output, _ = previous_verified_analysis(conn, bundle)
    return output


def build_bundle_payload(
    conn,
    bundle: dict[str, Any],
    *,
    member_ids: list[int] | None = None,
) -> dict[str, Any]:
    if member_ids is None:
        member_ids = bundles_repo.get_members(conn, int(bundle["id"]))
    return {
        "bundle_id": str(bundle["id"]),
        "bundle_key": bundle.get("bundle_key"),
        "bundle_type": bundle.get("bundle_type"),
        "max_e_grade": bundle.get("max_e_grade"),
        "member_count": bundle.get("member_count"),
        "author_count": bundle.get("author_count"),
        "source_count": bundle.get("source_count"),
        "signals": [_signal_payload(conn, sid) for sid in member_ids],
    }


def build_prompt(
    conn,
    bundle: dict[str, Any],
    *,
    task_type: str,
    settings: Any,
    previous_analysis: str | None = None,
    prompt_version: str | None = None,
) -> str:
    template = load_template(settings, prompt_version=prompt_version)
    member_ids: list[int] | None = None
    if task_type == "incremental":
        previous_bundle_id: int | None = None
        if previous_analysis is None:
            previous_analysis, previous_bundle_id = previous_verified_analysis(conn, bundle)
        if previous_bundle_id is not None:
            current_ids = set(bundles_repo.get_members(conn, int(bundle["id"])))
            previous_ids = set(bundles_repo.get_members(conn, previous_bundle_id))
            delta_ids = sorted(current_ids - previous_ids)
            if delta_ids:
                # Incremental jobs should pay only for evidence not already analyzed.
                member_ids = delta_ids
    payload = build_bundle_payload(conn, bundle, member_ids=member_ids)
    return (
        template.replace("{{task_type}}", task_type)
        .replace("{{bundle_json}}", json.dumps(payload, ensure_ascii=False, indent=2))
        .replace("{{previous_analysis}}", previous_analysis or "")
    )


def build_messages(
    conn,
    bundle: dict[str, Any],
    *,
    task_type: str,
    settings: Any,
    previous_analysis: str | None = None,
    prompt_version: str | None = None,
) -> list[dict[str, str]]:
    prompt = build_prompt(
        conn,
        bundle,
        task_type=task_type,
        settings=settings,
        previous_analysis=previous_analysis,
        prompt_version=prompt_version,
    )
    return [
        {
            "role": "system",
            "content": "You are a precise market-signal analyst. Output one valid JSON object only; never invent evidence.",
        },
        {"role": "user", "content": prompt},
    ]


def independent_author_count(conn, bundle_id: int) -> int:
    rows = conn.execute(
        """
        SELECT n.id, n.author_id, n.author_name
        FROM bundle_members m
        JOIN normalized_signals n ON n.id = m.signal_id
        WHERE m.bundle_id = ?
        """,
        (bundle_id,),
    ).fetchall()
    identities: set[str] = set()
    for row in rows:
        if row["author_id"] not in (None, ""):
            identities.add(f"id:{row['author_id']}")
        elif row["author_name"] not in (None, ""):
            identities.add(f"name:{str(row['author_name']).strip().lower()}")
        else:
            identities.add(f"signal:{row['id']}")
    return len(identities)
