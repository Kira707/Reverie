"""Zero-SDK OpenAI-compatible streaming adapter built directly on httpx.AsyncClient."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from .pricing import calculate_cost_usd
from .profiles import ModelProfile, ParameterResolver, match_model_profile
from .types import LLMDelta, LLMError, LLMResult, LLMToolCall, LLMUsage


class ToolCallAccumulator:
    """Reassembles fragmented streaming tool_call deltas keyed by chunk ``index``."""

    def __init__(self) -> None:
        self._slots: dict[int, dict[str, Any]] = {}

    def feed(self, deltas: list[dict[str, Any]]) -> None:
        for item in deltas:
            idx = int(item.get("index", len(self._slots)))
            slot = self._slots.setdefault(
                idx, {"id": "", "name": "", "arguments": []}
            )
            if item.get("id"):
                slot["id"] = str(item["id"])
            fn = item.get("function")
            if isinstance(fn, dict):
                if fn.get("name"):
                    slot["name"] += str(fn["name"])
                if fn.get("arguments"):
                    slot["arguments"].append(str(fn["arguments"]))

    def finalize(self) -> list[LLMToolCall]:
        calls: list[LLMToolCall] = []
        for idx in sorted(self._slots):
            slot = self._slots[idx]
            # Deterministic fallback ID when a provider omits tool_call.id.
            call_id = slot["id"] or f"call_{idx}"
            calls.append(
                LLMToolCall(
                    id=call_id,
                    name=slot["name"],
                    arguments="".join(slot["arguments"]),
                )
            )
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
        resolved, _warnings, profile = ParameterResolver.resolve(self.model_id, merged)
        payload: dict[str, Any] = {
            "model": self.model_id,
            "messages": messages,
            "stream": stream,
            **resolved,
        }
        if stream:
            payload["stream_options"] = {"include_usage": True}
        if tools and profile.supports_tools:
            payload["tools"] = tools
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
        acc = ToolCallAccumulator()
        finish_reason = "stop"
        raw_usage: dict[str, Any] | None = None
        response_model = self.model_id

        try:
            async with client.stream(
                "POST", self._endpoint(), headers=self._headers(), json=payload
            ) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")[:500]
                    raise LLMError(
                        f"Upstream LLM HTTP {resp.status_code}: {body}",
                        status_code=resp.status_code,
                    )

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
                        raise LLMError(f"Malformed SSE JSON chunk from upstream: {raw_data[:200]}") from exc

                    if chunk.get("model"):
                        response_model = str(chunk["model"])
                    if chunk.get("usage"):
                        raw_usage = chunk["usage"]

                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    if choice.get("finish_reason"):
                        finish_reason = str(choice["finish_reason"])

                    delta = choice.get("delta") or {}
                    c_delta = str(delta.get("content") or "")
                    r_delta = str(
                        delta.get("reasoning_content") or delta.get("reasoning") or ""
                    )
                    if delta.get("tool_calls"):
                        acc.feed(delta["tool_calls"])

                    if c_delta:
                        content_parts.append(c_delta)
                    if r_delta:
                        reasoning_parts.append(r_delta)
                    if c_delta or r_delta:
                        yield LLMDelta(content_delta=c_delta, reasoning_delta=r_delta)
        except httpx.HTTPError as exc:
            raise LLMError(f"Upstream LLM transport error: {exc}") from exc
        finally:
            if owns_client:
                await client.aclose()

        content = "".join(content_parts)
        reasoning = "".join(reasoning_parts)
        tool_calls = acc.finalize()

        # Reasoning-model empty content guard: surface truncation explicitly instead of silent empty text.
        if finish_reason == "length" and not content.strip() and not tool_calls:
            raise LLMError(
                "Model stopped with finish_reason='length' and empty content "
                "(output token budget likely exhausted by reasoning_content); "
                "increase max_tokens or lower reasoning_effort."
            )

        usage = _extract_usage(raw_usage, response_model, profile)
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

        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        finish_reason = str(choice.get("finish_reason") or "stop")
        content = str(msg.get("content") or "")
        reasoning = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
        raw_calls = msg.get("tool_calls") or []
        tool_calls = [
            LLMToolCall(
                id=str(tc.get("id") or f"call_{i}"),
                name=str((tc.get("function") or {}).get("name") or ""),
                arguments=str((tc.get("function") or {}).get("arguments") or "{}"),
            )
            for i, tc in enumerate(raw_calls)
        ]

        if finish_reason == "length" and not content.strip() and not tool_calls:
            raise LLMError(
                "Model stopped with finish_reason='length' and empty content "
                "(output token budget exhausted)."
            )

        response_model = str(data.get("model") or self.model_id)
        usage = _extract_usage(data.get("usage"), response_model, profile)
        return LLMResult(
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            usage=usage,
            model=response_model,
        )
