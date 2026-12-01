"""Sandbox implementations: Unix-socket worker client (prod) & local restricted fallback (dev/test)."""

from __future__ import annotations

import asyncio
import codecs
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path, PureWindowsPath
from typing import Any

from ..protocols import ExecResult
from .workspace import contained_path

MAX_SANDBOX_TIMEOUT_S = 30
MAX_OUTPUT_BYTES = 256 * 1024

_FORBIDDEN_SHELLS = frozenset(
    {"sh", "bash", "zsh", "dash", "fish", "ksh", "csh", "cmd", "powershell", "pwsh"}
)
_SHELL_METACHARS = frozenset({"|", "||", "&&", ";", ">", ">>", "<", "<<", "`"})

StreamOpener = Callable[[], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]


def validate_sandbox_argv(argv: list[str]) -> list[str]:
    """Enforce direct execve semantics: disallow shells, NUL bytes, and raw shell operators."""
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
        raise ValueError("argv must be a non-empty list of non-empty strings")
    if any("\x00" in a for a in argv):
        raise ValueError("argv contains illegal NUL byte")

    exe = PureWindowsPath(argv[0]).name.lower().removesuffix(".exe")
    if exe in _FORBIDDEN_SHELLS:
        raise ValueError(f"Direct shell invocation is forbidden: {argv[0]!r}")
    for arg in argv[1:]:
        if arg in _SHELL_METACHARS:
            raise ValueError(f"Raw shell operator is forbidden in argv: {arg!r}")
    return list(argv)


def validate_sandbox_command(command: str) -> str:
    if not isinstance(command, str) or not command.strip() or "\x00" in command:
        raise ValueError("command must be a non-blank string without NUL bytes")
    return command


def _truncate(raw: bytes) -> str:
    kept = raw[:MAX_OUTPUT_BYTES]
    clipped = len(raw) > len(kept)
    encodings = ("utf-8", "cp936", "gb18030") if os.name == "nt" else ("utf-8",)
    for encoding in encodings:
        try:
            decoded = codecs.getincrementaldecoder(encoding)().decode(kept, final=not clipped)
            break
        except UnicodeDecodeError:
            continue
    else:
        decoded = kept.decode("utf-8", errors="replace")
    if clipped:
        return f"{decoded}\n... [truncated {len(raw) - len(kept)} bytes]"
    return decoded


def _windows_system_directory() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"


def _powershell_executable() -> Path:
    # Resolve from system installation locations. PATH and cwd can contain project files.
    program_files = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles")
    if program_files:
        pwsh = Path(program_files) / "PowerShell" / "7" / "pwsh.exe"
        if pwsh.is_absolute() and pwsh.is_file():
            return pwsh
    powershell = _windows_system_directory() / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if not powershell.is_absolute() or not powershell.is_file():
        raise FileNotFoundError("PowerShell installation unavailable")
    return powershell


