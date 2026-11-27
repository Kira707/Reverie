"""Step 2 verification: EventStore, derive_messages(), prompt view, profiles, pricing, and streaming LLM."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import httpx
import pytest

from backend.reverie_runtime.events import (
    ASSISTANT_MESSAGE,
    COMPACTION_SUMMARY,
    CONFIG_SNAPSHOT,
    CONTEXT_INJECTED,
    TOOL_RESULT,
    TURN_ROLLED_BACK,
    USER_MESSAGE,
    make_tool_result_data,
    make_user_message_data,
)
from backend.reverie_runtime.llm import (
    LLMError,
    LLMUsage,
    OpenAICompatibleAdapter,
    ParameterResolver,
    ToolCallAccumulator,
    calculate_cost_usd,
)
from backend.reverie_runtime.session import (
    MemoryEventStore,
    build_structured_prompt_view,
    derive_messages,
)
from backend.reverie_runtime.session.projection import (
    DEFAULT_PRUNED_TOOL_PLACEHOLDER,
    ORPHAN_TOOL_RESULT_PLACEHOLDER,
)


def test_runtime_zero_web_or_orm_imports() -> None:
    runtime_root = Path("backend/reverie_runtime")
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
    for py_file in runtime_root.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if any(alias.name == f or alias.name.startswith(f"{f}.") for f in forbidden):
                        violations.append(f"{py_file}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                mod = node.module
                if any(mod == f or mod.startswith(f"{f}.") for f in forbidden):
                    violations.append(f"{py_file}: from {mod} import ...")
    assert violations == []


async def test_derive_messages_rollback_compaction_orphan_and_ui_diff_isolation() -> None:
    store = MemoryEventStore()
    sid = "sess-proj"

    await store.append(sid, CONFIG_SNAPSHOT, {"system_prompt": "STATIC SYSTEM PREFIX", "tools_hash": "h1"})
    u1 = await store.append(sid, USER_MESSAGE, make_user_message_data("First question"))
    await store.append(
        sid,
        ASSISTANT_MESSAGE,
        {
            "content": "",
            "tool_calls": [
                {"id": "c1", "name": "edit", "arguments": '{"path":"a.txt"}'},
                {"id": "c_orphan", "name": "read", "arguments": '{"path":"b.txt"}'},
            ],
        },
    )
    await store.append(
        sid,
        TOOL_RESULT,
        make_tool_result_data(
            tool_call_id="c1",
            name="edit",
            content="Edited a.txt successfully",
            ui_diff="--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-old\n+new\n",
        ),
    )
    await store.append(
        sid,
        CONTEXT_INJECTED,
        {"source": "skill", "key": "latex", "content": "Always verify equations."},
    )

    # Second turn gets rolled back via tombstone.
    u2 = await store.append(sid, USER_MESSAGE, make_user_message_data("Mistake question"))
    await store.append(sid, ASSISTANT_MESSAGE, {"content": "Mistake answer", "tool_calls": []})
    await store.append(sid, TURN_ROLLED_BACK, {"target_user_seq": u2.seq, "reverted_to_seq": u2.seq - 1})

    # Synthetic continuation user message.
    await store.append(sid, USER_MESSAGE, make_user_message_data("[继续检查]", is_synthetic=True))

    log = await store.read(sid)
    msgs = derive_messages(log)

    # Static prefix stays untouched at index 0; tail injection never mutates system message.
    assert msgs[0] == {"role": "system", "content": "STATIC SYSTEM PREFIX"}
    assert msgs[1] == {"role": "user", "content": "First question"}
    assert msgs[2]["role"] == "assistant"
    assert len(msgs[2]["tool_calls"]) == 2

    # c1 result must NOT contain ui_diff; c_orphan gets deterministic placeholder.
    assert msgs[3] == {"role": "tool", "tool_call_id": "c1", "content": "Edited a.txt successfully"}
    assert "ui_diff" not in msgs[3]
    assert "@@" not in msgs[3]["content"]
    assert msgs[4] == {
        "role": "tool",
        "tool_call_id": "c_orphan",
        "content": ORPHAN_TOOL_RESULT_PLACEHOLDER,
    }
    assert msgs[5]["role"] == "user" and "Always verify equations." in msgs[5]["content"]
    # Rolled-back turn is gone; synthetic message remains.
    assert all("Mistake" not in str(m.get("content") or "") for m in msgs)
    assert msgs[-1] == {"role": "user", "content": "[继续检查]"}

    # Compaction summary covers u1 and prunes c1 without mutating static prefix.
    await store.append(
        sid,
        COMPACTION_SUMMARY,
        {
            "covers_to_seq": u1.seq,
            "pruned_calls": ["c1"],
            "summary": "User asked first question and edited a.txt.",
        },
    )
    log2 = await store.read(sid)
    msgs2 = derive_messages(log2)
    assert msgs2[0] == {"role": "system", "content": "STATIC SYSTEM PREFIX"}
    assert msgs2[1]["role"] == "user" and "User asked first question" in msgs2[1]["content"]
    tool_c1 = next(m for m in msgs2 if m.get("tool_call_id") == "c1")
    assert tool_c1["content"] == DEFAULT_PRUNED_TOOL_PLACEHOLDER

    view = build_structured_prompt_view(log2, tools_schema=[{"type": "function", "function": {"name": "read"}}])
    categories = [b["category"] for b in view["blocks"]]
    assert "system_core" in categories
    assert "tools_schema" in categories
    assert "compaction_summary" in categories
    assert "tail_injection" in categories
    assert view["total_estimated_tokens"] > 0


def test_parameter_resolver_and_pricing() -> None:
    resolved, warnings, profile = ParameterResolver.resolve(
        "o3-mini",
        {"max_tokens": 999999, "temperature": 0.7, "top_p": 0.9, "reasoning_effort": "high"},
    )
    assert profile.token_limit_key == "max_completion_tokens"
    assert "max_completion_tokens" in resolved
    assert resolved["max_completion_tokens"] == profile.max_output_tokens
    assert "temperature" not in resolved
    assert "top_p" not in resolved
    assert resolved["reasoning_effort"] == "high"
    assert len(warnings) >= 3

    cost = calculate_cost_usd(
        "deepseek-chat",
        LLMUsage(prompt_tokens=1_000_000, completion_tokens=1_000_000, cached_tokens=500_000),
    )
    # 0.5M * 0.27 + 0.5M * 0.07 + 1M * 1.10 = 0.135 + 0.035 + 1.10 = 1.27
    assert cost == pytest.approx(1.27, rel=1e-6)


def test_tool_call_accumulator_fallback_id() -> None:
    acc = ToolCallAccumulator()
    acc.feed([{"index": 0, "function": {"name": "read", "arguments": '{"pa'}}])
    acc.feed([{"index": 0, "function": {"arguments": 'th":"a.md"}'}}])
    calls = acc.finalize()
    assert len(calls) == 1
    assert calls[0].id == "call_0"
    assert calls[0].name == "read"
    assert calls[0].arguments == '{"path":"a.md"}'


async def test_openai_compatible_streaming_and_empty_length_guard() -> None:
    sse_lines = [
        'data: {"model":"deepseek-reasoner","choices":[{"delta":{"reasoning_content":"Thinking..."},"finish_reason":null}]}\n\n',
        'data: {"model":"deepseek-reasoner","choices":[{"delta":{"content":"Hello "},"finish_reason":null}]}\n\n',
        'data: {"model":"deepseek-reasoner","choices":[{"delta":{"content":"world","tool_calls":[{"index":0,"id":"tc_1","function":{"name":"glob","arguments":"{\\"pattern\\""}}]},"finish_reason":null}]}\n\n',
        'data: {"model":"deepseek-reasoner","choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":":\\"*.md\\"}"}}]},"finish_reason":"tool_calls"}]}\n\n',
        'data: {"model":"deepseek-reasoner","choices":[],"usage":{"prompt_tokens":1000,"completion_tokens":200,"prompt_cache_hit_tokens":600}}\n\n',
        "data: [DONE]\n\n",
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body["stream_options"] == {"include_usage": True}
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content="".join(sse_lines).encode("utf-8"),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = OpenAICompatibleAdapter(
            base_url="https://api.example.com/v1",
            api_key="sk-test",
            model_id="deepseek-reasoner",
            client=client,
        )
        deltas = [d async for d in adapter.stream([{"role": "user", "content": "hi"}])]

    final = deltas[-1].result
    assert final is not None
    assert final.content == "Hello world"
    assert final.reasoning == "Thinking..."
    assert len(final.tool_calls) == 1
    assert final.tool_calls[0].id == "tc_1"
    assert final.tool_calls[0].arguments == '{"pattern":"*.md"}'
    assert final.usage.cached_tokens == 600
    assert final.usage.cost_usd > 0

    # Reasoning-exhausted empty output must explicitly raise LLMError.
    def empty_length_handler(_request: httpx.Request) -> httpx.Response:
        payload = (
            'data: {"choices":[{"delta":{"reasoning_content":"long thought"},"finish_reason":"length"}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, content=payload.encode("utf-8"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(empty_length_handler)) as client:
        adapter = OpenAICompatibleAdapter(
            base_url="https://api.example.com/v1",
            api_key="sk-test",
            model_id="deepseek-reasoner",
            client=client,
        )
        with pytest.raises(LLMError, match="finish_reason='length'"):
            async for _ in adapter.stream([{"role": "user", "content": "solve"}]):
                pass
