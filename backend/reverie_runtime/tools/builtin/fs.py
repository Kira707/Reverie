"""Workspace filesystem and autonomous retrieval tools (read, write, edit, glob, grep).

Every path passes through ``contained_path()``. ``write`` and ``edit`` attach a standard
unified diff in ``ToolOutput.ui_diff`` exclusively for UI rendering without polluting
the model-visible ``content`` payload.
"""

from __future__ import annotations

import asyncio
from bisect import bisect_left
import codecs
import difflib
import fnmatch
import hashlib
import io
import json
import os
import re
import shutil
import threading
from itertools import islice
from pathlib import Path
from typing import Any

from ...protocols import ToolContext, ToolOutput
from ...context_engine.workspace_rules import workspace_rule_name
from ...sandbox.process import run_process
from ...sandbox.workspace import (
    PathContainmentError, WorkspaceQuotaManager, contained_path, finish_workspace_operation, open_contained_file,
    run_workspace_operation, workspace_relative_path,
)

_DEFAULT_READ_WINDOW = 250
_EDIT_MATCH_HINTS = 5
_DISPLAY_LINE_PREFIX = re.compile(r"^[ \t]*\d+ \| ?", re.MULTILINE)
_FILE_NEWLINE = re.compile(r"\r\n|\r|\n")
_READ_CHUNK_BYTES = 64 * 1024
_READ_OUTPUT_BYTES = 64 * 1024
_READ_LINE_BYTES = 16 * 1024
_LINE_END = re.compile(r"[\n\v\f\x1c-\x1e\x85\u2028\u2029]")
_PAGE_MARKER = re.compile(r"(?:-{5,}|<!--\s*page\s*(\d+)\s*-->)", re.IGNORECASE)
_MAX_GLOB_RESULTS = 200
_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv"})


def _unified_diff(rel_path: str, before: str, after: str) -> str:
    lines = difflib.unified_diff(
        _normalize_newlines(before).splitlines(keepends=True),
        _normalize_newlines(after).splitlines(keepends=True),
        fromfile=f"a/{rel_path}",
        tofile=f"b/{rel_path}",
    )
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                   for line in lines)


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


async def _run_cancellable_read(function, *args, **kwargs):
    stop = threading.Event()
    operation = asyncio.create_task(asyncio.to_thread(function, *args, stop=stop, **kwargs))
    try:
        return await asyncio.shield(operation)
    except asyncio.CancelledError:
        stop.set()
        try:
            await finish_workspace_operation(operation)
        except Exception:
            # Cancellation owns the outcome, including errors from a read already unwinding.
            pass
        raise


