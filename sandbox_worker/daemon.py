"""Resident network-isolated sandbox worker daemon (Unix Domain Socket + execve + setrlimit).

Runs inside a rootless, read-only, network_mode:none container. Direct argv and the
explicit POSIX shell entry point share the same process-group and resource limits.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path, PureWindowsPath
from typing import Any

try:
    import resource
except ImportError:  # pragma: no cover - Windows host importing module for unit tests
    resource = None  # type: ignore[assignment]

MAX_OUTPUT_BYTES = 256 * 1024
MAX_TIMEOUT_S = 30
MAX_MEMORY_BYTES = 512 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_PROCS = 64

_FORBIDDEN_SHELLS = frozenset(
    {"sh", "bash", "zsh", "dash", "fish", "ksh", "csh", "cmd", "powershell", "pwsh"}
)
_SHELL_METACHARS = frozenset({"|", "||", "&&", ";", ">", ">>", "<", "<<", "`"})


def validate_argv(argv: Any) -> list[str]:
    """Validate argv for direct execve; reject shells, NUL bytes, and raw shell operators."""
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x for x in argv):
        raise ValueError("argv must be a non-empty list of non-empty strings")
    if any("\x00" in arg for arg in argv):
        raise ValueError("argv contains illegal NUL byte")

    exe = PureWindowsPath(argv[0]).name.lower().removesuffix(".exe")
    if exe in _FORBIDDEN_SHELLS:
        raise ValueError(f"Direct shell invocation is forbidden in sandbox: {argv[0]!r}")
    for token in argv[1:]:
        if token in _SHELL_METACHARS:
            raise ValueError(f"Shell pipe/redirection token is forbidden in argv: {token!r}")
    return list(argv)


def resolve_contained_cwd(workspace_base: Path, cwd: str) -> Path:
    """Contain cwd strictly inside workspace_base."""
    base = workspace_base.resolve()
    raw = (cwd or ".").strip()
    if raw in ("", "."):
        return base
    candidate = Path(raw)
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        if ".." in Path(raw).parts:
            raise ValueError(f"Parent traversal forbidden in cwd: {cwd!r}")
        resolved = (base / raw).resolve()
    if not resolved.is_relative_to(base):
        raise ValueError(f"cwd escapes sandbox workspace base: {cwd!r}")
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError(f"cwd does not exist or is not a directory: {cwd!r}")
    return resolved


def _apply_posix_rlimits(timeout_s: int) -> None:
    if resource is None:
        return
    cpu_limit = max(2, timeout_s + 2)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit))
    resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY_BYTES, MAX_MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FILE_BYTES, MAX_FILE_BYTES))
    if hasattr(resource, "RLIMIT_NPROC"):
        resource.setrlimit(resource.RLIMIT_NPROC, (MAX_PROCS, MAX_PROCS))


def _truncate_output(raw: bytes) -> str:
    if len(raw) <= MAX_OUTPUT_BYTES:
        return raw.decode("utf-8", errors="replace")
    kept = raw[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
    return f"{kept}\n... [truncated {len(raw) - MAX_OUTPUT_BYTES} bytes]"


def _request_argv(payload: dict[str, Any], cwd: Path) -> list[str]:
    invocation = {"argv", "command", "python_script"} & payload.keys()
    if len(invocation) != 1:
        raise ValueError("Supply exactly one of argv, command or python_script")
    if "command" in invocation:
        command = payload["command"]
        if not isinstance(command, str) or not command.strip() or "\x00" in command:
            raise ValueError("command must be a non-blank string without NUL bytes")
        return ["/bin/sh", "-c", command]
    if "python_script" in invocation:
        script = payload["python_script"]
        if not isinstance(script, str) or not script or "\x00" in script:
            raise ValueError("python_script must be a non-empty relative path")
        if Path(script).is_absolute() or ".." in Path(script).parts:
            raise ValueError("python_script must be relative to cwd")
        target = (cwd / script).resolve()
        if not target.is_relative_to(cwd) or not target.is_file():
            raise ValueError("python_script must be a file within cwd")
        return [sys.executable, str(target)]
    return validate_argv(payload["argv"])


async def execute_request(
    payload: dict[str, Any],
    *,
    workspace_base: Path,
    semaphore: asyncio.Semaphore,
) -> dict[str, Any]:
    """Execute one validated JSON request under concurrency and resource caps."""
    timeout_s = max(1, min(MAX_TIMEOUT_S, int(payload.get("timeout_s") or MAX_TIMEOUT_S)))
    cwd = resolve_contained_cwd(workspace_base, str(payload.get("cwd") or "."))
    argv = _request_argv(payload, cwd)

    async with semaphore:
        tmp_dir = tempfile.mkdtemp(prefix="rev_sbx_")
        # Allowlist only. Shell startup variables (ENV/BASH_ENV) and host secrets stay outside.
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": tmp_dir,
            "TMPDIR": tmp_dir,
            "TEMP": tmp_dir,
            "TMP": tmp_dir,
            "PYTHONIOENCODING": "utf-8",
            "MPLBACKEND": "Agg",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "core.fsmonitor",
            "GIT_CONFIG_VALUE_0": "false",
            "GIT_CONFIG_KEY_1": "diff.ignoreSubmodules",
            "GIT_CONFIG_VALUE_1": "all",
        }
        start = time.monotonic()
        proc: asyncio.subprocess.Process | None = None
        timed_out = False
        try:
            kwargs: dict[str, Any] = {
                "cwd": str(cwd),
                "env": env,
                "stdin": asyncio.subprocess.DEVNULL,
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
            }
            if os.name == "posix":
                kwargs["start_new_session"] = True
                kwargs["preexec_fn"] = lambda: _apply_posix_rlimits(timeout_s)

            proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
            output = asyncio.create_task(proc.communicate())
            try:
                stdout_b, stderr_b = await asyncio.wait_for(asyncio.shield(output), timeout=timeout_s)
            except asyncio.TimeoutError:
                timed_out = True
                if os.name == "posix":
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    proc.kill()
                stdout_b, stderr_b = await output

            duration_ms = int((time.monotonic() - start) * 1000)
            exit_code = -9 if timed_out else int(proc.returncode if proc.returncode is not None else -1)
            return {
                "exit_code": exit_code,
                "stdout": _truncate_output(stdout_b),
                "stderr": _truncate_output(stderr_b),
                "timed_out": timed_out,
                "duration_ms": duration_ms,
                "error_kind": (
                    "executable_not_found" if "command" in payload and exit_code == 127 else None
                ),
            }
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


async def handle_client(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    workspace_base: Path,
    semaphore: asyncio.Semaphore,
) -> None:
    try:
        raw_line = await asyncio.wait_for(reader.readline(), timeout=10.0)
        if not raw_line:
            return
        try:
            req = json.loads(raw_line.decode("utf-8"))
            if not isinstance(req, dict):
                raise ValueError("Request payload must be a JSON object")
            resp = await execute_request(req, workspace_base=workspace_base, semaphore=semaphore)
        except Exception as exc:
            if isinstance(exc, FileNotFoundError):
                error_kind = "executable_not_found"
                detail = "Executable is unavailable"
            elif isinstance(exc, ValueError):
                error_kind = "invalid_arguments"
                detail = str(exc)
            else:
                error_kind = "sandbox_error"
                detail = "Unable to execute request"
            resp = {
                "exit_code": 126,
                "stdout": "",
                "stderr": f"Sandbox rejected request: {detail}",
                "timed_out": False,
                "duration_ms": 0,
                "error_kind": error_kind,
            }
        writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
        await writer.drain()
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def serve(socket_path: str, workspace_base: Path, max_concurrency: int = 2) -> None:
    sock = Path(socket_path)
    sock.parent.mkdir(parents=True, exist_ok=True)
    if sock.exists():
        sock.unlink()

    sem = asyncio.Semaphore(max(1, max_concurrency))
    server = await asyncio.start_unix_server(
        lambda r, w: handle_client(r, w, workspace_base=workspace_base, semaphore=sem),
        path=str(sock),
    )
    os.chmod(sock, 0o660)
    async with server:
        await server.serve_forever()


def main() -> None:
    socket_path = os.environ.get("SANDBOX_SOCKET_PATH", "/run/reverie-sandbox/worker.sock")
    workspace_base = Path(os.environ.get("SANDBOX_WORKSPACE_BASE", "/workspace"))
    max_concurrency = int(os.environ.get("SANDBOX_MAX_CONCURRENCY", "2"))
    asyncio.run(serve(socket_path, workspace_base, max_concurrency=max_concurrency))


if __name__ == "__main__":
    main()
