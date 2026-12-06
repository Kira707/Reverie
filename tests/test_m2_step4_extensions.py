"""M2 Step 4 verification: ContextInjectionEngine (Skills/Presets/Lorebook), anti-SSRF web, subagent, and MCP bridge."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from backend.reverie_runtime.context import RuntimeContext
from backend.reverie_runtime.context_engine import (
    ContextInjectionEngine,
    build_l1_catalogue,
    parse_character_card_v2,
    scan_skills,
)
from backend.reverie_runtime.events import (
    CONTEXT_INJECTED,
    SUBAGENT_END,
    SUBAGENT_START,
    TOOL_APPROVAL,
    TOOL_RESULT,
    TURN_END,
)
from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMToolCall, LLMUsage
from backend.reverie_runtime.loop import HookBus, InterruptController, make_default_hook_bus, run_turn
from backend.reverie_runtime.protocols import ToolContext
from backend.reverie_runtime.session import MemoryEventStore, derive_messages
from backend.reverie_runtime.tools import (
    ApprovalPolicy,
    MCPBridge,
    build_runtime_registry,
)
from backend.reverie_runtime.tools.builtin.subagent import SubagentBudget
from backend.reverie_runtime.tools.builtin.web import (
    SSRFBlockedError,
    SSRFSafeAsyncHTTPTransport,
    fetch_url_safely,
    validate_public_ip,
)


class _ScriptedModel:
    def __init__(self, steps: list[LLMResult]) -> None:
        self.model_id = "mock-m2-step4"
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


async def test_skills_hot_scan_diagnostics_load_skill_and_tail_injection(tmp_path: Path) -> None:
    # Built-in skills default to pull and scan cleanly.
    builtin_scan = scan_skills()
    names = [s.name for s in builtin_scan.skills]
    assert "codebase-architecture-audit" in names
    assert "structured-research-synthesis" in names
    assert "data-analysis-report" in names
    assert "academic-literature-review" not in names
    assert "scientific-plotting" not in names
    assert builtin_scan.diagnostics == ()
    assert len(names) == 7 and all(skill.mode == "pull" for skill in builtin_scan.skills)
    assert "codebase-architecture-audit" in build_l1_catalogue(builtin_scan.skills)

    # Hot-scan reports exact file path & line number for broken YAML frontmatter.
    bad_dir = tmp_path / "skills"
    bad_dir.mkdir()
    (bad_dir / "broken.md").write_text("---\nname: bad\ndescription: [unclosed\n---\nBody", encoding="utf-8")
    (bad_dir / "no_fm.md").write_text("# Just Markdown without frontmatter", encoding="utf-8")
    bad_scan = scan_skills(bad_dir)
    assert len(bad_scan.diagnostics) == 2
    diag_map = {d.path: d for d in bad_scan.diagnostics}
    assert diag_map["broken.md"].line_no >= 2
    assert diag_map["no_fm.md"].line_no == 1

    # Pull mode returns an index, and reads scripts from the package without workspace writes.
    ws = tmp_path / "ws"
    ws.mkdir()
    reg = build_runtime_registry(include_sandbox=False, include_workflow=True)
    out = await reg.execute(
        "load_skill",
        json.dumps({"name": "data-analysis-report"}),
        ToolContext("s", "p", ws, "c_skill"),
    )
    assert not out.is_error
    assert "scripts/profile_csv.py" in out.content
    resource = await reg.execute(
        "load_skill",
        json.dumps({"name": "data-analysis-report", "resource_path": "scripts/profile_csv.py", "max_lines": 2}),
        ToolContext("s", "p", ws, "c_read"),
    )
    assert not resource.is_error and "Next page: start_line=3" in resource.content
    escaped = await reg.execute(
        "load_skill",
        json.dumps({"name": "data-analysis-report", "resource_path": "../no_fm.md"}),
        ToolContext("s", "p", ws, "c_escape"),
    )
    assert escaped.is_error
    assert list(ws.iterdir()) == []

    # Auto-Inject mode + Character Card V2 Lorebook: injected strictly at tail, never mutating static prefix!
    card = parse_character_card_v2(
        {
            "spec": "chara_card_v2",
            "data": {
                "name": "Aria",
                "system_prompt": "Analytical reviewer.",
                "character_book": {
                    "entries": [
                        {
                            "name": "Reverie Lore",
                            "keys": ["prefix cache"],
                            "content": "Prefix cache stays frozen at message index 0.",
                            "priority": 10,
                        }
                    ]
                },
            },
        }
    )
    assert "Aria" in card.render_static_block()

    bus = HookBus()
    bus.on_pre_turn(ContextInjectionEngine(lorebook_entries=card.lorebook_entries))
    store = MemoryEventStore()
    ctx = RuntimeContext(
        session_id="sess-inj",
        project_id="p1",
        workspace_root=ws,
        store=store,
        model=_ScriptedModel([LLMResult(content="Plotted with cache notes.", finish_reason="stop")]),
        tools=reg,
        system_prompt="FROZEN_HEAD",
        hooks=bus,
    )
    evs = [e async for e in run_turn(ctx, "Please run data analysis on prefix cache hit rate")]
    inj_events = [e for e in evs if e.type == CONTEXT_INJECTED]
    sources_keys = {(e.data["source"], e.data["key"]) for e in inj_events}
    assert ("skill", "data-analysis-report") not in sources_keys
    assert ("lorebook", "Reverie Lore") in sources_keys

    msgs = derive_messages(await store.read("sess-inj"))
    assert msgs[0] == {"role": "system", "content": "FROZEN_HEAD"}


@pytest.mark.parametrize("mode", ("plan", "subagent"))
async def test_long_skill_resources_stay_inline_without_workspace_writes(tmp_path: Path, mode: str) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    package = tmp_path / "skills" / "long"
    (package / "references").mkdir(parents=True)
    body = "skill instructions " * 600
    reference = "reference contents " * 600
    (package / "SKILL.md").write_text(f"---\nname: long\ndescription: sample\n---\n{body}", encoding="utf-8")
    (package / "references" / "long.md").write_text(reference, encoding="utf-8")
    calls = [
        LLMToolCall("body", "load_skill", '{"name":"long"}'),
        LLMToolCall("resource", "load_skill", '{"name":"long","resource_path":"references/long.md"}'),
    ]
    steps = [
        LLMResult(content="", tool_calls=calls, finish_reason="tool_calls"),
        LLMResult(content="Read both files.", finish_reason="stop"),
    ]
    if mode == "subagent":
        steps = [LLMResult(content="", tool_calls=[
            LLMToolCall("child", "subagent", '{"agent_role":"reader","task":"Read the skill resources"}'),
        ], finish_reason="tool_calls"), *steps, LLMResult(content="Resources read.", finish_reason="stop")]
    store = MemoryEventStore()
    ctx = RuntimeContext(
        session_id="skill-plan", project_id="p", workspace_root=ws,
        store=store, system_prompt="SYS", hooks=make_default_hook_bus(), model=_ScriptedModel(steps),
        tools=build_runtime_registry(include_sandbox=False, include_workflow=True, include_subagent=True),
        execution_mode="plan" if mode == "plan" else "standard", metadata={"skills_dir": package.parent},
    )
    events = [event async for event in run_turn(ctx, "Read the skill resources")]
    if mode == "subagent":
        child = next(event for event in await store.read(ctx.session_id) if event.type == SUBAGENT_START)
        events = await store.read(child.data["child_session_id"])
    results = {event.data["tool_call_id"]: event.data["content"] for event in events if event.type == TOOL_RESULT}
    assert body.strip() in results["body"]
    assert reference in results["resource"]
    assert list(ws.iterdir()) == []


async def test_anti_ssrf_dns_rebinding_transport_and_web_tools(tmp_path: Path) -> None:
    # Private, loopback, cloud metadata, and IPv4-mapped IPv6 must all be rejected.
    for bad_ip in ("127.0.0.1", "10.0.0.5", "172.16.1.1", "192.168.1.1", "169.254.169.254", "::1", "::ffff:127.0.0.1"):
        with pytest.raises(SSRFBlockedError):
            validate_public_ip(bad_ip)
    assert validate_public_ip("93.184.216.34") == "93.184.216.34"

    # Pin validated IP directly in transport request while preserving Host header & SNI.
    seen_requests: list[httpx.Request] = []

    def mock_inner(req: httpx.Request) -> httpx.Response:
        seen_requests.append(req)
        if req.url.path == "/redirect-to-meta":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            content=b"<html><body><h1>Reverie</h1><script>evil()</script><p>Safe text.</p></body></html>",
        )

    async def fake_dns(host: str, _port: int) -> list[str]:
        if host == "rebind.evil":
            return ["93.184.216.34", "127.0.0.1"]  # mixed public + loopback -> MUST BLOCK!
        return ["93.184.216.34"]

    transport = SSRFSafeAsyncHTTPTransport(
        resolver=fake_dns,
        inner_transport=httpx.MockTransport(mock_inner),
    )

    final_url, status, md = await fetch_url_safely("https://example.org/docs", transport=transport)
    assert status == 200 and final_url == "https://example.org/docs"
    assert "# Reverie" in md and "Safe text." in md and "evil()" not in md
    # Verify actual wire request targeted pinned IP with original Host + SNI!
    assert seen_requests[0].url.host == "93.184.216.34"
    assert seen_requests[0].headers["host"] == "example.org"
    assert seen_requests[0].extensions["sni_hostname"] == b"example.org"

    # Mixed DNS record resolving to loopback must be rejected before connecting.
    with pytest.raises(SSRFBlockedError):
        await fetch_url_safely("https://rebind.evil/a", transport=transport)

    # 302 redirect from public host to AWS/cloud metadata IP must be blocked on hop 2!
    with pytest.raises(SSRFBlockedError):
        await fetch_url_safely("https://example.org/redirect-to-meta", transport=transport)

    # web_search DuckDuckGo Lite parsing check.
    ddg_html = (
        '<a class="result-link" href="https://example.org/r">Reverie Paper</a>'
        '<td class="result-snippet">Event-sourced agent runtime.</td>'
    )
    reg = build_runtime_registry(include_sandbox=False, include_workflow=False, include_web=True)
    search_out = await reg.execute(
        "web_search",
        json.dumps({"query": "Reverie agent"}),
        ToolContext(
            "s",
            "p",
            tmp_path,
            "c_ws",
            metadata={
                "web_search_transport": SSRFSafeAsyncHTTPTransport(
                    resolver=fake_dns,
                    inner_transport=httpx.MockTransport(
                        lambda _r: httpx.Response(200, content=ddg_html.encode("utf-8"))
                    ),
                )
            },
        ),
    )
    assert not search_out.is_error
    assert "[Provider: ddg_lite]" in search_out.content
    assert "Reverie Paper" in search_out.content and "https://example.org/r" in search_out.content


async def test_subagent_delegation_gates_and_strict_approval(tmp_path: Path) -> None:
    (tmp_path / "data.txt").write_text("Metric=99.1%", encoding="utf-8")
    store = MemoryEventStore()
    reg = build_runtime_registry(
        include_sandbox=True, include_workflow=True, include_rag=True, include_web=True, include_subagent=True
    )
    # Full set of builtin tool contracts loaded in deterministic order.
    assert len(reg.schemas()) == 17

    # Script: parent delegates -> child tries run_python (StrictApprovalPolicy DENYs!), reads data.txt, replies -> parent finishes.
    model = _ScriptedModel(
        [
            # Parent step 0: delegate to researcher subagent
            LLMResult(
                content="Delegating lookup.",
                tool_calls=[
                    LLMToolCall(
                        id="c_sub1",
                        name="subagent",
                        arguments=json.dumps(
                            {"agent_role": "researcher", "task": "Read data.txt and report Metric"}
                        ),
                    )
                ],
                finish_reason="tool_calls",
            ),
            # Child step 0: attempts run_python (converted ASK->DENY) + reads data.txt
            LLMResult(
                content="Checking data.",
                tool_calls=[
                    LLMToolCall(id="child_py", name="run_python", arguments='{"code":"print(1)"}'),
                    LLMToolCall(id="child_rd", name="read", arguments='{"path":"data.txt"}'),
                ],
                finish_reason="tool_calls",
                usage=LLMUsage(prompt_tokens=80, completion_tokens=20, total_tokens=100, cost_usd=0.001),
            ),
            # Child step 1: final child answer
            LLMResult(
                content="Verified Metric=99.1% from data.txt.",
                finish_reason="stop",
                usage=LLMUsage(prompt_tokens=120, completion_tokens=15, total_tokens=135, cost_usd=0.001),
            ),
            # Parent step 1: final answer
            LLMResult(content="Subagent confirmed Metric=99.1%.", finish_reason="stop"),
        ]
    )

    ctx = RuntimeContext(
        session_id="parent-sess",
        project_id="proj-1",
        workspace_root=tmp_path,
        store=store,
        model=model,
        tools=reg,
        system_prompt="SYS",
        interrupt=InterruptController(),
        metadata={"subagent_budget": SubagentBudget(max_depth=1, max_spawns_per_session=1, max_steps=5)},
    )
    evs = [e async for e in run_turn(ctx, "Delegate reading data.txt")]
    parent_log = await store.read("parent-sess")
    sub_start = next(e for e in parent_log if e.type == SUBAGENT_START)
    sub_end = next(e for e in parent_log if e.type == SUBAGENT_END)
    child_sid = sub_start.data["child_session_id"]
    assert sub_end.data["child_session_id"] == child_sid
    assert sub_end.data["usage"]["total_tokens"] == 235

    # Child session must have denied run_python via StrictApprovalPolicy (no TOOL_APPROVAL deadlock).
    child_log = await store.read(child_sid)
    assert not any(e.type == TOOL_APPROVAL for e in child_log)
    child_py_res = next(e for e in child_log if e.type == TOOL_RESULT and e.data["tool_call_id"] == "child_py")
    assert child_py_res.data["is_error"] is True and "Subagent policy denied" in child_py_res.data["content"]

    # Spawn quota gate (max_spawns_per_session=1) must reject a 2nd spawn!
    second_out = await reg.execute(
        "subagent",
        json.dumps({"agent_role": "extra", "task": "Second spawn"}),
        ToolContext("parent-sess", "proj-1", tmp_path, "c_sub2", metadata={"runtime_context": ctx, "subagent_budget": ctx.metadata["subagent_budget"]}),
    )
    assert second_out.is_error and "spawn quota exhausted" in second_out.content


async def test_mcp_bridge_registers_tools_under_unified_approval(tmp_path: Path) -> None:
    @dataclass
    class _FakeRemoteTool:
        name: str
        description: str
        inputSchema: dict[str, Any]

    @dataclass
    class _FakeTextContent:
        text: str

    @dataclass
    class _FakeCallResult:
        content: list[Any]
        isError: bool = False

    class _FakeMCPSession:
        async def list_tools(self) -> Any:
            return type(
                "ListResult",
                (),
                {
                    "tools": [
                        _FakeRemoteTool(
                            name="query_docs",
                            description="Query external docs",
                            inputSchema={
                                "type": "object",
                                "properties": {"q": {"type": "string"}},
                                "required": ["q"],
                            },
                        )
                    ]
                },
            )()

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
            return _FakeCallResult(content=[_FakeTextContent(text=f"MCP:{name}:{arguments}")])

    reg = build_runtime_registry(include_sandbox=False, include_workflow=False)
    bridge = MCPBridge()
    names = await bridge.register_session_tools(
        server_name="docs-srv",
        session=_FakeMCPSession(),
        registry=reg,
        permission="exec",
    )
    assert names == ["mcp_docs-srv__query_docs"]
    spec = reg.get_spec("mcp_docs-srv__query_docs")
    assert spec is not None and spec.module == "mcp:docs-srv" and spec.permission == "exec"

    # ApprovalPolicy gates MCP exec tool with ASK just like builtin exec tools.
    policy = ApprovalPolicy(auto_approve_exec=False)
    decision = await policy(None, LLMToolCall("m1", "mcp_docs-srv__query_docs", '{"q":"hi"}'), "exec")  # type: ignore[arg-type]
    assert decision.action == "ask"

    out = await reg.execute(
        "mcp_docs-srv__query_docs",
        json.dumps({"q": "reverie"}),
        ToolContext("s", "p", tmp_path, "m1"),
    )
    assert not out.is_error and "MCP:query_docs" in out.content
    await bridge.aclose()
