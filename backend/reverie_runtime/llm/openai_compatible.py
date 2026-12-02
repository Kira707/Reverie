"""Zero-SDK OpenAI-compatible streaming adapter built directly on httpx.AsyncClient."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from hashlib import sha256
from typing import Any

import httpx

from ..http_errors import SSRFBlockedError
from ._streaming import http_response_error, is_json_object, stream_error, transport_error
from .pricing import calculate_cost_usd
from .profiles import ModelProfile, ParameterResolver, match_model_profile
from .types import LLMDelta, LLMError, LLMResult, LLMToolCall, LLMUsage, validate_tool_call_ids


def _validate_tool_call(call: LLMToolCall, index: int) -> LLMToolCall:
    if not call.name.strip() or not is_json_object(call.arguments):
        raise LLMError(
            f"Tool call at index {index} requires a name and complete JSON object arguments",
            kind="invalid_tool_call",
            semantic_output_started=True,
        )
    return call


class ToolCallAccumulator:
    """Reassembles fragmented streaming tool_call deltas keyed by chunk ``index``."""

    def __init__(self) -> None:
        self._slots: dict[int, dict[str, Any]] = {}

    def feed(self, deltas: list[dict[str, Any]]) -> None:
        for item in deltas:
            try:
                idx = int(item.get("index", len(self._slots)))
            except (TypeError, ValueError, OverflowError) as exc:
                raise LLMError("Invalid tool call index", kind="invalid_tool_call") from exc
            if idx < 0:
                raise LLMError("Invalid tool call index", kind="invalid_tool_call")
            slot = self._slots.setdefault(
                idx, {"id": "", "name": "", "arguments": []}
            )
            if item.get("id"):
                slot["id"] = str(item["id"])
            fn = item.get("function")
            if isinstance(fn, dict):
                for key in ("name", "arguments"):
                    part = fn.get(key)
                    if part is None:
                        continue
                    if not isinstance(part, str):
                        raise LLMError(f"Invalid tool call {key}", kind="invalid_tool_call")
                    if key == "name":
                        slot["name"] += part
                    else:
                        slot["arguments"].append(part)

    def finalize(self) -> list[LLMToolCall]:
        calls: list[LLMToolCall] = []
        validate_tool_call_ids(slot["id"] or f"call_{idx}" for idx, slot in self._slots.items())
        for idx in sorted(self._slots):
            slot = self._slots[idx]
            # Deterministic fallback ID when a provider omits tool_call.id.
            call_id = slot["id"] or f"call_{idx}"
            call = LLMToolCall(
                id=call_id,
                name=slot["name"],
                arguments="".join(slot["arguments"]),
            )
            calls.append(_validate_tool_call(call, idx))
        return calls


def _extract_usage(raw_usage: dict[str, Any] | None, model_id: str, profile: ModelProfile) -> LLMUsage:
    if not raw_usage:
        return LLMUsage()
    prompt_tokens = int(raw_usage.get("prompt_tokens") or 0)
    completion_tokens = int(raw_usage.get("completion_tokens") or 0)
    total_tokens = int(raw_usage.get("total_tokens") or (prompt_tokens + completion_tokens))

    # Support OpenAI (prompt_tokens_details.cached_tokens) and DeepSeek (prompt_cache_hit_tokens).
    cached = 0
    details = raw_usage.get("prompt_tokens_details")
    if isinstance(details, dict) and details.get("cached_tokens") is not None:
        cached = int(details["cached_tokens"])
    elif raw_usage.get("prompt_cache_hit_tokens") is not None:
        cached = int(raw_usage["prompt_cache_hit_tokens"])

    base = LLMUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cached,
        total_tokens=total_tokens,
    )
    cost = calculate_cost_usd(model_id, base, profile=profile)
    return LLMUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cached,
        total_tokens=total_tokens,
        cost_usd=cost,
    )


class OpenAICompatibleAdapter:
    """Direct ``/chat/completions`` streaming adapter with cache usage & truncation guards."""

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
        provider_id: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model_id = model_id
        self.profile = profile or match_model_profile(model_id)
        self.context_window = self.profile.context_window
        lower_model = model_id.lower()
        self.reasoning_replay_source: str | None = None
        if "deepseek" in lower_model and (
            self.profile.supports_reasoning or "deepseek-v4" in lower_model or "deepseek-flash" in lower_model
        ):
            route = json.dumps([provider_id, self._endpoint(), model_id])
            self.reasoning_replay_source = sha256(route.encode("utf-8")).hexdigest()
        self._external_client = client
        self._timeout_s = timeout_s
        self._default_overrides = dict(default_overrides or {})

    def _endpoint(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }

    def _build_payload(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        stream: bool,
        overrides: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], ModelProfile]:
        merged = {**self._default_overrides, **(overrides or {})}
        resolved, _warnings, profile = ParameterResolver.resolve(
            self.model_id, merged, profile=self.profile
        )
        thinking = resolved.get("thinking")
        replay_reasoning = bool(
            self.reasoning_replay_source
            and tools
            and profile.supports_tools
            and not (isinstance(thinking, dict) and thinking.get("type") == "disabled")
        )
        wire_messages = [
            {key: value for key, value in message.items() if key != "reasoning_content"}
            if "reasoning_content" in message and (not replay_reasoning or message.get("role") != "assistant")
            else message
            for message in messages
        ]
        payload: dict[str, Any] = {
            "model": self.model_id,
            "messages": wire_messages,
            "stream": stream,
            **resolved,
        }
        if stream:
            payload["stream_options"] = {"include_usage": True}
        if tools and profile.supports_tools:
            payload["tools"] = tools
        return payload, profile

    def request_output_limit(self, overrides: dict[str, Any]) -> int:
        merged = {**self._default_overrides, **overrides}
        resolved, _, profile = ParameterResolver.resolve(self.model_id, merged, profile=self.profile)
        return int(resolved.get(profile.token_limit_key) or profile.max_output_tokens)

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
        acc = ToolCallAccumulator()
        finish_reason: str | None = None
        semantic_started = False
        raw_usage: dict[str, Any] | None = None
        response_model = self.model_id

        try:
            async with client.stream(
                "POST", self._endpoint(), headers=self._headers(), json=payload
            ) as resp:
                if resp.status_code >= 400:
                    raise await http_response_error(resp)

                async for line in resp.aiter_lines():
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    raw_data = line[5:].strip()
                    if raw_data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(raw_data)
                    except json.JSONDecodeError as exc:
                        raise LLMError(
                            "Malformed OpenAI SSE JSON chunk", kind="incomplete_stream"
                        ) from exc
                    if not isinstance(chunk, dict):
                        raise LLMError("Invalid OpenAI SSE chunk", kind="incomplete_stream")
                    if chunk.get("error") is not None:
                        raise stream_error(chunk["error"])

                    if chunk.get("model"):
                        response_model = str(chunk["model"])
                    if isinstance(chunk.get("usage"), dict):
                        raw_usage = chunk["usage"]

                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    if not isinstance(choices, list) or not isinstance(choices[0], dict):
                        raise LLMError("Invalid OpenAI SSE choices", kind="incomplete_stream")
                    choice = choices[0]
                    reason = choice.get("finish_reason")
                    if isinstance(reason, str) and reason.strip():
                        finish_reason = reason

                    delta = choice.get("delta") or {}
                    if not isinstance(delta, dict):
                        raise LLMError("Invalid OpenAI SSE delta", kind="incomplete_stream")
                    c_delta = str(delta.get("content") or "")
                    r_delta = str(
                        delta.get("reasoning_content") or delta.get("reasoning") or ""
                    )
                    tool_deltas = delta.get("tool_calls")
                    if c_delta or r_delta or tool_deltas:
                        semantic_started = True
                    if tool_deltas:
                        if not isinstance(tool_deltas, list) or not all(
                            isinstance(item, dict) for item in tool_deltas
                        ):
                            raise LLMError("Malformed tool call delta", kind="invalid_tool_call")
                        acc.feed(tool_deltas)

                    if c_delta:
                        content_parts.append(c_delta)
                    if r_delta:
                        reasoning_parts.append(r_delta)
                    if c_delta or r_delta or tool_deltas:
                        yield LLMDelta(
                            content_delta=c_delta, reasoning_delta=r_delta, tool_delta=bool(tool_deltas)
                        )
        except LLMError as exc:
            exc.semantic_output_started |= semantic_started
            if raw_usage:
                exc.usage = _extract_usage(raw_usage, response_model, profile)
            raise
        except (httpx.HTTPError, ConnectionError, SSRFBlockedError) as exc:
            error = transport_error(exc, started=semantic_started)
            if raw_usage:
                error.usage = _extract_usage(raw_usage, response_model, profile)
            raise error from exc
        finally:
            if owns_client:
                await client.aclose()

        usage = _extract_usage(raw_usage, response_model, profile) if raw_usage else None
        if finish_reason is None:
            raise LLMError(
                "OpenAI stream ended without finish_reason",
                kind="incomplete_stream",
                semantic_output_started=semantic_started,
                usage=usage,
            )

        content = "".join(content_parts)
        reasoning = "".join(reasoning_parts)
        truncated = finish_reason in ("length", "max_tokens")
        try:
            tool_calls = [] if truncated else acc.finalize()
        except LLMError as exc:
            exc.semantic_output_started |= semantic_started
            exc.usage = usage
            raise
        if finish_reason == "tool_calls" and not tool_calls:
            raise LLMError(
                "OpenAI stream finished with tool_calls but no calls",
                kind="invalid_tool_call",
                semantic_output_started=semantic_started,
                usage=usage,
            )

        # Reasoning-model empty content guard: surface truncation explicitly instead of silent empty text.
        if truncated and not content.strip():
            raise LLMError(
                f"Model stopped with finish_reason={finish_reason!r} and empty content "
                "(output token budget likely exhausted by reasoning_content); "
                "increase max_tokens or lower reasoning_effort.",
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
        merged = {**(overrides or {}), "max_tokens": max_tokens}
        payload, profile = self._build_payload(
            messages, tools=None, stream=False, overrides=merged
        )
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient(timeout=self._timeout_s)
        try:
            resp = await client.post(
                self._endpoint(),
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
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

        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        finish_reason = str(choice.get("finish_reason") or "stop")
        content = str(msg.get("content") or "")
        reasoning = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
        truncated = finish_reason in ("length", "max_tokens")
        raw_calls = [] if truncated else (msg.get("tool_calls") or [])
        tool_calls = []
        for i, tc in enumerate(raw_calls):
            function = tc.get("function") or {}
            name = function.get("name")
            arguments = function.get("arguments")
            call = LLMToolCall(
                id=str(tc.get("id") or f"call_{i}"),
                name=name if isinstance(name, str) else "",
                arguments=arguments if isinstance(arguments, str) else "",
            )
            tool_calls.append(_validate_tool_call(call, i))

        response_model = str(data.get("model") or self.model_id)
        usage = _extract_usage(data.get("usage"), response_model, profile)
        validate_tool_call_ids((call.id for call in tool_calls), usage=usage)
        if truncated and not content.strip():
            raise LLMError(
                f"Model stopped with finish_reason={finish_reason!r} and empty content "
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
