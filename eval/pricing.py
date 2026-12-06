"""Exact dual-currency (CNY & USD) cost accounting for offline benchmark runs."""

from __future__ import annotations

from dataclasses import dataclass

from backend.reverie_runtime.llm.pricing import calculate_cost_usd
from backend.reverie_runtime.llm.types import LLMUsage

CNY_PER_USD = 7.2


@dataclass(frozen=True, slots=True)
class EvalPricingRate:
    model_pattern: str
    currency: str
    input_per_1m_cny: float
    cached_input_per_1m_cny: float
    output_per_1m_cny: float
    cny_per_usd: float = CNY_PER_USD

    def to_dict(self) -> dict[str, object]:
        return {
            "model_pattern": self.model_pattern,
            "currency": self.currency,
            "input_per_1m_cny": self.input_per_1m_cny,
            "cached_input_per_1m_cny": self.cached_input_per_1m_cny,
            "output_per_1m_cny": self.output_per_1m_cny,
            "cny_per_usd": self.cny_per_usd,
        }


# Official off-peak API pricing for deepseek-v4.1-flash (AGENTS.md Section 5).
DEEPSEEK_V41_FLASH_RATE = EvalPricingRate(
    model_pattern="deepseek-v4.1-flash",
    currency="CNY",
    input_per_1m_cny=1.00,
    cached_input_per_1m_cny=0.02,
    output_per_1m_cny=4.00,
)


def compute_eval_cost(
    model_id: str,
    *,
    prompt_tokens: int,
    cached_tokens: int,
    completion_tokens: int,
) -> tuple[float, float, EvalPricingRate]:
    """Return ``(cost_cny, cost_usd, rate)`` honoring exact CNY off-peak rates for deepseek-v4.1-flash."""
    cached = max(0, min(cached_tokens, prompt_tokens))
    uncached = max(0, prompt_tokens - cached)
    completion = max(0, completion_tokens)

    if "deepseek-v4.1-flash" in model_id.lower() or "deepseek-flash" in model_id.lower():
        rate = DEEPSEEK_V41_FLASH_RATE
        cost_cny = (
            (uncached / 1_000_000.0) * rate.input_per_1m_cny
            + (cached / 1_000_000.0) * rate.cached_input_per_1m_cny
            + (completion / 1_000_000.0) * rate.output_per_1m_cny
        )
        cost_usd = cost_cny / rate.cny_per_usd
        return round(cost_cny, 8), round(cost_usd, 8), rate

    usage = LLMUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cached_tokens,
        total_tokens=prompt_tokens + completion_tokens,
    )
    cost_usd = calculate_cost_usd(model_id, usage)
    cost_cny = cost_usd * CNY_PER_USD
    fallback_rate = EvalPricingRate(
        model_pattern=model_id,
        currency="USD",
        input_per_1m_cny=round(0.0, 4),
        cached_input_per_1m_cny=round(0.0, 4),
        output_per_1m_cny=round(0.0, 4),
    )
    return round(cost_cny, 8), round(cost_usd, 8), fallback_rate
