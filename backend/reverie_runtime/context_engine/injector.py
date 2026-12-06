"""Tail-adjacent ContextInjectionEngine (PRE_TURN hook for Auto-Inject Skills & Lorebooks)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..events import CONTEXT_INJECTED, context_content_hash, make_context_injected_data
from ..session.projection import _filter_rolled_back, covered_sequence, latest_compaction, read_context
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
        tail_skill_catalogue: str | None = None,
    ) -> None:
        self._skills_dir = Path(skills_dir) if skills_dir is not None else None
        self._resolved_skills = tuple(skills) if skills is not None else None
        self._lorebook = tuple(lorebook_entries)
        self._auto_inject_skills = auto_inject_skills
        self._max_per_turn = max(1, max_injections_per_turn)
        self._tail_skill_catalogue = tail_skill_catalogue

    async def __call__(self, ctx: RuntimeContext, user_text: str) -> list[dict[str, Any]]:
        active = _filter_rolled_back(await read_context(ctx.store, ctx.session_id))
        covered = covered_sequence(latest_compaction(active))
        visible = {
            (ev.data.get("source"), ev.data.get("key")): ev.data
            for ev in active
            if ev.type == CONTEXT_INJECTED and ev.seq > covered
        }

        if not self._auto_inject_skills:
            skills = ()
        elif self._resolved_skills is not None:
            skills = self._resolved_skills
        elif self._skills_dir is not None:
            skills = scan_skills(self._skills_dir).skills
        else:
            skills = ()

        candidates = {
            ("skill", skill.name): (
                skill.body,
                not skill.triggers or _matches_triggers(user_text, skill.triggers),
            )
            for skill in skills
            if skill.mode == "auto"
        }
        project_revisions = {skill.name: skill.revision for skill in skills if skill.revision}
        candidates.update({
            ("lorebook", entry.key): (
                entry.content,
                entry.always_inject or _matches_triggers(
                    user_text, entry.keywords,
                    case_sensitive=entry.case_sensitive, is_regex=entry.is_regex,
                ),
            )
            for entry in self._lorebook
            if entry.enabled and entry.injection_mode == "auto"
        })

        injections = [
            make_context_injected_data(source, key, "", revoked=True)
            for (source, key), payload in visible.items()
            if source in ("skill", "lorebook") and key
            and (source, key) not in candidates and not payload.get("revoked")
        ]
        catalogue = visible.get(("skill_catalogue", "effective"))
        if self._tail_skill_catalogue is not None:
            content = "Use this current skill catalogue for new loads. It supersedes the static index.\n" + self._tail_skill_catalogue
            if catalogue is None or catalogue.get("content_hash") != context_content_hash(content):
                injections.append(make_context_injected_data("skill_catalogue", "effective", content))
        elif catalogue and not catalogue.get("revoked"):
            injections.append(make_context_injected_data("skill_catalogue", "effective", "", revoked=True))
        added = 0
        for (source, key), (content, matched) in candidates.items():
            previous = visible.get((source, key), {})
            was_active = bool(previous) and not previous.get("revoked")
            if not was_active and (not user_text.strip() or not matched):
                continue
            previous_hash = previous.get("content_hash") or context_content_hash(
                str(previous.get("content") or "")
            )
            project_revision = project_revisions.get(key) if source == "skill" else None
            if (was_active and previous_hash == context_content_hash(content)
                    and previous.get("project_skill_revision") == project_revision):
                continue
            injections.append(make_context_injected_data(source, key, content))
            if project_revision:
                injections[-1]["project_skill_revision"] = project_revision
            added += 1
            if added >= self._max_per_turn:
                break
        return injections
