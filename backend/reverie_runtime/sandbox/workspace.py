"""Workspace path containment (SSOT) and disk quota enforcement.

Pure standard-library module so reverie_runtime stays 100% self-contained
while backend/core/paths.py re-exports contained_path() directly.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from threading import Lock, RLock
from typing import BinaryIO, ParamSpec, TypeVar
from weakref import WeakValueDictionary

from ..protocols import DEFAULT_MAX_WORKSPACE_BYTES

ARTIFACT_RUNS = ".artifacts/.runs"
_quota_locks: WeakValueDictionary[Path, RLock] = WeakValueDictionary()
_quota_locks_guard = Lock()
_observed_writes: dict[Path, list[set[Path]]] = {}


_P = ParamSpec("_P")
_T = TypeVar("_T")


async def finish_workspace_operation(operation: asyncio.Future[_T]) -> _T:
    """Keep waiting for filesystem work when cancellation cannot stop the worker."""
    try:
        return await asyncio.shield(operation)
    except asyncio.CancelledError:
        while not operation.done():
            try:
                await asyncio.shield(operation)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not operation.cancelled():
            operation.exception()
        raise


async def run_workspace_operation(function: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs) -> _T:
    return await finish_workspace_operation(asyncio.create_task(asyncio.to_thread(function, *args, **kwargs)))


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


def execution_directory(root: Path, execution_id: str) -> Path:
    if not isinstance(execution_id, str) or not re.fullmatch(r"[0-9a-f]{32}", execution_id):
        raise ValueError("Invalid sandbox execution_id")
    rel = f"{ARTIFACT_RUNS}/{execution_id}"
    directory = contained_path(root, rel)
    if directory != root.resolve() / rel:
        raise PathContainmentError("Sandbox staging directories cannot be symlinks")
    return directory


class WorkspaceQuotaError(ValueError):
    pass


@dataclass(slots=True)
class WorkspaceQuotaManager:
    """Filesystem helper bound to a single project workspace directory."""

    root: Path
    max_bytes: int = DEFAULT_MAX_WORKSPACE_BYTES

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
        for dirpath, dirnames, filenames in os.walk(self.root, followlinks=False):
            if Path(dirpath) == self.root / ".artifacts" and ".runs" in dirnames:
                dirnames.remove(".runs")
            for name in filenames:
                fp = os.path.join(dirpath, name)
                try:
                    info = os.lstat(fp)
                    if stat.S_ISREG(info.st_mode):
                        total += info.st_size
                except FileNotFoundError:
                    continue
        return total

    def check_quota(self, additional_bytes: int) -> None:
        if additional_bytes <= 0:
            return
        used = self.usage_bytes()
        if used + additional_bytes > self.max_bytes:
            raise WorkspaceQuotaError(
                f"Workspace disk quota exceeded: {used + additional_bytes} > {self.max_bytes} bytes"
            )

    @contextmanager
    def transaction(self):
        """Serialize quota checks and commits across callers sharing this project."""
        with _quota_locks_guard:
            lock = _quota_locks.get(self.root)
            if lock is None:
                lock = RLock()
                _quota_locks[self.root] = lock
        with lock:
            yield

    @contextmanager
    def observe_writes(self):
        """Exclude managed writes from legacy sandbox artifact detection."""
        paths: set[Path] = set()
        with self.transaction():
            _observed_writes.setdefault(self.root, []).append(paths)
        try:
            yield paths
        finally:
            with self.transaction():
                observers = _observed_writes[self.root]
                remaining = [observer for observer in observers if observer is not paths]
                if remaining:
                    _observed_writes[self.root] = remaining
                else:
                    del _observed_writes[self.root]

    def write_bytes(self, rel_path: str, data: bytes, *, create_only: bool = False) -> None:
        self._write(rel_path, len(data), data, create_only=create_only)

    def write_stream(self, rel_path: str, size: int, stream: BinaryIO) -> None:
        """Publish a previously measured binary stream from its current position."""
        self._write(rel_path, size, stream)

    def _write(
        self, rel_path: str, size: int, data: bytes | BinaryIO, *, create_only: bool = False
    ) -> None:
        with self.transaction():
            target = self.resolve(rel_path)
            if target == self.root or target.is_dir():
                raise IsADirectoryError(rel_path)
            if target.is_relative_to(self.root / ARTIFACT_RUNS):
                raise PathContainmentError("Sandbox staging is reserved for active executions")
            try:
                info = target.stat()
            except FileNotFoundError:
                info = None
            if info is not None and create_only:
                raise FileExistsError(rel_path)
            if info is not None and not stat.S_ISREG(info.st_mode):
                raise ValueError("Path must be a regular file")
            self.check_quota(size - (info.st_size if info is not None else 0))
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
                temp_path = Path(temp.name)
                try:
                    if isinstance(data, bytes):
                        temp.write(data)
                    else:
                        shutil.copyfileobj(data, temp, length=64 * 1024)
                        if temp.tell() != size:
                            raise ValueError("Staged stream size changed")
                    temp.close()
                    if info is not None:
                        temp_path.chmod(stat.S_IMODE(info.st_mode))
                    os.replace(temp_path, target)
                    for paths in _observed_writes.get(self.root, ()):
                        paths.add(target)
                finally:
                    temp.close()
                    temp_path.unlink(missing_ok=True)


# Existing adapters import this name for general workspace operations.
WorkspaceManager = WorkspaceQuotaManager
