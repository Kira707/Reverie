"""B3.2 regressions for subprocess bounds, cancellation, and workspace accounting."""

import asyncio
import os
import shutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.core.config import Settings
from backend.core.errors import ValidationError
from backend.reverie_runtime.context import RuntimeContext
from backend.reverie_runtime.events import TOOL_APPROVAL, TURN_END
from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMToolCall
from backend.reverie_runtime.loop.hooks import ExecutionDecision, HookBus, make_l3_artifact_offload_hook
from backend.reverie_runtime.loop.interrupt import InterruptController
from backend.reverie_runtime.loop.runner import resume_turn, run_turn
from backend.reverie_runtime.protocols import ToolContext, ToolOutput
from backend.reverie_runtime.sandbox.ipc import MAX_FRAME_BYTES, read_frame, write_frame
from backend.reverie_runtime.sandbox.process import MAX_OUTPUT_BYTES
from backend.reverie_runtime.sandbox.worker_client import LocalRestrictedSandbox, SandboxWorkerClient
from backend.reverie_runtime.sandbox.workspace import WorkspaceQuotaError
from backend.reverie_runtime.session.memory_store import MemoryEventStore
from backend.reverie_runtime.tools.builtin.fs import tool_edit, tool_grep, tool_write
from backend.reverie_runtime.tools.builtin.sandbox_exec import tool_run_command, tool_run_python
from backend.reverie_runtime.tools.mcp_bridge import MCPBridge
from backend.reverie_runtime.tools.registry import ToolRegistry, ToolSpec
from backend.services.project_service import ProjectService
from sandbox_worker import daemon


@asynccontextmanager
async def worker(project: Path, *, bwrap: str | None = None):
    sem = asyncio.Semaphore(2)
    opener = asyncio.start_server
    args = ("127.0.0.1", 0)
    if sys.platform == "linux":
        opener = asyncio.start_unix_server
        args = (str(project.parent / "worker.sock"),)
    server = await opener(
        lambda r, w: daemon.handle_client(
            r, w, workspace_base=project.parent, semaphore=sem, bwrap=bwrap,
        ),
        *args,
    )
    if sys.platform == "linux":
        async def connect():
            return await asyncio.open_unix_connection(args[0])
    else:
        addr = server.sockets[0].getsockname()[:2]

        async def connect():
            return await asyncio.open_connection(*addr)
    async with server:
        yield SandboxWorkerClient(
            workspace_root=project, project_id=project.name, stream_opener=connect,
        ), connect


@pytest.mark.parametrize("remote", [False, True])
async def test_large_output_drains_both_pipes_and_keeps_head_and_tail(tmp_path, remote):
    count = 2 * 1024 * 1024
    code = (
        "import sys;"
        f"sys.stdout.write('HEAD'+'a'*{count}+'TAIL');"
        f"sys.stderr.write('FIRST'+'b'*{count}+'LAST')"
    )
    async with worker(tmp_path) as (client, _):
        sandbox = client if remote else LocalRestrictedSandbox(tmp_path)
        result = await sandbox.exec([sys.executable, "-c", code], ".", 8)
    assert result.exit_code == 0
    for preview, start, end in ((result.stdout, "HEAD", "TAIL"), (result.stderr, "FIRST", "LAST")):
        assert preview.startswith(start) and preview.endswith(end)
        omission = count + len(start) + len(end) - MAX_OUTPUT_BYTES
        assert f"\n... [truncated {omission} bytes]\n" in preview


async def test_worker_rejects_bad_length_and_project_traversal(tmp_path):
    async with worker(tmp_path) as (_, connect):
        reader, writer = await connect()
        writer.write((MAX_FRAME_BYTES + 1).to_bytes(4, "big"))
        await writer.drain()
        result = await read_frame(reader)
        assert result["error_kind"] == "protocol_error"
        writer.close()
        await writer.wait_closed()
        for params in ({"project_id": "../sibling"}, {"cwd": "../sibling"}, {"cwd": "/"}):
            reader, writer = await connect()
            request = {
                "execution_id": uuid4().hex, "project_id": tmp_path.name, "cwd": ".",
                "argv": [sys.executable, "-c", "raise AssertionError('must not execute')"],
            }
            await write_frame(writer, {**request, **params})
            assert (await read_frame(reader))["error_kind"] == "invalid_arguments"
            writer.close()
            await writer.wait_closed()


@pytest.mark.skipif(not shutil.which("rg"), reason="requires ripgrep")
async def test_grep_limits_output_from_ripgrep(tmp_path):
    (tmp_path / "matches.txt").write_bytes(b"match first\n" + b"match other\n" * 40_000)
    ctx = ToolContext("s", "p", tmp_path, "grep")
    result = await asyncio.wait_for(tool_grep({"pattern": "match", "max_matches": 2}, ctx), timeout=4)
    assert "2 matching line(s) in 1 file(s)" in result.content
    assert "matches.txt (2 match(es))\n    1: match first\n    2: match other" in result.content
    assert "narrow path, glob, or pattern" in result.content
    assert "    3:" not in result.content


