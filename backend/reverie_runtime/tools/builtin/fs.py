"""Workspace filesystem and autonomous retrieval tools (read, write, edit, glob, grep).

Every path passes through ``contained_path()``. ``write`` and ``edit`` attach a standard
unified diff in ``ToolOutput.ui_diff`` exclusively for UI rendering without polluting
the model-visible ``content`` payload.
"""

from __future__ import annotations

import asyncio
import codecs
import difflib
import fnmatch
import io
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from ...protocols import ToolContext, ToolOutput
from ...sandbox.process import run_process
from ...sandbox.workspace import (
    PathContainmentError, WorkspaceQuotaManager, contained_path, open_contained_file,
    run_workspace_operation, workspace_relative_path,
)

_DEFAULT_READ_WINDOW = 250
_READ_CHUNK_BYTES = 64 * 1024
_READ_OUTPUT_BYTES = 64 * 1024
_READ_LINE_BYTES = 16 * 1024
_LINE_END = re.compile(r"[\n\v\f\x1c-\x1e\x85\u2028\u2029]")
_PAGE_MARKER = re.compile(r"(?:-{5,}|<!--\s*page\s*(\d+)\s*-->)", re.IGNORECASE)
_MAX_GLOB_RESULTS = 200
_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv"})


def _unified_diff(rel_path: str, before: str, after: str) -> str:
    lines = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f"a/{rel_path}",
        tofile=f"b/{rel_path}",
    )
    return "".join(lines)


def _parsed_original(root: Path, rel: str) -> str | None:
    try:
        with open_contained_file(root, ".parsed/catalog.json") as stream:
            raw = json.load(stream)
    except (OSError, ValueError):
        return None
    documents = raw.get("documents", raw) if isinstance(raw, dict) else None
    if not isinstance(documents, dict):
        return None
    matches = [
        key for key, entry in documents.items()
        if isinstance(entry, dict) and entry.get("parsed_path") == rel
        and (entry.get("parse_status") == "ready" or entry.get("status") == "completed")
    ]
    return matches[0] if len(matches) == 1 else None


def _scan_read_lines(
    root: Path, rel: str, start: int, end: int, *, track_pages: bool = False,
) -> tuple[int, list[str], tuple[int, int] | None]:
    decoder = io.IncrementalNewlineDecoder(codecs.getincrementaldecoder("utf-8")(), True)
    rows: list[str] = []
    fragments: list[str] = []
    line_number = 1
    line_bytes = 0
    output_bytes = 0
    clipped = False
    line_open = False
    budget_exhausted = False
    marker_candidate = ""
    page = 1
    first_page = last_page = None

    def consume(segment: str, *, newline: bool) -> None:
        nonlocal line_number, line_bytes, clipped, line_open, output_bytes, budget_exhausted
        nonlocal marker_candidate, page, first_page, last_page
        if track_pages and line_number <= end:
            marker_candidate += segment[:max(0, 129 - len(marker_candidate))]
            if newline:
                marker = _PAGE_MARKER.fullmatch(marker_candidate.strip()) if len(marker_candidate) < 129 else None
                if marker:
                    page = int(marker[1]) if marker[1] and len(marker[1]) <= 9 else page + 1
                marker_candidate = ""
        if start <= line_number <= end and not budget_exhausted:
            if segment and not clipped:
                raw = segment.encode("utf-8")
                room = _READ_LINE_BYTES - line_bytes
                kept = raw[:room]
                fragments.append(kept.decode("utf-8", errors="ignore"))
                line_bytes += len(kept)
                clipped = len(raw) > room
            if newline:
                prefix = f"{line_number:>5} | "
                marker = " ... [line truncated]" if clipped else ""
                row_bytes = len(prefix) + line_bytes + len(marker) + 1
                if output_bytes + row_bytes > _READ_OUTPUT_BYTES:
                    budget_exhausted = True
                else:
                    rows.append(prefix + "".join(fragments) + marker)
                    output_bytes += row_bytes
                    if first_page is None:
                        first_page = page
                    last_page = page
                fragments.clear()
                line_bytes = 0
                clipped = False
        if newline:
            line_number += 1
            line_open = False
        elif segment:
            line_open = True

    with open_contained_file(root, rel) as source:
        if os.fstat(source.fileno()).st_size == 0:
            return 0, [], None
        while True:
            raw = source.read(_READ_CHUNK_BYTES)
            text = decoder.decode(raw, final=not raw)
            offset = 0
            for match in _LINE_END.finditer(text):
                consume(text[offset:match.start()], newline=True)
                offset = match.end()
            consume(text[offset:], newline=False)
            if not raw:
                break
    if line_open:
        consume("", newline=True)
    pages = (first_page, last_page) if track_pages and first_page is not None and last_page is not None else None
    return line_number - 1, rows, pages


