import asyncio
import uuid
from pathlib import Path

import pytest

from backend.core.config import Settings
from backend.reverie_runtime.context import RuntimeContext
from backend.reverie_runtime.events import AGENT_ERROR, TOOL_RESULT, TURN_END
from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMToolCall
from backend.reverie_runtime.loop.runner import run_turn
from backend.reverie_runtime.protocols import ToolContext
from backend.reverie_runtime.sandbox.worker_client import LocalRestrictedSandbox
from backend.reverie_runtime.session import MemoryEventStore
from backend.reverie_runtime.tools.builtin.sandbox_exec import tool_run_python
from backend.reverie_runtime.tools.registry import ToolRegistry, ToolSpec
from backend.services.project_service import ProjectService
from tools import dev_local


class ToolFailureModel:
    model_id = "test"
    context_window = 16_000

    async def stream(self, messages, tools=None, overrides=None):
        if messages[-1]["role"] == "tool":
            assert "failed unexpectedly" in messages[-1]["content"]
            yield LLMDelta(result=LLMResult("Continued after tool failure."))
        else:
            yield LLMDelta(result=LLMResult("", tool_calls=[LLMToolCall("call", "test_tool", "{}")]))


@pytest.mark.parametrize("error", [RuntimeError, AttributeError])
async def test_unexpected_tool_failure_becomes_result_and_turn_completes(tmp_path, error):
    async def fail(*_):
        raise error("private diagnostic")

    registry = ToolRegistry()
    registry.register(ToolSpec("test_tool", "Test tool", {"type": "object"}, permission="read"), fail)
    store = MemoryEventStore()
    ctx = RuntimeContext("s", "p", tmp_path, store, ToolFailureModel(), registry, "Test")

    events = [event async for event in run_turn(ctx, "Use the test tool")]
    [result] = [event for event in await store.read("s") if event.type == TOOL_RESULT]
    assert result.data["is_error"] is True
    assert result.data["error_kind"] == "tool_execution_error"
    assert error.__name__ in result.data["content"]
    assert "private diagnostic" not in result.data["content"]
    assert not any(event.type == AGENT_ERROR for event in events)
    assert events[-1].type == TURN_END and events[-1].data["outcome"] == "completed"


async def test_tool_registry_propagates_cancellation(tmp_path):
    async def cancel(*_):
        raise asyncio.CancelledError

    registry = ToolRegistry()
    registry.register(ToolSpec("test_tool", "Test tool", {"type": "object"}), cancel)
    with pytest.raises(asyncio.CancelledError):
        await registry.execute("test_tool", "{}", ToolContext("s", "p", tmp_path, "call"))


@pytest.mark.parametrize("action", [
    "(host / 'new.txt').write_text('outside')",
    "(host / 'leave.txt').unlink()",
    "(host / 'leave.txt').rename('moved.txt')",
    "Path('local.txt').rename(host / 'moved.txt')",
    "(host / '.env.research').read_text()",
])
async def test_local_run_python_refuses_host_path_operations(tmp_path, action):
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "local.txt").write_text("local")
    (tmp_path / "leave.txt").write_text("keep")
    context = ToolContext("s", "p", root, "call", sandbox=LocalRestrictedSandbox(root))
    code = f"from pathlib import Path\nhost = Path({str(tmp_path)!r})\n{action}"

    output = await tool_run_python({"code": code}, context)

    assert output.is_error
    assert "Sandbox path boundary" in output.content
    assert (tmp_path / "leave.txt").read_text() == "keep"
    assert (root / "local.txt").read_text() == "local"
    assert not (tmp_path / "new.txt").exists()
    assert not (tmp_path / "moved.txt").exists()


async def test_local_run_python_allows_workspace_io_and_imports(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    context = ToolContext("s", "p", root, "call", sandbox=LocalRestrictedSandbox(root))
    output = await tool_run_python({"code": """
import json
import shutil
import httpx
from pathlib import Path

path = Path('inside')
path.mkdir()
file = path / 'payload.txt'
file.write_text(json.dumps({'value': 42}))
print(json.loads(file.read_text())['value'], httpx.__name__)
file.rename(path / 'renamed.txt')
shutil.rmtree(path)
"""}, context)
    assert not output.is_error, output.content
    assert "42 httpx" in output.content
    assert not (root / "inside").exists()


async def test_listing_recreates_missing_project_workspace(tmp_path, caplog):
    service = ProjectService(Settings(data_dir=tmp_path, _env_file=None))
    project_id = uuid.uuid4()
    root = service.workspace_path(project_id)
    root.mkdir()
    root.rmdir()

    assert await service.list_files(project_id) == []
    assert root.is_dir()
    assert f"Recreated missing workspace directory for project {project_id}" in caplog.text


def test_reset_keeps_workspaces_when_database_is_locked(tmp_path, monkeypatch):
    database = tmp_path / "dev.sqlite"
    database.touch()
    workspace = tmp_path / "dev-workspaces"
    workspace.mkdir()
    (workspace / "keep.txt").touch()
    monkeypatch.setattr(dev_local, "DEV_DB_PATH", database)
    monkeypatch.setattr(dev_local, "DEV_WORKSPACES_DIR", workspace)
    unlink = Path.unlink

    def locked(path, *args, **kwargs):
        if path == database:
            raise PermissionError("database is in use")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked)
    with pytest.raises(OSError, match="dev.sqlite") as failure:
        dev_local._reset_dev_state()
    assert isinstance(failure.value.__cause__, PermissionError)
    assert database.exists()
    assert (workspace / "keep.txt").is_file()