def _powershell_script(command: str) -> str:
    return (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$ErrorActionPreference = 'Stop'; $LASTEXITCODE = 0; try { & {\n"
        f"{command}\n"
        "if ($?) { $script:reverieExitCode = 0 } "
        "elseif ($LASTEXITCODE) { $script:reverieExitCode = $LASTEXITCODE } "
        "else { $script:reverieExitCode = 1 }\n"
        "} | Out-Default; exit $script:reverieExitCode\n"
        "} catch [System.Management.Automation.CommandNotFoundException] {\n"
        "[Console]::Error.WriteLine($_.Exception.Message); exit 127\n"
        "} catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }"
    )


class SandboxWorkerClient:
    """IPC client talking over Unix Domain Socket to the resident network_mode:none sandbox-worker."""

    command_environment = "Linux / POSIX sh"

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
        return await self._request({"argv": validate_sandbox_argv(argv)}, cwd, timeout_s)

    async def exec_command(self, command: str, cwd: str, timeout_s: int) -> ExecResult:
        return await self._request({"command": validate_sandbox_command(command)}, cwd, timeout_s)

    async def exec_python(self, script: str, cwd: str, timeout_s: int) -> ExecResult:
        target_cwd = contained_path(self._workspace_root, cwd or ".")
        script_path = contained_path(target_cwd, script)
        script_rel = script_path.relative_to(target_cwd).as_posix()
        return await self._request({"python_script": script_rel}, cwd, timeout_s)

    async def _request(self, invocation: dict[str, Any], cwd: str, timeout_s: int) -> ExecResult:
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
                **invocation,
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
                error_kind=data.get("error_kind"),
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

    command_environment = "Windows / PowerShell" if os.name == "nt" else "Linux / POSIX sh"

    def __init__(self, workspace_root: Path | str, *, max_concurrency: int = 2) -> None:
        self._workspace_root = Path(workspace_root).resolve()
        self._semaphore = asyncio.Semaphore(max(1, max_concurrency))

    @staticmethod
    def _build_sanitized_env(tmp_dir: str) -> dict[str, str]:
        # Strip all REVERIE_*, ARK_API_KEY_*, and host secrets before spawning child processes.
        env: dict[str, str] = {
            "PATH": os.pathsep.join(
                entry for entry in os.get_exec_path() if os.path.isabs(entry)
            ),
            "HOME": tmp_dir,
            "USERPROFILE": tmp_dir,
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
        if os.name == "nt":
            for win_key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT"):
                if win_key in os.environ:
                    env[win_key] = os.environ[win_key]
        return env

    @staticmethod
    async def _kill_process_tree(proc: asyncio.subprocess.Process) -> None:
        if os.name == "posix":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            # Windows: kill entire process tree via taskkill /T /F.
            killer = await asyncio.create_subprocess_exec(
                str(_windows_system_directory() / "taskkill.exe"),
                "/T",
                "/F",
                "/PID",
                str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            if await killer.wait() != 0 and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass

    async def exec(self, argv: list[str], cwd: str, timeout_s: int) -> ExecResult:
        return await self._execute(validate_sandbox_argv(argv), cwd, timeout_s)

    async def exec_command(self, command: str, cwd: str, timeout_s: int) -> ExecResult:
        command = validate_sandbox_command(command)
        if os.name == "nt":
            argv = [
                str(_powershell_executable()), "-NoProfile", "-NonInteractive", "-Command",
                _powershell_script(command),
            ]
        else:
            argv = ["/bin/sh", "-c", command]
        return await self._execute(argv, cwd, timeout_s, shell=True)

    async def exec_python(self, script: str, cwd: str, timeout_s: int) -> ExecResult:
        target_cwd = contained_path(self._workspace_root, cwd or ".")
        return await self._execute(
            [sys.executable, str(contained_path(target_cwd, script))], cwd, timeout_s
        )

    async def _execute(
        self, argv: list[str], cwd: str, timeout_s: int, *, shell: bool = False
    ) -> ExecResult:
        clamped_timeout = max(1, min(MAX_SANDBOX_TIMEOUT_S, int(timeout_s)))
        target_cwd = contained_path(self._workspace_root, cwd or ".")
        if not target_cwd.exists() or not target_cwd.is_dir():
            raise ValueError(f"Working directory does not exist: {cwd!r}")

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

                proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
                output = asyncio.create_task(proc.communicate())
                try:
                    stdout_b, stderr_b = await asyncio.wait_for(
                        asyncio.shield(output), timeout=clamped_timeout
                    )
                except asyncio.TimeoutError:
                    timed_out = True
                    await self._kill_process_tree(proc)
                    stdout_b, stderr_b = await output

                duration_ms = int((time.monotonic() - start) * 1000)
                exit_code = -9 if timed_out else int(proc.returncode if proc.returncode is not None else -1)
                return ExecResult(
                    exit_code=exit_code,
                    stdout=_truncate(stdout_b),
                    stderr=_truncate(stderr_b),
                    timed_out=timed_out,
                    duration_ms=duration_ms,
                    error_kind="executable_not_found" if shell and exit_code == 127 else None,
                )
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
