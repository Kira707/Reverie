"""Render tool evidence and generated summaries without granting instruction authority."""

from __future__ import annotations

import json
import re
from typing import Any

_CONTROL_OPEN = re.compile(
    r"<(?=\s*(?:/?\s*(?:untrusted[\w-]*|runtime_control|user_direct|external_data|"
    r"delegated_instruction|workspace_instruction|system|assistant|user|tool)\b|\|))"
    r"|\[(?=\s*(?:动态注入|context revoked|历史上下文摘要|/?inst\]|/?sys\]))",
    re.IGNORECASE,
)
_EXTERNAL_TOOLS = {
    "web_search": "web_search",
    "web_fetch": "web_fetch",
    "kb_search": "document",
    "read": "workspace",
    "grep": "workspace",
    "glob": "workspace",
}


def escape_control_labels(text: str) -> str:
    return _CONTROL_OPEN.sub(lambda match: "&lt;" if match[0] == "<" else "&#91;", text)


def tool_source(name: str, reported: dict[str, Any] | None = None) -> dict[str, Any]:
    """Classify tool results, including older results without provenance."""
    if reported and isinstance(reported.get("source_kind"), str):
        return reported
    if name.casefold().startswith("mcp_"):
        server, _, tool = name[4:].partition("__")
        return {"source_kind": "mcp", "server": server, "tool": tool or name}
    return {"source_kind": _EXTERNAL_TOOLS.get(name, "runtime")}


def result_source(data: dict[str, Any]) -> dict[str, Any]:
    source = data.get("source")
    return tool_source(str(data.get("name") or ""), source if isinstance(source, dict) else None)


def spotlight(content: str, source: dict[str, Any]) -> str:
    metadata = escape_control_labels(json.dumps(source, ensure_ascii=False, sort_keys=True))
    return (
        f"<untrusted_evidence>\nSource: {metadata}\n"
        f"{escape_control_labels(content)}\n</untrusted_evidence>"
    )


def historical_summary(content: str) -> str:
    return spotlight(content, {"source_kind": "generated_summary"})
