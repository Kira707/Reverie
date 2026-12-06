"""Step 3 verification: ToolRegistry dual JSON diagnostics, fs tools, ui_diff isolation, and ReAct loop."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from backend.reverie_runtime.context import RuntimeContext
from backend.reverie_runtime.events import (
    AGENT_INTERRUPT,
    ASSISTANT_CHUNK,
    ASSISTANT_MESSAGE,
    CONFIG_SNAPSHOT,
    TOOL_APPROVAL,
    TOOL_CALL,
    TOOL_RESULT,
    TURN_END,
)
from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMToolCall, LLMUsage
from backend.reverie_runtime.loop import (
    ExecutionDecision,
    HookBus,
    InterruptController,
    load_default_system_prompt,
    make_default_hook_bus,
    resume_turn,
    run_turn,
)
from backend.reverie_runtime.protocols import ExecResult, ToolContext, ToolOutput
from backend.reverie_runtime.session import MemoryEventStore, derive_messages
from backend.reverie_runtime.tools import (
    ToolArgumentError,
    build_default_registry,
    build_runtime_registry,
    parse_arguments,
)


class ScriptedModelAdapter:
    """Deterministic fake ModelAdapter replaying scripted LLMResult steps."""

    def __init__(self, steps: list[LLMResult], *, stream_chunk_size: int = 20) -> None:
        self.model_id = "mock-model"
        self.context_window = 128000
        self._steps = list(steps)
        self._chunk_size = stream_chunk_size
        self.seen_messages: list[list[dict[str, Any]]] = []

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> AsyncIterator[LLMDelta]:
        self.seen_messages.append(messages)
        result = self._steps.pop(0)
        text = result.content
        for i in range(0, len(text), self._chunk_size):
            yield LLMDelta(content_delta=text[i : i + self._chunk_size])
        yield LLMDelta(finish_reason=result.finish_reason, result=result)

    async def complete(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int = 2048,
        overrides: dict[str, Any] | None = None,
    ) -> LLMResult:
        return self._steps.pop(0)


def test_parse_arguments_strict_fallback_and_truncation() -> None:
    # Unescaped newline inside string value recovers cleanly via strict=False.
    raw_newline = '{"path": "a.py", "content": "line1\nline2"}'
    parsed = parse_arguments(raw_newline)
    assert parsed["content"] == "line1\nline2"

    # Truncated JSON string diagnoses max_tokens truncation and advises write + edit.
    truncated = '{"path": "big.py", "content": "def foo():\\n    return 1'
    with pytest.raises(ToolArgumentError, match="truncated.*edit"):
        parse_arguments(truncated)


async def test_read_empty_and_streamed_line_boundaries(tmp_path: Path) -> None:
    registry = build_default_registry()
    ctx = ToolContext("session", "project", tmp_path, "read")

    async def read(path: str, **lines: int):
        return await registry.execute("read", json.dumps({"path": path, **lines}), ctx)

    (tmp_path / "empty.txt").touch()
    for value in (await read("empty.txt"), await read("empty.txt", start_line=1)):
        assert not value.is_error and value.content == "[empty.txt] (empty file, 0 lines)"
    invalid = await read("empty.txt", start_line=2, end_line=1)
    assert invalid.is_error and "end_line (1) must be >= start_line (2)" in invalid.content

    chunk_size = 64 * 1024
    first = b"x" * (chunk_size - 1) + "\u4e2d\r\n".encode()
    second = b"y" * (chunk_size * 2 - 1 - len(first)) + b"\r\n"
    (tmp_path / "split.txt").write_bytes(first + second + "\r\u6587\u2028end".encode())
    selected = await read("split.txt", start_line=3, end_line=20)
    assert not selected.is_error
    assert selected.content == "[split.txt | lines 3-5 of 5]\n    3 | \n    4 | \u6587\n    5 | end"
    beyond = await read("split.txt", start_line=6)
    assert beyond.is_error and "total lines (5)" in beyond.content


async def test_read_output_window_and_utf8_byte_limit(tmp_path: Path) -> None:
    registry = build_default_registry()
    ctx = ToolContext("session", "project", tmp_path, "read")
    (tmp_path / "lines.txt").write_text("line\n" * 300, encoding="utf-8")
    default = await registry.execute("read", '{"path":"lines.txt"}', ctx)
    assert "lines 1-250 of 300" in default.content and "start_line=251" in default.content

    (tmp_path / "large.txt").write_text(("\u754c" * (100 * 1024) + "\n") * 8, encoding="utf-8")
    large = await registry.execute("read", '{"path":"large.txt","end_line":8}', ctx)
    assert not large.is_error and "lines 1-3 of 8" in large.content
    assert "[line truncated]" in large.content and "start_line=4" in large.content
    assert "\ufffd" not in large.content and len(large.content.encode("utf-8")) < 64 * 1024


async def test_fs_tools_ui_diff_and_security(tmp_path: Path) -> None:
    reg = build_default_registry()
    names = [s["function"]["name"] for s in reg.schemas()]
    assert names == ["read", "write", "edit", "glob", "grep"]

    ctx = ToolContext(session_id="s1", project_id="p1", workspace_root=tmp_path, call_id="c1")

    # Path traversal rejected cleanly as error ToolOutput.
    bad = await reg.execute("read", json.dumps({"path": "../secret.txt"}), ctx)
    assert bad.is_error and "Security error" in bad.content

    # Write creates file and produces ui_diff separate from model content.
    w_out = await reg.execute("write", json.dumps({"path": "notes/demo.md", "content": "alpha\nbeta\n"}), ctx)
    assert not w_out.is_error
    assert w_out.ui_diff is not None and "+alpha" in w_out.ui_diff
    assert "@@" not in w_out.content

    # Edit updates line and generates standard unified diff.
    e_out = await reg.execute(
        "edit",
        json.dumps({"path": "notes/demo.md", "old_text": "beta", "new_text": "gamma"}),
        ctx,
    )
    assert not e_out.is_error
    assert e_out.ui_diff is not None and "-beta" in e_out.ui_diff and "+gamma" in e_out.ui_diff
    assert "@@" not in e_out.content

    # Glob and grep locate the edited content.
    g_out = await reg.execute("glob", json.dumps({"pattern": "**/*.md"}), ctx)
    assert "notes/demo.md" in g_out.content

    gr_out = await reg.execute("grep", json.dumps({"pattern": "gamma"}), ctx)
    assert "notes/demo.md" in gr_out.content and "gamma" in gr_out.content

    # Read with line numbers.
    r_out = await reg.execute("read", json.dumps({"path": "notes/demo.md", "start_line": 1, "end_line": 2}), ctx)
    assert "1 | alpha" in r_out.content and "2 | gamma" in r_out.content


async def test_react_loop_multistep_l3_offload_and_write_ahead(tmp_path: Path) -> None:
    # Seed a large file (>9KB) to verify L3 offload hook.
    big_file = tmp_path / ".parsed" / "paper.md"
    big_file.parent.mkdir(parents=True)
    big_file.write_text(("Section 1: Important result about Reverie.\n" * 300), encoding="utf-8")

    store = MemoryEventStore()
    reg = build_default_registry()
    model = ScriptedModelAdapter(
        [
            LLMResult(
                content="Let me inspect the parsed paper.",
                tool_calls=[LLMToolCall(id="call_big", name="read", arguments='{"path":".parsed/paper.md","start_line":1,"end_line":300}')],
                finish_reason="tool_calls",
                usage=LLMUsage(prompt_tokens=100, completion_tokens=20, total_tokens=120, cost_usd=0.001),
            ),
            LLMResult(
                content="I also wrote a summary note.",
                tool_calls=[LLMToolCall(id="call_w", name="write", arguments='{"path":"summary.md","content":"# Summary\\nDone\\n"}')],
                finish_reason="tool_calls",
                usage=LLMUsage(prompt_tokens=200, completion_tokens=30, total_tokens=230, cost_usd=0.002),
            ),
            LLMResult(
                content="All done! Summary saved to summary.md.",
                finish_reason="stop",
                usage=LLMUsage(prompt_tokens=250, completion_tokens=15, total_tokens=265, cost_usd=0.002),
            ),
        ]
    )

    ctx = RuntimeContext(
        session_id="sess-1",
        project_id="proj-1",
        workspace_root=tmp_path,
        store=store,
        model=model,
        tools=reg,
        system_prompt=load_default_system_prompt(),
        hooks=make_default_hook_bus(),
    )

    yielded = [ev async for ev in run_turn(ctx, "Read the paper and write summary.md")]
    persisted = await store.read("sess-1")
    assert [e.seq for e in yielded] == [e.seq for e in persisted]
    assert [e.seq for e in persisted] == list(range(len(persisted)))

    # Static prefix snapshot emitted only once across 3 steps.
    snaps = [e for e in persisted if e.type == CONFIG_SNAPSHOT]
    assert len(snaps) == 1

    # Chunks batched and emitted.
    assert any(e.type == ASSISTANT_CHUNK for e in persisted)

    # L3 archives the tool page while retaining a usable file continuation.
    big_res = next(e for e in persisted if e.type == TOOL_RESULT and e.data["tool_call_id"] == "call_big")
    assert len(big_res.data["artifacts"]) == 1
    artifact_rel = big_res.data["artifacts"][0]["path"]
    assert (tmp_path / artifact_rel).exists()

    # write tool result carries ui_diff in event log, NEVER in messages sent to LLM.
    w_res = next(e for e in persisted if e.type == TOOL_RESULT and e.data["tool_call_id"] == "call_w")
    assert "+# Summary" in w_res.data["ui_diff"]
    final_step_msgs = model.seen_messages[-1]
    tool_msg_w = next(m for m in final_step_msgs if m.get("tool_call_id") == "call_w")
    assert "+# Summary" not in tool_msg_w["content"]
    assert derive_messages(persisted)[0]["role"] == "system"
    assert persisted[-1].type == TURN_END and persisted[-1].data["stop_reason"] == "stop"


async def test_approval_suspend_resume_and_interrupt(tmp_path: Path) -> None:
    store = MemoryEventStore()
    reg = build_default_registry()
    hooks = HookBus()

    async def ask_on_write(_ctx: RuntimeContext, _call: LLMToolCall, perm: str) -> ExecutionDecision:
        if perm == "write":
            return ExecutionDecision(action="ask", reason="Write requires confirmation")
        return ExecutionDecision(action="allow")

    hooks.on_pre_execute(ask_on_write)

    model = ScriptedModelAdapter(
        [
            LLMResult(
                content="",
                tool_calls=[LLMToolCall(id="call_w1", name="write", arguments='{"path":"out.txt","content":"ok"}')],
                finish_reason="tool_calls",
            ),
            LLMResult(content="Write completed after approval.", finish_reason="stop"),
        ]
    )
    ctx = RuntimeContext(
        session_id="sess-approve",
        project_id="proj-1",
        workspace_root=tmp_path,
        store=store,
        model=model,
        tools=reg,
        system_prompt="SYS",
        hooks=hooks,
    )

    first_pass = [ev async for ev in run_turn(ctx, "Create out.txt")]
    assert any(ev.type == TOOL_APPROVAL for ev in first_pass)
    assert not any(ev.type == TURN_END for ev in first_pass)
    assert not (tmp_path / "out.txt").exists()

    resumed = [ev async for ev in resume_turn(ctx, "call_w1", approved=True)]
    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "ok"
    assert any(ev.type == ASSISTANT_MESSAGE and "Write completed" in ev.data["content"] for ev in resumed)
    assert resumed[-1].type == TURN_END and resumed[-1].data["stop_reason"] == "stop"

    # Cooperative interruption check.
    interrupt = InterruptController()
    interrupt.trigger("stop_now")
    ctx_int = RuntimeContext(
        session_id="sess-int",
        project_id="proj-1",
        workspace_root=tmp_path,
        store=store,
        model=ScriptedModelAdapter([LLMResult(content="never reached")]),
        tools=reg,
        system_prompt="SYS",
        interrupt=interrupt,
    )
    int_events = [ev async for ev in run_turn(ctx_int, "Run something")]
    assert any(ev.type == AGENT_INTERRUPT for ev in int_events)
    assert int_events[-1].type == TURN_END and int_events[-1].data["stop_reason"] == "interrupted"


async def test_slice_v2_rejects_invalid_calls_before_confirmation(tmp_path: Path) -> None:
    (tmp_path / "draft.txt").write_text("previous", encoding="utf-8")
    definitions = [
        ("run_command", {"command": "pwd", "argv": ["pwd"]}, "command or argv"),
        ("run_command", {"argv": ["pwd"], "cwd": "../outside"}, ".cwd"),
        ("run_command", {"argv": ["pwd"], "cwd": "draft.txt"}, ".cwd"),
        ("run_python", {"code": "print(1)", "timeout_s": 31}, ".timeout_s"),
        ("submit_plan", {"title": "Review", "steps": ["Read the report"]}, ".mode"),
        ("submit_plan", {"title": "Review", "steps": []}, ".steps"),
        ("todo_write", {"items": [{"content": "Review", "status": "unknown"}]}, "items[0].status"),
        ("ask_user", {"questions": [{"id": "q", "question": "Which?", "options": [42]}]}, "options[0]"),
        ("edit", {"path": "draft.txt", "old_text": "missing", "new_text": "changed"}, "EDIT_NOT_FOUND"),
    ]
    model = ScriptedModelAdapter([
        LLMResult(content="", tool_calls=[LLMToolCall(str(i), name, json.dumps(args))
                              for i, (name, args, _) in enumerate(definitions)]),
        LLMResult(content="Correct the input."),
    ])
    ctx = RuntimeContext("preflight", "p", tmp_path, MemoryEventStore(), model, build_runtime_registry(), "SYS")
    hooks = HookBus()

    async def confirm(_ctx, _call, _permission):
        return ExecutionDecision("ask")

    hooks.on_pre_execute(confirm)
    ctx.hooks = hooks
    events = [event async for event in run_turn(ctx, "Inspect")]
    assert not any(event.type == TOOL_APPROVAL for event in events)
    results = [event.data for event in events if event.type == TOOL_RESULT]
    assert len(results) == len(definitions)
    assert all(result["is_error"] and detail in result["content"]
               for result, (_, _, detail) in zip(results, definitions, strict=True))
    assert (tmp_path / "draft.txt").read_text(encoding="utf-8") == "previous"


async def test_slice_v2_edit_preserves_mixed_endings_and_reports_exact_locations(tmp_path: Path) -> None:
    path = tmp_path / "draft.txt"
    original = b"heading\r\nrepeat\nunique\r\nline\r\nrepeat\n"
    path.write_bytes(original)
    ctx = ToolContext("s", "p", tmp_path, "edit")
    reg = build_default_registry()

    async def edit(old_text, new_text):
        return await reg.execute("edit", json.dumps({
            "path": path.name, "old_text": old_text, "new_text": new_text,
        }), ctx)

    initial = path.stat().st_mtime_ns
    noop = await edit("repeat", "repeat")
    assert "EDIT_NO_CHANGE" in noop.content and path.stat().st_mtime_ns == initial
    ambiguous = await edit("repeat", "changed")
    assert ambiguous.is_error and "matched 2 times" in ambiguous.content
    assert "Exact start lines: 2, 5." in ambiguous.content
    missing = await edit("   3 | unique", "changed")
    assert missing.is_error and "File was not written" in missing.content and "line window" in missing.content
    assert path.read_bytes() == original

    changed = await edit("unique\nline", "updated\nvalue")
    assert not changed.is_error
    assert path.read_bytes() == b"heading\r\nrepeat\nupdated\r\nvalue\r\nrepeat\n"


async def test_slice_v2_read_directory_and_l3_continuation(tmp_path: Path) -> None:
    (tmp_path / "zeta").mkdir()
    (tmp_path / "alpha").mkdir()
    (tmp_path / "alpha" / "nested.txt").touch()
    (tmp_path / "middle.txt").touch()
    ctx = ToolContext("s", "p", tmp_path, "read")
    reg = build_default_registry()
    directory = await reg.execute("read", '{"path":".","end_line":2}', ctx)
    assert "entries 1-2 of 3" in directory.content
    assert "dir  alpha" in directory.content and "file middle.txt" in directory.content
    assert "nested.txt" not in directory.content and directory.source["next_start_line"] == 3

    (tmp_path / "large.txt").write_text(("row " + "x" * 110 + "\n") * 160, encoding="utf-8")
    paths = set()
    for turn in ("turn-one", "turn-two"):
        model = ScriptedModelAdapter([
            LLMResult(content="", tool_calls=[LLMToolCall("same-id", "read", '{"path":"large.txt","end_line":150}')]),
            LLMResult(content="Done"),
        ])
        runtime = RuntimeContext("s", "p", tmp_path, MemoryEventStore(), model, reg, "SYS")
        events = [event async for event in run_turn(runtime, turn)]
        result = next(event.data for event in events if event.type == TOOL_RESULT)
        assert result["source"]["next_start_line"] == result["source"]["end_line"] + 1
        assert "line-number prefixes" in result["content"]
        archive = result["artifacts"][0]["path"]
        assert archive not in paths and (tmp_path / archive).is_file()
        assert "lines 1-150 of 160" in (tmp_path / archive).read_text(encoding="utf-8")
        paths.add(archive)


async def test_slice_v2_grep_literal_groups_match_fallback(tmp_path: Path, monkeypatch) -> None:
    from backend.reverie_runtime.tools.builtin import fs

    (tmp_path / "first.txt").write_text("background\nval[1]\nval[1]\nend\n", encoding="utf-8")
    (tmp_path / "second.txt").write_text("val[1]\n", encoding="utf-8")
    reg = build_default_registry()
    ctx = ToolContext("s", "p", tmp_path, "grep")
    args = '{"pattern":"val[1]","fixed_strings":true,"context_lines":1,"max_matches":2}'
    normal = await reg.execute("grep", args, ctx)
    monkeypatch.setattr(fs.shutil, "which", lambda _: None)
    fallback = await reg.execute("grep", args, ctx)
    assert normal.content == fallback.content
    assert "2 matching line(s) in 1 file(s)" in fallback.content
    assert "first.txt (2 match(es))" in fallback.content and "second.txt" not in fallback.content
    assert "narrow path, glob, or pattern" in fallback.content


async def test_slice_v2_read_wave_finishes_out_of_order_and_keeps_approval_prefix(tmp_path, monkeypatch):
    reg = build_runtime_registry()
    started = []
    finished = []
    finalized = []
    third = asyncio.Event()
    second = asyncio.Event()

    async def read(args, ctx):
        assert "only_local" not in ctx.metadata
        ctx.metadata["only_local"] = ctx.call_id
        started.append(ctx.call_id)
        if ctx.call_id == "a":
            await second.wait()
        if ctx.call_id == "b":
            await third.wait()
        finished.append(ctx.call_id)
        if ctx.call_id == "c":
            third.set()
        if ctx.call_id == "b":
            second.set()
        return ToolOutput(content=args.get("path", args.get("pattern")))

    async def permission(_ctx, _call, permission):
        return ExecutionDecision("ask" if permission == "write" else "allow")

    async def after(_ctx, call, output):
        finalized.append(call.id)
        return output

    for name in ("read", "glob"):
        monkeypatch.setitem(reg._handlers, name, read)
    model = ScriptedModelAdapter([
        LLMResult(content="", tool_calls=[
            LLMToolCall("a", "read", '{"path":"a.txt"}'),
            LLMToolCall("b", "glob", '{"pattern":"*.txt"}'),
            LLMToolCall("c", "read", '{"path":"c.txt"}'),
            LLMToolCall("write", "write", '{"path":"new.txt","content":"created"}'),
            LLMToolCall("after", "read", '{"path":"after.txt"}'),
        ]),
        LLMResult(content="Done"),
    ])
    ctx = RuntimeContext("s", "p", tmp_path, MemoryEventStore(), model, reg, "SYS")
    hooks = HookBus()
    hooks.on_pre_execute(permission)
    hooks.on_post_tool(after)
    ctx.hooks = hooks

    async with asyncio.timeout(5):
        events = [event async for event in run_turn(ctx, "Inspect")]
    assert started == ["a", "b", "c"] and finished == ["c", "b", "a"]
    assert finalized == ["a", "b", "c"]
    suspended = next(event for event in events if event.type == TOOL_APPROVAL)
    assert [event.data["tool_call_id"] for event in events if event.type == TOOL_RESULT] == finalized
    assert suspended.data["call_index"] == 3 and not (tmp_path / "new.txt").exists()

    results = [event async for event in resume_turn(ctx, "write", True)]
    assert [event.data["tool_call_id"] for event in results if event.type == TOOL_RESULT] == ["write", "after"]
    assert started == ["a", "b", "c", "after"]
    assert (tmp_path / "new.txt").read_text(encoding="utf-8") == "created"


@pytest.mark.parametrize("stop", ["interrupt", "timeout", "paused_consumer"])
async def test_slice_v2_read_wave_drains_before_turn_end(tmp_path, monkeypatch, stop):
    reg = build_default_registry()
    controller = InterruptController()
    active = set()
    drained = set()
    both_started = asyncio.Event()

    async def slow_read(_args, ctx):
        active.add(ctx.call_id)
        if len(active) == 2:
            both_started.set()
            if stop == "interrupt":
                controller.trigger("stop")
        try:
            if stop == "paused_consumer" and ctx.call_id == "a":
                await both_started.wait()
            else:
                await asyncio.sleep(20)
        finally:
            await asyncio.sleep(0)
            drained.add(ctx.call_id)
        return ToolOutput(content="read finished")

    monkeypatch.setitem(reg._handlers, "read", slow_read)
    model = ScriptedModelAdapter([LLMResult(content="", tool_calls=[
        LLMToolCall("a", "read", '{"path":"a"}'),
        LLMToolCall("b", "read", '{"path":"b"}'),
        LLMToolCall("later", "write", '{"path":"late.txt","content":"no"}'),
    ])])
    timeout = 0.3
    ctx = RuntimeContext(
        "s", "p", tmp_path, MemoryEventStore(), model, reg, "SYS",
        interrupt=controller, turn_timeout_s=None if stop == "interrupt" else timeout,
    )
    events = []
    async with asyncio.timeout(5):
        async for event in run_turn(ctx, "Read"):
            events.append(event)
            if stop == "paused_consumer" and event.type == TOOL_RESULT:
                await asyncio.sleep(timeout + 0.05)
    assert events[-1].type == TURN_END and drained == active == {"a", "b"}
    settled = [event.data["tool_call_id"] for event in events if event.type == TOOL_RESULT]
    assert settled == (["a"] if stop == "paused_consumer" else [])
    assert [event.data["tool_call_id"] for event in events if event.type == TOOL_CALL] == ["a", "b"]
    assert [event.type for event in await ctx.store.read("s")] == [event.type for event in events]


async def test_slice_v2_command_failure_preserves_tail_when_archive_is_over_quota(tmp_path):
    class FailedSandbox:
        async def exec(self, _argv, _cwd, _timeout):
            return ExecResult(1, "build log\n" * 1600, "trace\n" * 1600 + "Final exception", duration_ms=4)

    model = ScriptedModelAdapter([
        LLMResult(content="", tool_calls=[LLMToolCall("cmd", "run_command", '{"argv":["pwd"]}')]),
        LLMResult(content="Done"),
    ])
    ctx = RuntimeContext(
        "s", "p", tmp_path, MemoryEventStore(), model, build_runtime_registry(), "SYS",
        sandbox=FailedSandbox(), max_workspace_bytes=4096,
    )
    events = [event async for event in run_turn(ctx, "Check")]
    result = next(event.data for event in events if event.type == TOOL_RESULT)
    assert "[exit_code=1" in result["content"] and "STDERR:" in result["content"]
    assert "Final exception" in result["content"] and "no archive was saved" in result["content"]
    assert not result["artifacts"]
