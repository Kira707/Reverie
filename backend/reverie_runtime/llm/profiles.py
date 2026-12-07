"""Model capability profiles and cross-provider parameter sanitization."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

_PROFILES_PATH = Path(__file__).resolve().parent.parent / "data" / "model_profiles.json"
_TOKEN_CAPABILITIES = (
    "context_window",
    "max_output_tokens",
    "auto_compact_soft_tokens",
    "auto_compact_target_tokens",
    "default_request_output_tokens",
)
DEFAULT_AUTO_COMPACT_THRESHOLD = 0.80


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
    auto_compact_soft_tokens: int | None = None
    auto_compact_target_tokens: int | None = None
    default_request_output_tokens: int | None = None

    def with_capabilities(self, overrides: Mapping[str, Any] | None) -> ModelProfile:
        if not overrides:
            return self
        tokens = {
            key: int(overrides[key])
            for key in _TOKEN_CAPABILITIES
            if overrides.get(key) is not None
        }
        if any(value <= 0 for value in tokens.values()):
            raise ValueError("Model token capabilities must be positive")
        if "max_output_tokens" in tokens and self.default_request_output_tokens is None:
            tokens.setdefault(
                "default_request_output_tokens",
                min(self.max_output_tokens, tokens["max_output_tokens"]),
            )
        profile = replace(self, **tokens)
        soft = profile.auto_compact_soft_tokens
        if soft is not None:
            soft = min(soft, profile.context_window)
            target = profile.auto_compact_target_tokens
            if target is None or target >= soft:
                target = max(1, soft * 3 // 4)
            profile = replace(profile, auto_compact_soft_tokens=soft, auto_compact_target_tokens=target)
        return profile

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
            **{
                key: int(raw[key])
                for key in _TOKEN_CAPABILITIES[2:]
                if raw.get(key) is not None
            },
        )


@lru_cache(maxsize=1)
def load_model_profiles() -> tuple[ModelProfile, tuple[ModelProfile, ...]]:
    data = json.loads(_PROFILES_PATH.read_text(encoding="utf-8"))
    default_profile = ModelProfile.from_dict(data["default"], pattern="default")
    profiles = tuple(ModelProfile.from_dict(item) for item in data.get("profiles", []))
    return default_profile, profiles


def match_model_profile(
    model_id: str, capabilities: Mapping[str, Any] | None = None
) -> ModelProfile:
    default_profile, profiles = load_model_profiles()
    lower = model_id.lower()
    for profile in profiles:
        if profile.pattern.lower() in lower:
            return profile.with_capabilities(capabilities)
    return default_profile.with_capabilities(capabilities)


class ParameterResolver:
    """Normalizes user overrides (renames token key, strips conflicting params)."""

    @staticmethod
    def resolve(
        model_id: str, overrides: dict[str, Any] | None = None, *, profile: ModelProfile | None = None
    ) -> tuple[dict[str, Any], list[str], ModelProfile]:
        profile = profile or match_model_profile(model_id)
        resolved: dict[str, Any] = {}
        warnings: list[str] = []
        unsupported = set(profile.unsupported_params)

        for key, value in (overrides or {}).items():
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

        if str(resolved.get("reasoning_effort", "")).strip().lower() == "high":
            resolved.setdefault(profile.token_limit_key, profile.max_output_tokens)
        elif profile.default_request_output_tokens is not None:
            resolved.setdefault(
                profile.token_limit_key,
                min(profile.default_request_output_tokens, profile.max_output_tokens),
            )
        return resolved, warnings, profile
