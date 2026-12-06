"""Shared workspace file versions, preview classification, and companion catalog."""

from __future__ import annotations

import codecs
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import uuid
from collections.abc import AsyncIterable, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header

from backend.core.errors import ValidationError
from backend.core.paths import PathContainmentError, WorkspaceQuotaManager, contained_path, open_contained_file
from backend.reverie_runtime.sandbox.workspace import run_workspace_operation
from backend.schemas.projects import ParseStatus, PreviewKind

CATALOG_PATH = ".parsed/catalog.json"
PARSABLE_EXTENSIONS = frozenset({".pdf", ".docx"})
EDIT_BYTES = 2 * 1024 * 1024
PREVIEW_BYTES = 256 * 1024
FILE_BLOCK_BYTES = 64 * 1024
_MULTIPART_OVERHEAD = 64 * 1024
_PART_METADATA_BYTES = 16 * 1024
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
_logger = logging.getLogger(__name__)


async def receive_upload(
    chunks: AsyncIterable[bytes], content_type: str, content_length: str | None,
    destination: BinaryIO, max_file_bytes: int, remaining_bytes: Callable[[str | None], int],
) -> tuple[str, int]:
    """Stage one multipart file while enforcing limits before requesting the next ASGI chunk."""
    media, parameters = parse_options_header(content_type)
    boundary = parameters.get(b"boundary", b"")
    if media != b"multipart/form-data" or not 1 <= len(boundary) <= 70:
        raise ValidationError("Expected multipart/form-data with a valid boundary")
    request_limit = max_file_bytes + _MULTIPART_OVERHEAD

    def oversized(message: str) -> ValidationError:
        return ValidationError(message, status_code=413, code="payload_too_large")

    if content_length and content_length.isascii() and content_length.isdecimal():
        declared = content_length.lstrip("0") or "0"
        if len(declared) > len(str(request_limit)) or int(declared) > request_limit:
            raise oversized("Multipart upload exceeds the request size limit")

    headers: dict[bytes, bytes] = {}
    header_name, header_value, path_data = bytearray(), bytearray(), bytearray()
    part = b""
    parts: set[bytes] = set()
    filename = path = None
    size = metadata_size = 0
    quota_limit = max_file_bytes
    complete = False

    def account_metadata(count: int) -> None:
        nonlocal metadata_size
        metadata_size += count
        if metadata_size > _PART_METADATA_BYTES:
            raise oversized("Multipart upload metadata exceeds the size limit")

    def on_part_begin() -> None:
        headers.clear()

    def on_header_end() -> None:
        headers[bytes(header_name).lower()] = bytes(header_value)
        header_name.clear()
        header_value.clear()

    def collect_header(target: bytearray, data: bytes, start: int, end: int) -> None:
        account_metadata(end - start)
        target.extend(data[start:end])

    def check_quota() -> None:
        if size > quota_limit:
            raise oversized("Upload exceeds the remaining workspace disk quota")

    def on_headers_finished() -> None:
        nonlocal part, filename, quota_limit
        disposition, options = parse_options_header(headers.get(b"content-disposition", b""))
        part = options.get(b"name", b"")
        if disposition != b"form-data" or part not in (b"file", b"path") or part in parts:
            raise ValidationError("Expected one multipart file and at most one path")
        parts.add(part)
        if part == b"file":
            if b"filename" not in options:
                raise ValidationError("Multipart file part is missing a filename")
            filename = options[b"filename"].decode("utf-8")
            quota_limit = remaining_bytes(path if path else None)

    def on_part_data(data: bytes, start: int, end: int) -> None:
        nonlocal size
        count = end - start
        if part == b"file":
            size += count
            if size > max_file_bytes:
                raise oversized(f"File exceeds maximum upload size ({max_file_bytes} bytes)")
            check_quota()
            destination.write(data[start:end])
        else:
            account_metadata(count)
            path_data.extend(data[start:end])

    def on_part_end() -> None:
        nonlocal path, quota_limit
        if part == b"path":
            path = path_data.decode("utf-8")
            if filename is not None:
                quota_limit = remaining_bytes((path or filename or "uploaded_file").strip())
                check_quota()

    def on_end() -> None:
        nonlocal complete, quota_limit
        if filename is not None and not path:
            quota_limit = remaining_bytes((filename or "uploaded_file").strip())
            check_quota()
        complete = True

    parser = MultipartParser(boundary, {
        "on_part_begin": on_part_begin,
        "on_header_field": lambda data, start, end: collect_header(header_name, data, start, end),
        "on_header_value": lambda data, start, end: collect_header(header_value, data, start, end),
        "on_header_end": on_header_end,
        "on_headers_finished": on_headers_finished,
        "on_part_data": on_part_data,
        "on_part_end": on_part_end,
        "on_end": on_end,
    })

    def feed(chunk: bytes) -> None:
        for start in range(0, len(chunk), FILE_BLOCK_BYTES):
            parser.write(chunk[start:start + FILE_BLOCK_BYTES])

    received = 0
    try:
        async for chunk in chunks:
            received += len(chunk)
            if received > request_limit:
                raise oversized("Multipart upload exceeds the request size limit")
            if chunk:
                await run_workspace_operation(feed, chunk)
    except (MultipartParseError, UnicodeDecodeError) as exc:
        raise ValidationError("Malformed multipart upload") from exc
    if not complete or filename is None:
        raise ValidationError("Multipart upload ended before receiving a complete file")
    rel = (path or filename or "uploaded_file").strip()
    destination.seek(0)
    return rel, size


