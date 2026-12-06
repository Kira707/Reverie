"""Reverie engineering gatekeeper (tools/runtime_check.py).

Verifies runtime invariants, zero Web/ORM import isolation, naming discipline,
deterministic projection, path security, and an offline multi-step ReAct loop
without starting any web server or external database.
"""

from __future__ import annotations

import ast
import asyncio
import json
import sys
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

# Allow running directly via `python tools/runtime_check.py`.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import httpx

from backend.reverie_runtime.context import RuntimeContext
from backend.reverie_runtime.events import (
    AGENT_INTERRUPT,
    ASSISTANT_MESSAGE,
    COMPACTION_SUMMARY,
    CONFIG_SNAPSHOT,
    CONTEXT_INJECTED,
    TOOL_RESULT,
    TURN_END,
    TURN_ROLLED_BACK,
    USER_MESSAGE,
    make_tool_result_data,
    make_user_message_data,
)
from backend.reverie_runtime.llm import (
    LLMDelta,
    LLMError,
    LLMResult,
    LLMToolCall,
    LLMUsage,
    OpenAICompatibleAdapter,
    ParameterResolver,
    calculate_cost_usd,
)
from backend.reverie_runtime.loop import (
    GoalContract,
    HookBus,
    InterruptController,
    attach_mode_hooks,
    load_default_system_prompt,
    make_default_hook_bus,
    resume_turn,
    run_turn,
)
from backend.reverie_runtime.sandbox import (
    LocalRestrictedSandbox,
    PathContainmentError,
    contained_path,
    validate_sandbox_argv,
)
from backend.reverie_runtime.session.compaction import HANDOFF_SECTIONS
from backend.reverie_runtime.session import (
    MemoryEventStore,
    build_structured_prompt_view,
    compact_session,
    derive_messages,
)
from backend.reverie_runtime.session.projection import ORPHAN_TOOL_RESULT_PLACEHOLDER
from backend.reverie_runtime.tools import (
    ApprovalPolicy,
    StrictApprovalPolicy,
    ToolArgumentError,
    build_default_registry,
    build_runtime_registry,
    parse_arguments,
)


class _ScriptedModel:
    def __init__(self, steps: list[LLMResult]) -> None:
        self.model_id = "check-model"
        self.context_window = 128000
        self._steps = list(steps)
        self.seen_messages: list[list[dict[str, Any]]] = []

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> AsyncIterator[LLMDelta]:
        self.seen_messages.append(messages)
        result = self._steps.pop(0)
        if result.content:
            yield LLMDelta(content_delta=result.content)
        yield LLMDelta(finish_reason=result.finish_reason, result=result)

    async def complete(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int = 2048,
        overrides: dict[str, Any] | None = None,
    ) -> LLMResult:
        return self._steps.pop(0)


