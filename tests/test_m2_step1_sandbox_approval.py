"""M2 Step 1 verification: sandbox_worker daemon, dual sandbox clients, run_python artifacts, and ApprovalPolicy."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from backend.core.config import Settings
from backend.reverie_runtime.context import RuntimeContext
from backend.reverie_runtime.events import TOOL_APPROVAL, TOOL_RESULT, TURN_END
from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMToolCall
from backend.reverie_runtime.loop import HookBus, resume_turn, run_turn
from backend.reverie_runtime.sandbox import (
    LocalRestrictedSandbox,
    SandboxWorkerClient,
    validate_sandbox_argv,
)
from backend.reverie_runtime.session import MemoryEventStore
from backend.reverie_runtime.tools import (
    ApprovalPolicy,
    StrictApprovalPolicy,
    build_runtime_registry,
)
from sandbox_worker import daemon as worker_daemon


class _ScriptedAdapter:
    def __init__(self, steps: list[LLMResult]) -> None:
        self.model_id = "mock-m2"
        self.context_window = 128000
        self._steps = list(steps)

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> AsyncIterator[LLMDelta]:
        res = self._steps.pop(0)
        if res.content:
            yield LLMDelta(content_delta=res.content)
        yield LLMDelta(finish_reason=res.finish_reason, result=res)

    async def complete(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int = 2048,
        overrides: dict[str, Any] | None = None,
    ) -> LLMResult:
        return self._steps.pop(0)


def test_prod_forbids_local_sandbox_mode() -> None:
    with pytest.raises(ValueError, match="REVERIE_SANDBOX_MODE='local' is forbidden in prod"):
        Settings(
            env="prod",
            jwt_secret="a" * 40,
            byok_master_key="f" * 64,
            cookie_secure=True,
            sandbox_mode="local",
        )

    prod_auto = Settings(
        env="prod",
        jwt_secret="a" * 40,
        byok_master_key="f" * 64,
        cookie_secure=True,
    )
    assert prod_auto.effective_sandbox_mode == "worker"

    dev_auto = Settings(env="dev")
    assert dev_auto.effective_sandbox_mode == "local"


def test_sandbox_argv_rejects_shells_and_pipes() -> None:
    assert validate_sandbox_argv(["python", "--version"]) == ["python", "--version"]
    for bad in [
        [],
        ["sh", "-c", "echo hi"],
        ["bash", "-c", "ls"],
        ["powershell", "-Command", "ls"],
        ["python", "a.py", "|", "cat"],
        ["echo", "hi", ">", "out.txt"],
        ["python", "a\x00.py"],
    ]:
        with pytest.raises(ValueError):
            validate_sandbox_argv(bad)
        with pytest.raises(ValueError):
            worker_daemon.validate_argv(bad)


async def test_worker_daemon_and_client_ipc_protocol(tmp_path: Path) -> None:
    sem = asyncio.Semaphore(2)
    resp = await worker_daemon.execute_request(
        {"argv": [sys.executable, "-c", "print('daemon-ok')"], "cwd": ".", "timeout_s": 10},
        workspace_base=tmp_path,
        semaphore=sem,
    )
    assert resp["exit_code"] == 0
    assert "daemon-ok" in resp["stdout"]
    assert resp["timed_out"] is False

    # Exercise SandboxWorkerClient <-> daemon.handle_client wire framing via in-memory TCP loopback.
    server = await asyncio.start_server(
        lambda r, w: worker_daemon.handle_client(r, w, workspace_base=tmp_path, semaphore=sem),
        "127.0.0.1",
        0,
    )
    port = server.sockets[0].getsockname()[1]
    async with server:
        client = SandboxWorkerClient(
            workspace_root=tmp_path,
            stream_opener=lambda: asyncio.open_connection("127.0.0.1", port),
        )
        res = await client.exec([sys.executable, "-c", "print(21 * 2)"], ".", 10)
        assert res.exit_code == 0
        assert res.stdout.strip() == "42"


async def test_local_sandbox_env_isolation_artifacts_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARK_API_KEY_1", "super-secret-ark-key")
    monkeypatch.setenv("REVERIE_JWT_SECRET", "super-secret-jwt")

    sandbox = LocalRestrictedSandbox(tmp_path)
    reg = build_runtime_registry(include_sandbox=True)
    assert "run_python" in [s["function"]["name"] for s in reg.schemas()]
    assert "run_command" in [s["function"]["name"] for s in reg.schemas()]

    # Verify host secrets are stripped and .artifacts/ files (.png, .svg, .csv) are captured.
    code = """