def scan_read_lines(
    root: Path, rel: str, start: int, end: int, *,
    stop: threading.Event, track_pages: bool = False, numbered: bool = True,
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
                prefix = f"{line_number:>5} | " if numbered else ""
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
        while not stop.is_set():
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


def _directory_rows(
    root: Path, directory: Path, start: int, end: int, *, stop: threading.Event,
) -> tuple[int, list[str]]:
    entries = []
    for child in directory.iterdir():
        if stop.is_set():
            break
        try:
            safe_child = contained_path(root, child.relative_to(root).as_posix())
        except (OSError, PathContainmentError):
            continue
        if safe_child.is_dir():
            entries.append((child.name, "dir"))
        elif safe_child.is_file():
            entries.append((child.name, "file"))
    entries.sort(key=lambda entry: (entry[0].casefold(), entry[0]))
    return len(entries), [
        f"{index:>5} | {kind:<4} {name}"
        for index, (name, kind) in enumerate(entries[start - 1:end], start)
    ]


async def tool_read(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    rel = workspace_relative_path(args["path"]).as_posix()
    start = args.get("start_line", 1)
    end = args.get("end_line", start + _DEFAULT_READ_WINDOW - 1)
    path = contained_path(ctx.workspace_root, rel)
    directory = path.is_dir()

    parsed = rel.casefold().startswith(".parsed/") and rel.casefold().endswith(".md")
    original = await run_workspace_operation(_parsed_original, ctx.workspace_root, rel) if parsed else None
    source: dict[str, Any] = {"source_kind": "document" if parsed else "workspace", "path": rel}
    if parsed:
        source["parsed_path"] = rel
    if original:
        source["original_path"] = original
    pages = None
    if directory:
        # Bound each listing page before the L3 preview is applied.
        total, numbered = await _run_cancellable_read(
            _directory_rows, ctx.workspace_root.resolve(), path, start, min(end, start + 249),
        )
    else:
        total, numbered, pages = await _run_cancellable_read(
            scan_read_lines, ctx.workspace_root, rel, start, end,
            track_pages=bool(original and original.casefold().endswith(".pdf")),
        )
    unit = "entries" if directory else "lines"
    if total == 0:
        empty = "directory" if directory else "file"
        return ToolOutput(content=f"[{rel}] (empty {empty}, 0 {unit})", source=source)

    if start > total:
        return ToolOutput(
            content=f"[READ_RANGE] {rel}: start_line={start} exceeds total {unit} ({total}).",
            is_error=True, error_kind="invalid_arguments", source=source,
        )

    end = start + len(numbered) - 1
    source.update(start_line=start, end_line=end, total_lines=total)
    if directory:
        source["directory"] = True
    if pages:
        source.update(start_page=pages[0], end_page=pages[1])
    if end < total:
        source["next_start_line"] = end + 1
    return ToolOutput(
        content=format_read_page(rel, unit, start, end, total, numbered),
        source=source, read_total_lines=total,
    )


def format_read_page(path: str, unit: str, start: int, end: int, total: int, rows: list[str]) -> str:
    parts = [f"[{path} | {unit} {start}-{end} of {total}]", *rows]
    if end < total:
        parts.append(f"... ({total - end} more {unit}; call read with next_start_line={end + 1} "
                     f"as start_line={end + 1} to continue)")
    if unit == "lines" and end < total:
        parts.append("For edit.old_text, copy the text without the displayed line-number prefixes.")
    return "\n".join(parts)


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
    if workspace_rule_name(rel) is not None:
        ctx.metadata["written_workspace_rule"] = (rel, hashlib.sha256(encoded).hexdigest())
    diff_str = _unified_diff(rel, previous, content)
    line_count = len(content.splitlines())
    verb = "Updated" if existed else "Created"
    return ToolOutput(
        content=f"{verb} {rel} ({line_count} lines, {len(encoded)} bytes).",
        ui_diff=diff_str,
    )


def _normalize_newlines(text: str) -> str:
    return _FILE_NEWLINE.sub("\n", text)


def _edit_hint(before: str, old_text: str) -> str:
    cleaned = _DISPLAY_LINE_PREFIX.sub("", old_text)
    expected = [" ".join(line.split()) for line in cleaned.split("\n")]
    if not any(expected):
        return ""
    lines = before.split("\n")
    first = expected[0]
    best_line = None
    best_score = 0.75
    for index, line in enumerate(lines):
        candidate = " ".join(line.split())
        if candidate == first and first:
            best_line = index + 1
            break
        if index < 5000 and min(len(candidate), len(first)) >= 5:
            matcher = difflib.SequenceMatcher(None, first[:160], candidate[:160])
            ratio = matcher.ratio() if matcher.quick_ratio() > best_score else 0.0
            if ratio > best_score:
                best_score, best_line = ratio, index + 1
    if best_line is None:
        return ""
    lo, hi = max(1, best_line - 2), min(len(lines), best_line + 2)
    preview = "\n".join(f"{n:>5} | {lines[n - 1][:160]}" for n in range(lo, hi + 1))
    return f"\nPossible line window {lo}-{hi}; verify with read before retrying:\n{preview}"


def _edit_proposal(root: Path, rel: str, args: dict[str, Any]) -> tuple[ToolOutput, str | None]:
    old = _normalize_newlines(args["old_text"])
    new = _normalize_newlines(args["new_text"])
    if old == new:
        return ToolOutput(content=f"[EDIT_NO_CHANGE] {rel}: old_text equals new_text after newline normalization. File was not written."), None
    with io.TextIOWrapper(open_contained_file(root, rel), encoding="utf-8", newline="") as stream:
        before = stream.read()
    normalized = _normalize_newlines(before)
    occurrences = normalized.count(old)
    if not occurrences:
        return ToolOutput(
            content=f"[EDIT_NOT_FOUND] {rel}: old_text was not found. File was not written. "
                    "Check indentation, whitespace, and accidentally copied line-number prefixes."
                    + _edit_hint(normalized, old),
            is_error=True, error_kind="edit_not_found",
        ), None

    matches = re.finditer(re.escape(old), normalized)
    if occurrences > 1 and not args.get("replace_all", False):
        starts = [str(normalized.count("\n", 0, match.start()) + 1)
                  for match in islice(matches, _EDIT_MATCH_HINTS)]
        return ToolOutput(
            content=f"[EDIT_AMBIGUOUS] {rel}: old_text matched {occurrences} times. File was not written. "
                    f"Exact start lines: {', '.join(starts)}. "
                    "Read the relevant window and add unique context, or use replace_all=true if intended.",
            is_error=True, error_kind="edit_ambiguous",
        ), None

    # Translate normalized offsets back to the original text, leaving untouched bytes intact.
    crlf_positions = [match.start() - index for index, match in enumerate(re.finditer(r"\r\n", before))]
    default_newline = next((match[0] for match in _FILE_NEWLINE.finditer(before)), "\n")
    parts = []
    offset = 0
    for match in matches:
        start = match.start() + bisect_left(crlf_positions, match.start())
        end = match.end() + bisect_left(crlf_positions, match.end())
        endings = iter(_FILE_NEWLINE.findall(before[start:end]))
        fallback = _FILE_NEWLINE.search(before, end)
        newline = fallback[0] if fallback else default_newline
        parts.extend((before[offset:start], re.sub(r"\n", lambda _: next(endings, newline), new)))
        offset = end
    parts.append(before[offset:])
    after = "".join(parts)
    return ToolOutput(
        content=f"Edited {rel}: replaced {occurrences} occurrence(s).",
        ui_diff=_unified_diff(rel, before, after),
    ), after


async def tool_edit(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    rel = workspace_relative_path(args["path"]).as_posix()
    ws = WorkspaceQuotaManager(ctx.workspace_root, ctx.max_workspace_bytes)

    def edit() -> tuple[ToolOutput, str | None]:
        with ws.transaction():
            output, after = _edit_proposal(ws.root, rel, args)
            if after is not None:
                ws.write_bytes(rel, after.encode("utf-8"))
            return output, after

    async with ws.async_transaction():
        output, after = await run_workspace_operation(edit)
    if after is not None and workspace_rule_name(rel) is not None:
        ctx.metadata["written_workspace_rule"] = (rel, hashlib.sha256(after.encode("utf-8")).hexdigest())
    return output


async def preview_mutation(name: str, args: dict[str, Any], ctx: ToolContext) -> tuple[ToolOutput | None, dict]:
    rel = workspace_relative_path(args["path"]).as_posix()

    def preview() -> tuple[ToolOutput | None, dict]:
        try:
            if name == "edit":
                output, after = _edit_proposal(ctx.workspace_root, rel, args)
                if after is None:
                    return output, {}
                diff = output.ui_diff or ""
                return None, {"preview_diff": diff} if 0 < len(diff) <= 8192 else {}
            limit = 4096
            with io.TextIOWrapper(open_contained_file(ctx.workspace_root, rel), encoding="utf-8", newline="") as stream:
                before = stream.read(limit + 1)
            preview = {"previous_content": before[:limit], "previous_truncated": len(before) > limit}
            if len(before) <= limit and len(args["content"]) <= limit:
                preview["preview_diff"] = _unified_diff(rel, before, args["content"])
            return None, preview
        except FileNotFoundError:
            if name == "write":
                return None, {"previous_content": None}
            return ToolOutput(
                content=f"[PATH_NOT_FOUND] edit.path: {rel!r}. File was not written. "
                        "Read the parent directory or use glob to locate the file.",
                is_error=True, error_kind="path_not_found",
            ), {}
        except (OSError, ValueError) as exc:
            return ToolOutput(
                content=f"[INVALID_ARGUMENTS] {name}.path: {exc}. File was not written.",
                is_error=True, error_kind="invalid_arguments",
            ), {}

    return await run_workspace_operation(preview)


def _glob_sync(root: Path, base: Path, pattern: str, *, stop: threading.Event) -> tuple[list[str], bool]:
    matches: list[str] = []
    if not base.exists():
        return matches, False

    for candidate in base.glob(pattern):
        if stop.is_set():
            break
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

    matches, truncated = await _run_cancellable_read(
        _glob_sync, ctx.workspace_root.resolve(), base, pattern
    )
    if not matches:
        return ToolOutput(content=f"No files matched pattern '{pattern}' under '{base_dir}'.")
    body = "\n".join(matches)
    if truncated:
        body += f"\n... (truncated to first {_MAX_GLOB_RESULTS} files)"
    return ToolOutput(content=body, source={"source_kind": "workspace", "matches": matches[:3]})


def _python_grep_rows(
    root: Path, target: Path, pattern: str, file_glob: str | None,
    context_lines: int, limit: int,
) -> list[tuple[str, int, str, bool]]:
    regex = re.compile(pattern)
    files = [target] if target.is_file() else []
    if not files:
        for parent, directories, names in os.walk(target, followlinks=False):
            directories[:] = [name for name in directories if name not in _SKIP_DIRS]
            files.extend(Path(parent) / name for name in names)
    rows = []
    count = 0
    for file in sorted(files, key=lambda path: path.relative_to(root).as_posix()):
        rel = file.relative_to(root).as_posix()
        if file_glob and not (fnmatch.fnmatchcase(file.name, file_glob) or fnmatch.fnmatchcase(rel, file_glob)):
            continue
        try:
            with io.TextIOWrapper(open_contained_file(root, rel), encoding="utf-8") as stream:
                text = stream.read()
        except (OSError, ValueError):
            continue
        if "\0" in text:
            continue
        lines = text.split("\n")
        if lines[-1] == "":
            lines.pop()
        matches = set()
        visible = set()
        for index, line in enumerate(lines):
            if regex.search(line):
                matches.add(index)
                visible.update(range(max(0, index - context_lines), min(len(lines), index + context_lines + 1)))
                count += 1
                if count > limit:
                    break
        rows.extend((rel, index + 1, lines[index], index in matches) for index in sorted(visible))
        if count > limit:
            break
    return rows


def _format_grep(
    rows: list[tuple[str, int, str, bool]], pattern: str, limit: int, context_lines: int,
    *, capture_truncated: bool = False,
) -> ToolOutput:
    groups: dict[str, list[tuple[int, str, bool]]] = {}
    count = 0
    truncated = capture_truncated
    for path, line, value, matched in rows:
        if matched:
            count += 1
            if count > limit:
                truncated = True
                break
        groups.setdefault(path, []).append((line, value, matched))

    count = min(count, limit)
    groups = {path: group for path, group in groups.items() if any(row[2] for row in group)}
    parts = [f"{count} matching line(s) in {len(groups)} file(s)."] if count else [
        f"No matches for pattern '{pattern}'." if not truncated else "No complete matches captured."
    ]
    for path, group in groups.items():
        starts = {line for line, _, matched in group if matched}
        if not starts:
            continue
        parts.append(f"\n{path} ({len(starts)} match(es))")
        last = None
        for line, value, matched in group:
            if not matched and not any(n in starts for n in range(line - context_lines, line + context_lines + 1)):
                continue
            if last is not None and line > last + 1:
                parts.append("   ?")
            parts.append(f"{line:>5}{':' if matched else '-'} {value}")
            last = line
    if truncated:
        parts.append(f"... (showing up to {limit} matching lines; narrow path, glob, or pattern to see more.)")
    locations = []
    for path, group in groups.items():
        for line, _, matched in group:
            if matched and len(locations) < 3:
                locations.append(f"{path}:{line}")
    return ToolOutput(content="\n".join(parts), source={"source_kind": "workspace", "matches": locations})


async def tool_grep(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    root = ctx.workspace_root.resolve()
    search_rel = args.get("path", ".")
    target = root / workspace_relative_path(search_rel).as_posix()
    if contained_path(root, search_rel) != target:
        raise PathContainmentError("Search path contains a symlink")
    if not target.exists():
        raise FileNotFoundError(search_rel)

    pattern = args["pattern"]
    literal = args.get("fixed_strings", False)
    file_glob = args.get("glob")
    context_lines = args.get("context_lines", 0)
    limit = args.get("max_matches", 80)

    rg_bin = shutil.which("rg")
    if rg_bin:
        argv = [
            rg_bin, "--json", "--sort=path", "--hidden", "--no-ignore", "--crlf",
            *(f"--glob=!**/{name}/**" for name in sorted(_SKIP_DIRS)),
            f"--max-count={limit + 1}",
        ]
        if literal:
            argv.append("--fixed-strings")
        if context_lines:
            argv.append(f"-C{context_lines}")
        if file_glob:
            argv.extend(["--glob", file_glob])
        argv.extend(["--", pattern, target.relative_to(root).as_posix()])

        async with WorkspaceQuotaManager(root).async_transaction():
            if contained_path(root, search_rel) != target:
                raise PathContainmentError("Search path contains a symlink")
            exit_code, stdout, _, _ = await run_process(argv, cwd=root, stdin=asyncio.subprocess.DEVNULL)
        if exit_code in (0, 1):
            captured = stdout.head.rpartition(b"\n")[0] if stdout.omitted else (stdout.head + stdout.tail)
            rows = []
            for raw in captured.splitlines():
                message = json.loads(raw)
                if message["type"] not in {"match", "context"}:
                    continue
                data = message["data"]
                path = data["path"].get("text")
                line = data["lines"].get("text")
                if path is not None and line is not None:
                    rows.append((Path(path).as_posix().replace("\\", "/"), data["line_number"],
                                 line.rstrip("\r\n"), message["type"] == "match"))
            return _format_grep(rows, pattern, limit, context_lines, capture_truncated=bool(stdout.omitted))

    rows = await run_workspace_operation(
        _python_grep_rows, root, target, re.escape(pattern) if literal else pattern, file_glob,
        context_lines, limit,
    )
    return _format_grep(rows, pattern, limit, context_lines)


HANDLERS = {
    "read": tool_read,
    "write": tool_write,
    "edit": tool_edit,
    "glob": tool_glob,
    "grep": tool_grep,
}
