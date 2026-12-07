"""M2 Step 1 verification: sandbox_worker daemon, dual sandbox clients, run_python artifacts, and ApprovalPolicy."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backend.core.config import Settings
from backend.reverie_runtime.context import RuntimeContext
from backend.reverie_runtime.events import CONFIG_SNAPSHOT, TOOL_APPROVAL, TOOL_RESULT, TURN_END
from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMToolCall
from backend.reverie_runtime.loop import HookBus, resume_turn, run_turn
from backend.reverie_runtime.loop.hooks import ExecutionDecision
from backend.reverie_runtime.loop.modes import attach_mode_hooks
from backend.reverie_runtime.protocols import ToolContext
from backend.reverie_runtime.sandbox import (
    LocalRestrictedSandbox,
    SandboxWorkerClient,
    validate_sandbox_argv,
)
from backend.reverie_runtime.sandbox.command_policy import CommandDenied, ensure_shell_allowed
from backend.reverie_runtime.session import MemoryEventStore
from backend.reverie_runtime.tools import (
    ApprovalPolicy,
    StrictApprovalPolicy,
    build_runtime_registry,
)
from backend.reverie_runtime.tools.approval import effective_tool_permission, is_readonly_command
from backend.reverie_runtime.tools import approval as approval_module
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
        {"argv": [sys.executable, "-c", "print('daemon-ok')"], "cwd": ".", "timeout_s": 10,
         "project_id": tmp_path.name, "execution_id": "a" * 32},
        workspace_base=tmp_path.parent,
        semaphore=sem,
    )
    assert resp["exit_code"] == 0
    assert "daemon-ok" in resp["stdout"]
    assert resp["timed_out"] is False

    # Exercise SandboxWorkerClient <-> daemon.handle_client wire framing via in-memory TCP loopback.
    server = await asyncio.start_server(
        lambda r, w: worker_daemon.handle_client(r, w, workspace_base=tmp_path.parent, semaphore=sem),
        "127.0.0.1",
        0,
    )
    port = server.sockets[0].getsockname()[1]
    async with server:
        client = SandboxWorkerClient(
            workspace_root=tmp_path,
            project_id=tmp_path.name,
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


@pytest.mark.parametrize("mode", ["plan", "standard"])
async def test_run_command_effective_permissions(tmp_path: Path, mode: str) -> None:
    (tmp_path / "notes.txt").write_text("notes", encoding="utf-8")
    hooks = HookBus()
    attach_mode_hooks(hooks, mode)
    hooks.on_pre_execute(ApprovalPolicy())
    sandbox = LocalRestrictedSandbox(tmp_path)
    ctx = RuntimeContext(
        session_id="readonly",
        project_id="project",
        workspace_root=tmp_path,
        store=MemoryEventStore(),
        model=_ScriptedAdapter([
            LLMResult(
                content="",
                tool_calls=[
                    LLMToolCall("read", "run_command", '{"command":"cat notes.txt"}'),
                    LLMToolCall("write", "run_command", '{"command":"echo changed > notes.txt"}'),
                ],
                finish_reason="tool_calls",
            ),
            LLMResult(content="done", finish_reason="stop"),
        ]),
        tools=build_runtime_registry(),
        system_prompt="SYS",
        execution_mode=mode,
        sandbox=sandbox,
        hooks=hooks,
    )
    events = [event async for event in run_turn(ctx, "Inspect notes")]
    snapshot = next(event for event in events if event.type == CONFIG_SNAPSHOT)
    assert sandbox.command_environment in snapshot.data["system_prompt"]
    assert str(tmp_path) not in snapshot.data["system_prompt"]
    read = next(event for event in events if event.type == TOOL_RESULT and event.data["tool_call_id"] == "read")
    assert not read.data["is_error"] and "notes" in read.data["content"]
    if mode == "plan":
        write = next(event for event in events if event.type == TOOL_RESULT and event.data["tool_call_id"] == "write")
        assert write.data["is_error"] and "read-only lock" in write.data["content"]
    else:
        approval = next(event for event in events if event.type == TOOL_APPROVAL)
        assert approval.data["tool_call_id"] == "write" and approval.data["permission"] == "exec"
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "notes"


def test_readonly_command_uses_narrow_options() -> None:
    for command in (
        "pwd", "ls -la", 'Get-ChildItem -LiteralPath "space dir"', "cat notes.txt",
        "head -n 3 notes.txt", "rg -n 'search term' notes.txt", "find . -type f",
        "git status --short", "git diff --stat", "git log -n 1", "git show HEAD",
        "git branch --show-current", "python --version",
    ):
        assert is_readonly_command({"command": command}), command
    for command in (
        "pwd; ls", "ls && pwd", "ls || pwd", "cat a | head", "ls > out",
        "cat < in", "ls `pwd`", "ls $(pwd)", "ls\nls", "ls\tls", "ls *", "ls name#suffix",
        "./ls", "cat ../outside", "Get-Content env:SECRET", "python -c code",
        "git -c core.fsmonitor=evil status", "git --git-dir repo status", "git --work-tree repo status",
        "git diff --ext-diff", "git branch create", "pytest --collect-only",
    ):
        assert not is_readonly_command({"command": command}), command
    for argv in (["rg", "--pre=cmd", "pattern"], ["sort", "-o", "out"]):
        assert not is_readonly_command({"argv": argv})
    for option in ("-exec", "-execdir", "-delete", "-fprint"):
        assert not is_readonly_command({"argv": ["find", ".", option, "value"]})
    assert is_readonly_command({"argv": ["rg", "-n", "search term", "notes.txt"]})


def test_git_execution_drivers_keep_exec_permission(tmp_path: Path) -> None:
    project = tmp_path / "project"
    config = project / ".git" / "config"
    config.parent.mkdir(parents=True)
    ctx = RuntimeContext(
        session_id="git",
        project_id="project",
        workspace_root=project,
        store=MemoryEventStore(),
        model=_ScriptedAdapter([]),
        tools=build_runtime_registry(),
        system_prompt="SYS",
    )
    call = LLMToolCall("git", "run_command", '{"command":"git status"}')
    config.write_text("[core]\n  filemode = false\n", encoding="utf-8")
    assert effective_tool_permission(ctx, call, "exec") == "read"
    config.write_text('[filter "example"]\n  clean = helper\n', encoding="utf-8")
    assert effective_tool_permission(ctx, call, "exec") == "exec"


@pytest.mark.parametrize(("mode", "write_action", "exec_action"), [
    ("confirm_mutations", "ask", "ask"),
    ("auto_edit", "allow", "ask"),
    ("auto_all", "allow", "allow"),
])
async def test_three_approval_modes(tmp_path: Path, mode, write_action, exec_action) -> None:
    ctx = RuntimeContext(
        session_id="approval", project_id="project", workspace_root=tmp_path,
        store=MemoryEventStore(), model=_ScriptedAdapter([]),
        tools=build_runtime_registry(), system_prompt="SYS",
    )
    policy = ApprovalPolicy(approval_mode=mode)
    cases = [
        ("read", {}, "read", "allow"),
        ("run_command", {"argv": ["pwd"]}, "exec", "allow"),
        ("write", {}, "write", write_action),
        ("run_command", {"argv": ["git", "add", "notes.txt"]}, "exec", exec_action),
        ("run_python", {}, "exec", exec_action),
        ("run_command", {"argv": ["curl"]}, "exec", "deny"),
        ("submit_plan", {}, "read", "ask"),
    ]
    for name, arguments, permission, action in cases:
        call = LLMToolCall("approval", name, json.dumps(arguments))
        assert (await policy(ctx, call, permission)).action == action


@pytest.mark.parametrize(("mode", "command", "action"), [
    ("auto_all", "Get-ChildItem | Select-Object -Last 20; pytest -p no:cacheprovider", "allow"),
    ("auto_all", "Write-Output key=value $LASTEXITCODE > result.txt", "allow"),
    ("auto_all", "Write-Output ok && sudo true", "deny"),
    ("auto_all", "Write-Output ok || Remove-Item C:\\ -Recurse", "deny"),
    ("auto_all", "Write-Output ok > ../outside.txt", "deny"),
    ("auto_edit", "Get-ChildItem | Select-Object -Last 20", "allow"),
    ("auto_edit", "Get-ChildItem | Select-Object -Last 20; pytest -p no:cacheprovider", "allow"),
    ("auto_edit", "Get-ChildItem | Where-Object { $_.Length -gt 0 } | ForEach-Object { $_.Name }", "allow"),
    ("auto_edit", "pytest tests/test_one.py::test_case -p no:cacheprovider | Select-Object -Last 20", "allow"),
    ("auto_edit", "pytest -p no:cacheprovider -k 'approval and not skipped'", "allow"),
    ("auto_edit", "pytest -p arbitrary_plugin", "ask"),
    ("auto_edit", "pytest -p no:cacheprovider > result.txt", "ask"),
    ("auto_edit", "Get-ChildItem | Set-Content result.txt", "ask"),
    ("auto_edit", "Get-ChildItem; git add notes.txt", "ask"),
    ("confirm_mutations", "pytest -p no:cacheprovider", "ask"),
])
async def test_compound_command_tiers_with_workspace_guidance(tmp_path, mode, command, action) -> None:
    (tmp_path / "AGENTS.md").write_text("Use the workspace test runner.", encoding="utf-8")
    ctx = RuntimeContext(
        "approval", "project", tmp_path, MemoryEventStore(), _ScriptedAdapter([]),
        build_runtime_registry(), "SYS",
        sandbox=SimpleNamespace(command_environment="Windows / PowerShell"),
        metadata={"workspace_instructions_active": True},
    )
    call = LLMToolCall("command", "run_command", json.dumps({"command": command}))
    assert (await ApprovalPolicy(approval_mode=mode)(ctx, call, "exec")).action == action


@pytest.mark.parametrize("command", [
    "Get-ChildItem | Where-Object { $_.Length -gt 0 } | ForEach-Object { $_.Name }",
    "Get-ChildItem | ? { $_.Name -like '*.py' } | % { $_.FullName }",
    "pytest -p no:cacheprovider; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }",
    "pytest -p no:cacheprovider; Write-Output $LASTEXITCODE",
])
def test_powershell_literal_read_pipeline_and_exit_check(command: str) -> None:
    ensure_shell_allowed(command, powershell=True)


async def test_local_shell_diagnostics_and_unicode(tmp_path: Path) -> None:
    sandbox = LocalRestrictedSandbox(tmp_path)
    registry = build_runtime_registry()
    ctx = ToolContext("local", "project", tmp_path, "shell", sandbox)

    async def run(args: dict[str, Any]):
        return await registry.execute("run_command", json.dumps(args), ctx)

    for args in ({}, {"argv": ["pwd"], "command": "pwd"}, {"command": "a\x00"}, {"command": 42}):
        result = await run(args)
        assert result.is_error and "invalid_arguments" in result.content
        assert sandbox.command_environment in result.content
    for args in ({"argv": ["reverie_missing_b31"]}, {"command": "reverie_missing_b31"}):
        missing = await run(args)
        assert missing.is_error and "executable_not_found" in missing.content
    nonzero = await run({"command": "exit 23"})
    assert nonzero.is_error and "nonzero_exit" in nonzero.content and "exit_code=23" in nonzero.content

    value = "\u4e2d\u6587"
    command = f"Write-Output '{value}'" if os.name == "nt" else f"printf '%s' '{value}'"
    output = await run({"command": command})
    assert not output.is_error and value in output.content
    if os.name == "nt":
        code = "import sys; sys.stdout.buffer.write(bytes([214,208,206,196])); sys.exit(17)"
        executable = sys.executable.replace("'", "''")
        native = await run({"command": f"& '{executable}' -c '{code}'"})
        assert native.is_error and value in native.content and "exit_code=17" in native.content
        checked = await run({
            "command": f"& '{executable}' -c '{code}'; if ($LASTEXITCODE -ne 0) {{ exit $LASTEXITCODE }}",
        })
        assert checked.is_error and value in checked.content and "exit_code=17" in checked.content
        listing = await run({"command": "pwd"})
        assert not listing.is_error and tmp_path.name in listing.content
    sleep = "Start-Sleep -Seconds 8" if os.name == "nt" else "sleep 8"
    timeout = await run({"command": sleep, "timeout_s": 2})
    assert timeout.is_error and "timed_out" in timeout.content and "exit_code=-9" in timeout.content


@pytest.mark.parametrize("separator", [";", "&&", "||", "|", "|&", "\n", "&"])
def test_shell_policy_checks_every_command_unit(separator) -> None:
    with pytest.raises(CommandDenied, match="forbidden"):
        ensure_shell_allowed(f"echo ok {separator} dd --version")
    ensure_shell_allowed("echo 'dd; rm' && (printf ok | cat)")


@pytest.mark.parametrize(
    ("command", "powershell"),
    [
        ("echo ok; (rm --version)", False),
        ('echo "$(sudo --version)"', False),
        ("echo `dd --version`", False),
        ("Write-Output ok | Remove-Item example", True),
        ("Write-Output ok; & 'rm' example", True),
        ("Write-Output ok\rRemove-Item example", True),
        ("Write-Output ok; & ('r' + 'm')", True),
        ("Write-Output ok; pwsh -EncodedCommand AA==", True),
        ("Get-ChildItem | ForEach-Object { $_.Name; Invoke-Expression $_ }", True),
        ("Get-ChildItem | Where-Object { $_.Delete() }", True),
        ("Get-ChildItem | ForEach-Object { $_ }; iwr example.test", True),
        ("pytest; if ($LASTEXITCODE) { Invoke-Expression $LASTEXITCODE }", True),
    ],
)
def test_shell_policy_rejects_nested_and_opaque_forms(command, powershell) -> None:
    with pytest.raises(CommandDenied):
        ensure_shell_allowed(command, powershell=powershell)


async def test_legacy_human_approval_cannot_override_absolute_shell_denial(tmp_path, monkeypatch) -> None:
    async def unexpected_execution(*args, **kwargs):
        pytest.fail("A forbidden command reached execution")

    async def always_ask(*args):
        return ExecutionDecision("ask")

    command = "echo ok && (dd --version)"
    tool = LLMToolCall("command", "run_command", json.dumps({"command": command}))
    sandbox = SimpleNamespace(command_environment="Linux / POSIX sh", exec_command=unexpected_execution)
    hooks = HookBus()
    hooks.on_pre_execute(always_ask)
    ctx = RuntimeContext(
        session_id="shell", project_id="project", workspace_root=tmp_path,
        store=MemoryEventStore(), sandbox=sandbox, hooks=hooks,
        model=_ScriptedAdapter([
            LLMResult(content="", tool_calls=[tool], finish_reason="tool_calls"),
            LLMResult(content="Command blocked"),
        ]),
        tools=build_runtime_registry(), system_prompt="SYS",
    )
    with monkeypatch.context() as legacy_policy:
        legacy_policy.setattr(approval_module, "absolute_command_denial", lambda *_: None)
        initial = [ev async for ev in run_turn(ctx, "run command")]
    assert any(ev.type == TOOL_APPROVAL for ev in initial)
    for mode in ("auto_all", "confirm_mutations"):
        assert (await ApprovalPolicy(approval_mode=mode)(ctx, tool, "exec")).action == "deny"
    resumed = [ev async for ev in resume_turn(ctx, tool.id, True)]
    result = next(ev for ev in resumed if ev.type == TOOL_RESULT)
    assert result.data["is_error"] and "forbidden" in result.data["content"]

    tool_ctx = ToolContext(ctx.session_id, ctx.project_id, tmp_path, tool.id, sandbox)
    direct = await ctx.tools.execute("run_command", tool.arguments, tool_ctx)
    assert direct.is_error and "command_denied" in direct.content
    with pytest.raises(CommandDenied):
        worker_daemon._request_argv({"command": command}, tmp_path)


async def test_worker_python_selects_its_interpreter(tmp_path: Path) -> None:
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "probe.py").write_text(
        "import os, sys\nassert 'BASH_ENV' not in os.environ\n"
        "assert 'ARK_API_KEY_1' not in os.environ\nprint(sys.executable)\n",
        encoding="utf-8",
    )
    sem = asyncio.Semaphore(2)
    server = await asyncio.start_server(
        lambda r, w: worker_daemon.handle_client(r, w, workspace_base=tmp_path.parent, semaphore=sem),
        "127.0.0.1", 0,
    )
    port = server.sockets[0].getsockname()[1]
    async with server:
        client = SandboxWorkerClient(
            workspace_root=tmp_path,
            project_id=tmp_path.name,
            stream_opener=lambda: asyncio.open_connection("127.0.0.1", port),
        )
        output = await client.exec_python("probe.py", "nested", 10)
    assert output.exit_code == 0 and Path(output.stdout.strip()).samefile(sys.executable)


@pytest.mark.skipif(os.name != "posix", reason="production shell requires /bin/sh")
async def test_worker_exec_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "blocked")
    monkeypatch.setenv("BASH_ENV", "blocked")
    monkeypatch.setenv("ARK_API_KEY_1", "blocked")
    sem = asyncio.Semaphore(2)
    server = await asyncio.start_server(
        lambda r, w: worker_daemon.handle_client(r, w, workspace_base=tmp_path.parent, semaphore=sem),
        "127.0.0.1", 0,
    )
    port = server.sockets[0].getsockname()[1]
    async with server:
        client = SandboxWorkerClient(
            workspace_root=tmp_path,
            project_id=tmp_path.name,
            stream_opener=lambda: asyncio.open_connection("127.0.0.1", port),
        )
        command = "test -z \"${ENV}${BASH_ENV}${ARK_API_KEY_1}\" && printf 'worker' | cat"
        result = await client.exec_command(command, ".", 10)
        missing = await client.exec_command("reverie_missing_b31", ".", 10)
    assert result.exit_code == 0 and result.stdout == "worker"
    assert missing.exit_code == 127 and missing.error_kind == "executable_not_found"
