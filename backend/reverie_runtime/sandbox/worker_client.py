"""Sandbox implementations: Unix-socket worker client (prod) & local restricted fallback (dev/test)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from ..protocols import ExecResult
from .workspace import contained_path

MAX_SANDBOX_TIMEOUT_S = 30
MAX_OUTPUT_BYTES = 256 * 1024

_FORBIDDEN_SHELLS = frozenset(
    {"sh", "bash", "zsh", "dash", "fish", "ksh", "csh", "cmd", "cmd.exe", "powershell", "pwsh"}
)
_SHELL_METACHARS = frozenset({"|", "||", "&&", ";", ">", ">>", "<", "<<", "`"})

StreamOpener = Callable[[], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]


def validate_sandbox_argv(argv: list[str]) -> list[str]:
    """Enforce direct execve semantics: disallow shells, NUL bytes, and raw shell operators."""
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
        raise ValueError("argv must be a non-empty list of non-empty strings")
    if any("\x00" in a for a in argv):
        raise ValueError("argv contains illegal NUL byte")

    exe = Path(argv[0]).name.lower()
    if exe in _FORBIDDEN_SHELLS:
        raise ValueError(f"Direct shell invocation is forbidden: {argv[0]!r}")
    for arg in argv[1:]:
        if arg in _SHELL_METACHARS:
            raise ValueError(f"Raw shell operator is forbidden in argv: {arg!r}")
    return list(argv)


def _truncate(raw: bytes) -> str:
    if len(raw) <= MAX_OUTPUT_BYTES:
        return raw.decode("utf-8", errors="replace")
    head = raw[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
    return f"{head}\n... [truncated {len(raw) - MAX_OUTPUT_BYTES} bytes]"


class SandboxWorkerClient:
    """IPC client talking over Unix Domain Socket to the resident network_mode:none sandbox-worker."""

    def __init__(
        self,
        *,
        socket_path: str = "/run/reverie-sandbox/worker.sock",
        workspace_root: Path | str,
        container_workspace_prefix: str = "",
        stream_opener: StreamOpener | None = None,
    ) -> None:
        self._socket_path = socket_path
        self._workspace_root = Path(workspace_root).resolve()
        self._container_prefix = container_workspace_prefix.rstrip("/")
        self._stream_opener = stream_opener

    async def _open_stream(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if self._stream_opener is not None:
            return await self._stream_opener()
        if not hasattr(asyncio, "open_unix_connection"):
            raise RuntimeError(
                "Unix Domain Sockets are unavailable on this OS; use LocalRestrictedSandbox in dev/test."
            )
        return await asyncio.open_unix_connection(self._socket_path)

    async def exec(self, argv: list[str], cwd: str, timeout_s: int) -> ExecResult:
        clean_argv = validate_sandbox_argv(argv)
        clamped_timeout = max(1, min(MAX_SANDBOX_TIMEOUT_S, int(timeout_s)))

        target_cwd = contained_path(self._workspace_root, cwd or ".")
        rel_cwd = target_cwd.relative_to(self._workspace_root).as_posix()
        worker_cwd = (
            f"{self._container_prefix}/{rel_cwd}".rstrip("/")
            if self._container_prefix
            else (rel_cwd if rel_cwd != "." else ".")
        )

        reader, writer = await self._open_stream()
        try:
            req = {
                "argv": clean_argv,
                "cwd": worker_cwd,
                "timeout_s": clamped_timeout,
            }
            writer.write((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()

            raw_resp = await asyncio.wait_for(reader.readline(), timeout=clamped_timeout + 5.0)
            if not raw_resp:
                raise RuntimeError("Sandbox worker closed connection without response")
            data: dict[str, Any] = json.loads(raw_resp.decode("utf-8"))
            return ExecResult(
                exit_code=int(data.get("exit_code", -1)),
                stdout=str(data.get("stdout", "")),
                stderr=str(data.get("stderr", "")),
                timed_out=bool(data.get("timed_out", False)),
                duration_ms=int(data.get("duration_ms", 0)),
            )
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass


class LocalRestrictedSandbox:
    """Dev/test-only local subprocess sandbox with workspace containment, env stripping, and tree kill.

    Production deployments MUST use SandboxWorkerClient backed by network_mode:none container.
    """

    def __init__(self, workspace_root: Path | str, *, max_concurrency: int = 2) -> None:
        self._workspace_root = Path(workspace_root).resolve()
        self._semaphore = asyncio.Semaphore(max(1, max_concurrency))

    @staticmethod
    def _build_sanitized_env(tmp_dir: str) -> dict[str, str]:
        # Strip all REVERIE_*, ARK_API_KEY_*, and host secrets before spawning child processes.
        env: dict[str, str] = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": tmp_dir,
            "USERPROFILE": tmp_dir,
            "TMPDIR": tmp_dir,
            "TEMP": tmp_dir,
            "TMP": tmp_dir,
            "PYTHONIOENCODING": "utf-8",
            "MPLBACKEND": "Agg",
        }
        if os.name == "nt":
            for win_key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT"):
                if win_key in os.environ:
                    env[win_key] = os.environ[win_key]
        return env

    @staticmethod
    async def _kill_process_tree(proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        if os.name == "posix":
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            # Windows: kill entire process tree via taskkill /T /F.
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/T",
                "/F",
                "/PID",
                str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()

    async def exec(self, argv: list[str], cwd: str, timeout_s: int) -> ExecResult:
        clean_argv = validate_sandbox_argv(argv)
        clamped_timeout = max(1, min(MAX_SANDBOX_TIMEOUT_S, int(timeout_s)))
        target_cwd = contained_path(self._workspace_root, cwd or ".")
        if not target_cwd.exists() or not target_cwd.is_dir():
            raise FileNotFoundError(f"Working directory does not exist: {cwd!r}")

        async with self._semaphore:
            tmp_dir = tempfile.mkdtemp(prefix="rev_local_sbx_")
            start = time.monotonic()
            timed_out = False
            try:
                kwargs: dict[str, Any] = {
                    "cwd": str(target_cwd),
                    "env": self._build_sanitized_env(tmp_dir),
                    "stdin": asyncio.subprocess.DEVNULL,
                    "stdout": asyncio.subprocess.PIPE,
                    "stderr": asyncio.subprocess.PIPE,
                }
                if os.name == "posix":
                    kwargs["start_new_session"] = True
                else:
                    kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

                proc = await asyncio.create_subprocess_exec(*clean_argv, **kwargs)
                try:
                    stdout_b, stderr_b = await asyncio.wait_for(
                        proc.communicate(), timeout=clamped_timeout
                    )
                except asyncio.TimeoutError:
                    timed_out = True
                    await self._kill_process_tree(proc)
                    stdout_b, stderr_b = await proc.communicate()

                duration_ms = int((time.monotonic() - start) * 1000)
                exit_code = -9 if timed_out else int(proc.returncode if proc.returncode is not None else -1)
                return ExecResult(
                    exit_code=exit_code,
                    stdout=_truncate(stdout_b),
                    stderr=_truncate(stderr_b),
                    timed_out=timed_out,
                    duration_ms=duration_ms,
                )
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
