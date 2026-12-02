"""Pure dataclasses and error types for LLM streaming and accounting."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field


class LLMError(RuntimeError):
    """Raised on upstream HTTP failures, malformed streams, or length-truncated empty outputs."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        kind: str = "upstream",
        retry_after_ms: int | None = None,
        semantic_output_started: bool = False,
        usage: LLMUsage | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.kind = kind
        self.retry_after_ms = retry_after_ms
        self.semantic_output_started = semantic_output_started
        self.usage = usage


class LLMQuotaExceeded(LLMError):
    """The admission policy rejected a request before it reached the provider."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=402, kind="quota_exceeded")


@dataclass(frozen=True, slots=True)
class LLMToolCall:
    id: str
    name: str
    arguments: str

    def to_openai_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": self.arguments,
            },
        }


def validate_tool_call_ids(ids: Iterable[str], *, usage: LLMUsage | None = None) -> None:
    seen = set()
    for call_id in ids:
        if call_id in seen:
            raise LLMError(
                f"Duplicate tool call ID {call_id!r} in one batch",
                kind="invalid_tool_call",
                semantic_output_started=True,
                usage=usage,
            )
        seen.add(call_id)


@dataclass(frozen=True, slots=True)
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0


@dataclass(frozen=True, slots=True)
class LLMResult:
    content: str
    reasoning: str = ""
    tool_calls: list[LLMToolCall] = field(default_factory=list)
    finish_reason: str = "stop"
    usage: LLMUsage = field(default_factory=LLMUsage)
    model: str = ""

    @property
    def truncated(self) -> bool:
        return self.finish_reason in ("length", "max_tokens")


@dataclass(frozen=True, slots=True)
class LLMDelta:
    """Streamed increment. Tool progress signals output without exposing incomplete arguments."""

    content_delta: str = ""
    reasoning_delta: str = ""
    finish_reason: str | None = None
    result: LLMResult | None = None
    tool_delta: bool = False
