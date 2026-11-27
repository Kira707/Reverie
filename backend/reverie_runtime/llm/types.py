"""Pure dataclasses and error types for LLM streaming and accounting."""

from __future__ import annotations

from dataclasses import dataclass, field


class LLMError(RuntimeError):
    """Raised on upstream HTTP failures, malformed streams, or length-truncated empty outputs."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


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


@dataclass(frozen=True, slots=True)
class LLMDelta:
    """Single streamed increment; the terminal delta carries ``result``."""

    content_delta: str = ""
    reasoning_delta: str = ""
    finish_reason: str | None = None
    result: LLMResult | None = None
