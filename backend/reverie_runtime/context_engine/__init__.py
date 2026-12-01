"""Isomorphic dynamic context injection engine (Skills, Character Cards, Presets, Lorebooks)."""

from __future__ import annotations

from .injector import ContextInjectionEngine
from .presets import (
    CharacterCard,
    LorebookEntry,
    PromptPreset,
    parse_character_card_v2,
    parse_lorebook_entries,
    parse_prompt_preset,
)
from .skills import (
    DEFAULT_SKILLS_DIR,
    SkillDiagnostic,
    SkillRecord,
    SkillScanResult,
    build_l1_catalogue,
    scan_skills,
    read_skill_resource,
)

__all__ = [
    "CharacterCard",
    "ContextInjectionEngine",
    "DEFAULT_SKILLS_DIR",
    "LorebookEntry",
    "PromptPreset",
    "SkillDiagnostic",
    "SkillRecord",
    "SkillScanResult",
    "build_l1_catalogue",
    "parse_character_card_v2",
    "parse_lorebook_entries",
    "parse_prompt_preset",
    "scan_skills",
    "read_skill_resource",
]
