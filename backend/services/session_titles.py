"""Deterministic titles and optional bounded, stateless title generation."""

import re
from pathlib import Path

from backend.reverie_runtime.context import RuntimeContext
from backend.reverie_runtime.llm.types import LLMResult

_PROMPT = Path(__file__).resolve().parents[1] / "reverie_runtime" / "data" / "prompts" / "title.md"
_MODE_PREFIX = re.compile(r"^/(plan|goal|standard)(?:\s+|$)", re.I)


def fallback_title(content: str) -> str:
    clean = _MODE_PREFIX.sub("", " ".join(content.split()))
    return (clean[:48] + ("..." if len(clean) > 48 else "")) or "New Session"


async def request_title(ctx: RuntimeContext, content: str) -> tuple[str | None, LLMResult]:
    result = await ctx.model.complete([
        {"role": "system", "content": _PROMPT.read_text(encoding="utf-8").strip()},
        {"role": "user", "content": content[:1500]},
    ], max_tokens=64, overrides={"thinking_effort": "off"})
    line = next((line.strip() for line in result.content.splitlines() if line.strip()), "")
    title = " ".join(line.strip(" \t\"'`“”‘’«»#").split()[:12])[:56].rstrip(" .。!！?？:：")
    return (title or None) if not result.truncated and not result.tool_calls else None, result
