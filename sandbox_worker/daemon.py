"""Resident Unix-socket worker for project-scoped sandbox execution."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import sys
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from backend.reverie_runtime.protocols import DEFAULT_MAX_WORKSPACE_BYTES
from backend.reverie_runtime.sandbox.command_policy import (
    CommandDenied, ensure_argv_allowed, ensure_shell_allowed,
)
from backend.reverie_runtime.sandbox.ipc import FrameError, read_frame, write_frame
from backend.reverie_runtime.sandbox.process import run_process
from backend.reverie_runtime.sandbox.worker_client import (
    MAX_SANDBOX_TIMEOUT_S,
    validate_sandbox_argv as validate_argv,
    validate_sandbox_command,
)
from backend.reverie_runtime.sandbox.workspace import (
    WorkspaceQuotaError, WorkspaceQuotaManager, contained_path, execution_directory,
    run_with_workspace_quota,
)

try:
    import resource
except ImportError:  # Windows host for containment-only tests
    resource = None

MAX_MEMORY_BYTES = 512 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_PROCS = 64

# Neither the workspace parent, daemon code, nor the socket volume is mounted here.
_ISOLATION_CHECK = """
test ! -e /run/reverie-sandbox &&
test ! -e /app/daemon.py &&
test -d /workspace && test -d /tmp || exit 125
exec "$@"
"""


def _apply_posix_rlimits(timeout_s: int, max_workspace_bytes: int) -> None:
    if resource is None:
        return
    cpu_limit = max(2, timeout_s + 2)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit))
    resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY_BYTES, MAX_MEMORY_BYTES))
    # Allow the quota watcher to distinguish a project overflow from the per-file limit.
    max_file = min(MAX_FILE_BYTES, max_workspace_bytes + 1)
    resource.setrlimit(resource.RLIMIT_FSIZE, (max_file, max_file))
    if hasattr(resource, "RLIMIT_NPROC"):
        resource.setrlimit(resource.RLIMIT_NPROC, (MAX_PROCS, MAX_PROCS))


def _project_directory(base: Path, project_id: Any) -> Path:
    if not isinstance(project_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", project_id):
        raise ValueError("Invalid sandbox project_id")
    project = contained_path(base, project_id)
    if project != base.resolve() / project_id or not project.is_dir():
        raise ValueError("Sandbox project directory is missing or invalid")
    return project


def _request_argv(payload: dict[str, Any], cwd: Path) -> list[str]:
    invocation = {"argv", "command", "python_script"} & payload.keys()
    if len(invocation) != 1:
        raise ValueError("Supply exactly one of argv, command or python_script")
    if "command" in invocation:
        command = validate_sandbox_command(payload["command"])
        ensure_shell_allowed(command)
        return ["/bin/sh", "-c", command]
    if "python_script" in invocation:
        target = contained_path(cwd, payload["python_script"])
        if not target.is_file():
            raise ValueError("python_script must be a file within cwd")
        return [sys.executable, str(target)]
    argv = validate_argv(payload["argv"])
    ensure_argv_allowed(argv)
    return argv


def _bubblewrap_argv(
    bwrap: str, project: Path, cwd: Path, stage: Path | None, argv: list[str],
    *, check_isolation: bool,
) -> list[str]:
    command = [
        bwrap, "--unshare-user", "--disable-userns", "--unshare-pid", "--unshare-net",
        "--unshare-ipc", "--unshare-uts", "--die-with-parent", "--cap-drop", "ALL",
        "--proc", "/proc", "--dev", "/dev", "--perms", "01777", "--tmpfs", "/tmp",
    ]
    for path in ("/usr", "/bin", "/lib", "/lib64"):
        if Path(path).exists():
            command.extend(("--ro-bind", path, path))
    command.extend(("--bind", str(project), "/workspace"))
    if stage is not None:
        command.extend(("--bind", str(stage), "/workspace/.artifacts"))
    command.extend(("--chdir", str(Path("/workspace") / cwd.relative_to(project)), "--"))
    if check_isolation:
        command.extend(("/bin/sh", "-c", _ISOLATION_CHECK, "reverie-isolation"))
    return command + argv


async def _check_isolation(bwrap: str) -> None:
    with tempfile.TemporaryDirectory(prefix="rev_sbx_probe_") as temp:
        base = Path(temp)
        project = base / "project"
        project.mkdir()
        stage = project / ".artifacts" / ".runs" / "probe"
        stage.mkdir(parents=True)
        (base / "sibling").mkdir()
        (project / "visible").touch()
        (stage / "own").touch()
        (stage.parent / "other").mkdir()
        marker = f"reverie-{base.name}"
        exit_code, _, stderr, _ = await run_process(
            _bubblewrap_argv(
                bwrap, project, project, stage,
                ["/bin/sh", "-ec", (
                    "test -f /workspace/visible; test -f /workspace/.artifacts/own; "
                    "test ! -e /workspace/.artifacts/.runs; test ! -e /workspace/sibling; "
                    'touch "/tmp/$1"; test -w /workspace'
                ), "reverie-probe", marker],
                check_isolation=True,
            ),
            start_new_session=True, process_group=True, timeout_s=5,
            stdin=asyncio.subprocess.DEVNULL,
        )
        if exit_code or (Path("/tmp") / marker).exists():
            raise RuntimeError(f"Bubblewrap isolation self-test failed: {stderr.text()}")
        exit_code, _, stderr, _ = await run_process(
            _bubblewrap_argv(
                bwrap, project, project, stage, [str(Path(sys.executable).resolve()), "-V"],
                check_isolation=True,
            ),
            start_new_session=True, process_group=True, timeout_s=5,
            stdin=asyncio.subprocess.DEVNULL,
        )
        if exit_code:
            raise RuntimeError(f"Sandbox Python self-test failed: {stderr.text()}")


def _result(execution_id: Any, **fields: Any) -> dict[str, Any]:
    return {
        "execution_id": execution_id,
        "exit_code": 126,
        "stdout": "",
        "stderr": "",
        "timed_out": False,
        "cancelled": False,
        "duration_ms": 0,
        "error_kind": None,
        **fields,
    }


async def execute_request(
    payload: dict[str, Any],
    *,
    workspace_base: Path,
    semaphore: asyncio.Semaphore,
    bwrap: str | None = None,
    check_isolation: bool = True,
) -> dict[str, Any]:
    execution_id = payload.get("execution_id")
    project = _project_directory(workspace_base, payload.get("project_id"))
    run_dir = execution_directory(project, execution_id)
    stage = run_dir if payload.get("stage_artifacts") is True else None
    if stage is not None and not stage.is_dir():
        raise ValueError("Sandbox execution staging directory is missing")
    cwd = contained_path(project, payload.get("cwd", "."))
    if not cwd.is_dir():
        raise ValueError("Sandbox cwd does not exist or is not a directory")
    argv = _request_argv(payload, cwd)
    timeout_s = max(1, min(MAX_SANDBOX_TIMEOUT_S, int(payload.get("timeout_s") or MAX_SANDBOX_TIMEOUT_S)))

    limit = payload.get("max_workspace_bytes", DEFAULT_MAX_WORKSPACE_BYTES)
    if type(limit) is not int or limit <= 0:
        raise ValueError("Invalid sandbox project quota")
    quota = WorkspaceQuotaManager(project, limit)

    async def execute() -> dict[str, Any]:
        nonlocal argv
        start = time.monotonic()
        with (nullcontext("/tmp") if bwrap else tempfile.TemporaryDirectory(prefix="rev_sbx_")) as tmp:
            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "HOME": tmp, "TMPDIR": tmp, "TEMP": tmp, "TMP": tmp,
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
            if stage is not None:
                env["REVERIE_ARTIFACTS_DIR"] = "/workspace/.artifacts" if bwrap else str(stage)
            if bwrap:
                if "python_script" in payload:
                    argv[0] = str(Path(sys.executable).resolve())
                    script = Path(argv[1])
                    if stage is not None and script.is_relative_to(stage):
                        argv[1] = str(Path("/workspace/.artifacts") / script.relative_to(stage))
                    else:
                        argv[1] = str(Path("/workspace") / script.relative_to(project))
                argv = _bubblewrap_argv(bwrap, project, cwd, stage, argv, check_isolation=check_isolation)
            kwargs = {}
            if os.name == "posix":
                kwargs = {
                    "start_new_session": True,
                    "preexec_fn": lambda: _apply_posix_rlimits(timeout_s, limit),
                }
            exit_code, stdout, stderr, timed_out = await run_process(
                argv, cwd=project if bwrap else cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
                timeout_s=timeout_s, process_group=True, **kwargs,
            )
        return _result(
            execution_id, exit_code=exit_code, stdout=stdout.text(), stderr=stderr.text(),
            output_omitted_bytes=stdout.omitted + stderr.omitted,
            timed_out=timed_out, duration_ms=int((time.monotonic() - start) * 1000),
            error_kind="executable_not_found" if "command" in payload and exit_code == 127 else None,
        )

    async with semaphore:
        try:
            return await run_with_workspace_quota(quota, execute)
        except WorkspaceQuotaError as exc:
            return _result(execution_id, exit_code=-9, error_kind="workspace_quota", stderr=str(exc))


async def handle_client(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    workspace_base: Path,
    semaphore: asyncio.Semaphore,
    bwrap: str | None = None,
    check_isolation: bool = True,
) -> None:
    execution_id = None
    execution = control = None
    try:
        try:
            req = await asyncio.wait_for(read_frame(reader), timeout=10.0)
            raw_id = req.get("execution_id")
            if not isinstance(raw_id, str) or not re.fullmatch(r"[0-9a-f]{32}", raw_id):
                raise FrameError("Invalid sandbox execution_id")
            execution_id = raw_id
            execution = asyncio.create_task(execute_request(
                req, workspace_base=workspace_base, semaphore=semaphore,
                bwrap=bwrap, check_isolation=check_isolation,
            ))
            control = asyncio.create_task(read_frame(reader))
            done, _ = await asyncio.wait((execution, control), return_when=asyncio.FIRST_COMPLETED)
            if control in done:
                execution.cancel()
                await asyncio.gather(execution, return_exceptions=True)
                # EOF also reaches this branch, so disconnect always reaps before returning.
                if control.result() != {"cancel": execution_id}:
                    raise FrameError("Invalid sandbox cancellation frame")
                resp = _result(execution_id, exit_code=-9, cancelled=True)
            else:
                resp = execution.result()
        except (FrameError, TimeoutError) as exc:
            resp = _result(execution_id, error_kind="protocol_error", stderr=str(exc) or "Frame timed out")
        except FileNotFoundError:
            resp = _result(execution_id, error_kind="executable_not_found", stderr="Executable is unavailable")
        except CommandDenied as exc:
            resp = _result(execution_id, error_kind="command_denied", stderr=str(exc)[:1024])
        except (TypeError, ValueError, OverflowError) as exc:
            resp = _result(execution_id, error_kind="invalid_arguments", stderr=str(exc)[:1024])
        except Exception:
            resp = _result(execution_id, error_kind="sandbox_error", stderr="Unable to execute request")
        await write_frame(writer, resp)
    except (ConnectionError, FrameError):
        pass
    finally:
        tasks = [task for task in (execution, control) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


async def serve(
    socket_path: str, workspace_base: Path, max_concurrency: int = 2,
    *, use_bwrap: bool = True, check_isolation: bool = True,
) -> None:
    bwrap = shutil.which("bwrap") if use_bwrap else None
    if use_bwrap and bwrap is None:
        raise RuntimeError("Bubblewrap is required for sandbox isolation")
    if bwrap and check_isolation:
        await _check_isolation(bwrap)

    sock = Path(socket_path)
    sock.parent.mkdir(parents=True, exist_ok=True)
    sock.unlink(missing_ok=True)
    sem = asyncio.Semaphore(max(1, max_concurrency))
    server = await asyncio.start_unix_server(
        lambda r, w: handle_client(
            r, w, workspace_base=workspace_base, semaphore=sem,
            bwrap=bwrap, check_isolation=check_isolation,
        ),
        path=str(sock),
    )
    os.chmod(sock, 0o660)
    async with server:
        await server.serve_forever()


def main() -> None:
    socket_path = os.environ.get("SANDBOX_SOCKET_PATH", "/run/reverie-sandbox/worker.sock")
    workspace_base = Path(os.environ.get("SANDBOX_WORKSPACE_BASE", "/workspace"))
    max_concurrency = int(os.environ.get("SANDBOX_MAX_CONCURRENCY", "2"))
    asyncio.run(serve(
        socket_path, workspace_base, max_concurrency,
        use_bwrap=os.environ.get("SANDBOX_USE_BWRAP") != "0",
        check_isolation=os.environ.get("SANDBOX_CHECK_ISOLATION") != "0",
    ))


if __name__ == "__main__":
    main()
