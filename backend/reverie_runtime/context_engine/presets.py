"""Character Card V2, Prompt Preset, and Lorebook parsers sharing the same injection engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class LorebookEntry:
    key: str
    keywords: tuple[str, ...]
    content: str
    case_sensitive: bool = False
    is_regex: bool = False
    priority: int = 0
    enabled: bool = True
    injection_mode: str = "auto"  # "auto" | "pull"
    always_inject: bool = False


@dataclass(frozen=True, slots=True)
class CharacterCard:
    name: str
    description: str = ""
    personality: str = ""
    scenario: str = ""
    system_prompt: str = ""
    first_message: str = ""
    lorebook_entries: tuple[LorebookEntry, ...] = ()

    def render_static_block(self) -> str:
        parts = [f"## Character Persona: {self.name}"]
        if self.system_prompt:
            parts.append(self.system_prompt)
        if self.description:
            parts.append(f"### Description\n{self.description}")
        if self.personality:
            parts.append(f"### Personality\n{self.personality}")
        if self.scenario:
            parts.append(f"### Scenario\n{self.scenario}")
        return "\n\n".join(parts)


@dataclass(frozen=True, slots=True)
class PromptPreset:
    name: str
    system_prefix: str = ""
    model_overrides: dict[str, Any] = field(default_factory=dict)
    lorebook_entries: tuple[LorebookEntry, ...] = ()


def parse_lorebook_entries(payload: dict[str, Any] | list[dict[str, Any]]) -> tuple[LorebookEntry, ...]:
    """Parse Reverie Lorebook JSON (single entry or collection) or Character Card V2 entries."""
    raw_entries: Any
    if isinstance(payload, list):
        raw_entries = payload
    elif isinstance(payload, dict):
        if "entries" in payload or "items" in payload:
            raw_entries = payload.get("entries") or payload.get("items") or []
            if isinstance(raw_entries, dict):
                raw_entries = list(raw_entries.values())
        elif "content" in payload:
            # Single-entry lorebook record for fine-grained per-item control.
            raw_entries = [payload]
        else:
            raw_entries = []
    else:
        return ()

    parsed: list[LorebookEntry] = []
    for idx, item in enumerate(raw_entries):
        if not isinstance(item, dict):
            continue
        if item.get("enabled") is False:
            continue
        raw_keys = item.get("keys") or item.get("keywords") or []
        if isinstance(raw_keys, str):
            keywords = tuple(k.strip() for k in raw_keys.split(",") if k.strip())
        elif isinstance(raw_keys, list):
            keywords = tuple(str(k).strip() for k in raw_keys if str(k).strip())
        else:
            keywords = ()
        content = str(item.get("content") or "").strip()
        always_inject = bool(item.get("always_inject", False))
        injection_mode = str(item.get("injection_mode") or "auto").strip().lower()
        if injection_mode not in ("auto", "pull"):
            injection_mode = "auto"
        if not content:
            continue
        if not keywords and not always_inject and injection_mode == "auto":
            # Auto entry without explicit keywords behaves as always-inject once per session.
            always_inject = True
        entry_key = str(item.get("name") or item.get("comment") or item.get("id") or f"entry_{idx}")
        parsed.append(
            LorebookEntry(
                key=entry_key,
                keywords=keywords,
                content=content,
                case_sensitive=bool(item.get("case_sensitive", False)),
                is_regex=bool(item.get("is_regex", False)),
                priority=int(item.get("priority") or item.get("insertion_order") or 0),
                enabled=True,
                injection_mode=injection_mode,
                always_inject=always_inject,
            )
        )

    parsed.sort(key=lambda e: (-e.priority, e.key))
    return tuple(parsed)


def parse_character_card_v2(payload: dict[str, Any]) -> CharacterCard:
    """Compatible with both flat payloads and spec ``chara_card_v2`` (nested ``data`` object)."""
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    name = str(data.get("name") or "Unnamed Character").strip()
    char_book = data.get("character_book")
    lore = parse_lorebook_entries(char_book) if isinstance(char_book, (dict, list)) else ()
    return CharacterCard(
        name=name,
        description=str(data.get("description") or "").strip(),
        personality=str(data.get("personality") or "").strip(),
        scenario=str(data.get("scenario") or "").strip(),
        system_prompt=str(data.get("system_prompt") or "").strip(),
        first_message=str(data.get("first_mes") or data.get("first_message") or "").strip(),
        lorebook_entries=lore,
    )


def parse_prompt_preset(payload: dict[str, Any], *, fallback_name: str = "Preset") -> PromptPreset:
    name = str(payload.get("name") or fallback_name).strip()
    system_prefix = str(payload.get("system_prefix") or payload.get("system_prompt") or "").strip()
    overrides = payload.get("model_overrides")
    lore_raw = payload.get("lorebook") or payload.get("entries")
    lore = parse_lorebook_entries(lore_raw) if isinstance(lore_raw, (dict, list)) else ()
    return PromptPreset(
        name=name,
        system_prefix=system_prefix,
        model_overrides=dict(overrides) if isinstance(overrides, dict) else {},
        lorebook_entries=lore,
    )
