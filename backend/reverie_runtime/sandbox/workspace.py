"""Workspace path containment (SSOT) and disk quota enforcement.

Pure standard-library module so reverie_runtime stays 100% self-contained
while backend/core/paths.py re-exports contained_path() directly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath


class PathContainmentError(ValueError):
    """Raised whenever a requested path attempts to escape the project workspace."""


def contained_path(workspace_root: Path | str, raw_path: str) -> Path:
    """Resolve a relative path strictly within ``workspace_root``.

    Security invariants:
    - Rejects NUL bytes, absolute paths (POSIX/Windows/UNC), drive prefixes, and ``..`` segments.
    - Resolves symlinks on existing ancestors/targets and guarantees the final target
      lies inside the resolved ``workspace_root``.
    """
    if not isinstance(raw_path, str):
        raise PathContainmentError("Path must be a string")
    if "\x00" in raw_path:
        raise PathContainmentError("Path contains illegal NUL byte")

    cleaned = raw_path.strip()
    if cleaned in ("", "."):
        return Path(workspace_root).resolve()

    # Reject POSIX absolute, Windows absolute/drive, and UNC paths regardless of host OS.
    if cleaned.startswith(("/", "\\")):
        raise PathContainmentError(f"Absolute paths are forbidden: {raw_path!r}")
    win_pure = PureWindowsPath(cleaned)
    if win_pure.drive or win_pure.is_absolute():
        raise PathContainmentError(f"Drive or absolute paths are forbidden: {raw_path!r}")
    posix_pure = PurePosixPath(cleaned.replace("\\", "/"))
    if posix_pure.is_absolute():
        raise PathContainmentError(f"Absolute paths are forbidden: {raw_path!r}")
    if any(part == ".." for part in posix_pure.parts):
        raise PathContainmentError(f"Parent traversal ('..') is forbidden: {raw_path!r}")

    root = Path(workspace_root).resolve()
    # Walk component by component to catch symlinks pointing outside root even when
    # the leaf file does not exist yet.
    cursor = root
    for part in posix_pure.parts:
        if part in ("", "."):
            continue
        cursor = cursor / part
        if cursor.is_symlink():
            resolved_link = cursor.resolve()
            if not resolved_link.is_relative_to(root):
                raise PathContainmentError(f"Symlink escapes workspace: {raw_path!r}")

    resolved = cursor.resolve()
    if not resolved.is_relative_to(root):
        raise PathContainmentError(f"Resolved path escapes workspace: {raw_path!r}")
    return resolved


@dataclass(slots=True)
class WorkspaceManager:
    """Filesystem helper bound to a single project workspace directory."""

    root: Path
    max_bytes: int = 512 * 1024 * 1024

    def __post_init__(self) -> None:
        self.root = Path(self.root).resolve()

    def ensure_exists(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        return self.root

    def resolve(self, raw_path: str) -> Path:
        return contained_path(self.root, raw_path)

    def relative(self, target: Path) -> str:
        rel = target.resolve().relative_to(self.root)
        return rel.as_posix()

    def usage_bytes(self) -> int:
        if not self.root.exists():
            return 0
        total = 0
        for dirpath, _dirnames, filenames in os.walk(self.root, followlinks=False):
            for name in filenames:
                fp = os.path.join(dirpath, name)
                try:
                    if not os.path.islink(fp):
                        total += os.path.getsize(fp)
                except OSError:
                    continue
        return total

    def check_quota(self, additional_bytes: int) -> None:
        if additional_bytes <= 0:
            return
        used = self.usage_bytes()
        if used + additional_bytes > self.max_bytes:
            raise ValueError(
                f"Workspace disk quota exceeded: {used + additional_bytes} > {self.max_bytes} bytes"
            )
