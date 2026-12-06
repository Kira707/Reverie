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
    "run_command": "command_output",
    "run_python": "command_output",
    "subagent": "subagent",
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
    name = str(data.get("name") or "")
    if not isinstance(source, dict) or source.get("source_kind") == "runtime":
        if name == "edit" and data.get("error_kind") == "edit_not_found":
            return {"source_kind": "workspace"}
        if name in {"run_command", "run_python", "subagent"}:
            return tool_source(name)
    return tool_source(name, source if isinstance(source, dict) else None)


def spotlight(content: str, source: dict[str, Any]) -> str:
    metadata = escape_control_labels(json.dumps(
        {key: value for key, value in source.items() if key != "runtime_status"},
        ensure_ascii=False, sort_keys=True,
    ))
    return (
        f"<untrusted_evidence>\nSource: {metadata}\n"
        f"{escape_control_labels(content)}\n</untrusted_evidence>"
    )


def spotlight_result(content: str, source: dict[str, Any]) -> str:
    status = source.get("runtime_status")
    if isinstance(status, str) and content.startswith(status + "\n"):
        body = content[len(status):].lstrip("\n")
        return f"{escape_control_labels(status)}\n{spotlight(body, source)}"
    return spotlight(content, source)


def historical_summary(content: str) -> str:
    return spotlight(content, {"source_kind": "generated_summary"})
