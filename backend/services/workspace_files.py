"""Shared workspace file versions, preview classification, and companion catalog."""

from __future__ import annotations

import asyncio
import codecs
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, ParamSpec, TypeVar

from backend.core.paths import PathContainmentError, WorkspaceQuotaManager, contained_path
from backend.schemas.projects import ParseStatus, PreviewKind

CATALOG_PATH = ".parsed/catalog.json"
PARSABLE_EXTENSIONS = frozenset({".pdf", ".docx"})
EDIT_BYTES = 2 * 1024 * 1024
PREVIEW_BYTES = 256 * 1024
FILE_BLOCK_BYTES = 64 * 1024
_TEXT_KINDS: dict[str, PreviewKind] = {
    ".md": "markdown", ".markdown": "markdown", ".csv": "csv",
    ".htm": "html", ".html": "html",
}
_IMAGE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp",
}
_BINARY_SUFFIXES = PARSABLE_EXTENSIONS | frozenset({
    ".doc", ".docm", ".xls", ".xlsx", ".xlsm", ".ppt", ".pptx", ".odt",
    ".zip", ".gz", ".7z", ".rar", ".tar", ".exe", ".dll", ".bin",
    ".bmp", ".tif", ".tiff", ".ico", ".avif", ".heic", ".svg", ".svgz",
    ".mp3", ".mp4", ".wav", ".webm", ".mov", ".woff", ".woff2",
}) | _IMAGE_TYPES.keys()
_BINARY_CONTROLS = re.compile(rb"[\x00-\x08\x0b\x0e-\x1f\x7f]")
_P = ParamSpec("_P")
_T = TypeVar("_T")
_logger = logging.getLogger(__name__)


