"""Shared error handling for the two HTTP model adapters."""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from ..http_errors import SSRFBlockedError
from .types import LLMError

RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})


def _retry_after_ms(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return max(0, int(value) * 1000)
    except ValueError:
        pass
    try:
        retry_at = parsedate_to_datetime(value)
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        return max(0, math.ceil((retry_at - datetime.now(timezone.utc)).total_seconds() * 1000))
    except (TypeError, ValueError, OverflowError):
        return None


def _error_kind(error: dict[str, Any], status_code: int | None = None) -> str:
    codes = {str(error.get(key) or "") for key in ("code", "type")}
    if codes & {"context_length_exceeded", "context_window_exceeded", "context_overflow"}:
        return "context_overflow"
    if status_code == 429 or codes & {"rate_limit_error", "rate_limit_exceeded"}:
        return "rate_limit"
    if status_code in RETRYABLE_STATUS_CODES or codes & {"overloaded_error", "server_error"}:
        return "transient"
    return "upstream"


async def http_response_error(response: httpx.Response) -> LLMError:
    body = (await response.aread()).decode("utf-8", errors="replace")
    try:
        payload = json.loads(body)
    except ValueError:
        payload = None
    error = payload.get("error") if isinstance(payload, dict) else None
    return LLMError(
        f"Upstream LLM HTTP {response.status_code}: {body[:500]}",
        status_code=response.status_code,
        kind=_error_kind(error if isinstance(error, dict) else {}, response.status_code),
        retry_after_ms=_retry_after_ms(response.headers.get("Retry-After")),
    )


def stream_error(error: Any) -> LLMError:
    if isinstance(error, dict):
        return LLMError(
            str(error.get("message") or "Upstream LLM stream error"),
            kind=_error_kind(error),
        )
    return LLMError(str(error))


def transport_error(
    exc: httpx.HTTPError | ConnectionError | SSRFBlockedError, *, started: bool = False,
) -> LLMError:
    if isinstance(exc, SSRFBlockedError):
        return LLMError(
            "Model provider request blocked by outbound network policy",
            kind="policy_blocked", semantic_output_started=started,
        )
    transient = isinstance(
        exc, (httpx.NetworkError, httpx.RemoteProtocolError, httpx.TimeoutException, ConnectionError)
    )
    kind = "incomplete_stream" if started else ("transient" if transient else "upstream")
    message = "Upstream LLM stream interrupted" if started else "Upstream LLM transport error"
    return LLMError(f"{message}: {exc}", kind=kind, semantic_output_started=started)


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"Invalid JSON constant: {value}")


def is_json_object(arguments: str) -> bool:
    try:
        return isinstance(json.loads(arguments, parse_constant=_reject_json_constant), dict)
    except (ValueError, RecursionError):
        return False
