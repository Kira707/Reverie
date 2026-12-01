"""Step 3 verification: ToolRegistry dual JSON diagnostics, fs tools, ui_diff isolation, and ReAct loop."""

from __future__ import annotations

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
from backend.reverie_runtime.protocols import ToolContext
from backend.reverie_runtime.session import MemoryEventStore, derive_messages
from backend.reverie_runtime.tools import (
    ToolArgumentError,
    build_default_registry,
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

    # L3 offload spilled >8KB read output into .artifacts/tool_call_big.txt.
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
