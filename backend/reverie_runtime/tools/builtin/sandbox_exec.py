"""Sandboxed execution tools (run_python, run_command) with automatic .artifacts/ capture."""

from __future__ import annotations

import asyncio
import mimetypes
import re
import sys
from pathlib import Path
from typing import Any

from ...protocols import ToolContext, ToolOutput
from ...sandbox.worker_client import validate_sandbox_argv, validate_sandbox_command
from ...sandbox.workspace import contained_path

_ARTIFACT_EXTENSIONS = frozenset(
    {".png", ".svg", ".jpg", ".jpeg", ".webp", ".csv", ".tsv", ".json", ".html", ".pdf", ".txt"}
)


def _snapshot_artifacts(artifacts_dir: Path, workspace_root: Path) -> dict[str, tuple[int, int]]:
    snap: dict[str, tuple[int, int]] = {}
    if not artifacts_dir.exists():
        return snap
    root = workspace_root.resolve()
    for fp in artifacts_dir.rglob("*"):
        if not fp.is_file() or fp.is_symlink():
            continue
        if fp.name.startswith("_run_"):
            continue
        resolved = fp.resolve()
        if not resolved.is_relative_to(root):
            continue
        st = resolved.stat()
        snap[resolved.relative_to(root).as_posix()] = (st.st_mtime_ns, st.st_size)
    return snap


def _collect_new_artifacts(
    before: dict[str, tuple[int, int]],
    after: dict[str, tuple[int, int]],
) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    for rel_path in sorted(after):
        if before.get(rel_path) == after[rel_path]:
            continue
        ext = Path(rel_path).suffix.lower()
        if ext not in _ARTIFACT_EXTENSIONS:
            continue
        mime, _ = mimetypes.guess_type(rel_path)
        collected.append(
            {
                "kind": "sandbox_artifact",
                "path": rel_path,
                "size_bytes": after[rel_path][1],
                "mime": mime or "application/octet-stream",
            }
        )
    return collected


def _format_exec_output(
    *,
    exit_code: int,
    stdout: str,
    stderr: str,
    timed_out: bool,
    duration_ms: int,
    artifacts: list[dict[str, Any]],
) -> str:
    parts = [f"[exit_code={exit_code} | duration_ms={duration_ms} | timed_out={timed_out}]"]
    if stdout.strip():
        parts.append(f"STDOUT:\n{stdout.rstrip()}")
    if stderr.strip():
        parts.append(f"STDERR:\n{stderr.rstrip()}")
    if artifacts:
        art_lines = "\n".join(f"- {a['path']} ({a['size_bytes']} bytes)" for a in artifacts)
        parts.append(f"ARTIFACTS:\n{art_lines}")
    if len(parts) == 1:
        parts.append("(no output)")
    return "\n\n".join(parts)


async def tool_run_python(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    if ctx.sandbox is None:
        return ToolOutput(
            content="Sandbox is not configured for this runtime context.",
            is_error=True,
        )

    code = str(args["code"])
    timeout_s = max(1, min(30, int(args.get("timeout_s") or 20)))

    artifacts_dir = contained_path(ctx.workspace_root, ".artifacts")
    safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", ctx.call_id)[:48] or "exec"
    script_rel = f".artifacts/_run_{safe_id}.py"
    script_abs = contained_path(ctx.workspace_root, script_rel)

    def _prepare() -> dict[str, tuple[int, int]]:
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        snap = _snapshot_artifacts(artifacts_dir, ctx.workspace_root)
        script_abs.write_text(code, encoding="utf-8")
        return snap

    before_snap = await asyncio.to_thread(_prepare)
    try:
        exec_python = getattr(ctx.sandbox, "exec_python", None)
        if exec_python is not None:
            res = await exec_python(script_rel, ".", timeout_s)
        else:
            res = await ctx.sandbox.exec([sys.executable, script_rel], ".", timeout_s)
    finally:
        await asyncio.to_thread(script_abs.unlink, missing_ok=True)

    after_snap = await asyncio.to_thread(_snapshot_artifacts, artifacts_dir, ctx.workspace_root)
    new_artifacts = _collect_new_artifacts(before_snap, after_snap)

    content = _format_exec_output(
        exit_code=res.exit_code,
        stdout=res.stdout,
        stderr=res.stderr,
        timed_out=res.timed_out,
        duration_ms=res.duration_ms,
        artifacts=new_artifacts,
    )
    return ToolOutput(
        content=content,
        is_error=res.exit_code != 0 or res.timed_out,
        artifacts=new_artifacts,
    )


def command_failure(ctx: ToolContext, kind: str, detail: str) -> ToolOutput:
    environment = getattr(ctx.sandbox, "command_environment", "OS / Shell unavailable")
    return ToolOutput(content=f"[{kind} | {environment}]\n{detail}", is_error=True)


async def tool_run_command(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    try:
        if ("command" in args) == ("argv" in args):
            raise ValueError("Supply exactly one of command or argv")
        command = validate_sandbox_command(args["command"]) if "command" in args else None
        argv = validate_sandbox_argv(args["argv"]) if "argv" in args else None
        cwd = args.get("cwd") or "."
        timeout_s = max(1, min(30, int(args.get("timeout_s") or 20)))
        target_cwd = contained_path(ctx.workspace_root, cwd)
        rel_cwd = target_cwd.relative_to(ctx.workspace_root.resolve()).as_posix()
    except (TypeError, ValueError) as exc:
        return command_failure(ctx, "invalid_arguments", str(exc))

    if ctx.sandbox is None:
        return command_failure(ctx, "sandbox_unavailable", "Sandbox is not configured.")

    try:
        if command is not None:
            res = await ctx.sandbox.exec_command(command, rel_cwd, timeout_s)
        else:
            assert argv is not None
            res = await ctx.sandbox.exec(argv, rel_cwd, timeout_s)
    except FileNotFoundError:
        return command_failure(ctx, "executable_not_found", "Executable or shell is unavailable.")
    except ValueError as exc:
        return command_failure(ctx, "invalid_arguments", str(exc))
    except (OSError, RuntimeError):
        return command_failure(ctx, "sandbox_error", "Sandbox execution could not be completed.")
    content = _format_exec_output(
        exit_code=res.exit_code,
        stdout=res.stdout,
        stderr=res.stderr,
        timed_out=res.timed_out,
        duration_ms=res.duration_ms,
        artifacts=[],
    )
    if res.timed_out:
        return command_failure(ctx, "timed_out", content)
    if res.error_kind or res.exit_code != 0:
        return command_failure(ctx, res.error_kind or "nonzero_exit", content)
    return ToolOutput(content=content)


HANDLERS = {
    "run_python": tool_run_python,
    "run_command": tool_run_command,
}