def check_zero_web_or_orm_imports() -> str:
    runtime_dir = REPO_ROOT / "backend" / "reverie_runtime"
    forbidden = {
        "fastapi",
        "starlette",
        "sqlalchemy",
        "redis",
        "backend.core",
        "backend.models",
        "backend.schemas",
        "backend.services",
        "backend.routers",
    }
    violations: list[str] = []
    scanned = 0
    for py_file in sorted(runtime_dir.rglob("*.py")):
        scanned += 1
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if any(alias.name == f or alias.name.startswith(f"{f}.") for f in forbidden):
                        violations.append(f"{py_file.relative_to(REPO_ROOT)}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                mod = node.module
                if any(mod == f or mod.startswith(f"{f}.") for f in forbidden):
                    violations.append(f"{py_file.relative_to(REPO_ROOT)}: from {mod}")
    assert not violations, f"Forbidden runtime imports detected: {violations}"
    return f"scanned {scanned} modules under backend/reverie_runtime, 0 violations"


def check_legacy_naming_absent() -> str:
    # Build legacy needles dynamically so this script does not match itself.
    legacy_terms = ("agent_" + "runtime", "agent-" + "workbench")
    hits: list[str] = []
    for root_name in ("backend", "tests", "tools"):
        root = REPO_ROOT / root_name
        if not root.exists():
            continue
        for fp in root.rglob("*.py"):
            text = fp.read_text(encoding="utf-8")
            for term in legacy_terms:
                if term in text:
                    hits.append(f"{fp.relative_to(REPO_ROOT)} contains '{term}'")
    assert not hits, f"Legacy names found: {hits}"
    return "0 legacy naming regressions"


def check_contained_path() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        ok = contained_path(ws, "papers/a.md")
        assert ok.is_relative_to(ws.resolve())
        for bad in ("../escape", "a/../../b", "/etc/passwd", "C:\\Windows\\win.ini", "x\x00y"):
            try:
                contained_path(ws, bad)
            except PathContainmentError:
                continue
            raise AssertionError(f"Path should have been rejected: {bad}")
    return "blocked traversal, absolute, drive, and NUL inputs"


def check_registry_determinism_and_json_diagnostics() -> str:
    r1 = build_default_registry()
    r2 = build_default_registry()
    assert r1.tools_hash() == r2.tools_hash()
    assert [s["function"]["name"] for s in r1.schemas()] == ["read", "write", "edit", "glob", "grep"]

    parsed = parse_arguments('{"path":"a.py","content":"a\nb"}')
    assert parsed["content"] == "a\nb"
    try:
        parse_arguments('{"path":"a.py","content":"unterminated')
    except ToolArgumentError as exc:
        assert "edit" in str(exc)
    else:
        raise AssertionError("Expected truncation ToolArgumentError")
    return f"tools_hash={r1.tools_hash()[:12]}..., dual JSON diagnostics OK"


def check_parameter_resolver_and_pricing() -> str:
    resolved, warnings, _ = ParameterResolver.resolve(
        "o3-mini", {"max_tokens": 4096, "temperature": 0.5}
    )
    assert "max_completion_tokens" in resolved and "temperature" not in resolved and warnings
    cost = calculate_cost_usd(
        "deepseek-chat",
        LLMUsage(prompt_tokens=1_000_000, completion_tokens=500_000, cached_tokens=800_000),
    )
    assert abs(cost - (0.2 * 0.27 + 0.8 * 0.07 + 0.5 * 1.10)) < 1e-6
    return f"o3 mapping & cache-discounted pricing verified (${cost:.4f})"


async def check_projection_invariants() -> str:
    store = MemoryEventStore()
    sid = "check-proj"
    await store.append(sid, CONFIG_SNAPSHOT, {"system_prompt": "FROZEN_PREFIX", "tools_hash": "abc"})
    u1 = await store.append(sid, USER_MESSAGE, make_user_message_data("Q1"))
    assert u1.data["is_synthetic"] is False
    await store.append(
        sid,
        ASSISTANT_MESSAGE,
        {
            "content": "",
            "tool_calls": [
                {"id": "c1", "name": "write", "arguments": "{}"},
                {"id": "c2", "name": "read", "arguments": "{}"},
            ],
        },
    )
    await store.append(
        sid,
        TOOL_RESULT,
        make_tool_result_data(
            tool_call_id="c1",
            name="write",
            content="Wrote file.md",
            ui_diff="--- a/file.md\n+++ b/file.md\n@@ -0,0 +1 @@\n+hi\n",
        ),
    )
    await store.append(sid, CONTEXT_INJECTED, {"source": "skill", "key": "k", "content": "tail"})
    u2 = await store.append(sid, USER_MESSAGE, make_user_message_data("Q2_rollback"))
    await store.append(sid, ASSISTANT_MESSAGE, {"content": "A2_rollback", "tool_calls": []})
    await store.append(sid, TURN_ROLLED_BACK, {"target_user_seq": u2.seq, "reverted_to_seq": u2.seq - 1})

    log = await store.read(sid)
    assert [e.seq for e in log] == list(range(len(log)))
    msgs = derive_messages(log)
    assert msgs[0] == {"role": "system", "content": "FROZEN_PREFIX"}
    assert msgs[3] == {"role": "tool", "tool_call_id": "c1", "content": "Wrote file.md"}
    assert msgs[4] == {"role": "tool", "tool_call_id": "c2", "content": ORPHAN_TOOL_RESULT_PLACEHOLDER}
    assert all("Q2_rollback" not in str(m.get("content") or "") for m in msgs)

    await store.append(
        sid,
        COMPACTION_SUMMARY,
        {"covers_to_seq": u1.seq, "pruned_calls": ["c1"], "summary": "Summary block"},
    )
    log2 = await store.read(sid)
    msgs2 = derive_messages(log2)
    assert msgs2[0] == {"role": "system", "content": "FROZEN_PREFIX"}
    view = build_structured_prompt_view(log2)
    assert view["blocks"][0]["category"] == "system_core"
    return "rollback, compaction, static prefix freeze, orphan guard & ui_diff isolation OK"


async def check_reasoning_length_guard() -> str:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=(
                b'data: {"choices":[{"delta":{"reasoning_content":"..."},"finish_reason":"length"}]}\n\n'
                b"data: [DONE]\n\n"
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = OpenAICompatibleAdapter(
            base_url="https://api.example.com/v1",
            api_key="sk-x",
            model_id="deepseek-reasoner",
            client=client,
        )
        try:
            async for _ in adapter.stream([{"role": "user", "content": "x"}]):
                pass
        except LLMError:
            return "explicit LLMError raised on reasoning-exhausted empty length stop"
    raise AssertionError("Expected LLMError for length-truncated empty output")


async def check_offline_react_loop_and_interrupt() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        (ws / "big.txt").write_text("line of text\n" * 900, encoding="utf-8")
        store = MemoryEventStore()
        model = _ScriptedModel(
            [
                LLMResult(
                    content="Reading big file",
                    tool_calls=[LLMToolCall(id="tc1", name="read", arguments='{"path":"big.txt","start_line":1,"end_line":900}')],
                    finish_reason="tool_calls",
                ),
                LLMResult(
                    content="Writing output",
                    tool_calls=[LLMToolCall(id="tc2", name="write", arguments='{"path":"note.md","content":"hello\\n"}')],
                    finish_reason="tool_calls",
                ),
                LLMResult(content="Done.", finish_reason="stop"),
            ]
        )
        ctx = RuntimeContext(
            session_id="s-loop",
            project_id="p-loop",
            workspace_root=ws,
            store=store,
            model=model,
            tools=build_default_registry(),
            system_prompt=load_default_system_prompt(),
            hooks=make_default_hook_bus(),
        )
        events = [e async for e in run_turn(ctx, "Inspect big.txt and write note.md")]
        persisted = await store.read("s-loop")
        assert len(events) == len(persisted)
        res_tc1 = next(e for e in persisted if e.type == TOOL_RESULT and e.data["tool_call_id"] == "tc1")
        assert res_tc1.data["artifacts"] and (ws / res_tc1.data["artifacts"][0]["path"]).exists()
        res_tc2 = next(e for e in persisted if e.type == TOOL_RESULT and e.data["tool_call_id"] == "tc2")
        assert "+hello" in res_tc2.data["ui_diff"]
        assert persisted[-1].type == TURN_END

        # Interrupt check
        ctrl = InterruptController()
        ctrl.trigger("cancel")
        ctx2 = RuntimeContext(
            session_id="s-int",
            project_id="p-loop",
            workspace_root=ws,
            store=store,
            model=_ScriptedModel([LLMResult(content="unused")]),
            tools=build_default_registry(),
            system_prompt="SYS",
            interrupt=ctrl,
        )
        int_evs = [e async for e in run_turn(ctx2, "stop me")]
        assert any(e.type == AGENT_INTERRUPT for e in int_evs)
        assert int_evs[-1].data["stop_reason"] == "interrupted"
    return "multi-step loop, L3 artifact offload, ui_diff & cooperative interrupt OK"


async def check_sandbox_execve_timeout_and_approval_policies() -> str:
    for bad in (["sh", "-c", "id"], ["python", "a.py", "|", "cat"]):
        try:
            validate_sandbox_argv(bad)
        except ValueError:
            continue
        raise AssertionError(f"Expected ValueError for forbidden argv: {bad}")

    with tempfile.TemporaryDirectory() as tmp:
        sbx = LocalRestrictedSandbox(tmp)
        res = await sbx.exec([sys.executable, "-c", "import time; time.sleep(10)"], ".", 1)
        assert res.timed_out is True and res.exit_code == -9

    policy = ApprovalPolicy(auto_approve_writes=False, auto_approve_exec=False)
    strict = StrictApprovalPolicy(policy)
    dummy_ctx: Any = None
    d_read = await policy(dummy_ctx, LLMToolCall("1", "read", "{}"), "read")
    d_curl = await policy(
        dummy_ctx, LLMToolCall("2", "run_command", '{"argv":["curl","http://x"]}'), "exec"
    )
    d_py_main = await policy(dummy_ctx, LLMToolCall("3", "run_python", '{"code":"1"}'), "exec")
    d_py_sub = await strict(dummy_ctx, LLMToolCall("4", "run_python", '{"code":"1"}'), "exec")
    assert d_read.action == "allow"
    assert d_curl.action == "deny"
    assert d_py_main.action == "ask"
    assert d_py_sub.action == "deny"
    return "execve shell guard, timeout tree kill, ApprovalPolicy & StrictApprovalPolicy OK"


async def check_plan_goal_modes_and_compaction() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        store = MemoryEventStore()
        reg = build_runtime_registry(include_sandbox=False, include_workflow=True)

        # Plan mode locks write until submit_plan is approved.
        p_bus = HookBus()
        attach_mode_hooks(p_bus, "plan")
        p_model = _ScriptedModel(
            [
                LLMResult(
                    content="planning",
                    tool_calls=[
                        LLMToolCall("w0", "write", '{"path":"x.txt","content":"no"}'),
                        LLMToolCall("p0", "submit_plan", '{"title":"T","steps":["S1"]}'),
                    ],
                    finish_reason="tool_calls",
                ),
                LLMResult(
                    content="executing",
                    tool_calls=[LLMToolCall("w1", "write", '{"path":"x.txt","content":"yes"}')],
                    finish_reason="tool_calls",
                ),
                LLMResult(content="done", finish_reason="stop"),
            ]
        )
        p_ctx = RuntimeContext(
            session_id="chk-plan",
            project_id="p",
            workspace_root=ws,
            store=store,
            model=p_model,
            tools=reg,
            system_prompt="SYS",
            execution_mode="plan",
            hooks=p_bus,
        )
        evs1 = [e async for e in run_turn(p_ctx, "plan")]
        assert not (ws / "x.txt").exists()
        evs2 = [e async for e in resume_turn(p_ctx, "p0", approved=True)]
        assert (ws / "x.txt").read_text(encoding="utf-8") == "yes"
        assert evs2[-1].type == TURN_END

        # Goal mode injects is_synthetic=True continuation and finishes on complete_goal.
        g_bus = HookBus()
        contract = GoalContract(objective="ship", max_steps=5, max_cost_usd=1.0, max_consecutive_errors=2)
        attach_mode_hooks(g_bus, "goal", goal_contract=contract)
        g_model = _ScriptedModel(
            [
                LLMResult(content="premature stop", finish_reason="stop"),
                LLMResult(
                    content="completing",
                    tool_calls=[
                        LLMToolCall("checked", "read", '{"path":"x.txt"}'),
                        LLMToolCall("cg", "complete_goal",
                                    '{"summary":"shipped","evidence":[{"tool_call_id":"checked","observation":"Read x.txt"}]}'),
                    ],
                    finish_reason="tool_calls",
                ),
                LLMResult(content="Shipped and verified."),
            ]
        )
        g_ctx = RuntimeContext(
            session_id="chk-goal",
            project_id="p",
            workspace_root=ws,
            store=store,
            model=g_model,
            tools=reg,
            system_prompt="SYS",
            execution_mode="goal",
            hooks=g_bus,
            metadata={"goal_contract": contract},
        )
        g_evs = [e async for e in run_turn(g_ctx, "goal")]
        assert any(e.type == USER_MESSAGE and e.data.get("is_synthetic") is True for e in g_evs)
        assert g_evs[-1].data["goal_progress"]["completed"] is True

        # L2 compaction preserves static prefix.
        c_model = _ScriptedModel([LLMResult(
            content="\n\n".join(f"## {section}\nCompacted summary." for section in HANDOFF_SECTIONS),
        )])
        c_ctx = RuntimeContext(
            session_id="chk-goal",
            project_id="p",
            workspace_root=ws,
            store=store,
            model=c_model,
            tools=reg,
            system_prompt="SYS",
        )
        comp = await compact_session(c_ctx, keep_hint="preserve shipped", force=True)
        assert comp.compacted is True
        msgs = derive_messages(await store.read("chk-goal"))
        assert msgs[0] == {"role": "system", "content": "SYS"}
    return "Plan readonly lock/unlock, Goal synthetic continuation & L2 compaction prefix freeze OK"


async def check_kb_search_citations_contract() -> str:
    from backend.reverie_runtime.protocols import RetrievedChunk, ToolContext

    class _FakeRetriever:
        async def search(self, project_id: str, query: str, top_k: int) -> list[RetrievedChunk]:
            return [
                RetrievedChunk(
                    chunk_id="chk-1",
                    doc_name="paper.pdf",
                    page_no=2,
                    content="Prefix cache hit rate is 94.2%.",
                    score=0.95,
                    parsed_path=".parsed/paper.md",
                    start_line=10,
                    end_line=15,
                    snippet="Prefix cache hit rate is 94.2%.",
                    vector_score=0.88,
                    fts_score=0.77,
                    rrf_score=0.032,
                    rerank_score=0.95,
                )
            ]

    reg = build_runtime_registry(include_sandbox=False, include_workflow=False, include_rag=True)
    with tempfile.TemporaryDirectory() as tmp:
        out = await reg.execute(
            "kb_search",
            '{"query":"prefix cache","top_k":3}',
            ToolContext("s", "p", Path(tmp), "c_kb", retriever=_FakeRetriever()),
        )
    assert not out.is_error
    assert "[ref:chk-1 | paper.pdf | p.2 | L10-L15]" in out.content
    assert len(out.citations) == 1
    assert {
        "chunk_id",
        "doc_name",
        "page_no",
        "parsed_path",
        "start_line",
        "end_line",
        "snippet",
        "vector_score",
        "fts_score",
        "rrf_score",
        "rerank_score",
    } <= set(out.citations[0].keys())
    return "kb_search [ref:...] formatting & 11-field citations[] contract OK"


async def check_ssrf_skills_subagent_and_mcp() -> str:
    from backend.reverie_runtime.context_engine import scan_skills
    from backend.reverie_runtime.tools import MCPBridge
    from backend.reverie_runtime.tools.builtin.web import (
        SSRFBlockedError,
        SSRFSafeAsyncHTTPTransport,
        fetch_url_safely,
        validate_public_ip,
    )

    # 1. Anti-DNS-Rebinding SSRF guard
    for bad_ip in ("127.0.0.1", "169.254.169.254", "10.0.0.1", "::ffff:127.0.0.1"):
        try:
            validate_public_ip(bad_ip)
        except SSRFBlockedError:
            continue
        raise AssertionError(f"SSRF IP should be blocked: {bad_ip}")

    async def _rebind_dns(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34", "169.254.169.254"]

    tr = SSRFSafeAsyncHTTPTransport(
        resolver=_rebind_dns,
        inner_transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="no")),
    )
    try:
        await fetch_url_safely("https://rebind.test/x", transport=tr)
    except SSRFBlockedError:
        pass
    else:
        raise AssertionError("Expected SSRFBlockedError on rebinding DNS record")

    # 2. Builtin skills & full 17-tool bidirectional contract integrity check
    scan = scan_skills()
    assert len(scan.skills) >= 2 and not scan.diagnostics
    full_reg = build_runtime_registry(
        include_sandbox=True,
        include_workflow=True,
        include_rag=True,
        include_web=True,
        include_subagent=True,
    )
    assert len(full_reg.schemas()) == 17

    # 3. MCPBridge dynamic tool wrapping check
    class _DummyMCP:
        async def list_tools(self) -> Any:
            t = type("T", (), {"name": "ping", "description": "Ping", "inputSchema": {"type": "object", "properties": {}}})()
            return type("L", (), {"tools": [t]})()

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
            return type("R", (), {"isError": False, "content": [{"text": f"pong:{name}"}]})()

    bridge = MCPBridge()
    added = await bridge.register_session_tools(server_name="demo", session=_DummyMCP(), registry=full_reg)
    assert added == ["mcp_demo__ping"]
    assert full_reg.get_spec("mcp_demo__ping").module == "mcp:demo"  # type: ignore[union-attr]
    await bridge.aclose()
    return "anti-SSRF IP pinning, 17 builtin contracts, >=2 skills & MCPBridge OK"


async def check_deterministic_eval_stamp_and_flash_pricing() -> str:
    from backend.reverie_runtime.context import RuntimeMode
    from eval.pricing import compute_eval_cost

    cny, usd, rate = compute_eval_cost(
        "deepseek-v4.1-flash",
        prompt_tokens=1_500_000,
        cached_tokens=1_000_000,
        completion_tokens=250_000,
    )
    # 1M * 0.02 + 0.5M * 1.00 + 0.25M * 4.00 = 0.02 + 0.50 + 1.00 = 1.52 CNY
    assert abs(cny - 1.52) < 1e-6 and abs(usd - (1.52 / 7.2)) < 1e-5
    assert rate.cached_input_per_1m_cny == 0.02 and rate.input_per_1m_cny == 1.00 and rate.output_per_1m_cny == 4.00

    with tempfile.TemporaryDirectory() as tmp:
        ctx = RuntimeContext(
            session_id="det-check",
            project_id="eval",
            workspace_root=Path(tmp),
            store=MemoryEventStore(),
            model=_ScriptedModel([]),
            tools=build_default_registry(),
            system_prompt="FROZEN_EVAL_PROMPT",
            runtime_mode=RuntimeMode.DETERMINISTIC,
            corpus_fingerprint="sha256-corpus",
        )
        s1 = ctx.compute_env_stamp().combined_hash()
        s2 = ctx.compute_env_stamp().combined_hash()
        assert s1 == s2 and len(s1) == 64
        comp = await compact_session(ctx, force=False)
        assert comp.compacted is False
    return f"DETERMINISTIC EnvStamp={s1[:12]}... & deepseek-v4.1-flash off-peak rate (¥{cny:.2f}) OK"


async def main() -> int:
    checks: list[tuple[str, Any]] = [
        ("1. Runtime zero Web/ORM imports (AST)", check_zero_web_or_orm_imports),
        ("2. Naming discipline (no legacy names)", check_legacy_naming_absent),
        ("3. Workspace path containment", check_contained_path),
        ("4. ToolRegistry determinism & JSON diagnostics", check_registry_determinism_and_json_diagnostics),
        ("5. ParameterResolver & cache-aware pricing", check_parameter_resolver_and_pricing),
        ("6. derive_messages() invariants", check_projection_invariants),
        ("7. Reasoning empty-output length guard", check_reasoning_length_guard),
        ("8. Offline ReAct loop, L3 offload & interrupt", check_offline_react_loop_and_interrupt),
        ("9. Sandbox execve/timeout & HITL approval policies", check_sandbox_execve_timeout_and_approval_policies),
        ("10. Plan/Goal modes & cache-aware compaction", check_plan_goal_modes_and_compaction),
        ("11. Hybrid RAG kb_search citations contract", check_kb_search_citations_contract),
        ("12. Anti-SSRF, Skills, 17 contracts & MCPBridge", check_ssrf_skills_subagent_and_mcp),
        ("13. Deterministic Eval EnvStamp & Flash pricing", check_deterministic_eval_stamp_and_flash_pricing),
    ]

    passed = 0
    for name, fn in checks:
        result = fn()
        if asyncio.iscoroutine(result):
            result = await result
        passed += 1
        print(f"[PASS] {name}: {result}")

    print(f"\nALL {passed}/{len(checks)} RUNTIME CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
