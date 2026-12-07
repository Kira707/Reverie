"""Sandbox execution and per-run artifact publication."""

from __future__ import annotations

import asyncio
import mimetypes
import os
import shutil
import stat
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from uuid import uuid4
from weakref import WeakValueDictionary

from ...protocols import ExecResult, ToolContext, ToolOutput
from ...sandbox.command_policy import (
    CommandDenied, ensure_argv_allowed, ensure_shell_allowed, uses_powershell,
)
from ...sandbox.worker_client import validate_sandbox_argv, validate_sandbox_command
from ...sandbox.workspace import (
    run_workspace_operation,
    run_with_workspace_quota,
    WorkspaceQuotaError, WorkspaceQuotaManager, contained_path, execution_directory,
)

_ARTIFACT_EXTENSIONS = frozenset(
    {".png", ".svg", ".jpg", ".jpeg", ".webp", ".csv", ".tsv", ".json", ".html", ".pdf", ".txt"}
)
_SCRIPT_NAME = ".reverie-script.py"
_legacy_locks: WeakValueDictionary[tuple[asyncio.AbstractEventLoop, Path], asyncio.Lock] = (
    WeakValueDictionary()
)


def _artifact_files(directory: Path) -> dict[Path, int]:
    files = {}
    for parent, dirs, names in os.walk(directory, followlinks=False):
        dirs[:] = [name for name in dirs if name not in {".runs", ".legacy"}]
        for name in names:
            path = Path(parent) / name
            if path.suffix.lower() not in _ARTIFACT_EXTENSIONS:
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                relative = path.relative_to(directory)
                if contained_path(directory, relative.as_posix()) == path:
                    files[path] = info.st_size
    return files


def _finish_execution(
    quota: WorkspaceQuotaManager, execution_id: str, *, publish: bool,
    prior_legacy: dict[Path, int] | None, managed_writes: set[Path],
) -> list[dict[str, Any]]:
    stage = execution_directory(quota.root, execution_id)
    root = quota.root / ".artifacts"
    with quota.transaction():
        try:
            staged = _artifact_files(stage) if publish else {}
            candidates = [(source, source.relative_to(stage), size) for source, size in staged.items()]
            # Development fallback: only new direct writes from the serialized sandbox call
            # are candidates. Managed writes and other active staging directories are excluded.
            if prior_legacy is not None:
                created = _artifact_files(root)
                for source in created.keys() - prior_legacy.keys() - managed_writes:
                    if publish:
                        rel = source.relative_to(root)
                        legacy = contained_path(stage, f".legacy/{rel.as_posix()}")
                        if legacy != stage / ".legacy" / rel:
                            raise ValueError("Invalid legacy artifact path")
                        legacy.parent.mkdir(parents=True, exist_ok=True)
                        source.replace(legacy)
                        candidates.append((legacy, rel, created[source]))
                    else:
                        source.unlink(missing_ok=True)
            if publish:
                # Publication renames files already charged to this same project.
                quota.require_within_quota()
            published = []
            moved: list[Path] = []
            try:
                for source, relative, size in sorted(candidates, key=lambda item: item[1]):
                    destination = root / relative
                    if os.path.lexists(destination):
                        destination = root / execution_id / relative
                    rel_path = destination.relative_to(quota.root).as_posix()
                    if quota.resolve(rel_path) != destination or os.path.lexists(destination):
                        raise ValueError("Invalid sandbox artifact destination")
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    source.replace(destination)
                    moved.append(destination)
                    mime, _ = mimetypes.guess_type(rel_path)
                    published.append({
                        "kind": "sandbox_artifact", "path": rel_path, "size_bytes": size,
                        "mime": mime or "application/octet-stream",
                    })
            except BaseException:
                for destination in moved:
                    destination.unlink(missing_ok=True)
                raise
            return published
        finally:
            shutil.rmtree(stage, ignore_errors=True)