class WorkspaceChanges:
    """Retain replaced files until the associated database change commits."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.committed = False
        self._staging: Path | None = None
        self._undo: list[Callable[[], None]] = []

    def _backup_path(self) -> Path:
        if self._staging is None:
            staging = contained_path(self.root.parent, f".workspace-change-{uuid.uuid4().hex}")
            staging.mkdir(mode=0o700)
            self._staging = staging
        return contained_path(self._staging, str(len(self._undo)))

    def _check_path(self, path: Path) -> None:
        if contained_path(self.root, path.relative_to(self.root).as_posix()) != path:
            raise PathContainmentError("Workspace path changed during mutation")

    def preserve_file(self, path: Path) -> None:
        self._check_path(path)
        if path.exists():
            if not path.is_file():
                raise IsADirectoryError(path)
            backup = self._backup_path()
            try:
                os.link(path, backup)
            except OSError:
                shutil.copy2(path, backup)

            def restore() -> None:
                if not path.exists() or not backup.samefile(path):
                    os.replace(backup, path)

            self._undo.append(restore)
        else:
            self._undo.append(lambda: path.unlink(missing_ok=True))

    def remove(self, path: Path) -> None:
        self._check_path(path)
        if path.exists():
            backup = self._backup_path()
            os.replace(path, backup)
            self._undo.append(lambda: os.replace(backup, path))

    def move(self, source: Path, target: Path) -> None:
        self._check_path(source)
        self._check_path(target)
        if target.exists():
            self.remove(target)
        os.replace(source, target)
        self._undo.append(lambda: os.replace(target, source))

    def mkdir(self, path: Path) -> None:
        self._check_path(path)
        parents = []
        while not path.exists():
            parents.append(path)
            path = path.parent
        for directory in reversed(parents):
            directory.mkdir()
            self._undo.append(directory.rmdir)

    def finish(self) -> None:
        if not self.committed:
            for undo in reversed(self._undo):
                undo()
        if self._staging is not None:
            try:
                shutil.rmtree(self._staging)
            except OSError:
                _logger.exception("Could not clean workspace staging for %s", self.root.name)

    @staticmethod
    async def run(function: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs) -> _T:
        # A cancelled request must wait for its disk operation before restoring files.
        task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            raise


def media_type(header: bytes) -> str | None:
    if re.match(rb"%PDF-[0-9]\.[0-9](?:[\r\n]|$)", header):
        return "application/pdf"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(header) >= 16 and header[:4] == b"RIFF" and header[8:16] in (
        b"WEBPVP8 ", b"WEBPVP8L", b"WEBPVP8X",
    ):
        return "image/webp"
    return None


@dataclass(frozen=True, slots=True)
class FileVersion:
    stat: os.stat_result
    sha256: str
    kind: PreviewKind
    inline_type: str | None
    content: str

    @property
    def etag(self) -> str:
        return f'"{self.stat.st_size:x}-{self.stat.st_mtime_ns:x}-{self.sha256}"'

    @property
    def modified_ms(self) -> int:
        return self.stat.st_mtime_ns // 1_000_000

    @property
    def is_text(self) -> bool:
        return self.kind in ("text", "markdown", "csv", "html")


def inspect_file(path: Path, *, preview_limit: int = 0) -> FileVersion:
    """Hash the original and validate text without building its full decoded representation."""
    with path.open("rb") as stream:
        return inspect_stream(stream, path.suffix, preview_limit=preview_limit)


def inspect_stream(stream: BinaryIO, suffix: str, *, preview_limit: int = 0) -> FileVersion:
    digest = hashlib.sha256()
    suffix = suffix.lower()
    decoder = codecs.getincrementaldecoder("utf-8")()
    prefix = bytearray()
    info = os.fstat(stream.fileno())
    header = stream.read(16)
    detected = media_type(header)
    expected = "application/pdf" if suffix == ".pdf" else _IMAGE_TYPES.get(suffix)
    inline_type = expected if expected == detected else None
    is_text = suffix not in _BINARY_SUFFIXES and detected is None
    stream.seek(0)
    for block in iter(lambda: stream.read(FILE_BLOCK_BYTES), b""):
        digest.update(block)
        if is_text:
            if _BINARY_CONTROLS.search(block):
                is_text = False
                continue
            try:
                decoder.decode(block)
                prefix.extend(block[:max(0, preview_limit - len(prefix))])
            except UnicodeDecodeError:
                is_text = False
    if is_text:
        try:
            decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            is_text = False
    if is_text:
        kind = _TEXT_KINDS.get(suffix, "text")
        content = codecs.getincrementaldecoder("utf-8")().decode(bytes(prefix))
    else:
        kind = "pdf" if suffix == ".pdf" else "image" if inline_type else "binary"
        content = ""
    return FileVersion(info, digest.hexdigest(), kind, inline_type, content)


def read_catalog(root: Path) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(metadata_path(root, CATALOG_PATH).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    documents = data.get("documents", data)
    if not isinstance(documents, dict):
        return {}
    return {key: value for key, value in documents.items() if isinstance(value, dict)}


def catalog_bytes(entries: dict[str, dict[str, Any]]) -> bytes:
    # Reserve enough disk quota to record each queued parser's failure, even on a full disk quota.
    pending = sum(entry.get("parse_status") == "queued" for entry in entries.values())
    return json.dumps({"documents": entries}, ensure_ascii=False).encode("utf-8") + b" " * (512 * pending)


def write_catalog(
    ws: WorkspaceQuotaManager, entries: dict[str, dict[str, Any]], changes: WorkspaceChanges,
) -> None:
    path = metadata_path(ws.root, CATALOG_PATH)
    changes.mkdir(path.parent)
    changes.preserve_file(path)
    ws.write_bytes(CATALOG_PATH, catalog_bytes(entries))


def metadata_path(root: Path, rel: str) -> Path:
    """Managed companions may never resolve through a symlink to another file."""
    target = contained_path(root, rel)
    if target != root / rel:
        raise PathContainmentError("Workspace metadata paths cannot be symlinks")
    return target


def parsed_path(source_path: str) -> str:
    return f".parsed/v2/{hashlib.sha256(source_path.encode('utf-8')).hexdigest()[:32]}.md"


def legacy_path(source: Path) -> str:
    return f".parsed/{source.stem}.md"


def workspace_sources(
    root: Path, directory: Path | None = None, *, include_hidden: bool = False,
) -> Iterator[tuple[str, Path]]:
    """Yield regular workspace files, excluding internal directories and symlink aliases."""
    for directory_name, dirs, files in os.walk(directory or root):
        parent = Path(directory_name)
        dirs[:] = sorted(
            name for name in dirs
            if (include_hidden or not name.startswith(".")) and not (parent / name).is_junction()
        )
        for name in sorted(files):
            if not include_hidden and name.startswith("."):
                continue
            path = Path(directory_name) / name
            rel = path.relative_to(root).as_posix()
            try:
                if contained_path(root, rel) == path and stat.S_ISREG(path.lstat().st_mode):
                    yield rel, path
            except (FileNotFoundError, PathContainmentError):
                continue


def companion_state(
    root: Path, rel: str, version: FileVersion, entries: dict[str, dict[str, Any]],
    *, legacy_sources: dict[str, list[str]] | None = None,
) -> tuple[ParseStatus, str | None, str | None]:
    entry = entries.get(rel)
    source = contained_path(root, rel)
    if entry and "parse_status" in entry:
        if entry.get("source_sha256") != version.sha256:
            return "none", None, None
        status = entry["parse_status"]
        if status in ("queued", "failed"):
            return status, None, entry.get("parse_error")
        companion = parsed_path(rel)
        if status == "ready" and entry.get("parsed_path") == companion and metadata_path(root, companion).is_file():
            return "ready", companion, None
        return "none", None, None

    companion = legacy_path(source)
    if not metadata_path(root, companion).is_file():
        return "none", None, None
    claims = [key for key, value in entries.items() if value.get("parsed_path") == companion]
    if claims:
        if claims == [rel] and entry and entry.get("status") == "completed":
            return "ready", companion, None
    elif entry is None and source.suffix.lower() in PARSABLE_EXTENSIONS:
        if legacy_sources is None:
            candidates = [
                key for key, path in workspace_sources(root)
                if path.suffix.lower() in PARSABLE_EXTENSIONS and legacy_path(path) == companion
            ]
        else:
            candidates = legacy_sources.get(companion, [])
        if candidates == [rel]:
            return "ready", companion, None
    return "none", None, None
