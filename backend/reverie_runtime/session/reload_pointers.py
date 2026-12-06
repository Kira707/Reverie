"""Deterministic, bounded reload instructions for folded tool results."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .provenance import escape_control_labels, result_source

_ARGUMENT_KEYS = {
    "read": ("path", "start_line", "end_line"),
    "write": ("path",),
    "edit": ("path", "replace_all"),
    "glob": ("base_dir", "pattern"),
    "grep": ("path", "pattern", "glob", "fixed_strings"),
    "run_command": ("cwd", "command", "argv"),
    "run_python": ("code",),
    "kb_search": ("query",),
    "load_skill": ("name", "resource_path", "start_line", "max_lines"),
}


def key_arguments(name: str, raw: Any) -> dict[str, Any]:
    try:
        args = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return {}
    if not isinstance(args, dict):
        return {}
    return {key: args[key] for key in _ARGUMENT_KEYS.get(name, ()) if key in args}


def _clip(value: Any, limit: int) -> str:
    text = str(value).replace("\r", r"\r").replace("\n", r"\n")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def reload_pointer(result: dict[str, Any], args: dict[str, Any]) -> str:
    name = str(result.get("name") or "tool")
    body = str(result.get("content") or "")
    source = result_source(result)
    archives = [
        item["path"] for item in result.get("artifacts") or []
        if item.get("kind") == "tool_output" and item.get("path")
    ]
    if name == "read":
        span = re.match(r"\[[^\n]*?\s\|\s(?:lines|entries) (\d+)-(\d+) of (\d+)\]", body)
        start = source.get("start_line") or (span[1] if span else args.get("start_line", 1))
        end = source.get("archive_end_line") or source.get("end_line") or (span[2] if span else "?")
        total = source.get("total_lines") or (span[3] if span else "?")
        path = _clip(source.get("path") or args.get("path", "?"), 180)
        details = f"read path={path}, lines {start}–{end} of {total}"
    elif name in {"glob", "grep"}:
        scope = _clip(args.get("path") or args.get("base_dir") or ".", 95)
        pattern = _clip(args.get("pattern", "?"), 90)
        matches = source.get("matches") or []
        if not matches and name == "glob" and body and not body.startswith("No files matched"):
            matches = body.splitlines()[:3]
        if not matches and name == "grep":
            path = ""
            for row in body.splitlines():
                if group := re.fullmatch(r"(.+) \(\d+ match\(es\)\)", row):
                    path = group[1]
                elif path and (hit := re.match(r"\s*(\d+):", row)):
                    matches.append(f"{path}:{hit[1]}")
                    if len(matches) == 3:
                        break
        locations = ", ".join(_clip(hit, 70) for hit in matches[:3])
        details = f"scope={scope}, pattern={pattern}"
        if args.get("glob"):
            details += f", file glob={_clip(args['glob'], 55)}"
        if args.get("fixed_strings"):
            details += ", fixed_strings=true"
        if locations:
            details += f"; first matches: {locations}"
    elif name in {"run_command", "run_python"}:
        exit_code = re.search(r"\bexit_code=(-?\d+)", body)
        details = f"cwd={_clip(args.get('cwd', '.'), 100)}, exit={exit_code[1] if exit_code else 'unknown'}"
        if result.get("is_error"):
            stderr = body.partition("STDERR:\n")[2].split("\n\n", 1)[0]
            lines = stderr.splitlines()
            detail = _clip(lines[-1], 105) if lines else result.get("error_kind", "execution error")
            signature = hashlib.sha256(f"{exit_code[1] if exit_code else ''}\0{detail}".encode()).hexdigest()[:12]
            details += f"; error={detail} ({signature})"
    elif name == "kb_search":
        citations = result.get("citations") or []
        details = "; ".join(
            f"{_clip(c.get('chunk_id', '?'), 48)} → {_clip(c.get('parsed_path', '?'), 110)} "
            f"p.{c.get('page_no') or '?'} L{c.get('start_line', '?')}–L{c.get('end_line', '?')}"
            for c in citations[:2]
        ) or f"re-run query={_clip(args.get('query', '?'), 130)}"
        if len(citations) > 2:
            details += f"; +{len(citations) - 2} more (re-run search)"
    elif name == "load_skill":
        details = f"name={_clip(args.get('name') or source.get('name', '?'), 90)}"
        resource = args.get("resource_path") or source.get("resource_path")
        if resource:
            details += f", resource_path={_clip(resource, 110)}, start_line={args.get('start_line', 1)}"
            if source.get("next_line"):
                details += f", next start_line={source['next_line']}"
        else:
            resources = source.get("resources") or re.findall(r"(?m)^- ((?:scripts|references)/[^\n]+)", body)
            if resources:
                details += "; resources: " + ", ".join(_clip(path, 75) for path in resources[:3])
    else:
        first_line = body.partition("\n")[0]
        details = f"{len(body)} chars; preview: {_clip(first_line, 110)}"
    archive = f"; read archive={archives[-1]}" if archives else ""
    return escape_control_labels(f"[Folded {name} output | {details}{archive}]")