import os, pathlib
assert "ARK_API_KEY_1" not in os.environ
assert "REVERIE_JWT_SECRET" not in os.environ
out = pathlib.Path(".artifacts")
out.mkdir(exist_ok=True)
(out / "chart.svg").write_text("<svg><circle r='5'/></svg>", encoding="utf-8")
(out / "metrics.csv").write_text("k,v\\nacc,0.95\\n", encoding="utf-8")
(out / "plot.png").write_bytes(b"\\x89PNG\\r\\n\\x1a\\n" + b"\\x00" * 16)
print("artifacts-ready")
"""
    from backend.reverie_runtime.protocols import ToolContext

    tctx = ToolContext(
        session_id="s1",
        project_id="p1",
        workspace_root=tmp_path,
        call_id="call_art_1",
        sandbox=sandbox,
    )
    out = await reg.execute("run_python", json.dumps({"code": code, "timeout_s": 10}), tctx)
    assert not out.is_error, out.content
    assert "artifacts-ready" in out.content
    art_paths = [a["path"] for a in out.artifacts]
    assert art_paths == [
        ".artifacts/chart.svg",
        ".artifacts/metrics.csv",
        ".artifacts/plot.png",
    ]
    # Temporary runner script must be cleaned up.
    assert not list((tmp_path / ".artifacts").glob("_run_*.py"))

    # Timeout process-tree kill verification.
    res_to = await sandbox.exec([sys.executable, "-c", "import time; time.sleep(15)"], ".", 1)
    assert res_to.timed_out is True
    assert res_to.exit_code == -9


async def test_approval_policy_hitl_and_strict_subagent_policy(tmp_path: Path) -> None:
    sandbox = LocalRestrictedSandbox(tmp_path)
    reg = build_runtime_registry(include_sandbox=True)
    store = MemoryEventStore()

    # Main session: denied command -> DENY; run_python -> ASK -> resume approved -> executes & emits artifact.
    hooks = HookBus()
    hooks.on_pre_execute(ApprovalPolicy(auto_approve_writes=True, auto_approve_exec=False))

    model = _ScriptedAdapter(
        [
            LLMResult(
                content="Checking banned command and running python.",
                tool_calls=[
                    LLMToolCall(
                        id="c_deny",
                        name="run_command",
                        arguments=json.dumps({"argv": ["curl", "http://127.0.0.1"]}),
                    ),
                    LLMToolCall(
                        id="c_py",
                        name="run_python",
                        arguments=json.dumps(
                            {
                                "code": "import pathlib; pathlib.Path('.artifacts/res.csv').write_text('a,b\\n1,2\\n')"
                            }
                        ),
                    ),
                ],
                finish_reason="tool_calls",
            ),
            LLMResult(content="Finished after approval.", finish_reason="stop"),
        ]
    )

    ctx = RuntimeContext(
        session_id="sess-hitl",
        project_id="p1",
        workspace_root=tmp_path,
        store=store,
        model=model,
        tools=reg,
        system_prompt="SYS",
        sandbox=sandbox,
        hooks=hooks,
    )

    evs1 = [e async for e in run_turn(ctx, "Run analysis")]
    deny_res = next(e for e in evs1 if e.type == TOOL_RESULT and e.data["tool_call_id"] == "c_deny")
    assert deny_res.data["is_error"] is True and "forbidden" in deny_res.data["content"]

    ask_ev = next(e for e in evs1 if e.type == TOOL_APPROVAL and e.data["tool_call_id"] == "c_py")
    assert ask_ev.data["permission"] == "exec"
    assert not any(e.type == TURN_END for e in evs1)

    evs2 = [e async for e in resume_turn(ctx, "c_py", approved=True)]
    py_res = next(e for e in evs2 if e.type == TOOL_RESULT and e.data["tool_call_id"] == "c_py")
    assert py_res.data["is_error"] is False
    assert [a["path"] for a in py_res.data["artifacts"]] == [".artifacts/res.csv"]
    assert evs2[-1].type == TURN_END and evs2[-1].data["stop_reason"] == "stop"

    # Subagent StrictApprovalPolicy converts ASK into DENY instead of suspending.
    strict_hooks = HookBus()
    strict_hooks.on_pre_execute(StrictApprovalPolicy())
    sub_model = _ScriptedAdapter(
        [
            LLMResult(
                content="",
                tool_calls=[
                    LLMToolCall(id="c_sub", name="run_python", arguments=json.dumps({"code": "print(1)"}))
                ],
                finish_reason="tool_calls",
            ),
            LLMResult(content="Adjusted without exec.", finish_reason="stop"),
        ]
    )
    sub_ctx = RuntimeContext(
        session_id="sess-sub",
        project_id="p1",
        workspace_root=tmp_path,
        store=store,
        model=sub_model,
        tools=reg,
        system_prompt="SYS",
        sandbox=sandbox,
        hooks=strict_hooks,
    )
    sub_evs = [e async for e in run_turn(sub_ctx, "Try exec")]
    assert not any(e.type == TOOL_APPROVAL for e in sub_evs)
    sub_res = next(e for e in sub_evs if e.type == TOOL_RESULT and e.data["tool_call_id"] == "c_sub")
    assert sub_res.data["is_error"] is True and "Subagent policy denied" in sub_res.data["content"]
    assert sub_evs[-1].type == TURN_END