async def tool_read(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    rel = workspace_relative_path(args["path"]).as_posix()
    start = max(1, int(args.get("start_line") or 1))
    explicit_end = args.get("end_line")
    end = start + _DEFAULT_READ_WINDOW - 1 if explicit_end is None else int(explicit_end)
    if end < start:
        raise ValueError(f"end_line ({end}) must be >= start_line ({start})")

    parsed = rel.casefold().startswith(".parsed/") and rel.casefold().endswith(".md")
    original = await asyncio.to_thread(_parsed_original, ctx.workspace_root, rel) if parsed else None
    source: dict[str, Any] = {"source_kind": "document" if parsed else "workspace", "path": rel}
    if parsed:
        source["parsed_path"] = rel
    if original:
        source["original_path"] = original
    total, numbered, pages = await asyncio.to_thread(
        _scan_read_lines, ctx.workspace_root, rel, start, end,
        track_pages=bool(original and original.casefold().endswith(".pdf")),
    )
    if total == 0:
        return ToolOutput(content=f"[{rel}] (empty file, 0 lines)", source=source)

    if start > total:
        return ToolOutput(
            content=f"[{rel}] start_line={start} exceeds total lines ({total}).",
            is_error=True,
            source=source,
        )

    end = start + len(numbered) - 1
    source.update(start_line=start, end_line=end)
    if pages:
        source.update(start_page=pages[0], end_page=pages[1])
    header = f"[{rel} | lines {start}-{end} of {total}]"
    footer = ""
    if end < total:
        footer = f"\n... ({total - end} more lines; call read with start_line={end + 1} to continue)"
    return ToolOutput(content=f"{header}\n" + "\n".join(numbered) + footer, source=source)


async def tool_write(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    rel = workspace_relative_path(args["path"]).as_posix()
    content = str(args["content"])
    encoded = content.encode("utf-8")

    ws = WorkspaceQuotaManager(ctx.workspace_root, ctx.max_workspace_bytes)

    def write() -> tuple[bool, str]:
        with ws.transaction():
            try:
                with io.TextIOWrapper(open_contained_file(ws.root, rel), encoding="utf-8") as stream:
                    previous = stream.read()
            except FileNotFoundError:
                ws.write_bytes(rel, encoded)
                return False, ""
            ws.write_bytes(rel, encoded)
            return True, previous

    async with ws.async_transaction():
        existed, previous = await run_workspace_operation(write)
    diff_str = _unified_diff(rel, previous, content)
    line_count = len(content.splitlines())
    verb = "Updated" if existed else "Created"
    return ToolOutput(
        content=f"{verb} {rel} ({line_count} lines, {len(encoded)} bytes).",
        ui_diff=diff_str,
    )


async def tool_edit(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    rel = workspace_relative_path(args["path"]).as_posix()

    old_text = str(args["old_text"])
    new_text = str(args["new_text"])
    replace_all = bool(args.get("replace_all", False))
    if not old_text:
        raise ValueError("old_text must not be empty")

    ws = WorkspaceQuotaManager(ctx.workspace_root, ctx.max_workspace_bytes)

    def edit() -> ToolOutput:
        with ws.transaction():
            with io.TextIOWrapper(open_contained_file(ws.root, rel), encoding="utf-8") as stream:
                before = stream.read()
            occurrences = before.count(old_text)
            if occurrences == 0:
                return ToolOutput(
                    content=f"Edit failed: old_text not found in {args['path']}. Read the file first to verify exact text.",
                    is_error=True,
                )
            if occurrences > 1 and not replace_all:
                return ToolOutput(
                    content=(
                        f"Edit failed: old_text matched {occurrences} times in {args['path']}. "
                        "Provide more surrounding context or set replace_all=true."
                    ),
                    is_error=True,
                )
            count = occurrences if replace_all else 1
            after = before.replace(old_text, new_text, count)
            ws.write_bytes(rel, after.encode("utf-8"))
        return ToolOutput(
            content=f"Edited {rel}: replaced {count} occurrence(s).",
            ui_diff=_unified_diff(rel, before, after),
        )

    async with ws.async_transaction():
        return await run_workspace_operation(edit)


def _glob_sync(root: Path, base: Path, pattern: str) -> tuple[list[str], bool]:
    matches: list[str] = []
    if not base.exists():
        return matches, False

    for candidate in base.glob(pattern):
        if candidate.is_dir():
            continue
        try:
            resolved = candidate.resolve()
            if not resolved.is_relative_to(root):
                continue
            rel_parts = resolved.relative_to(root).parts
            if any(part in _SKIP_DIRS for part in rel_parts):
                continue
            matches.append(resolved.relative_to(root).as_posix())
        except OSError:
            continue

    matches.sort()
    truncated = len(matches) > _MAX_GLOB_RESULTS
    return matches[:_MAX_GLOB_RESULTS], truncated


async def tool_glob(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    base_dir = str(args.get("base_dir") or ".")
    base = contained_path(ctx.workspace_root, base_dir)
    if not base.exists():
        raise FileNotFoundError(f"Directory not found: {base_dir}")
    pattern = str(args["pattern"])

    matches, truncated = await asyncio.to_thread(
        _glob_sync, ctx.workspace_root.resolve(), base, pattern
    )
    if not matches:
        return ToolOutput(content=f"No files matched pattern '{pattern}' under '{base_dir}'.")
    body = "\n".join(matches)
    if truncated:
        body += f"\n... (truncated to first {_MAX_GLOB_RESULTS} files)"
    return ToolOutput(content=body)


def _python_grep_sync(
    root: Path,
    search_target: Path,
    pattern: str,
    file_glob: str | None,
    context_lines: int,
    max_matches: int,
) -> tuple[list[str], bool]:
    regex = re.compile(pattern)
    results: list[str] = []
    match_count = 0
    truncated = False

    def _scan_file(fp: Path) -> None:
        nonlocal match_count, truncated
        if truncated:
            return
        rel = fp.relative_to(root).as_posix()
        if file_glob and not (fnmatch.fnmatch(fp.name, file_glob) or fnmatch.fnmatch(rel, file_glob)):
            return
        try:
            with io.TextIOWrapper(open_contained_file(root, rel), encoding="utf-8") as stream:
                text = stream.read()
        except (OSError, ValueError):
            return

        lines = text.splitlines()
        for idx, line in enumerate(lines):
            if regex.search(line):
                match_count += 1
                if match_count > max_matches:
                    truncated = True
                    return
                lo = max(0, idx - context_lines)
                hi = min(len(lines) - 1, idx + context_lines)
                for cur in range(lo, hi + 1):
                    sep = ":" if cur == idx else "-"
                    results.append(f"{rel}{sep}{cur + 1}{sep}{lines[cur]}")
                if context_lines > 0:
                    results.append("--")

    if search_target.is_file():
        _scan_file(search_target)
        return results, truncated

    file_list: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(search_target, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for name in sorted(filenames):
            file_list.append(Path(dirpath) / name)

    for fp in file_list:
        _scan_file(fp)
        if truncated:
            break
    return results, truncated


async def tool_grep(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    root = ctx.workspace_root.resolve()
    search_rel = str(args.get("path") or ".")
    target = root / workspace_relative_path(search_rel).as_posix()
    if contained_path(root, search_rel) != target:
        raise PathContainmentError("Search path contains a symlink")
    if not target.exists():
        raise FileNotFoundError(f"Path not found: {search_rel}")

    pattern = str(args["pattern"])
    file_glob = args.get("glob")
    context_lines = max(0, min(5, int(args.get("context_lines") or 0)))
    max_matches = max(1, min(200, int(args.get("max_matches") or 80)))

    # Validate regex upfront for deterministic error messages.
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"Invalid regular expression: {exc}") from exc

    rg_bin = shutil.which("rg")
    if rg_bin:
        rel_target = target.relative_to(root).as_posix() or "."
        argv = [
            rg_bin,
            "--line-number",
            "--no-heading",
            "--color=never",
            "--path-separator=/",
            "--hidden",
            "--glob=!.git/**",
            "--glob=!node_modules/**",
            "--glob=!__pycache__/**",
            "--glob=!.venv/**",
        ]
        if context_lines > 0:
            argv.append(f"-C{context_lines}")
        if file_glob:
            argv.extend(["--glob", str(file_glob)])
        argv.extend(["--", pattern, rel_target])

        async with WorkspaceQuotaManager(root).async_transaction():
            if contained_path(root, search_rel) != target:
                raise PathContainmentError("Search path contains a symlink")
            exit_code, stdout, stderr, _ = await run_process(
                argv, cwd=root, stdin=asyncio.subprocess.DEVNULL,
            )
        if exit_code in (0, 1):
            if stdout.omitted:
                # Preserve the original first-match ordering and avoid parsing a cut line.
                prefix = stdout.head
                preview = prefix[:prefix.rfind(b"\n")] if b"\n" in prefix else prefix
                text = preview.decode("utf-8", errors="replace")
            else:
                text = stdout.text()
            raw_lines = [
                line[2:] if line.startswith("./") else line for line in text.splitlines()
            ]
            truncated = len(raw_lines) > max_matches
            lines = raw_lines[:max_matches]
            if not lines:
                return ToolOutput(content=f"No matches for pattern '{pattern}'.")
            out = "\n".join(lines)
            if truncated:
                out += f"\n... (truncated to {max_matches} lines)"
            if stdout.omitted:
                out += "\n... (search output exceeded the capture limit)"
            return ToolOutput(content=out)
        err = stderr.text().strip()
        if err:
            return ToolOutput(content=f"grep failed: {err}", is_error=True)

    lines, truncated = await asyncio.to_thread(
        _python_grep_sync, root, target, pattern, file_glob, context_lines, max_matches
    )
    if not lines:
        return ToolOutput(content=f"No matches for pattern '{pattern}'.")
    out = "\n".join(lines)
    if truncated:
        out += f"\n... (truncated to {max_matches} matches)"
    return ToolOutput(content=out)


HANDLERS = {
    "read": tool_read,
    "write": tool_write,
    "edit": tool_edit,
    "glob": tool_glob,
    "grep": tool_grep,
}
