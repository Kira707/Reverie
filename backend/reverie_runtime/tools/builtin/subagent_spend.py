"""Hold a payable reservation for each active child model request."""

import json
from contextlib import asynccontextmanager
from decimal import Decimal, ROUND_CEILING

from ...llm.profiles import match_model_profile
from ...llm.types import LLMError, LLMQuotaExceeded

_LEDGER_UNIT = Decimal("0.000001")
_MILLION = Decimal(1_000_000)
_CHILD_OUTPUT_TOKENS = 1024


class SubagentGoalBudgetExceeded(LLMError):
    def __init__(self) -> None:
        super().__init__("Remaining Goal cost budget cannot cover the subagent model requests.",
                         kind="subagent_goal_budget")


class SubagentSpend:
    def __init__(self, model, parent_overrides, account: Decimal | None, goal: Decimal | None) -> None:
        self.account = account
        self.goal = goal
        self.account_used = self.goal_used = Decimal(0)
        self.pending: dict[str, Decimal] = {}
        self.profile = getattr(model, "profile", None) or match_model_profile(model.model_id)
        self.overrides = {
            **parent_overrides, "thinking_effort": "off", "reasoning_effort": None,
            "max_tokens": _CHILD_OUTPUT_TOKENS, "max_completion_tokens": _CHILD_OUTPUT_TOKENS,
        }
        # Anthropic reads max_tokens, and OpenAI-compatible adapters map both names to their wire key.
        limit = getattr(model, "request_output_limit", None)
        self.output_tokens = (limit(self.overrides) if limit else
                              min(self.profile.max_output_tokens, _CHILD_OUTPUT_TOKENS))

    def quote(self, messages: list[dict], tools: list[dict]) -> Decimal:
        # A UTF-8 byte bound avoids depending on a tokenization heuristic for arbitrary tool text.
        # Allow provider template overhead in addition to the JSON wire data.
        prompt = len(json.dumps([messages, tools], ensure_ascii=False).encode("utf-8"))
        prompt += 512 + 16 * (len(messages) + len(tools))
        input_price = max(self.profile.input_per_1m_usd, self.profile.cached_input_per_1m_usd)
        cost = (prompt * Decimal(str(input_price))
                + self.output_tokens * Decimal(str(self.profile.output_per_1m_usd))) / _MILLION
        return cost.quantize(_LEDGER_UNIT, rounding=ROUND_CEILING)

    def _check(self, amount: Decimal) -> None:
        if self.account is not None and (self.account_used >= self.account or self.account_used + amount > self.account):
            raise LLMQuotaExceeded("Remaining platform quota cannot cover the subagent model requests.")
        if self.goal is not None and (self.goal_used >= self.goal or self.goal_used + amount > self.goal):
            raise SubagentGoalBudgetExceeded()

    def reserve_first(self, quotes: dict[str, Decimal]) -> None:
        self._check(sum(quotes.values(), Decimal(0)))
        self.pending.update(quotes)

    def reserve_wave(self, quotes: dict[str, Decimal]) -> str | None:
        """Reserve the whole wave, or return the first affordable branch for serial execution."""
        try:
            self.reserve_first(quotes)
        except (LLMQuotaExceeded, SubagentGoalBudgetExceeded):
            if len(quotes) > 1:
                for call_id, quote in quotes.items():
                    try:
                        self.reserve_first({call_id: quote})
                    except (LLMQuotaExceeded, SubagentGoalBudgetExceeded):
                        continue
                    return call_id
            raise
        return None

    @asynccontextmanager
    async def request(self, call_id: str, messages: list[dict], tools: list[dict]):
        # Reservation and settlement have no await points and run on the owning event loop.
        self.pending.pop(call_id, None)
        quote = self.quote(messages, tools)
        self._check(sum(self.pending.values(), quote))
        self.pending[call_id] = quote
        try:
            yield
        finally:
            self.pending.pop(call_id, None)

    def settle(self, call_id: str, usage: dict) -> None:
        cost = Decimal(str(usage.get("cost_usd") or 0))
        self.account_used += cost.quantize(_LEDGER_UNIT)
        self.goal_used += cost
        self.release(call_id)

    def release(self, call_id: str) -> None:
        self.pending.pop(call_id, None)
