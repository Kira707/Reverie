"""Stream integrity, pre-output retries, and model limits from Wave B2.1."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from backend.reverie_runtime.context import RuntimeContext, RuntimeMode
from backend.reverie_runtime.events import (
    AGENT_ERROR,
    AGENT_INTERRUPT,
    ALL_EVENT_TYPES,
    ASSISTANT_CHUNK,
    ASSISTANT_MESSAGE,
    GOAL_COMPLETION,
    INTERACTION_QUESTION,
    INTERACTION_RESOLVED,
    LLM_USAGE,
    STEP_END,
    TOOL_CALL,
    TOOL_RESULT,
    TURN_END,
    USER_MESSAGE,
)
from backend.reverie_runtime.llm import (
    AnthropicCompatibleAdapter,
    LLMError,
    LLMResult,
    OpenAICompatibleAdapter,
)
from backend.reverie_runtime.llm.profiles import match_model_profile
from backend.reverie_runtime.loop import runner
from backend.reverie_runtime.loop.interrupt import InterruptController
from backend.reverie_runtime.protocols import ExecResult
from backend.reverie_runtime.session.compaction import HANDOFF_SECTIONS
from backend.reverie_runtime.session import MemoryEventStore, derive_messages
from backend.reverie_runtime.session.compaction import compact_session
from backend.reverie_runtime.tools import build_default_registry, build_runtime_registry
from backend.reverie_runtime.tools.registry import ToolRegistry
from backend.services.quota_service import ResolvedLLMCredentials
from backend.services.turn_manager import _default_model_factory

_USER = {"role": "user", "content": "hello"}
_TOOL_START = {
    "type": "content_block_start",
    "index": 0,
    "content_block": {"type": "tool_use", "id": "call", "name": "glob", "input": {}},
}
_BLOCK_STOP = {"type": "content_block_stop", "index": 0}
_STOP_REASON = {"type": "message_delta", "delta": {"stop_reason": "tool_use"}}
_MESSAGE_STOP = {"type": "message_stop"}


def _openai(reason: str | None = None, **delta: Any) -> dict[str, Any]:
    return {"choices": [{"finish_reason": reason, "delta": delta}]}


def _tool_delta(arguments: str, *, name: str = "glob") -> list[dict[str, Any]]:
    return [{"index": 0, "id": "call", "function": {"name": name, "arguments": arguments}}]


def _sse(*frames: dict[str, Any] | str) -> httpx.Response:
    body = "".join(
        f"data: {frame if isinstance(frame, str) else json.dumps(frame)}\n\n"
        for frame in frames
    )
    return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})


def _runtime(tmp_path: Path, model: Any, **kwargs: Any) -> RuntimeContext:
    return RuntimeContext(
        session_id="b21",
        project_id="b21",
        workspace_root=tmp_path,
        store=MemoryEventStore(),
        model=model,
        tools=kwargs.pop("tools", ToolRegistry()),
        system_prompt="system",
        runtime_mode=kwargs.pop("runtime_mode", RuntimeMode.DETERMINISTIC),
        **kwargs,
    )


@pytest.mark.parametrize("model_id", ["deepseek-flash", "deepseek-v4.1-flash", "deepseek-reasoner"])
@pytest.mark.parametrize(("overrides", "explicit_limit"), [
    ({"thinking_effort": "high"}, None),
    ({"reasoning_effort": "high"}, None),
    ({"thinking_effort": "high", "max_tokens": 4096}, 4096),
])
async def test_high_effort_wire_output_budget(model_id, overrides, explicit_limit) -> None:
    profile = match_model_profile(model_id)
    assert profile.max_output_tokens >= 32768

    async def upstream(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["max_tokens"] == (explicit_limit or profile.max_output_tokens)
        return _sse(_openai("stop", content="Done"), "[DONE]")

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        model = OpenAICompatibleAdapter(
            base_url="https://test.invalid/v1", api_key="test", model_id=model_id, client=client,
        )
        deltas = [delta async for delta in model.stream([_USER], overrides=overrides)]
    assert deltas[-1].result.content == "Done"


async def test_anthropic_high_effort_uses_profile_ceiling() -> None:
    async def upstream(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["max_tokens"] == 32768
        return _sse(
            {**_TOOL_START, "content_block": {"type": "text", "text": "Done"}}, _BLOCK_STOP,
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}, _MESSAGE_STOP,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        model = AnthropicCompatibleAdapter(
            base_url="https://test.invalid", api_key="test", model_id="deepseek-v4.1-flash", client=client,
        )
        deltas = [delta async for delta in model.stream([_USER], overrides={"thinking_effort": "high"})]
    assert deltas[-1].result.content == "Done"


@pytest.mark.parametrize("recover", [True, False])
async def test_runner_retries_empty_length_only_once(tmp_path, recover) -> None:
    requests = []

    async def upstream(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        if recover and len(requests) == 2:
            return _sse(_openai("stop", content="Actionable result"), "[DONE]")
        return _sse(_openai("length", reasoning_content="Thinking through a long task..."), "[DONE]")

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        model = OpenAICompatibleAdapter(
            base_url="https://test.invalid/v1", api_key="test", model_id="deepseek-v4.1-flash",
            client=client,
        )
        ctx = _runtime(tmp_path, model, model_overrides={"thinking_effort": "high"})
        events = [event async for event in runner.run_turn(ctx, "Solve this")]

    assert len(requests) == 2
    assert requests[1]["messages"][:-1] == requests[0]["messages"]
    assert "Keep reasoning brief" in requests[1]["messages"][-1]["content"]
    usage = [event.data for event in events if event.type == LLM_USAGE]
    assert len(usage) == 2 and usage[0]["error_kind"] == "length_exhausted"
    if recover:
        [message] = [event for event in events if event.type == ASSISTANT_MESSAGE]
        assert message.data["content"] == "Actionable result"
        assert not any(event.type == AGENT_ERROR for event in events)
    else:
        [error] = [event for event in events if event.type == AGENT_ERROR]
        assert error.data["kind"] == usage[1]["error_kind"] == "length_exhausted"
        assert events[-1].data["outcome"] == "failed"


async def test_network_stop_guidance_in_second_result_and_reset_after_success(tmp_path) -> None:
    timeout = ExecResult(-9, "", "", timed_out=True)
    network = ExecResult(1, "", "Failed to connect to remote port 443: Connection refused")
    unrelated = ExecResult(1, "", "Unexpected command error")
    success = ExecResult(0, "Done", "")
    outcomes = iter([timeout, unrelated, success, timeout, network, success, timeout, network])
    requests = []

    async def exec_command(command, cwd, timeout_s):
        return next(outcomes)

    async def upstream(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        step = len(requests)
        if step == 9:
            return _sse(_openai("stop", content="Network is limited. Try a local path."), "[DONE]")
        arguments = json.dumps({"command": f"git status --short step-{step}"})
        return _sse(_openai("tool_calls", tool_calls=_tool_delta(arguments, name="run_command")), "[DONE]")

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        model = OpenAICompatibleAdapter(
            base_url="https://test.invalid/v1", api_key="test", model_id="deepseek-v4.1-flash",
            client=client,
        )
        ctx = _runtime(
            tmp_path, model, tools=build_runtime_registry(),
            sandbox=SimpleNamespace(exec_command=exec_command),
        )
        events = [event async for event in runner.run_turn(ctx, "Check tool recovery")]

    results = [event.data for event in events if event.type == TOOL_RESULT]
    assert len(results) == 8
    assert [i for i, result in enumerate(results) if "Stop repeating" in result["content"]] == [4, 7]
    for request_index in (5, 8):
        last_result = next(m for m in reversed(requests[request_index]["messages"]) if m["role"] == "tool")
        assert "Stop repeating the same fetch or retry" in last_result["content"]
        assert last_result["content"].endswith("asking for a local path.")


@pytest.mark.parametrize(
    ("frames", "kind", "started"),
    [
        (("[DONE]",), "incomplete_stream", False),
        ((_openai(content="partial"),), "incomplete_stream", True),
        ((_openai("tool_calls", tool_calls=_tool_delta('{"pattern":')),), "invalid_tool_call", True),
        ((_openai("tool_calls", tool_calls=_tool_delta("[]")),), "invalid_tool_call", True),
        ((_openai("tool_calls", tool_calls=_tool_delta("{}", name=" ")),), "invalid_tool_call", True),
        ((_openai("tool_calls", tool_calls=_tool_delta('{"bad":NaN}')),), "invalid_tool_call", True),
    ],
)
async def test_openai_rejects_incomplete_or_invalid_stream(frames, kind, started) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: _sse(*frames))) as client:
        model = OpenAICompatibleAdapter(base_url="https://test.invalid/v1", api_key="test", model_id="x", client=client)
        with pytest.raises(LLMError) as raised:
            async for delta in model.stream([_USER]):
                assert delta.result is None
    assert raised.value.kind == kind
    assert raised.value.semantic_output_started is started


@pytest.mark.parametrize(
    "frames",
    [
        (_TOOL_START, _BLOCK_STOP, _STOP_REASON),
        (_TOOL_START, _BLOCK_STOP, _MESSAGE_STOP),
        (_TOOL_START, _STOP_REASON, _MESSAGE_STOP),
        (_TOOL_START, {"type": "content_block_stop", "index": 1}, _STOP_REASON, _MESSAGE_STOP),
        *[
            (
                _TOOL_START,
                {"type": "content_block_delta", "index": 0,
                 "delta": {"type": "input_json_delta", "partial_json": partial}},
                _BLOCK_STOP,
                _STOP_REASON,
                _MESSAGE_STOP,
            )
            for partial in ('{"pattern":', "[]", "")
        ],
    ],
)
async def test_anthropic_rejects_incomplete_or_invalid_stream(frames) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: _sse(*frames))) as client:
        model = AnthropicCompatibleAdapter(base_url="https://test.invalid", api_key="test", model_id="x", client=client)
        with pytest.raises(LLMError) as raised:
            async for delta in model.stream([_USER]):
                assert delta.result is None
    assert raised.value.kind == "incomplete_stream"
    assert raised.value.semantic_output_started


async def test_closed_anthropic_tool_without_argument_deltas_accepts_empty_object() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return _sse(_TOOL_START, _BLOCK_STOP, _STOP_REASON, _MESSAGE_STOP)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        model = AnthropicCompatibleAdapter(base_url="https://test.invalid", api_key="test", model_id="x", client=client)
        deltas = [delta async for delta in model.stream([_USER])]
    assert deltas[0].tool_delta
    assert deltas[-1].result.tool_calls[0].arguments == "{}"


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
async def test_adapter_rejects_duplicate_tool_ids_in_stream_and_complete(protocol) -> None:
    if protocol == "openai":
        adapter = OpenAICompatibleAdapter
        first, = _tool_delta("{}")
        calls = [first, {**first, "index": 1, "function": {"name": "write", "arguments": "{}"}}]
        stream = _sse(_openai("tool_calls", tool_calls=calls))
        complete = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": calls}}]}
    else:
        adapter = AnthropicCompatibleAdapter
        second_block = {**_TOOL_START["content_block"], "name": "write"}
        stream = _sse(
            _TOOL_START, _BLOCK_STOP,
            {**_TOOL_START, "index": 1, "content_block": second_block},
            {**_BLOCK_STOP, "index": 1}, _STOP_REASON, _MESSAGE_STOP,
        )
        complete = {"stop_reason": "tool_use", "content": [_TOOL_START["content_block"], second_block]}

    def handler(request):
        return stream if json.loads(request.content)["stream"] else httpx.Response(200, json=complete)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        model = adapter(base_url="https://test.invalid/v1", api_key="test", model_id="x", client=client)
        with pytest.raises(LLMError, match="Duplicate tool call ID"):
            async for delta in model.stream([_USER]):
                assert delta.result is None
        with pytest.raises(LLMError, match="Duplicate tool call ID"):
            await model.complete([_USER])


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
async def test_adapters_preserve_truncated_text_through_turn_end(tmp_path, protocol) -> None:
    text = "The response was cut short"
    if protocol == "openai":
        adapter = OpenAICompatibleAdapter
        incomplete_call = _tool_delta('{"path":')
        stream = _sse(_openai("length", content=text, tool_calls=incomplete_call))
        complete = {"choices": [{
            "finish_reason": "length", "message": {"content": text, "tool_calls": incomplete_call},
        }]}
    else:
        adapter = AnthropicCompatibleAdapter
        text_block = {"type": "text", "text": text}
        stream = _sse(
            {**_TOOL_START, "content_block": text_block}, _BLOCK_STOP,
            {**_TOOL_START, "index": 1},
            {"type": "content_block_delta", "index": 1,
             "delta": {"type": "input_json_delta", "partial_json": '{"path":'}},
            {**_BLOCK_STOP, "index": 1},
            {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}}, _MESSAGE_STOP,
        )
        complete = {"stop_reason": "max_tokens", "content": [text_block, _TOOL_START["content_block"]]}

    def handler(request):
        return stream if json.loads(request.content)["stream"] else httpx.Response(200, json=complete)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        model = adapter(base_url="https://test.invalid/v1", api_key="test", model_id="x", client=client)
        result = await model.complete([_USER])
        assert result.content == text and result.truncated and not result.tool_calls
        events = [ev async for ev in runner.run_turn(_runtime(tmp_path, model), "hello")]
    response = next(ev for ev in events if ev.type == ASSISTANT_MESSAGE)
    assert response.data["content"] == text and response.data["finish_reason"] == "length"
    assert not any(ev.type == TOOL_CALL for ev in events)
    assert events[-1].type == TURN_END
    terminal = events[-1].data
    assert terminal["outcome"] == "incomplete" and terminal["truncated"]
    assert terminal["finish_reason"] == terminal["stop_reason"] == "length"


@pytest.mark.parametrize("failure", [429, 502, 503, 504, "reset", "overloaded"])
async def test_pre_semantic_failures_retry_same_request(tmp_path, monkeypatch, failure) -> None:
    requests: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.content)
        if len(requests) == 1:
            if failure == "reset":
                raise httpx.ReadError("connection reset", request=request)
            if failure == "overloaded":
                return _sse({"error": {"type": "overloaded_error", "message": "busy"}})
            return httpx.Response(failure)
        return _sse(_openai("stop", content="success"))

    monkeypatch.setattr(runner.random, "uniform", lambda *_: 0)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        model = OpenAICompatibleAdapter(base_url="https://test.invalid/v1", api_key="test", model_id="x", client=client)
        ctx = _runtime(tmp_path, model)
        events = [event async for event in runner.run_turn(ctx, "hello")]

    assert len(requests) == 2 and requests[0] == requests[1]
    assert [event.type for event in events].count(ASSISTANT_MESSAGE) == 1
    calls = [event.data for event in events if event.type == LLM_USAGE]
    assert len(calls) == len({call["usage_id"] for call in calls}) == 2
    assert calls[0]["failed"] and not calls[0]["usage_available"]
    assert not calls[1].get("failed")
    assert [event.type for event in events].count(STEP_END) == 1
    assert all(event.type != AGENT_ERROR for event in events)


async def test_exhausted_retries_respect_retry_after_and_backoff_cap(tmp_path, monkeypatch) -> None:
    windows, delays = [], []

    def jitter(lower: float, upper: float) -> float:
        windows.append((lower, upper))
        return upper

    async def sleep(delay: float) -> None:
        delays.append(delay)

    headers = iter([{"Retry-After": "20"}, {}, {}])

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers=next(headers, {}))

    monkeypatch.setattr(runner.random, "uniform", jitter)
    monkeypatch.setattr(runner.asyncio, "sleep", sleep)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        model = OpenAICompatibleAdapter(base_url="https://test.invalid/v1", api_key="test", model_id="x", client=client)
        events = [event async for event in runner.run_turn(_runtime(tmp_path, model), "hello")]

    assert windows == [(0, 0.5), (0, 1.0), (0, 2.0)]
    assert delays == [20.0, 1.0, 2.0]
    assert [event.type for event in events[-3:]] == [AGENT_ERROR, STEP_END, TURN_END]
    assert events[-3].data["kind"] == "rate_limit"


async def test_retry_after_above_local_limit_does_not_reissue(tmp_path) -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "120"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        model = OpenAICompatibleAdapter(base_url="https://test.invalid/v1", api_key="test", model_id="x", client=client)
        async with asyncio.timeout(1):
            events = [event async for event in runner.run_turn(_runtime(tmp_path, model), "hello")]

    assert calls == 1
    assert [event.type for event in events[-3:]] == [AGENT_ERROR, STEP_END, TURN_END]
    error = events[-3].data
    assert error["kind"] == "rate_limit" and error["retry_after_ms"] == 120_000
    assert "120000 ms" in error["message"] and "60s" in error["message"]


async def test_retry_after_http_date() -> None:
    retry_at = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=10), usegmt=True)
    transport = httpx.MockTransport(lambda _: httpx.Response(503, headers={"Retry-After": retry_at}))
    async with httpx.AsyncClient(transport=transport) as client:
        model = AnthropicCompatibleAdapter(base_url="https://test.invalid", api_key="test", model_id="x", client=client)
        with pytest.raises(LLMError) as raised:
            await anext(model.stream([_USER]))
    assert raised.value.kind == "transient"
    assert 8_000 <= raised.value.retry_after_ms <= 10_000


@pytest.mark.parametrize(
    "output", ["content", "reasoning", "tool", "anthropic_tool", "reset_after_content", "invalid_tool"]
)
async def test_semantic_output_blocks_retry_and_persists_terminal_events(tmp_path, output) -> None:
    calls = 0
    retryable = {"error": {"type": "rate_limit_error", "message": "slow down"}}

    class InterruptedBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _sse(_openai(content="partial")).content
            raise httpx.ReadError("connection reset")

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if output == "anthropic_tool":
            return _sse(_TOOL_START, {"type": "error", **retryable})
        if output == "reset_after_content":
            return httpx.Response(200, stream=InterruptedBody())
        if output == "invalid_tool":
            return _sse(_openai("tool_calls", tool_calls=_tool_delta('{"pattern":')))
        delta = {
            "content": {"content": "partial"},
            "reasoning": {"reasoning_content": "partial"},
            "tool": {"tool_calls": _tool_delta('{"pattern":')},
        }[output]
        return _sse(_openai(**delta), retryable)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = AnthropicCompatibleAdapter if output == "anthropic_tool" else OpenAICompatibleAdapter
        model = adapter(base_url="https://test.invalid", api_key="test", model_id="x", client=client)
        ctx = _runtime(tmp_path, model)
        events = [event async for event in runner.run_turn(ctx, "hello")]

    assert calls == 1
    assert events == await ctx.store.read(ctx.session_id)
    assert [event.type for event in events[-3:]] == [AGENT_ERROR, STEP_END, TURN_END]
    assert events[-3].data["semantic_output_started"]
    assert events[-1].data["stop_reason"] == "error"
    assert not {ASSISTANT_MESSAGE, TOOL_CALL}.intersection(event.type for event in events)
    calls = [event.data for event in events if event.type == LLM_USAGE]
    assert len(calls) == 1 and calls[0]["failed"]
    if output in ("content", "reasoning", "reset_after_content"):
        chunk = next(event for event in events if event.type == ASSISTANT_CHUNK)
        assert chunk.data["reasoning_delta" if output == "reasoning" else "delta"] == "partial"
    if output == "reset_after_content":
        assert events[-3].data["kind"] == "incomplete_stream"
    if output == "invalid_tool":
        assert events[-3].data["kind"] == "invalid_tool_call"


async def test_interrupt_during_retry_after_cancels_without_reissuing(tmp_path) -> None:
    entered_backoff = asyncio.Event()
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "15"})

    interrupt = InterruptController()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        model = OpenAICompatibleAdapter(base_url="https://test.invalid/v1", api_key="test", model_id="x", client=client)
        ctx = _runtime(tmp_path, model, interrupt=interrupt)

        async def collect():
            events = []
            async for event in runner.run_turn(ctx, "hello"):
                events.append(event)
                if event.type == LLM_USAGE:
                    entered_backoff.set()
            return events

        task = asyncio.create_task(collect())
        try:
            await asyncio.wait_for(entered_backoff.wait(), 1)
            interrupt.request()
            events = await asyncio.wait_for(task, 1)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert calls == 1
    assert [event.type for event in events[-3:]] == [STEP_END, AGENT_INTERRUPT, TURN_END]
    assert events[-1].data["stop_reason"] == "interrupted"
    assert all(event.type != AGENT_ERROR for event in events)


async def test_interrupt_wait_cascades_and_polls_parent_external_signal() -> None:
    entered = asyncio.Event()

    async def blocked_check() -> bool:
        entered.set()
        await asyncio.Future()
        return False

    parent = InterruptController(external_check=blocked_check)
    child = InterruptController(parent=parent).create_child()
    wait = asyncio.create_task(child.wait())
    await asyncio.wait_for(entered.wait(), 1)
    parent.request("local stop")
    await asyncio.wait_for(wait, 1)
    assert child.reason == parent.create_child().reason == "local stop"
    assert await child.is_requested() and await child.is_interrupted()

    signal = asyncio.Event()

    async def probe() -> bool:
        return signal.is_set()

    parent = InterruptController(external_check=probe)
    child = parent.create_child()
    asyncio.get_running_loop().call_later(0.02, signal.set)
    await asyncio.wait_for(child.wait(), 1)
    assert parent.reason == child.reason == "external_signal"


async def test_deepseek_replays_same_route_reasoning_during_tool_followup(tmp_path) -> None:
    requests = []
    responses = iter([
        _sse(_openai("stop", content="first", reasoning_content="earlier reasoning")),
        _sse(_openai("tool_calls", reasoning_content="need glob",
                     tool_calls=_tool_delta('{"pattern":"*.md"}'))),
        _sse(_openai("stop", content="done")),
    ])

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return next(responses)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        model = OpenAICompatibleAdapter(
            base_url="https://test.invalid/v1", api_key="test", model_id="deepseek-v4.1-flash",
            client=client, provider_id="original",
        )
        ctx = _runtime(tmp_path, model, tools=build_default_registry())
        _ = [event async for event in runner.run_turn(ctx, "first")]
        events = [event async for event in runner.run_turn(ctx, "follow-up")]

    assert requests[-1]["max_tokens"] == 16384
    assert [msg["reasoning_content"] for msg in requests[-1]["messages"] if msg["role"] == "assistant"] == [
        "earlier reasoning", "need glob",
    ]
    assert requests[-1]["messages"][-1]["role"] == "tool"
    assert any(event.type == TOOL_RESULT for event in events)
    log = await ctx.store.read(ctx.session_id)
    alternate = OpenAICompatibleAdapter(
        base_url=model.base_url, api_key="test", model_id=model.model_id, provider_id="alternate",
    )
    alternate_messages = derive_messages(log, reasoning_replay_source=alternate.reasoning_replay_source)
    assert all("reasoning_content" not in msg for msg in alternate_messages)

    non_deepseek = OpenAICompatibleAdapter(base_url=model.base_url, api_key="test", model_id="gpt-4o")
    projected = derive_messages(log, reasoning_replay_source=model.reasoning_replay_source)
    for adapter, tools, overrides in [
        (non_deepseek, ctx.tools.schemas(), None),
        (model, None, None),
        (model, ctx.tools.schemas(), {"thinking": {"type": "disabled"}}),
    ]:
        payload, _ = adapter._build_payload(projected, tools=tools, stream=True, overrides=overrides)
        assert all("reasoning_content" not in msg for msg in payload["messages"])


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
async def test_provider_capabilities_reach_adapter_limits(protocol) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        if protocol == "anthropic":
            return _sse({"type": "message_delta", "delta": {"stop_reason": "end_turn"}}, _MESSAGE_STOP)
        return _sse(_openai("stop"))

    creds = ResolvedLLMCredentials(
        base_url="https://test.invalid/v1", api_key="test", model_id="custom", is_byok=True,
        protocol=protocol, model_capabilities={
            "context_window": 700_000, "max_output_tokens": 6000, "auto_compact_soft_tokens": 300_000,
        },
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = _default_model_factory(creds, client)
        _ = [delta async for delta in adapter.stream([_USER], overrides={"max_tokens": 9999})]

    assert creds.context_window == adapter.context_window == 700_000
    assert creds.profile.auto_compact_soft_tokens == 300_000
    assert requests[0]["max_tokens"] == 6000


@pytest.mark.parametrize(("words", "tier"), [(75_000, "l1"), (20_000, "l2")])
async def test_1m_profile_drives_soft_compaction_and_hysteresis(tmp_path, monkeypatch, words, tier) -> None:
    model = OpenAICompatibleAdapter(
        base_url="https://test.invalid/v1", api_key="test", model_id="deepseek-v4.1-flash"
    )
    profile = match_model_profile(model.model_id)
    assert (profile.context_window, profile.max_output_tokens, profile.default_request_output_tokens) == (
        1_000_000, 32768, 16384,
    )
    assert (profile.auto_compact_soft_tokens, profile.auto_compact_target_tokens) == (256_000, 192_000)

    async def summarize(*args, **kwargs) -> LLMResult:
        return LLMResult(content="\n\n".join(f"## {section}\nEarlier observations." for section in HANDOFF_SECTIONS))

    monkeypatch.setattr(model, "complete", summarize)
    ctx = _runtime(tmp_path, model, runtime_mode=RuntimeMode.LIVE)
    await ctx.store.append_many(ctx.session_id, [
        ("config/snapshot", {"effective_tools": ctx.tools.schemas()}),
        (USER_MESSAGE, {"content": "old"}),
        (ASSISTANT_MESSAGE, {"tool_calls": [{"id": "old-call", "name": "read"}]}),
        (TOOL_RESULT, {"tool_call_id": "old-call", "name": "read", "content": " word" * words}),
        (USER_MESSAGE, {"content": "recent"}),
        (USER_MESSAGE, {"content": "latest"}),
        (LLM_USAGE, {"prompt_tokens": 255_999}),
    ])
    assert not (await compact_session(ctx)).compacted
    await ctx.store.append(ctx.session_id, LLM_USAGE, {"prompt_tokens": 256_000})
    assert (await compact_session(ctx)).tier == tier


def test_b21_event_baseline_and_legacy_llm_error() -> None:
    assert len(ALL_EVENT_TYPES) == 28
    assert {"plan/approved", "interaction/consumed"} <= ALL_EVENT_TYPES
    assert {INTERACTION_QUESTION, INTERACTION_RESOLVED, GOAL_COMPLETION} <= ALL_EVENT_TYPES
    legacy = LLMError("legacy", status_code=502)
    assert (str(legacy), legacy.status_code, legacy.kind, legacy.retry_after_ms, legacy.semantic_output_started) == (
        "legacy", 502, "upstream", None, False,
    )
