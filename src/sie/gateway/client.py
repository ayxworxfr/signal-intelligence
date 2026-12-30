"""DeepSeek-compatible JSON model gateway with cache, retries, and accounting."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from ..clock import Clock
from ..errors import BudgetGateError, ConfigError
from ..logging import get_logger, sanitize_error
from ..repositories import analyses as analyses_repo
from .budget import BudgetGate
from .cache import lookup_cache
from .usage import compute_cost_usd, estimate_messages_tokens

RETRY_STATUSES = {429}


@dataclass
class GatewayResult:
    ok: bool
    content: str | None = None
    cached: bool = False
    error_code: str | None = None
    retryable: bool = False
    http_status: int | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int | None = None
    error_excerpt: str | None = None
    finish_reason: str | None = None

    @property
    def output(self) -> str | None:
        return self.content


class AiGateway:
    """The single model-calling boundary in the system."""

    def __init__(
        self,
        conn,
        *,
        settings: Any,
        clock: Clock,
        http_client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        alert_fn: Callable[[str], Any] | None = None,
        max_retries: int = 3,
        retry_delays: tuple[float, float, float] = (2.0, 4.0, 8.0),
    ) -> None:
        self.conn = conn
        self.settings = settings
        self.clock = clock
        self._owns_client = http_client is None
        timeout = float(getattr(settings, "http_timeout_sec", 20.0))
        self.client = http_client or httpx.Client(timeout=timeout, transport=transport)
        self.sleep = sleep
        self.monotonic = monotonic
        self.max_retries = max_retries
        self.retry_delays = retry_delays
        self.gate = BudgetGate(conn, clock, settings, alert_fn=alert_fn)
        self.logger = get_logger()

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def _write_usage(
        self,
        *,
        job_id: int | None,
        model_name: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cached_tokens: int = 0,
        cost_usd: float = 0.0,
        cache_hit: bool = False,
        http_status: int | None = None,
        latency_ms: int | None = None,
        error_code: str | None = None,
    ) -> None:
        analyses_repo.insert_ai_usage(
            self.conn,
            job_id=job_id,
            model_name=model_name,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached_tokens,
            cost_usd=cost_usd,
            cache_hit=cache_hit,
            http_status=http_status,
            latency_ms=latency_ms,
            error_code=error_code,
            create_time=self.clock.now_iso(),
        )

    def _build_messages(
        self,
        *,
        messages: list[dict[str, str]] | None,
        prompt_text: str | None,
        system_text: str | None,
    ) -> list[dict[str, str]]:
        if messages is not None:
            return [{"role": str(m["role"]), "content": str(m["content"])} for m in messages]
        if prompt_text is None:
            raise ConfigError("prompt_text or messages is required")
        system = system_text or (
            "You are a precise analyst. Return only a single JSON object that satisfies the requested contract."
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt_text},
        ]

    def complete_json(
        self,
        *,
        job_id: int | None,
        task_type: str,
        input_hash: str,
        prompt_text: str | None = None,
        prompt: str | None = None,
        messages: list[dict[str, str]] | None = None,
        system_text: str | None = None,
        prompt_version: str | None = None,
        schema_version: str | None = None,
        model_name: str | None = None,
    ) -> GatewayResult:
        prompt_version = prompt_version or self.settings.prompt_version
        schema_version = schema_version or self.settings.schema_version
        model_name = model_name or self.settings.model_name

        cached = lookup_cache(
            self.conn,
            input_hash=input_hash,
            prompt_version=prompt_version,
            model_name=model_name,
            task_type=task_type,
            schema_version=schema_version,
        )
        if cached is not None:
            self._write_usage(
                job_id=job_id,
                model_name=model_name,
                cache_hit=True,
                http_status=None,
                latency_ms=0,
                error_code=None,
            )
            return GatewayResult(
                ok=True,
                content=cached["output_json"],
                cached=True,
                cost_usd=0.0,
                prompt_tokens=0,
                completion_tokens=0,
            )

        resolved_messages = self._build_messages(
            messages=messages, prompt_text=prompt_text if prompt_text is not None else prompt, system_text=system_text
        )
        input_tokens = estimate_messages_tokens(resolved_messages)
        self.gate.enforce(input_tokens)

        api_key = self.settings.require_model_key()
        base_url = str(self.settings.model_base_url).rstrip("/")
        url = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model_name,
            "messages": resolved_messages,
            "response_format": {"type": "json_object"},
            "temperature": 0,
            "max_tokens": int(getattr(self.settings, "max_output_tokens", 3000)),
            "stream": False,
        }

        attempt = 0
        while True:
            if attempt > 0:
                delay = self.retry_delays[min(attempt - 1, len(self.retry_delays) - 1)]
                self.sleep(delay)
            started = self.monotonic()
            try:
                response = self.client.post(
                    url,
                    headers=headers,
                    json=payload,
                    timeout=float(getattr(self.settings, "http_timeout_sec", 20.0)),
                )
                latency_ms = int((self.monotonic() - started) * 1000)
            except (httpx.TimeoutException, httpx.RequestError) as exc:
                latency_ms = int((self.monotonic() - started) * 1000)
                code = "timeout" if isinstance(exc, httpx.TimeoutException) else "network_error"
                self._write_usage(
                    job_id=job_id,
                    model_name=model_name,
                    latency_ms=latency_ms,
                    error_code=code,
                )
                if attempt < self.max_retries:
                    attempt += 1
                    continue
                return GatewayResult(
                    ok=False,
                    retryable=True,
                    error_code=code,
                    error_excerpt=sanitize_error(exc),
                    latency_ms=latency_ms,
                )

            status = int(response.status_code)
            if status == 200:
                try:
                    body = response.json()
                    choice = body["choices"][0]
                    content = choice["message"]["content"]
                    if not isinstance(content, str):
                        raise ValueError("model content is not a string")
                    finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None
                    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
                    prompt_tokens = int(usage.get("prompt_tokens") or input_tokens)
                    completion_tokens = int(usage.get("completion_tokens") or 0)
                    cached_tokens = int(
                        usage.get("prompt_cache_hit_tokens")
                        or usage.get("cached_tokens")
                        or 0
                    )
                except (ValueError, KeyError, TypeError, IndexError) as exc:
                    self._write_usage(
                        job_id=job_id,
                        model_name=model_name,
                        http_status=status,
                        latency_ms=latency_ms,
                        error_code="invalid_response",
                    )
                    return GatewayResult(
                        ok=False,
                        retryable=False,
                        error_code="invalid_response",
                        http_status=status,
                        latency_ms=latency_ms,
                        error_excerpt=sanitize_error(exc),
                    )
                cost = compute_cost_usd(
                    prompt_tokens,
                    completion_tokens,
                    input_price_per_mtok=self.settings.input_price_per_mtok,
                    output_price_per_mtok=self.settings.output_price_per_mtok,
                )
                self._write_usage(
                    job_id=job_id,
                    model_name=model_name,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cached_tokens=cached_tokens,
                    cost_usd=cost,
                    http_status=status,
                    latency_ms=latency_ms,
                    error_code=None,
                )
                self.logger.info(
                    "gateway_call",
                    job_id=job_id,
                    model_name=model_name,
                    http_status=status,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cost_usd=cost,
                    latency_ms=latency_ms,
                )
                return GatewayResult(
                    ok=True,
                    content=content,
                    cached=False,
                    http_status=status,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cached_tokens=cached_tokens,
                    cost_usd=cost,
                    latency_ms=latency_ms,
                    finish_reason=str(finish_reason) if finish_reason is not None else None,
                )

            retryable = status in RETRY_STATUSES or status >= 500
            error_code = f"http_{status}"
            error_excerpt = None
            try:
                body = response.json()
                if isinstance(body, dict):
                    err = body.get("error")
                    if isinstance(err, dict) and err.get("message"):
                        error_excerpt = sanitize_error(str(err["message"]))
            except ValueError:
                pass
            self._write_usage(
                job_id=job_id,
                model_name=model_name,
                http_status=status,
                latency_ms=latency_ms,
                error_code=error_code,
            )
            if retryable and attempt < self.max_retries:
                attempt += 1
                continue
            return GatewayResult(
                ok=False,
                retryable=retryable,
                error_code=error_code,
                http_status=status,
                latency_ms=latency_ms,
                error_excerpt=error_excerpt,
            )

    # Convenience alias used by some callers.
    complete = complete_json


Gateway = AiGateway
GatewayClient = AiGateway
DeepSeekGateway = AiGateway


def gateway_result_from_cached(cached_row: dict[str, Any]) -> GatewayResult:
    return GatewayResult(ok=True, content=cached_row.get("output_json"), cached=True)


__all__ = ["AiGateway", "Gateway", "GatewayResult", "BudgetGateError"]