@pytest.mark.parametrize("mode", ["local", "remote", "disconnect"])
async def test_live_cancellation_kills_descendants(tmp_path, mode):
    child = (
        "import time; from pathlib import Path; Path('started').touch(); "
        "time.sleep(1.5); Path('survived').touch()"
    )
    code = (
        f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); "
        "time.sleep(15)"
    )
    argv = [sys.executable, "-c", code]
    cancel = InterruptController()
    async with worker(tmp_path) as (remote, connect):
        if mode == "disconnect":
            _, writer = await connect()
            await write_frame(writer, {
                "project_id": tmp_path.name, "execution_id": uuid4().hex, "argv": argv,
            })
        else:
            sandbox = remote if mode == "remote" else LocalRestrictedSandbox(tmp_path)
            execution = asyncio.create_task(sandbox.exec(argv, ".", 10, cancel_event=cancel))
        async with asyncio.timeout(4):
            while not (tmp_path / "started").exists():
                await asyncio.sleep(0.01)
        if mode == "disconnect":
            writer.close()
            await writer.wait_closed()
        else:
            cancel.request()
            assert (await asyncio.wait_for(execution, timeout=1)).cancelled
        await asyncio.sleep(1.6)
    assert not (tmp_path / "survived").exists()


class _ToolModel:
    model_id = "b32-test"
    context_window = 16_000

    def __init__(self, name: str):
        self.name = name

    async def stream(self, messages, tools=None, overrides=None):
        yield LLMDelta(result=LLMResult(content="", tool_calls=[LLMToolCall("call", self.name, "{}")]))


@pytest.mark.parametrize("mode", [
    "tool", "mcp", "step_timeout", "turn_timeout", "resume_timeout", "approval_timeout",
])
async def test_runner_reaps_in_flight_coroutines(tmp_path, mode):
    started = asyncio.Event()
    finished = asyncio.Event()
    ctrl = InterruptController()

    async def pending(*_):
        started.set()
        try:
            await asyncio.sleep(20)
        finally:
            finished.set()

    registry = ToolRegistry()
    if mode == "mcp":
        async def list_tools():
            return [SimpleNamespace(name="pending", inputSchema={"type": "object"})]

        [name] = await MCPBridge().register_session_tools(
            server_name="test", session=SimpleNamespace(call_tool=pending, list_tools=list_tools),
            registry=registry, permission="read",
        )
    else:
        name = "pending"
        registry.register(ToolSpec(
            name=name, description="Pending test coroutine", parameters={"type": "object"},
            permission="read",
        ), pending)
    ctx = RuntimeContext(
        session_id="s", project_id="p", workspace_root=tmp_path,
        store=MemoryEventStore(), tools=registry, model=_ToolModel(name),
        system_prompt="test", interrupt=ctrl,
        step_timeout_s=0.15 if mode in ("step_timeout", "resume_timeout") else None,
        turn_timeout_s=0.15 if mode in ("turn_timeout", "approval_timeout") else None,
    )

    async def collect(source):
        return [event async for event in source]

    if mode in ("resume_timeout", "approval_timeout"):
        async def ask(*_):
            return ExecutionDecision("ask")

        ctx.hooks = HookBus()
        ctx.hooks.on_pre_execute(ask)
        events = await collect(run_turn(ctx, "start"))
        assert any(e.type == TOOL_APPROVAL for e in events)
        source = resume_turn(ctx, "call", True)
    else:
        source = run_turn(ctx, "start")
    if mode == "approval_timeout":
        await asyncio.sleep(0.2)
        resumed = await asyncio.wait_for(collect(source), timeout=1)
        assert not started.is_set()
        assert resumed[-1].data["stop_reason"] == "turn_timeout"
        assert resumed[-1].data["turn_id"] == next(
            event.data["turn_id"] for event in events if event.type == "turn/start"
        )
        return

    operation = asyncio.create_task(collect(source))
    await asyncio.wait_for(started.wait(), timeout=1)
    if mode in ("tool", "mcp"):
        ctrl.request()
        expected = "interrupted"
    else:
        expected = "step_timeout" if mode == "resume_timeout" else mode
    events = await asyncio.wait_for(operation, timeout=1)
    assert finished.is_set()
    assert [(e.type, e.data["stop_reason"]) for e in events if e.type == TURN_END] == [
        (TURN_END, expected),
    ]


async def test_artifacts_are_attributed_per_run_for_same_call_id(tmp_path):
    sandbox = LocalRestrictedSandbox(tmp_path)
    quota = 1024
    py_ctx = ToolContext("session1", "p", tmp_path, "same-call", sandbox, max_workspace_bytes=quota)
    sh_ctx = ToolContext("session2", "p", tmp_path, "same-call", sandbox, max_workspace_bytes=quota)
    code = (
        "import os; from pathlib import Path; stage = Path(os.environ['REVERIE_ARTIFACTS_DIR']); "
        "print(stage.name); (stage / 'same.txt').write_text({label!r}); "
        "Path('.artifacts/{label}.csv').write_text({label!r});"
    )
    first, second = await asyncio.gather(
        tool_run_python({"code": code.format(label="python")}, py_ctx),
        tool_run_command({"argv": [sys.executable, "-c", code.format(label="command")]}, sh_ctx),
    )
    assert not first.is_error and not second.is_error
    paths = [{art["path"] for art in output.artifacts} for output in (first, second)]
    assert len(paths[0]) == len(paths[1]) == 2 and not (paths[0] & paths[1])
    assert all((tmp_path / path).read_text() == "python" for path in paths[0])
    assert all((tmp_path / path).read_text() == "command" for path in paths[1])
    assert not list((tmp_path / ".artifacts" / ".runs").iterdir())