async def _execute(
    ctx: ToolContext, method: str, value: Any, cwd: str, timeout_s: int,
) -> tuple[ExecResult, list[dict[str, Any]]]:
    sandbox = ctx.sandbox
    assert sandbox is not None
    quota = WorkspaceQuotaManager(ctx.workspace_root, ctx.max_workspace_bytes)
    execution_id = uuid4().hex
    legacy = not getattr(sandbox, "isolates_artifacts", False)
    lock = nullcontext()
    if legacy:
        key = (asyncio.get_running_loop(), quota.root)
        lock = _legacy_locks.setdefault(key, asyncio.Lock())
    watch = quota.observe_writes() if legacy else nullcontext(set())

    def prepare() -> tuple[str | None, dict[Path, int] | None]:
        with quota.transaction():
            stage = execution_directory(quota.root, execution_id)
            stage.mkdir(parents=True, exist_ok=False)
            try:
                prior = _artifact_files(quota.root / ".artifacts") if legacy else None
                if method != "exec_python":
                    quota.require_within_quota()
                    return None, prior
                source = value.encode("utf-8")
                quota.check_quota(len(source))
                script = contained_path(stage, _SCRIPT_NAME)
                script.write_bytes(source)
                return script.relative_to(quota.root).as_posix(), prior
            except BaseException:
                shutil.rmtree(stage)
                raise

    async with lock:
        with watch as managed_writes:
            result = None
            prior = None
            try:
                async with quota.async_transaction():
                    script_rel, prior = await run_workspace_operation(prepare)
                options = {}
                if getattr(sandbox, "supports_execution_options", False):
                    options = {"cancel_event": ctx.interrupt, "execution_id": execution_id}
                enforces_quota = getattr(sandbox, "enforces_workspace_quota", False)
                if enforces_quota:
                    options["max_workspace_bytes"] = quota.max_bytes
                execute = getattr(sandbox, method, None)
                if script_rel is not None:
                    if execute is None:
                        execute, value = sandbox.exec, [sys.executable, script_rel]
                    else:
                        value = script_rel
                if enforces_quota:
                    result = await execute(value, cwd, timeout_s, **options)
                else:
                    result = await run_with_workspace_quota(
                        quota, lambda: execute(value, cwd, timeout_s, **options)
                    )
            finally:
                publish = (
                    result is not None and not result.cancelled and not result.timed_out
                    and result.error_kind != "workspace_quota"
                )
                async with quota.async_transaction():
                    artifacts = await run_workspace_operation(
                        _finish_execution, quota, execution_id, publish=publish,
                        prior_legacy=prior, managed_writes=managed_writes,
                    )
            return result, artifacts


def _head_tail(text: str, budget: int, *, tail_weight: int = 2) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= budget:
        return text
    head = budget // (1 + tail_weight)
    tail = budget - head
    return (encoded[:head].decode("utf-8", "ignore") + "\n? [preview clipped] ?\n"
            + encoded[-tail:].decode("utf-8", "ignore"))


def _format_exec_output(res: ExecResult, artifacts: list[dict[str, Any]]) -> ToolOutput:
    error = (
        "cancelled" if res.cancelled else "timed_out" if res.timed_out else
        res.error_kind or ("nonzero_exit" if res.exit_code != 0 else None)
    )
    header = f"[exit_code={res.exit_code} | duration_ms={res.duration_ms} | timed_out={res.timed_out}]"
    parts = [header]
    preview = [header]
    streams = [("STDOUT", res.stdout), ("STDERR", res.stderr)]
    if error:
        streams.reverse()
    for name, value in streams:
        value = value.rstrip()
        if value:
            parts.append(f"{name}:\n{value}")
            budget = 3000 if error and (name == "STDERR" or not res.stderr.strip()) else 500
            preview.append(f"{name}:\n{_head_tail(value, budget)}")
    if artifacts:
        art_lines = "\n".join(f"- {a['path']} ({a['size_bytes']} bytes)" for a in artifacts)
        parts.append(f"ARTIFACTS:\n{art_lines}")
    if len(parts) == 1:
        parts.append("(no output)")
    if error == "worker_busy":
        hint = "The worker is busy. Retry once it is available or do an independent read first."
        parts.append(hint)
        preview.append(hint)
    return ToolOutput(
        content="\n\n".join(parts), is_error=error is not None, error_kind=error,
        artifacts=artifacts, inline_preview="\n\n".join(preview),
        output_omitted_bytes=res.output_omitted_bytes,
        source={"source_kind": "command_output", "runtime_status": header},
    )


