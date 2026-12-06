"""Workspace path containment (SSOT) and disk quota enforcement.

Pure standard-library module so reverie_runtime stays 100% self-contained
while backend/core/paths.py re-exports contained_path() directly.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import os
import re
import shutil
import stat
import tempfile
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from threading import Lock
from typing import BinaryIO, ParamSpec, TypeVar
from weakref import WeakValueDictionary

from ..protocols import DEFAULT_MAX_WORKSPACE_BYTES

ARTIFACT_RUNS = ".artifacts/.runs"
_INTERNAL = ".workspace-internal"
_quota_locks: WeakValueDictionary[Path, Lock] = WeakValueDictionary()
_quota_locks_guard = Lock()
_observed_writes: dict[Path, list[set[Path]]] = {}
_observed_writes_guard = Lock()
_held_locks: ContextVar[tuple[_ProjectLock, ...]] = ContextVar("project_write_locks", default=())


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


class WorkspaceVersionConflict(ValueError):
    """The target changed before a staged write could be published."""


def workspace_relative_path(raw_path: str) -> PurePosixPath:
    if not isinstance(raw_path, str):
        raise PathContainmentError("Path must be a string")
    if "\x00" in raw_path:
        raise PathContainmentError("Path contains illegal NUL byte")

    cleaned = raw_path.strip()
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
    if any(":" in part for part in posix_pure.parts):
        raise PathContainmentError(f"Path contains a forbidden colon: {raw_path!r}")
    return posix_pure


def contained_path(workspace_root: Path | str, raw_path: str) -> Path:
    """Resolve a relative path strictly within ``workspace_root``."""
    relative = workspace_relative_path(raw_path)
    root = Path(workspace_root).resolve()
    # Walk component by component to catch symlinks pointing outside root even when
    # the leaf file does not exist yet.
    cursor = root
    for part in relative.parts:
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


def open_contained_file(workspace_root: Path | str, raw_path: str) -> BinaryIO:
    """Open a contained regular file without following symlinks or junctions."""
    relative = workspace_relative_path(raw_path)
    if not relative.parts:
        raise IsADirectoryError(raw_path)
    root = Path(workspace_root).absolute()
    if os.name == "nt":
        from .windows_file import open_verified_file

        return open_verified_file(root, relative)
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        raise NotImplementedError("Safe workspace opens require no-follow directory handles")

    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = None
    try:
        directory = os.open(root, directory_flags)
        for part in relative.parts[:-1]:
            child = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(
            relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory,
        )
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("Path must be a regular file")
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise PathContainmentError("Workspace file path contains a symlink or non-directory") from exc
        raise
    finally:
        if directory is not None:
            os.close(directory)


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


class _ProjectLock:
    """Pair a thread mutex with a persistent lock file outside the writable project."""

    def __init__(self, root: Path, *, namespace: str = "write", key: str | None = None) -> None:
        internal = root.parent / _INTERNAL
        directory = contained_path(root.parent, _INTERNAL)
        if directory != internal or internal.is_symlink() or internal.is_junction():
            raise PathContainmentError("Workspace lock directory must not be redirected")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / f"{root.name}.{namespace}{'.' + key if key else ''}.lock"
        self.stream: BinaryIO | None = None
        self.task: asyncio.Task | None = None
        with _quota_locks_guard:
            self.thread_lock = _quota_locks.get(self.path)
            if self.thread_lock is None:
                self.thread_lock = Lock()
                _quota_locks[self.path] = self.thread_lock

    def acquire(self) -> bool:
        if not self.thread_lock.acquire(blocking=False):
            return False
        stream = None
        try:
            fd = os.open(
                self.path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_BINARY", 0), 0o600,
            )
            stream = os.fdopen(fd, "r+b")
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException as exc:
            if stream is not None:
                stream.close()
            self.thread_lock.release()
            if isinstance(exc, OSError) and stream is not None and exc.errno in (errno.EACCES, errno.EAGAIN):
                return False
            raise
        self.stream = stream
        return True

    def release(self) -> None:
        stream, self.stream = self.stream, None
        try:
            stream.close()  # Closing the only descriptor releases the OS lock.
        finally:
            self.thread_lock.release()


def _in_transaction(lock: _ProjectLock) -> bool:
    # Scoped async callers delegate their synchronous filesystem work via asyncio.to_thread.
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return any(
        other.path == lock.path and other.stream is not None and (task is None or task is other.task)
        for other in _held_locks.get()
    )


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
        return self._usage_bytes()

    def upload_budget(self) -> tuple[int, int]:
        sizes = self._file_sizes()
        used = largest = 0
        for size, links in sizes:
            used += size
            if links == 1:
                largest = max(largest, size)
        return self.max_bytes - used, largest

    def _usage_bytes(self, *, stop_after: int | None = None) -> int:
        total = 0
        for size, _ in self._file_sizes():
            total += size
            if stop_after is not None and total > stop_after:
                return total
        return total

    def _file_sizes(self):
        seen: set[tuple[int, int]] = set()
        for info in _workspace_file_stats(self.root):
            if info.st_ino and info.st_nlink > 1:
                key = (info.st_dev, info.st_ino)
                if key in seen:
                    continue
                seen.add(key)
            yield info.st_size, info.st_nlink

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
        lock = _ProjectLock(self.root)
        if _in_transaction(lock):
            yield
            return
        while not lock.acquire():
            time.sleep(0.02)
        token = _held_locks.set((*_held_locks.get(), lock))
        try:
            yield
        finally:
            _held_locks.reset(token)
            lock.release()

    @asynccontextmanager
    async def async_transaction(self):
        lock = _ProjectLock(self.root)
        if _in_transaction(lock):
            yield
            return
        while not lock.acquire():
            await asyncio.sleep(0.02)
        lock.task = asyncio.current_task()
        token = _held_locks.set((*_held_locks.get(), lock))
        try:
            yield
        finally:
            _held_locks.reset(token)
            lock.release()

    @asynccontextmanager
    async def parse_claim(self, key: str):
        lock = _ProjectLock(self.root, namespace="parse", key=key)
        while not lock.acquire():
            await asyncio.sleep(0.05)
        try:
            yield
        finally:
            lock.release()

    @contextmanager
    def observe_writes(self):
        """Exclude managed writes from legacy sandbox artifact detection."""
        paths: set[Path] = set()
        with _observed_writes_guard:
            _observed_writes.setdefault(self.root, []).append(paths)
        try:
            yield paths
        finally:
            with _observed_writes_guard:
                observers = _observed_writes[self.root]
                remaining = [observer for observer in observers if observer is not paths]
                if remaining:
                    _observed_writes[self.root] = remaining
                else:
                    del _observed_writes[self.root]

    def write_bytes(
        self, rel_path: str, data: bytes, *, create_only: bool = False, expected_sha256: str | None = None,
    ) -> None:
        self._write(rel_path, len(data), data, create_only=create_only, expected_sha256=expected_sha256)

    def write_stream(self, rel_path: str, size: int, stream: BinaryIO) -> None:
        """Publish a previously measured binary stream from its current position."""
        self._write(rel_path, size, stream)

    def require_within_quota(self) -> None:
        used = self._usage_bytes(stop_after=self.max_bytes)
        if used > self.max_bytes:
            raise WorkspaceQuotaError(
                f"Workspace disk quota exceeded: {used} > {self.max_bytes} bytes"
            )

    def _write(
        self, rel_path: str, size: int, data: bytes | BinaryIO, *, create_only: bool = False,
        expected_sha256: str | None = None,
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
            self.check_quota(size - (info.st_size if info is not None and info.st_nlink == 1 else 0))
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
                    if expected_sha256 is not None:
                        try:
                            with open_contained_file(self.root, rel_path) as current:
                                digest = hashlib.file_digest(current, "sha256").hexdigest()
                        except (OSError, ValueError) as exc:
                            raise WorkspaceVersionConflict(rel_path) from exc
                        if digest != expected_sha256 or self.resolve(rel_path) != target:
                            raise WorkspaceVersionConflict(rel_path)
                    if create_only:
                        os.link(temp_path, target)
                    else:
                        os.replace(temp_path, target)
                    with _observed_writes_guard:
                        for paths in _observed_writes.get(self.root, ()):
                            paths.add(target)
                finally:
                    temp.close()
                    temp_path.unlink(missing_ok=True)


# Existing adapters import this name for general workspace operations.
WorkspaceManager = WorkspaceQuotaManager


def _workspace_file_stats(root: Path):
    def inaccessible(exc: OSError) -> None:
        if isinstance(exc, (FileNotFoundError, NotADirectoryError)):
            return
        raise exc

    if hasattr(os, "fwalk"):
        for _, _, filenames, directory in os.fwalk(root, onerror=inaccessible, follow_symlinks=False):
            for name in filenames:
                try:
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if stat.S_ISREG(info.st_mode):
                        yield info
                except FileNotFoundError:
                    continue
    else:
        for parent, dirs, filenames in os.walk(root, onerror=inaccessible, followlinks=False):
            dirs[:] = [name for name in dirs if not (Path(parent) / name).is_junction()]
            for name in filenames:
                try:
                    info = (Path(parent) / name).lstat()
                    if stat.S_ISREG(info.st_mode):
                        yield info
                except FileNotFoundError:
                    continue


def _snapshot_workspace(root: Path, backup: Path) -> None:
    copies: dict[tuple[int, int], str] = {}

    def copy_file(source: str, target: str) -> str:
        info = os.stat(source, follow_symlinks=False)
        key = (info.st_dev, info.st_ino)
        if info.st_ino and info.st_nlink > 1:
            previous = copies.get(key)
            if previous is not None:
                os.link(previous, target)
                return target
            copies[key] = target
        return shutil.copy2(source, target)

    def reject_junctions(directory: str, names: list[str]) -> set[str]:
        # copytree follows Windows junctions even with symlinks=True.
        if any((Path(directory) / name).is_junction() for name in names):
            raise PathContainmentError("Workspace rollback cannot copy through junctions")
        return set()

    shutil.copytree(
        root, backup, symlinks=True, copy_function=copy_file,
        ignore=reject_junctions if os.name == "nt" else None,
    )


def _restore_workspace(root: Path, backup: Path) -> None:
    discarded = contained_path(backup.parent, "discarded")
    root.rename(discarded)
    try:
        backup.rename(root)
    except OSError:
        discarded.rename(root)
        raise


async def run_with_workspace_quota(
    quota: WorkspaceQuotaManager, execute: Callable[[], Awaitable[_T]],
) -> _T:
    """Watch writes while a sandbox runs and roll back the run on quota overflow."""
    async with quota.async_transaction():
        await run_workspace_operation(quota.require_within_quota)
        internal = contained_path(quota.root.parent, _INTERNAL)
        # Bubblewrap exposes only the project, so the process cannot modify the rollback copy.
        with tempfile.TemporaryDirectory(prefix="sandbox-", dir=internal) as temporary:
            backup = contained_path(temporary, "backup")
            await run_workspace_operation(_snapshot_workspace, quota.root, backup)

            async def verify() -> None:
                try:
                    await run_workspace_operation(quota.require_within_quota)
                except (OSError, RecursionError) as exc:
                    raise WorkspaceQuotaError("Workspace disk quota could not be verified") from exc

            async def monitor() -> None:
                while True:
                    await asyncio.sleep(0.01)
                    await verify()

            operation = asyncio.ensure_future(execute())
            watcher = asyncio.create_task(monitor())
            overflow: WorkspaceQuotaError | None = None

            async def finish() -> None:
                for task in (operation, watcher):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(operation, watcher, return_exceptions=True)
                try:
                    if overflow is not None:
                        raise overflow
                    await verify()
                except WorkspaceQuotaError:
                    await run_workspace_operation(_restore_workspace, quota.root, backup)
                    raise

            try:
                await asyncio.wait((operation, watcher), return_when=asyncio.FIRST_COMPLETED)
                if watcher.done():
                    watcher.result()
                return operation.result()
            except WorkspaceQuotaError as exc:
                overflow = exc
                raise
            finally:
                await finish_workspace_operation(asyncio.create_task(finish()))
