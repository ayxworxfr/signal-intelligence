"""Local analysis cache lookup keyed by input hash and versions."""

from __future__ import annotations

from typing import Any

from ..repositories import analyses as analyses_repo


def lookup_cache(
    conn,
    *,
    input_hash: str,
    prompt_version: str,
    model_name: str,
    task_type: str,
    schema_version: str,
) -> dict[str, Any] | None:
    return analyses_repo.find_cached_analysis(
        conn,
        input_hash=input_hash,
        prompt_version=prompt_version,
        model_name=model_name,
        task_type=task_type,
        schema_version=schema_version,
    )


def build_cache_key(
    input_hash: str,
    prompt_version: str,
    model_name: str,
    task_type: str,
    schema_version: str,
) -> tuple[str, str, str, str, str]:
    return (input_hash, prompt_version, model_name, task_type, schema_version)


# Compatibility aliases.
find_cache = lookup_cache
get_cached_analysis = lookup_cache
