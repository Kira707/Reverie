"""Zero-SDK Anthropic-compatible streaming adapter built directly on httpx.AsyncClient."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..http_errors import SSRFBlockedError
from ._streaming import http_response_error, is_json_object, stream_error, transport_error
from .pricing import calculate_cost_usd
from .profiles import ModelProfile, match_model_profile
from .types import LLMDelta, LLMError, LLMResult, LLMToolCall, LLMUsage, validate_tool_call_ids

_ANTHROPIC_VERSION = "2023-06-01"
_THINKING_BUDGETS: dict[str, int] = {
    "low": 2048,
    "medium": 6144,
    "high": 16384,
}


def _convert_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not tools:
        return []
    out: list[dict[str, Any]] = []
    for item in tools:
        fn = item.get("function") if isinstance(item.get("function"), dict) else item
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        out.append(
            {
                "name": name,
                "description": str(fn.get("description") or ""),
                "input_schema": dict(fn.get("parameters") or {"type": "object", "properties": {}}),
            }
        )
    return out


def _convert_messages(
    messages: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    """Translate OpenAI-style projected messages to Anthropic (system, messages)."""
    sys_parts: list[str] = []
    converted: list[dict[str, Any]] = []

    def _append_msg(role: str, blocks: list[dict[str, Any]]) -> None:
        if not blocks:
            return
        if converted and converted[-1]["role"] == role:
            converted[-1]["content"].extend(blocks)
        else:
            converted.append({"role": role, "content": list(blocks)})

    for msg in messages:
        role = str(msg.get("role") or "user")
        if role == "system":
            text = str(msg.get("content") or "").strip()
            if text:
                sys_parts.append(text)
            continue

        if role == "user":
            text = str(msg.get("content") or "")
            _append_msg("user", [{"type": "text", "text": text}])
            continue

        if role == "assistant":
            blocks: list[dict[str, Any]] = []
            text = str(msg.get("content") or "")
            if text:
                blocks.append({"type": "text", "text": text})
            for idx, tc in enumerate(msg.get("tool_calls") or []):
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
                raw_args = fn.get("arguments") or "{}"
                if isinstance(raw_args, str):
                    try:
                        parsed_input = json.loads(raw_args)
                        if not isinstance(parsed_input, dict):
                            parsed_input = {"raw": raw_args}
                    except json.JSONDecodeError:
                        parsed_input = {"raw": raw_args}
                elif isinstance(raw_args, dict):
                    parsed_input = raw_args
                else:
                    parsed_input = {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(tc.get("id") or f"call_{idx}"),
                        "name": str(fn.get("name") or ""),
                        "input": parsed_input,
                    }
                )
            if not blocks:
                blocks.append({"type": "text", "text": ""})
            _append_msg("assistant", blocks)
            continue

        if role == "tool":
            call_id = str(msg.get("tool_call_id") or "")
            content = str(msg.get("content") or "")
            _append_msg(
                "user",
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": call_id,
                        "content": content,
                    }
                ],
            )

    return "\n\n".join(sys_parts), converted


def _extract_anthropic_usage(
    raw_usage: dict[str, Any] | None, model_id: str, profile: ModelProfile
) -> LLMUsage:
    if not raw_usage:
        return LLMUsage()
    input_tokens = int(raw_usage.get("input_tokens") or 0)
    cache_read = int(raw_usage.get("cache_read_input_tokens") or 0)
    cache_create = int(raw_usage.get("cache_creation_input_tokens") or 0)
    prompt_tokens = input_tokens + cache_read + cache_create
    completion_tokens = int(raw_usage.get("output_tokens") or 0)
    total_tokens = prompt_tokens + completion_tokens
    base = LLMUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cache_read,
        total_tokens=total_tokens,
    )
    cost = calculate_cost_usd(model_id, base, profile=profile)
    return LLMUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cache_read,
        total_tokens=total_tokens,
        cost_usd=cost,
    )


def _map_stop_reason(reason: str | None) -> str:
    if reason == "tool_use":
        return "tool_calls"
    if reason == "max_tokens":
        return "length"
    return "stop" if reason in (None, "end_turn", "stop_sequence") else reason


class AnthropicCompatibleAdapter:
    """Direct ``/v1/messages`` streaming adapter supporting Anthropic-compatible providers."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model_id: str,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 120.0,
        default_overrides: dict[str, Any] | None = None,
        profile: ModelProfile | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model_id = model_id
        self.profile = profile or match_model_profile(model_id)
        self.context_window = self.profile.context_window
        self._explicit_output_limit = profile.max_output_tokens if profile is not None else None
        self._external_client = client
        self._timeout_s = timeout_s
        self._default_overrides = dict(default_overrides or {})

    def _endpoint(self) -> str:
        if self.base_url.endswith("/messages"):
            return self.base_url
        if self.base_url.endswith("/v1"):
            return f"{self.base_url}/messages"
        return f"{self.base_url}/v1/messages"

    def _headers(self, *, stream: bool) -> dict[str, str]:
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": _ANTHROPIC_VERSION,
            "Content-Type": "application/json",
        }
        if stream:
            headers["Accept"] = "text/event-stream"
        return headers

    def _build_payload(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        stream: bool,
        overrides: dict[str, Any] | None,
        fallback_max_tokens: int | None = None,
    ) -> tuple[dict[str, Any], ModelProfile]:
        merged = {**self._default_overrides, **(overrides or {})}
        profile = self.profile
        system_prompt, anthropic_msgs = _convert_messages(messages)

        max_tokens, thinking_budget = self._output_limits(merged, fallback_max_tokens)
        payload: dict[str, Any] = {
            "model": self.model_id,
            "messages": anthropic_msgs,
            "max_tokens": max_tokens,
            "stream": stream,
        }
        if system_prompt:
            payload["system"] = system_prompt
        if thinking_budget >= 1024:
            payload["thinking"] = {"type": "enabled", "budget_tokens": thinking_budget}

        anth_tools = _convert_tools(tools)
        if anth_tools and profile.supports_tools:
            payload["tools"] = anth_tools
        return payload, profile

    def _output_limits(
        self, merged: dict[str, Any], fallback_max_tokens: int | None = None
    ) -> tuple[int, int]:
        profile = self.profile
        effort = str(merged.get("thinking_effort") or merged.get("reasoning_effort") or "").strip().lower()
        default = profile.default_request_output_tokens or 8192
        if effort == "high":
            default = profile.max_output_tokens
        max_tokens = min(
            profile.max_output_tokens,
            int(fallback_max_tokens or merged.get("max_tokens") or default),
        )
        budget = _THINKING_BUDGETS.get(effort, 0)
        if self._explicit_output_limit is not None:
            budget = min(budget, self._explicit_output_limit - 1)
        if budget >= 1024 and max_tokens <= budget:
            expanded = max(budget + 4096, min(profile.max_output_tokens, 32768))
            max_tokens = min(expanded, self._explicit_output_limit or expanded)
        return max_tokens, budget

    def request_output_limit(self, overrides: dict[str, Any]) -> int:
        return self._output_limits({**self._default_overrides, **overrides})[0]

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> AsyncIterator[LLMDelta]:
        payload, profile = self._build_payload(
            messages, tools=tools, stream=True, overrides=overrides
        )
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient(timeout=self._timeout_s)

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_slots: dict[int, dict[str, Any]] = {}
        open_blocks: dict[int, str] = {}
        seen_blocks: set[int] = set()
        stop_reason: str | None = None
        message_stopped = False
        semantic_started = False
        usage_acc: dict[str, Any] = {}
        response_model = self.model_id

        try:
            async with client.stream(
                "POST", self._endpoint(), headers=self._headers(stream=True), json=payload
            ) as resp:
                if resp.status_code >= 400:
                    raise await http_response_error(resp)

                async for line in resp.aiter_lines():
                    if not line or line.startswith(":") or not line.startswith("data:"):
                        continue
                    raw_data = line[5:].strip()
                    if raw_data == "[DONE]":
                        break
                    if not raw_data:
                        continue
                    try:
                        evt = json.loads(raw_data)
                    except json.JSONDecodeError as exc:
                        raise LLMError(
                            "Malformed Anthropic SSE JSON chunk", kind="incomplete_stream"
                        ) from exc
                    if not isinstance(evt, dict):
                        raise LLMError("Invalid Anthropic SSE chunk", kind="incomplete_stream")

                    ev_type = str(evt.get("type") or "")
                    if ev_type == "message_start":
                        msg = evt.get("message") or {}
                        if msg.get("model"):
                            response_model = str(msg["model"])
                        if isinstance(msg.get("usage"), dict):
                            usage_acc.update(msg["usage"])
                    elif ev_type == "content_block_start":
                        idx = evt.get("index")
                        if type(idx) is not int or idx < 0 or idx in seen_blocks or stop_reason:
                            raise LLMError("Invalid Anthropic block start", kind="incomplete_stream")
                        block = evt.get("content_block") or {}
                        if not isinstance(block, dict) or not block.get("type"):
                            raise LLMError("Invalid Anthropic block", kind="incomplete_stream")
                        block_type = str(block.get("type") or "")
                        open_blocks[idx] = block_type
                        seen_blocks.add(idx)
                        if block_type == "tool_use":
                            semantic_started = True
                            tool_slots[idx] = {
                                "id": str(block.get("id") or f"call_{idx}"),
                                "name": block.get("name"),
                                "input": block.get("input", {}),
                                "parts": [],
                            }
                            yield LLMDelta(tool_delta=True)
                        elif block_type == "text" and (text := str(block.get("text") or "")):
                            semantic_started = True
                            content_parts.append(text)
                            yield LLMDelta(content_delta=text)
                        elif block_type == "thinking" and (thinking := str(block.get("thinking") or "")):
                            semantic_started = True
                            reasoning_parts.append(thinking)
                            yield LLMDelta(reasoning_delta=thinking)
                        elif block_type == "redacted_thinking" or block_type.endswith("_tool_use"):
                            semantic_started = True
                    elif ev_type == "content_block_delta":
                        idx = evt.get("index")
                        if type(idx) is not int or idx not in open_blocks:
                            raise LLMError("Delta for unopened Anthropic block", kind="incomplete_stream")
                        delta = evt.get("delta") or {}
                        if not isinstance(delta, dict):
                            raise LLMError("Invalid Anthropic block delta", kind="incomplete_stream")
                        d_type = str(delta.get("type") or "")
                        if open_blocks[idx] == "tool_use" and d_type != "input_json_delta":
                            raise LLMError("Invalid Anthropic tool block delta", kind="incomplete_stream")
                        if d_type == "text_delta":
                            text = str(delta.get("text") or "")
                            if text:
                                semantic_started = True
                                content_parts.append(text)
                                yield LLMDelta(content_delta=text)
                        elif d_type == "thinking_delta":
                            thinking = str(delta.get("thinking") or "")
                            if thinking:
                                semantic_started = True
                                reasoning_parts.append(thinking)
                                yield LLMDelta(reasoning_delta=thinking)
                        elif d_type == "input_json_delta":
                            slot = tool_slots.get(idx)
                            if slot is not None:
                                partial = delta.get("partial_json")
                                if not isinstance(partial, str):
                                    raise LLMError(
                                        "Invalid Anthropic tool input delta", kind="incomplete_stream"
                                    )
                                slot["parts"].append(partial)
                    elif ev_type == "content_block_stop":
                        idx = evt.get("index")
                        if type(idx) is not int or idx not in open_blocks:
                            raise LLMError("Stop for unopened Anthropic block", kind="incomplete_stream")
                        del open_blocks[idx]
                    elif ev_type == "message_delta":
                        delta = evt.get("delta") or {}
                        if not isinstance(delta, dict):
                            raise LLMError("Invalid Anthropic message delta", kind="incomplete_stream")
                        reason = delta.get("stop_reason")
                        if isinstance(reason, str) and reason.strip():
                            if open_blocks:
                                raise LLMError(
                                    "Anthropic message_delta arrived before all blocks closed",
                                    kind="incomplete_stream",
                                )
                            stop_reason = reason
                        if isinstance(evt.get("usage"), dict):
                            usage_acc.update(evt["usage"])
                    elif ev_type == "message_stop":
                        message_stopped = True
                        break
                    elif ev_type == "error":
                        raise stream_error(evt.get("error") or evt)
        except LLMError as exc:
            exc.semantic_output_started |= semantic_started
            if usage_acc:
                exc.usage = _extract_anthropic_usage(usage_acc, response_model, profile)
            raise
        except (httpx.HTTPError, ConnectionError, SSRFBlockedError) as exc:
            error = transport_error(exc, started=semantic_started)
            if usage_acc:
                error.usage = _extract_anthropic_usage(usage_acc, response_model, profile)
            raise error from exc
        finally:
            if owns_client:
                await client.aclose()

        usage = _extract_anthropic_usage(usage_acc, response_model, profile) if usage_acc else None
        if stop_reason is None or not message_stopped or open_blocks:
            raise LLMError(
                "Anthropic stream ended without stop_reason, message_stop, or all blocks closed",
                kind="incomplete_stream",
                semantic_output_started=semantic_started,
                usage=usage,
            )

        content = "".join(content_parts)
        reasoning = "".join(reasoning_parts)
        finish_reason = _map_stop_reason(stop_reason)
        truncated = finish_reason == "length"
        tool_calls: list[LLMToolCall] = []
        for idx, slot in sorted(tool_slots.items()) if not truncated else ():
            parts = slot["parts"]
            initial_input = slot["input"]
            name = slot["name"]
            arguments = "".join(parts) if parts else json.dumps(initial_input, ensure_ascii=False)
            if (
                not isinstance(name, str)
                or not name.strip()
                or not isinstance(initial_input, dict)
                or (parts and initial_input)
                or not is_json_object(arguments)
            ):
                raise LLMError(
                    f"Anthropic tool block at index {idx} requires a name and complete JSON object input",
                    kind="incomplete_stream",
                    semantic_output_started=True,
                    usage=usage,
                )
            tool_calls.append(LLMToolCall(id=slot["id"], name=name, arguments=arguments))

        validate_tool_call_ids((call.id for call in tool_calls), usage=usage)
        if finish_reason == "tool_calls" and not tool_calls:
            raise LLMError(
                "Anthropic stream stopped for tool_use without a tool block",
                kind="incomplete_stream",
                semantic_output_started=semantic_started,
                usage=usage,
            )
        if truncated and not content.strip():
            raise LLMError(
                "Model stopped with finish_reason='length' and empty content "
                "(output token budget exhausted by thinking).",
                kind="length_exhausted",
                semantic_output_started=semantic_started,
                usage=usage,
            )

        result = LLMResult(
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            usage=usage or LLMUsage(),
            model=response_model,
        )
        yield LLMDelta(finish_reason=finish_reason, result=result)

    async def complete(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int = 2048,
        overrides: dict[str, Any] | None = None,
    ) -> LLMResult:
        payload, profile = self._build_payload(
            messages,
            tools=None,
            stream=False,
            overrides=overrides,
            fallback_max_tokens=max_tokens,
        )
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient(timeout=self._timeout_s)
        try:
            resp = await client.post(
                self._endpoint(),
                headers=self._headers(stream=False),
                json=payload,
            )
            if resp.status_code >= 400:
                raise await http_response_error(resp)
            data = resp.json()
        except (httpx.HTTPError, ConnectionError, SSRFBlockedError) as exc:
            raise transport_error(exc) from exc
        finally:
            if owns_client:
                await client.aclose()

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls: list[LLMToolCall] = []
        finish_reason = _map_stop_reason(data.get("stop_reason"))
        for idx, block in enumerate(data.get("content") or []):
            b_type = str(block.get("type") or "")
            if b_type == "text":
                content_parts.append(str(block.get("text") or ""))
            elif b_type == "thinking":
                reasoning_parts.append(str(block.get("thinking") or ""))
            elif b_type == "tool_use" and finish_reason != "length":
                tool_calls.append(
                    LLMToolCall(
                        id=str(block.get("id") or f"call_{idx}"),
                        name=str(block.get("name") or ""),
                        arguments=json.dumps(block.get("input") or {}, ensure_ascii=False),
                    )
                )

        content = "".join(content_parts)
        reasoning = "".join(reasoning_parts)
        response_model = str(data.get("model") or self.model_id)
        usage = _extract_anthropic_usage(data.get("usage"), response_model, profile)
        validate_tool_call_ids((call.id for call in tool_calls), usage=usage)
        if finish_reason == "length" and not content.strip():
            raise LLMError(
                "Model stopped with finish_reason='length' and empty content "
                "(output token budget exhausted).",
                kind="length_exhausted",
                usage=usage if data.get("usage") else None,
            )

        return LLMResult(
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            usage=usage,
            model=response_model,
        )