async def tool_run_python(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    if ctx.sandbox is None:
        return command_failure(ctx, "sandbox_unavailable", "Sandbox is not configured.")
    try:
        res, artifacts = await _execute(ctx, "exec_python", args["code"], ".", args.get("timeout_s", 20))
    except WorkspaceQuotaError as exc:
        return command_failure(ctx, "workspace_quota", str(exc))
    except (OSError, RuntimeError) as exc:
        return _sandbox_failure(ctx, exc)
    return _format_exec_output(res, artifacts)


def command_failure(ctx: ToolContext, kind: str, detail: str) -> ToolOutput:
    environment = getattr(ctx.sandbox, "command_environment", "OS / Shell unavailable")
    return ToolOutput(content=f"[{kind} | {environment}]\n{detail}", is_error=True, error_kind=kind)


def _sandbox_failure(ctx: ToolContext, exc: Exception) -> ToolOutput:
    if isinstance(exc, BlockingIOError) or "worker busy" in str(exc).casefold():
        return command_failure(ctx, "worker_busy", "The worker is busy. Retry once it is available.")
    return command_failure(ctx, "sandbox_error", "Sandbox execution could not be completed.")


async def tool_run_command(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    try:
        if ("command" in args) == ("argv" in args):
            raise ValueError("Supply exactly one of command or argv")
        target_cwd = contained_path(ctx.workspace_root, args.get("cwd") or ".")
        if "command" in args:
            method, value = "exec_command", validate_sandbox_command(args["command"])
            ensure_shell_allowed(value, powershell=uses_powershell(ctx.sandbox), cwd=target_cwd)
        else:
            method, value = "exec", validate_sandbox_argv(args["argv"])
            ensure_argv_allowed(value)
        timeout_s = max(1, min(30, int(args.get("timeout_s") or 20)))
        rel_cwd = target_cwd.relative_to(ctx.workspace_root.resolve()).as_posix()
    except CommandDenied as exc:
        return command_failure(ctx, "command_denied", str(exc))
    except (TypeError, ValueError) as exc:
        return command_failure(ctx, "invalid_arguments", str(exc))

    if ctx.sandbox is None:
        return command_failure(ctx, "sandbox_unavailable", "Sandbox is not configured.")

    try:
        res, artifacts = await _execute(ctx, method, value, rel_cwd, timeout_s)
    except WorkspaceQuotaError as exc:
        return command_failure(ctx, "workspace_quota", str(exc))
    except FileNotFoundError:
        return command_failure(ctx, "executable_not_found", "Executable or shell is unavailable.")
    except ValueError as exc:
        return command_failure(ctx, "invalid_arguments", str(exc))
    except (OSError, RuntimeError) as exc:
        return _sandbox_failure(ctx, exc)
    output = _format_exec_output(res, artifacts)
    if output.error_kind:
        environment = getattr(ctx.sandbox, "command_environment", "OS / Shell unavailable")
        prefix = f"[{output.error_kind} | {environment}]\n"
        output.content = prefix + output.content
        if output.inline_preview:
            output.inline_preview = prefix + output.inline_preview
    return output


HANDLERS = {
    "run_python": tool_run_python,
    "run_command": tool_run_command,
}
