"""Tail-only, version-bound context for user-controlled persistent state."""

from dataclasses import dataclass, replace
from typing import Any

from ..events import CONTEXT_INJECTED, MANAGED_CONTEXT_SOURCES, TOOL_RESULT, SessionEvent, context_content_hash
from ..session.projection import _filter_rolled_back, covered_sequence, latest_compaction
from .skills import project_skill_document_path


@dataclass(frozen=True, slots=True)
class ManagedContext:
    source: str
    key: str
    content: str
    version: int | str
    scope: str | None = None

    def reference(self) -> dict[str, Any]:
        return {
            "source": self.source, "key": self.key, "version": self.version, "scope": self.scope,
            "content_hash": self.version if self.source == "workspace_instruction" else context_content_hash(self.content),
        }


def reconcile(log: list[SessionEvent], desired: list[ManagedContext]) -> list[tuple[str, dict]]:
    active = _filter_rolled_back(log)
    covered = covered_sequence(latest_compaction(active))
    visible = {
        (ev.data["source"], ev.data["key"]): ev.data for ev in active
        if ev.seq > covered and ev.type == CONTEXT_INJECTED
        and ev.data.get("source") in MANAGED_CONTEXT_SOURCES and ev.data.get("key")
    }
    current = {(item.source, item.key): item.reference() for item in desired}
    changes = [ref for key, ref in current.items() if visible.get(key) != ref]
    changes.extend(
        {**ref, "revoked": True}
        for key, ref in visible.items() if key not in current and not ref.get("revoked")
    )
    return [(CONTEXT_INJECTED, value) for value in changes]


def hydrate(
    log: list[SessionEvent], desired: list[ManagedContext], project_skills: dict[str, str] | None = None,
) -> list[SessionEvent]:
    """Resolve only live revisions. The immutable event stream contains no private memory body."""
    current = {(item.source, item.key): item for item in desired}
    hydrated = []
    for event in log:
        source, key = event.data.get("source"), event.data.get("key")
        if project_skills is not None:
            if event.type == CONTEXT_INJECTED and source == "skill":
                revision = event.data.get("project_skill_revision")
                if revision and project_skills.get(key) != revision:
                    continue
            if event.type == TOOL_RESULT and isinstance(source, dict):
                name = event.data.get("name")
                revision = source.get("project_skill_revision")
                if name == "load_skill" and revision and project_skills.get(source.get("name")) != revision:
                    hydrated.append(replace(event, data={
                        **event.data, "content": "[Workspace skill revision is no longer active.]",
                        "source": {"source_kind": "runtime"},
                    }))
                    continue
                saved_path = source.get("saved_path")
                saved_digest = source.get("saved_sha256")
                if (name == "web_fetch" and isinstance(saved_path, str) and saved_digest
                        and project_skill_document_path(saved_path) and project_skills.get(saved_path) != saved_digest):
                    hydrated.append(replace(event, data={
                        **event.data, "content": f"[Saved {saved_path}. The skill preview is no longer current.]",
                    }))
                    continue
        if event.type != CONTEXT_INJECTED or source not in MANAGED_CONTEXT_SOURCES or event.data.get("revoked"):
            hydrated.append(event)
            continue
        item = current.get((source, key))
        if item is not None and item.reference() == event.data:
            event = replace(event, data={**event.data, "content": item.content, "resolved": True})
        elif "resolved" in event.data:
            event = replace(event, data={key: value for key, value in event.data.items() if key != "resolved"})
        hydrated.append(event)
    return hydrated
