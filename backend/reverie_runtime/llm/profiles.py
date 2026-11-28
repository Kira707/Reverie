"""Model capability profiles and cross-provider parameter sanitization."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

_PROFILES_PATH = Path(__file__).resolve().parent.parent / "data" / "model_profiles.json"


@dataclass(frozen=True, slots=True)
class ModelProfile:
    pattern: str
    context_window: int
    max_output_tokens: int
    supports_tools: bool
    supports_reasoning: bool
    token_limit_key: str
    unsupported_params: tuple[str, ...]
    input_per_1m_usd: float
    cached_input_per_1m_usd: float
    output_per_1m_usd: float

    @classmethod
    def from_dict(cls, raw: dict[str, Any], *, pattern: str = "default") -> ModelProfile:
        return cls(
            pattern=str(raw.get("pattern", pattern)),
            context_window=int(raw["context_window"]),
            max_output_tokens=int(raw["max_output_tokens"]),
            supports_tools=bool(raw.get("supports_tools", True)),
            supports_reasoning=bool(raw.get("supports_reasoning", False)),
            token_limit_key=str(raw.get("token_limit_key", "max_tokens")),
            unsupported_params=tuple(str(p) for p in raw.get("unsupported_params", [])),
            input_per_1m_usd=float(raw.get("input_per_1m_usd", 0.0)),
            cached_input_per_1m_usd=float(raw.get("cached_input_per_1m_usd", 0.0)),
            output_per_1m_usd=float(raw.get("output_per_1m_usd", 0.0)),
        )


@lru_cache(maxsize=1)
def load_model_profiles() -> tuple[ModelProfile, tuple[ModelProfile, ...]]:
    data = json.loads(_PROFILES_PATH.read_text(encoding="utf-8"))
    default_profile = ModelProfile.from_dict(data["default"], pattern="default")
    profiles = tuple(ModelProfile.from_dict(item) for item in data.get("profiles", []))
    return default_profile, profiles


def match_model_profile(model_id: str) -> ModelProfile:
    default_profile, profiles = load_model_profiles()
    lower = model_id.lower()
    for profile in profiles:
        if profile.pattern.lower() in lower:
            return profile
    return default_profile


class ParameterResolver:
    """Normalizes user overrides (renames token key, strips conflicting params)."""

    @staticmethod
    def resolve(
        model_id: str, overrides: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any], list[str], ModelProfile]:
        profile = match_model_profile(model_id)
        if not overrides:
            return {}, [], profile

        resolved: dict[str, Any] = {}
        warnings: list[str] = []
        unsupported = set(profile.unsupported_params)

        for key, value in overrides.items():
            if value is None:
                continue
            if key == "extra_body" and isinstance(value, dict):
                for ek, ev in value.items():
                    if ek in unsupported:
                        warnings.append(f"Stripped unsupported extra_body param '{ek}' for {model_id}")
                        continue
                    resolved[ek] = ev
                continue

            if key in ("max_tokens", "max_completion_tokens"):
                clamped = min(int(value), profile.max_output_tokens)
                if clamped != int(value):
                    warnings.append(
                        f"Clamped {key} from {value} to model max {profile.max_output_tokens}"
                    )
                target_key = profile.token_limit_key
                if target_key != key:
                    warnings.append(f"Mapped '{key}' -> '{target_key}' for {model_id}")
                resolved[target_key] = clamped
                continue

            if key in unsupported:
                warnings.append(f"Stripped unsupported param '{key}' for {model_id}")
                continue

            if key == "thinking_effort":
                effort = str(value).strip().lower()
                if effort in ("", "off", "none"):
                    continue
                if effort not in ("low", "medium", "high"):
                    warnings.append(f"Ignored unknown thinking_effort '{effort}'")
                    continue
                if not profile.supports_reasoning or "reasoning_effort" in unsupported:
                    warnings.append(
                        f"Stripped 'thinking_effort' (not supported by {model_id})"
                    )
                    continue
                resolved["reasoning_effort"] = effort
                continue

            if key == "reasoning_effort" and not profile.supports_reasoning:
                warnings.append(f"Stripped 'reasoning_effort' (not supported by {model_id})")
                continue

            resolved[key] = value

        return resolved, warnings, profile