async def test_worker_serializes_project_writes_and_keeps_distinct_artifact_stages(tmp_path):
    code = """
import os
import time
from pathlib import Path

Path({ready!r}).touch()
time.sleep(0.15)
assert not Path({other!r}).exists() or Path({finished!r}).exists()
(Path(os.environ['REVERIE_ARTIFACTS_DIR']) / 'same.txt').write_text({ready!r})
Path({done!r}).touch()
"""
    async with worker(tmp_path) as (client, _):
        outputs = await asyncio.gather(*(
            tool_run_python(
                {"code": code.format(ready=label, other=other, finished=f"{other}-done", done=f"{label}-done"),
                 "timeout_s": 5},
                ToolContext(label, tmp_path.name, tmp_path, "same-call", client),
            )
            for label, other in (("one", "two"), ("two", "one"))
        ))
    for expected, output in zip(("one", "two"), outputs, strict=True):
        assert not output.is_error, output.content
        assert len(output.artifacts) == 1
        assert (tmp_path / output.artifacts[0]["path"]).read_text() == expected
    assert not list((tmp_path / ".artifacts" / ".runs").iterdir())


async def test_shared_quota_for_upload_write_edit_l3_and_artifacts(tmp_path):
    project_id = uuid4()
    service = ProjectService(Settings(data_dir=tmp_path, max_workspace_bytes=8))
    root = service.workspace_dir(project_id)
    await service.upload_file(project_id, rel_path="a.txt", data=b"01234567")
    await service.upload_file(project_id, rel_path="a.txt", data=b"8765432")
    ctx = ToolContext("s", str(project_id), root, "x", LocalRestrictedSandbox(root), max_workspace_bytes=8)
    outcomes = await asyncio.gather(
        tool_write({"path": "b.txt", "content": "x"}, ctx),
        service.upload_file(project_id, rel_path="c.txt", data=b"y"),
        return_exceptions=True,
    )
    assert sum(isinstance(outcome, (ValidationError, WorkspaceQuotaError)) for outcome in outcomes) == 1
    with pytest.raises(WorkspaceQuotaError):
        await tool_edit({"path": "a.txt", "old_text": "87", "new_text": "876"}, ctx)
    output = await make_l3_artifact_offload_hook(max_bytes=2, preview_bytes=1)(
        ctx, LLMToolCall("x", "read", "{}"), ToolOutput("oversized"),
    )
    assert not output.artifacts and "disk quota" in output.content
    rejected = await tool_run_command({
        "argv": [sys.executable, "-c", (
            "import os; from pathlib import Path; "
            "(Path(os.environ['REVERIE_ARTIFACTS_DIR']) / 'too-big.txt').write_text('1234'); "
            "Path('.artifacts/direct.txt').write_text('1')"
        )],
    }, ctx)
    assert rejected.is_error and "quota" in rejected.content
    assert not list((root / ".artifacts").rglob("*.txt"))


async def test_uploaded_document_cannot_publish_companions_over_quota(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.services.project_service.parse_document_worker", lambda _: "m" * 1024)
    project_id = uuid4()
    service = ProjectService(Settings(data_dir=tmp_path, max_workspace_bytes=1024))
    upload = await service.upload_file(project_id, rel_path="a.pdf", data=b"PDF", await_parse=True)
    root = service.workspace_dir(project_id)
    assert (root / "a.pdf").read_bytes() == b"PDF"
    assert upload.parse_status == "failed"
    preview = await service.preview_file(project_id, "a.pdf")
    assert preview.parse_status == "failed"
    assert "disk quota" in preview.parse_error
    assert not list((root / ".parsed").rglob("*.md"))


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("bwrap"), reason="requires Linux bubblewrap")
async def test_bwrap_projects_socket_and_legacy_artifacts_are_isolated(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (tmp_path / "sibling").mkdir()
    bwrap = shutil.which("bwrap")
    await daemon._check_isolation(bwrap)
    async with worker(project, bwrap=bwrap) as (client, _):
        ctx = ToolContext("s", "project", project, "call", client)
        result = await tool_run_python({"code": (
            "import os; from pathlib import Path; "
            "assert not Path('/workspace/sibling').exists(); "
            "assert not Path('/run/reverie-sandbox/worker.sock').exists(); "
            "assert Path(os.environ['REVERIE_ARTIFACTS_DIR']).samefile('.artifacts'); "
            "Path('.artifacts/legacy.csv').write_text('isolated')"
        )}, ctx)
    assert not result.is_error, result.content
    assert [a["path"] for a in result.artifacts] == [".artifacts/legacy.csv"]
