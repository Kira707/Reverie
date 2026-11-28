"""Tail-adjacent ContextInjectionEngine (PRE_TURN hook for Auto-Inject Skills & Lorebooks)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..events import CONTEXT_INJECTED
from ..session.projection import _filter_rolled_back
from .presets import LorebookEntry
from .skills import DEFAULT_SKILLS_DIR, SkillRecord, scan_skills

if TYPE_CHECKING:
    from ..context import RuntimeContext


def _matches_triggers(
    text: str,
    triggers: tuple[str, ...],
    *,
    case_sensitive: bool = False,
    is_regex: bool = False,
) -> bool:
    haystack = text if case_sensitive else text.lower()
    flags = 0 if case_sensitive else re.IGNORECASE
    for trig in triggers:
        if not trig:
            continue
        if is_regex:
            try:
                if re.search(trig, text, flags=flags):
                    return True
            except re.error:
                continue
        else:
            needle = trig if case_sensitive else trig.lower()
            if needle in haystack:
                return True
    return False


class ContextInjectionEngine:
    """Evaluates Auto-Inject Skills and Lorebook triggers in PRE_TURN for tail-only injection."""

    def __init__(
        self,
        *,
        skills_dir: Path | str | None = DEFAULT_SKILLS_DIR,
        skills: tuple[SkillRecord, ...] | list[SkillRecord] | None = None,
        lorebook_entries: tuple[LorebookEntry, ...] | list[LorebookEntry] = (),
        auto_inject_skills: bool = True,
        max_injections_per_turn: int = 8,
    ) -> None:
        self._skills_dir = Path(skills_dir) if skills_dir is not None else None
        self._resolved_skills = tuple(skills) if skills is not None else None
        self._lorebook = tuple(lorebook_entries)
        self._auto_inject_skills = auto_inject_skills
        self._max_per_turn = max(1, max_injections_per_turn)

    async def __call__(self, ctx: RuntimeContext, user_text: str) -> list[dict[str, Any]]:
        if not user_text.strip():
            return []

        # Deduplicate against already-active injections in the current session log.
        log = await ctx.store.read(ctx.session_id)
        active = _filter_rolled_back(log)
        already_injected: set[tuple[str, str]] = {
            (str(ev.data.get("source") or ""), str(ev.data.get("key") or ""))
            for ev in active
            if ev.type == CONTEXT_INJECTED
        }

        injections: list[dict[str, Any]] = []

        if self._auto_inject_skills:
            if self._resolved_skills is not None:
                candidate_skills = self._resolved_skills
            elif self._skills_dir is not None:
                candidate_skills = scan_skills(self._skills_dir).skills
            else:
                candidate_skills = ()

            for skill in candidate_skills:
                if skill.mode != "auto":
                    continue
                if ("skill", skill.name) in already_injected:
                    continue
                should_inject = (not skill.triggers) or _matches_triggers(user_text, skill.triggers)
                if should_inject:
                    injections.append(
                        {"source": "skill", "key": skill.name, "content": skill.body}
                    )
                    already_injected.add(("skill", skill.name))
                    if len(injections) >= self._max_per_turn:
                        return injections

        for entry in self._lorebook:
            if not entry.enabled or entry.injection_mode != "auto":
                continue
            if ("lorebook", entry.key) in already_injected:
                continue
            matched = entry.always_inject or _matches_triggers(
                user_text,
                entry.keywords,
                case_sensitive=entry.case_sensitive,
                is_regex=entry.is_regex,
            )
            if matched:
                injections.append(
                    {"source": "lorebook", "key": entry.key, "content": entry.content}
                )
                already_injected.add(("lorebook", entry.key))
                if len(injections) >= self._max_per_turn:
                    return injections

        return injections
