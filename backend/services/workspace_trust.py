"""Detect and review exact workspace instruction revisions."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from backend.reverie_runtime.context_engine.workspace_rules import WORKSPACE_RULE_FILES, workspace_rule_name
from backend.reverie_runtime.sandbox.workspace import open_contained_file
from backend.reverie_runtime.session.projection import estimate_tokens
from backend.schemas.projects import WorkspaceInstructionOut

TRUST = "workspace_trust"
PROVENANCE = "workspace_provenance"
AUTHORED = "workspace_authored_rules"
RESERVED = {TRUST, PROVENANCE, AUTHORED}
MAX_BYTES = 64 * 1024
TOKEN_BUDGET = 1150
_REMOTE = re.compile(r'^\s*\[\s*(?:remote\s+["\']|remote\.|include(?:if)?(?:\s|\]))', re.I | re.M)


@dataclass(frozen=True)
class WorkspaceInstruction:
    status: WorkspaceInstructionOut
    content: str = ""


def _read(root: Path, path: str) -> bytes | None:
    try:
        with open_contained_file(root, path) as stream:
            data = stream.read(MAX_BYTES + 1)
    except FileNotFoundError:
        # On some platforms safe opens also report component failures as missing.
        target = root / path
        if target.is_symlink() or target.is_junction():
            raise ValueError("Linked workspace instructions cannot be opened")
        return None
    if len(data) > MAX_BYTES:
        raise ValueError("Workspace instruction exceeds 64 KiB")
    return data


def _has_external_git(root: Path) -> bool:
    git = root / ".git"
    if git.is_symlink() or git.is_junction() or git.is_file():
        return True
    try:
        config = _read(root, ".git/config")
        return config is not None and bool(_REMOTE.search(config.decode("utf-8-sig")))
    except (ValueError, OSError):
        return True


def _bounded_text(text: str) -> str:
    if estimate_tokens(text) <= TOKEN_BUDGET:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_tokens(text[:mid]) <= TOKEN_BUDGET:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "\n[Workspace instructions truncated to the context budget.]"


def inspect_workspace(root: Path, settings: dict) -> WorkspaceInstruction:
    authored = settings.get(PROVENANCE) == "authored" and not _has_external_git(root)
    provenance = "authored" if authored else "external"
    trust = trust_settings(settings)
    for name in WORKSPACE_RULE_FILES:
        try:
            data = _read(root, name)
            if data is None:
                continue
            text = data.decode("utf-8-sig")
            if "\x00" in text:
                raise ValueError("Binary workspace instructions are unsupported")
        except (OSError, ValueError):
            return WorkspaceInstruction(WorkspaceInstructionOut(
                provenance=provenance, rel_path=name, state="unavailable",
            ))
        digest = hashlib.sha256(data).hexdigest()
        verified = trust.get("trusted") == {"rel_path": name, "content_hash": digest}
        hashes = settings.get(AUTHORED)
        original = authored and isinstance(hashes, dict) and hashes.get(name) == digest
        if trust.get("disabled"):
            state = "disabled"
        elif verified or original:
            state = "applied"
        else:
            state = "pending"
        return WorkspaceInstruction(
            WorkspaceInstructionOut(provenance=provenance, rel_path=name, content_hash=digest, state=state),
            _bounded_text(text) if state == "applied" else "",
        )
    return WorkspaceInstruction(WorkspaceInstructionOut(provenance=provenance, state="absent"))


def authored_rule(settings: dict, path: str, data: bytes) -> dict:
    if workspace_rule_name(path) is None:
        return settings
    return authored_rule_hash(settings, path, hashlib.sha256(data).hexdigest())


def authored_rule_hash(settings: dict, path: str, digest: str) -> dict:
    name = workspace_rule_name(path)
    if name is None:
        return settings
    previous = settings.get(AUTHORED)
    hashes = {**(previous if isinstance(previous, dict) else {}), name: digest}
    return {**settings, AUTHORED: hashes}


def imported_rule(settings: dict, path: str) -> dict:
    if workspace_rule_name(path) is None and not path.casefold().startswith(".git/"):
        return settings
    return {**settings, PROVENANCE: "external"}


def trust_settings(settings: dict) -> dict:
    value = settings.get(TRUST)
    return value if isinstance(value, dict) else {}
