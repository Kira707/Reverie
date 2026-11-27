"""Exact USD cost calculation accounting for provider Prefix Cache discounts."""

from __future__ import annotations

from .profiles import ModelProfile, match_model_profile
from .types import LLMUsage


def calculate_cost_usd(
    model_id: str,
    usage: LLMUsage,
    *,
    profile: ModelProfile | None = None,
) -> float:
    prof = profile or match_model_profile(model_id)
    cached = max(0, min(usage.cached_tokens, usage.prompt_tokens))
    uncached_prompt = max(0, usage.prompt_tokens - cached)
    completion = max(0, usage.completion_tokens)

    cost = (
        (uncached_prompt / 1_000_000.0) * prof.input_per_1m_usd
        + (cached / 1_000_000.0) * prof.cached_input_per_1m_usd
        + (completion / 1_000_000.0) * prof.output_per_1m_usd
    )
    return round(cost, 8)
