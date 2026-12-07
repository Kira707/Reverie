"""Sandbox implementations: Unix-socket worker client (prod) & local restricted fallback (dev/test)."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path, PureWindowsPath
from typing import Any
from uuid import uuid4

from ..protocols import DEFAULT_MAX_WORKSPACE_BYTES, ExecResult
from .ipc import FrameError, read_frame, write_frame
from .process import CancelSignal, run_process, windows_system_directory
from .workspace import (
    WorkspaceQuotaError, WorkspaceQuotaManager, contained_path, execution_directory,
    run_with_workspace_quota,
)

MAX_SANDBOX_TIMEOUT_S = 30

_FORBIDDEN_SHELLS = frozenset(
    {"sh", "bash", "zsh", "dash", "fish", "ksh", "csh", "cmd", "powershell", "pwsh"}
)
_SHELL_METACHARS = frozenset({"|", "||", "&&", ";", ">", ">>", "<", "<<", "`"})

StreamOpener = Callable[[], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]


async def _cancelable_execution(
    execute: Callable[[], Awaitable[ExecResult]], cancel_event: CancelSignal | None,
) -> ExecResult:
    if cancel_event is None:
        return await execute()
    if cancel_event.is_set():
        return ExecResult(-9, "", "", cancelled=True)
    operation = asyncio.ensure_future(execute())
    cancel = asyncio.create_task(cancel_event.wait())
    try:
        done, _ = await asyncio.wait((operation, cancel), return_when=asyncio.FIRST_COMPLETED)
        if cancel in done:
            cancel.result()
            return ExecResult(-9, "", "", cancelled=True)
        return operation.result()
    finally:
        for task in (operation, cancel):
            if not task.done():
                task.cancel()
        await asyncio.gather(operation, cancel, return_exceptions=True)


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


def _powershell_executable() -> Path:
    # Resolve from system installation locations. PATH and cwd can contain project files.
    program_files = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles")
    if program_files:
        pwsh = Path(program_files) / "PowerShell" / "7" / "pwsh.exe"
        if pwsh.is_absolute() and pwsh.is_file():
            return pwsh
    powershell = windows_system_directory() / "WindowsPowerShell" / "v1.0" / "powershell.exe"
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
        project_id: str,
        stream_opener: StreamOpener | None = None,
        max_workspace_bytes: int = DEFAULT_MAX_WORKSPACE_BYTES,
    ) -> None:
        self._socket_path = socket_path
        self._workspace_root = Path(workspace_root).resolve()
        self._project_id = project_id
        self._stream_opener = stream_opener
        self._max_workspace_bytes = max_workspace_bytes

    async def _open_stream(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if self._stream_opener is not None:
            return await self._stream_opener()
        if not hasattr(asyncio, "open_unix_connection"):
            raise RuntimeError(
                "Unix Domain Sockets are unavailable on this OS; use LocalRestrictedSandbox in dev/test."
            )
        return await asyncio.open_unix_connection(self._socket_path)

    supports_execution_options = True
    isolates_artifacts = True
    enforces_workspace_quota = True

    async def exec(
        self, argv: list[str], cwd: str, timeout_s: int, *,
        cancel_event: CancelSignal | None = None, execution_id: str | None = None,
        max_workspace_bytes: int | None = None,
    ) -> ExecResult:
        return await self._request(
            {"argv": validate_sandbox_argv(argv)}, cwd, timeout_s, cancel_event, execution_id, max_workspace_bytes,
        )

    async def exec_command(
        self, command: str, cwd: str, timeout_s: int, *,
        cancel_event: CancelSignal | None = None, execution_id: str | None = None,
        max_workspace_bytes: int | None = None,
    ) -> ExecResult:
        return await self._request(
            {"command": validate_sandbox_command(command)}, cwd, timeout_s, cancel_event, execution_id, max_workspace_bytes,
        )

    async def exec_python(
        self, script: str, cwd: str, timeout_s: int, *,
        cancel_event: CancelSignal | None = None, execution_id: str | None = None,
        max_workspace_bytes: int | None = None,
    ) -> ExecResult:
        target_cwd = contained_path(self._workspace_root, cwd or ".")
        script_path = contained_path(target_cwd, script)
        script_rel = script_path.relative_to(target_cwd).as_posix()
        return await self._request(
            {"python_script": script_rel}, cwd, timeout_s, cancel_event, execution_id, max_workspace_bytes,
        )

    async def _request(
        self, invocation: dict[str, Any], cwd: str, timeout_s: int,
        cancel_event: CancelSignal | None, execution_id: str | None, max_workspace_bytes: int | None,
    ) -> ExecResult:
        clamped_timeout = max(1, min(MAX_SANDBOX_TIMEOUT_S, int(timeout_s)))
        target_cwd = contained_path(self._workspace_root, cwd or ".")
        request_id = execution_id or uuid4().hex
        request = {
            **invocation,
            "project_id": self._project_id,
            "execution_id": request_id,
            "stage_artifacts": execution_id is not None,
            "cwd": target_cwd.relative_to(self._workspace_root).as_posix(),
            "timeout_s": clamped_timeout,
            "max_workspace_bytes": self._max_workspace_bytes if max_workspace_bytes is None else
            min(self._max_workspace_bytes, max_workspace_bytes),
        }

        async def exchange() -> ExecResult:
            reader, writer = await self._open_stream()
            response = None

            async def cancel_remote() -> None:
                if response is None or response.done():
                    return
                try:
                    async with asyncio.timeout(clamped_timeout + 5.0):
                        await write_frame(writer, {"cancel": request_id})
                        await asyncio.shield(response)
                except (TimeoutError, OSError, FrameError):
                    pass

            try:
                async with asyncio.timeout(clamped_timeout + 5.0):
                    response = asyncio.create_task(read_frame(reader))
                    await write_frame(writer, request)
                    data = await asyncio.shield(response)
                    if data.get("execution_id") != request_id and data.get("error_kind") != "protocol_error":
                        raise FrameError("Sandbox response execution_id mismatch")
                    return ExecResult(
                        exit_code=int(data["exit_code"]),
                        stdout=str(data["stdout"]),
                        stderr=str(data["stderr"]),
                        timed_out=bool(data.get("timed_out", False)),
                        duration_ms=int(data.get("duration_ms", 0)),
                        error_kind=data.get("error_kind"),
                        cancelled=bool(data.get("cancelled", False)),
                        output_omitted_bytes=int(data.get("output_omitted_bytes", 0)),
                    )
            except (asyncio.CancelledError, TimeoutError):
                await cancel_remote()
                raise
            finally:
                writer.close()
                if response is not None:
                    response.cancel()
                    await asyncio.gather(response, return_exceptions=True)
                try:
                    await writer.wait_closed()
                except OSError:
                    pass

        return await _cancelable_execution(exchange, cancel_event)


class LocalRestrictedSandbox:
    """Dev/test-only local subprocess sandbox with workspace containment, env stripping, and tree kill.

    Production deployments MUST use SandboxWorkerClient backed by network_mode:none container.
    """

    command_environment = "Windows / PowerShell" if os.name == "nt" else "Linux / POSIX sh"

    def __init__(
        self, workspace_root: Path | str, *, max_concurrency: int = 2,
        max_workspace_bytes: int = DEFAULT_MAX_WORKSPACE_BYTES,
    ) -> None:
        self._workspace_root = Path(workspace_root).resolve()
        self._semaphore = asyncio.Semaphore(max(1, max_concurrency))
        self._max_workspace_bytes = max_workspace_bytes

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

    supports_execution_options = True
    enforces_workspace_quota = True

    async def exec(
        self, argv: list[str], cwd: str, timeout_s: int, *,
        cancel_event: CancelSignal | None = None, execution_id: str | None = None,
        max_workspace_bytes: int | None = None,
    ) -> ExecResult:
        return await self._execute(
            validate_sandbox_argv(argv), cwd, timeout_s, cancel_event, execution_id, max_workspace_bytes,
        )

    async def exec_command(
        self, command: str, cwd: str, timeout_s: int, *,
        cancel_event: CancelSignal | None = None, execution_id: str | None = None,
        max_workspace_bytes: int | None = None,
    ) -> ExecResult:
        command = validate_sandbox_command(command)
        if os.name == "nt":
            argv = [
                str(_powershell_executable()), "-NoProfile", "-NonInteractive", "-Command",
                _powershell_script(command),
            ]
        else:
            argv = ["/bin/sh", "-c", command]
        return await self._execute(argv, cwd, timeout_s, cancel_event, execution_id, max_workspace_bytes, shell=True)

    async def exec_python(
        self, script: str, cwd: str, timeout_s: int, *,
        cancel_event: CancelSignal | None = None, execution_id: str | None = None,
        max_workspace_bytes: int | None = None,
    ) -> ExecResult:
        target_cwd = contained_path(self._workspace_root, cwd or ".")
        script_path = contained_path(target_cwd, script)
        bootstrap = Path(__file__).with_name("local_python.py").resolve()
        return await self._execute(
            [sys.executable, "-I", "-B", "-X", "utf8", str(bootstrap), str(self._workspace_root), str(script_path)],
            cwd, timeout_s, cancel_event, execution_id, max_workspace_bytes,
        )

    async def _execute(
        self, argv: list[str], cwd: str, timeout_s: int, cancel_event: CancelSignal | None,
        execution_id: str | None, max_workspace_bytes: int | None, *, shell: bool = False,
    ) -> ExecResult:
        clamped_timeout = max(1, min(MAX_SANDBOX_TIMEOUT_S, int(timeout_s)))
        target_cwd = contained_path(self._workspace_root, cwd or ".")
        if not target_cwd.is_dir():
            raise ValueError(f"Working directory does not exist: {cwd!r}")

        async def execute() -> ExecResult:
            async with self._semaphore:
                start = time.monotonic()
                with tempfile.TemporaryDirectory(prefix="rev_local_sbx_") as tmp_dir:
                    env = self._build_sanitized_env(tmp_dir)
                    if execution_id is not None:
                        env["REVERIE_ARTIFACTS_DIR"] = str(
                            execution_directory(self._workspace_root, execution_id)
                        )
                    kwargs = (
                        {"start_new_session": True} if os.name == "posix"
                        else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
                    )
                    exit_code, stdout, stderr, timed_out = await run_process(
                        argv, cwd=target_cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
                        timeout_s=clamped_timeout, process_group=True, **kwargs,
                    )
                return ExecResult(
                    exit_code, stdout.text(windows=os.name == "nt"), stderr.text(windows=os.name == "nt"),
                    output_omitted_bytes=stdout.omitted + stderr.omitted,
                    timed_out=timed_out, duration_ms=int((time.monotonic() - start) * 1000),
                    error_kind="executable_not_found" if shell and exit_code == 127 else None,
                )

        limit = self._max_workspace_bytes if max_workspace_bytes is None else min(
            self._max_workspace_bytes, max_workspace_bytes,
        )
        quota = WorkspaceQuotaManager(self._workspace_root, limit)

        async def protected() -> ExecResult:
            try:
                return await run_with_workspace_quota(quota, execute)
            except WorkspaceQuotaError as exc:
                return ExecResult(-9, "", str(exc), error_kind="workspace_quota")

        return await _cancelable_execution(protected, cancel_event)
