"""Zero-SDK Anthropic-compatible streaming adapter built directly on httpx.AsyncClient."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from .pricing import calculate_cost_usd
from .profiles import ModelProfile, match_model_profile
from .types import LLMDelta, LLMError, LLMResult, LLMToolCall, LLMUsage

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
    return "stop"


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
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model_id = model_id
        self._profile = match_model_profile(model_id)
        self.context_window = self._profile.context_window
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
        profile = match_model_profile(self.model_id)
        system_prompt, anthropic_msgs = _convert_messages(messages)

        # Anthropic /v1/messages requires max_tokens; use model default unless internally specified.
        max_tokens = int(
            fallback_max_tokens
            or merged.get("max_tokens")
            or min(8192, profile.max_output_tokens)
        )
        payload: dict[str, Any] = {
            "model": self.model_id,
            "messages": anthropic_msgs,
            "max_tokens": max_tokens,
            "stream": stream,
        }
        if system_prompt:
            payload["system"] = system_prompt

        effort = str(
            merged.get("thinking_effort") or merged.get("reasoning_effort") or ""
        ).strip().lower()
        if effort in _THINKING_BUDGETS:
            budget = _THINKING_BUDGETS[effort]
            payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
            # Anthropic requires max_tokens strictly greater than thinking.budget_tokens.
            if payload["max_tokens"] <= budget:
                payload["max_tokens"] = min(
                    max(budget + 4096, profile.max_output_tokens),
                    max(budget + 4096, 32768),
                )

        anth_tools = _convert_tools(tools)
        if anth_tools and profile.supports_tools:
            payload["tools"] = anth_tools
        return payload, profile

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
        finish_reason = "stop"
        usage_acc: dict[str, Any] = {}
        response_model = self.model_id

        try:
            async with client.stream(
                "POST", self._endpoint(), headers=self._headers(stream=True), json=payload
            ) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")[:500]
                    raise LLMError(
                        f"Upstream LLM HTTP {resp.status_code}: {body}",
                        status_code=resp.status_code,
                    )

                async for line in resp.aiter_lines():
                    if not line or line.startswith(":") or not line.startswith("data:"):
                        continue
                    raw_data = line[5:].strip()
                    if not raw_data or raw_data == "[DONE]":
                        break
                    try:
                        evt = json.loads(raw_data)
                    except json.JSONDecodeError as exc:
                        raise LLMError(
                            f"Malformed Anthropic SSE JSON chunk: {raw_data[:200]}"
                        ) from exc

                    ev_type = str(evt.get("type") or "")
                    if ev_type == "message_start":
                        msg = evt.get("message") or {}
                        if msg.get("model"):
                            response_model = str(msg["model"])
                        if isinstance(msg.get("usage"), dict):
                            usage_acc.update(msg["usage"])
                    elif ev_type == "content_block_start":
                        idx = int(evt.get("index") or 0)
                        block = evt.get("content_block") or {}
                        if block.get("type") == "tool_use":
                            init_input = block.get("input")
                            buf = (
                                [json.dumps(init_input, ensure_ascii=False)]
                                if isinstance(init_input, dict) and init_input
                                else []
                            )
                            tool_slots[idx] = {
                                "id": str(block.get("id") or f"call_{idx}"),
                                "name": str(block.get("name") or ""),
                                "parts": buf,
                            }
                    elif ev_type == "content_block_delta":
                        idx = int(evt.get("index") or 0)
                        delta = evt.get("delta") or {}
                        d_type = str(delta.get("type") or "")
                        if d_type == "text_delta":
                            text = str(delta.get("text") or "")
                            if text:
                                content_parts.append(text)
                                yield LLMDelta(content_delta=text)
                        elif d_type == "thinking_delta":
                            thinking = str(delta.get("thinking") or "")
                            if thinking:
                                reasoning_parts.append(thinking)
                                yield LLMDelta(reasoning_delta=thinking)
                        elif d_type == "input_json_delta":
                            slot = tool_slots.get(idx)
                            if slot is not None:
                                partial = str(delta.get("partial_json") or "")
                                if partial:
                                    slot["parts"].append(partial)
                    elif ev_type == "message_delta":
                        delta = evt.get("delta") or {}
                        if delta.get("stop_reason"):
                            finish_reason = _map_stop_reason(str(delta["stop_reason"]))
                        if isinstance(evt.get("usage"), dict):
                            usage_acc.update(evt["usage"])
                    elif ev_type == "error":
                        err = evt.get("error") or {}
                        raise LLMError(str(err.get("message") or evt))
        except httpx.HTTPError as exc:
            raise LLMError(f"Upstream LLM transport error: {exc}") from exc
        finally:
            if owns_client:
                await client.aclose()

        content = "".join(content_parts)
        reasoning = "".join(reasoning_parts)
        tool_calls = [
            LLMToolCall(
                id=slot["id"],
                name=slot["name"],
                arguments="".join(slot["parts"]) or "{}",
            )
            for _idx, slot in sorted(tool_slots.items())
        ]

        if finish_reason == "length" and not content.strip() and not tool_calls:
            raise LLMError(
                "Model stopped with finish_reason='length' and empty content "
                "(output token budget exhausted by thinking)."
            )

        usage = _extract_anthropic_usage(usage_acc or None, response_model, profile)
        result = LLMResult(
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            usage=usage,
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
                raise LLMError(
                    f"Upstream LLM HTTP {resp.status_code}: {resp.text[:500]}",
                    status_code=resp.status_code,
                )
            data = resp.json()
        except httpx.HTTPError as exc:
            raise LLMError(f"Upstream LLM transport error: {exc}") from exc
        finally:
            if owns_client:
                await client.aclose()

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls: list[LLMToolCall] = []
        for idx, block in enumerate(data.get("content") or []):
            b_type = str(block.get("type") or "")
            if b_type == "text":
                content_parts.append(str(block.get("text") or ""))
            elif b_type == "thinking":
                reasoning_parts.append(str(block.get("thinking") or ""))
            elif b_type == "tool_use":
                tool_calls.append(
                    LLMToolCall(
                        id=str(block.get("id") or f"call_{idx}"),
                        name=str(block.get("name") or ""),
                        arguments=json.dumps(block.get("input") or {}, ensure_ascii=False),
                    )
                )

        finish_reason = _map_stop_reason(data.get("stop_reason"))
        content = "".join(content_parts)
        reasoning = "".join(reasoning_parts)
        if finish_reason == "length" and not content.strip() and not tool_calls:
            raise LLMError(
                "Model stopped with finish_reason='length' and empty content "
                "(output token budget exhausted)."
            )

        response_model = str(data.get("model") or self.model_id)
        usage = _extract_anthropic_usage(data.get("usage"), response_model, profile)
        return LLMResult(
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            usage=usage,
            model=response_model,
        )