class WorkspaceChanges:
    """Retain replaced files until the associated database change commits."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.committed = False
        self._staging: Path | None = None
        self._undo: list[Callable[[], None]] = []

    @property
    def modified(self) -> bool:
        return bool(self._undo)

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
            with open_contained_file(self.root, path.relative_to(self.root).as_posix()) as source:
                original = os.fstat(source.fileno())
                with backup.open("xb") as saved:
                    shutil.copyfileobj(source, saved, FILE_BLOCK_BYTES)
            os.utime(backup, ns=(original.st_atime_ns, original.st_mtime_ns))
            backup.chmod(stat.S_IMODE(original.st_mode))

            def restore() -> None:
                try:
                    current = path.stat()
                except FileNotFoundError:
                    current = None
                if current is None or (current.st_dev, current.st_ino) != (original.st_dev, original.st_ino):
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

    run = staticmethod(run_workspace_operation)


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


def inspect_file(root: Path, rel: str, *, preview_limit: int = 0) -> FileVersion:
    """Hash the original and validate text without building its full decoded representation."""
    with open_contained_file(root, rel) as stream:
        return inspect_stream(stream, Path(rel).suffix, preview_limit=preview_limit)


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
    stream.seek(0)
    return FileVersion(info, digest.hexdigest(), kind, inline_type, content)


def read_catalog(root: Path) -> dict[str, dict[str, Any]]:
    try:
        with open_contained_file(root, CATALOG_PATH) as stream:
            data = json.load(stream)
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
    pending = sum(entry.get("parse_status") in ("queued", "parsing") for entry in entries.values())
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


def format_pdf_companion(pages: list[dict[str, Any]]) -> str:
    """Keep physical page boundaries as Markdown comments without changing the reading view."""
    return "\n\n".join(
        f"<!-- page {number} -->\n\n{page['text'].rstrip()}"
        for number, page in enumerate(pages, start=1)
    )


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
    if entry and "parse_status" in entry:
        if entry.get("source_sha256") != version.sha256:
            return "none", None, None
        status = entry["parse_status"]
        if status in ("queued", "parsing", "failed"):
            return "failed" if status == "failed" else "queued", None, entry.get("parse_error")
        companion = parsed_path(rel)
        if status == "ready" and entry.get("parsed_path") == companion and metadata_path(root, companion).is_file():
            return "ready", companion, None
        return "none", None, None

    source = Path(rel)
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
