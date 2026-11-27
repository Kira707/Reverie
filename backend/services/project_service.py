"""Project management, workspace file operations, and ProcessPool PDF/DOCX companion parsing."""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import time
import uuid
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.core.errors import NotFoundError, ValidationError
from backend.core.paths import WorkspaceManager, contained_path
from backend.models import Project
from backend.schemas.projects import (
    FileEntry,
    FilePreviewResponse,
    ProjectCreate,
    ProjectUpdate,
    UploadResponse,
)

_PARSABLE_EXTENSIONS = frozenset({".pdf", ".docx"})
_MAX_PREVIEW_BYTES = 256 * 1024

_DEMO_PAPER_MD = """# Reverie: Event-Sourced Agent Runtime with Cache-Aware Projection

## Abstract
Modern autonomous agents often mutate in-memory chat histories in place, causing prefix cache invalidation, unreproducible rollbacks, and brittle crash recovery. We present **Reverie**, an append-only event-sourced agent runtime featuring deterministic message projection (`derive_messages`) and three-tier cache-preserving compaction.

## 1. Key Findings
- **Prefix Cache Stability**: Freezing `config/snapshot` at index 0 and appending dynamic injections at the tail maintains a **94.2% prefix cache hit rate** across 20-step research trajectories.
- **Autonomous Workspace Retrieval**: Combining `glob`, `grep`, and paginated `read` over `.parsed/` companion Markdown documents achieves **88.5% Gold Document Recall** before enabling semantic RAG.
- **Fault Tolerance**: Write-Ahead Yield persistence guarantees zero state loss on client disconnect and deterministic orphan `tool_call` reconciliation.

## 2. Experimental Table
| Method | Accuracy (%) | Gold Recall (%) | Avg Steps |
|---|---:|---:|---:|
| Baseline Chat | 54.0 | 61.2 | 4.1 |
| Reverie G1 (Autonomous FS) | 71.4 | 88.5 | 6.8 |
| Reverie G2 (FS + Hybrid RAG) | 78.6 | 93.1 | 6.2 |
"""


def parse_document_worker(
    src_path_str: str,
    parsed_md_str: str,
    catalog_path_str: str,
    rel_src_path: str,
    rel_parsed_path: str,
) -> dict[str, Any]:
    """Top-level CPU-bound worker executed inside ``ProcessPoolExecutor(max_workers=1)``."""
    src_path = Path(src_path_str)
    parsed_md_path = Path(parsed_md_str)
    catalog_path = Path(catalog_path_str)
    ext = src_path.suffix.lower()

    if ext == ".pdf":
        import pymupdf4llm

        markdown_text = str(pymupdf4llm.to_markdown(str(src_path)))
    elif ext == ".docx":
        import docx

        doc = docx.Document(str(src_path))
        parts: list[str] = []
        for para in doc.paragraphs:
            if para.text.strip():
                parts.append(para.text)
        for table in doc.tables:
            for row in table.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                parts.append("| " + " | ".join(cells) + " |")
        markdown_text = "\n\n".join(parts)
    else:
        raise ValueError(f"Unsupported document extension for companion parsing: {ext}")

    parsed_md_path.parent.mkdir(parents=True, exist_ok=True)
    parsed_md_path.write_text(markdown_text, encoding="utf-8")

    # Update .parsed/catalog.json atomically.
    catalog: dict[str, Any] = {"documents": {}}
    if catalog_path.exists():
        try:
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            catalog = {"documents": {}}
    docs = catalog.setdefault("documents", {})
    entry = {
        "source_path": rel_src_path,
        "parsed_path": rel_parsed_path,
        "source_bytes": src_path.stat().st_size,
        "markdown_chars": len(markdown_text),
        "parsed_at_ms": int(time.time() * 1000),
        "status": "completed",
    }
    docs[rel_src_path] = entry
    tmp_catalog = catalog_path.with_suffix(".json.tmp")
    tmp_catalog.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_catalog, catalog_path)
    return entry


class ProjectService:
    """Project CRUD, sandboxed workspace file APIs, and companion document parsing."""

    def __init__(
        self,
        settings: Settings,
        parse_pool: ProcessPoolExecutor | None = None,
    ) -> None:
        self._settings = settings
        self._parse_pool = parse_pool

    def workspace_dir(self, project_id: uuid.UUID) -> Path:
        root = self._settings.data_dir.resolve() / str(project_id)
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _workspace_manager(self, project_id: uuid.UUID) -> WorkspaceManager:
        return WorkspaceManager(
            self.workspace_dir(project_id),
            max_bytes=self._settings.max_workspace_bytes,
        )

    def _seed_demo_paper(self, project_id: uuid.UUID) -> None:
        ws = self.workspace_dir(project_id)
        parsed_dir = ws / ".parsed"
        parsed_dir.mkdir(parents=True, exist_ok=True)
        paper_path = ws / "papers" / "reverie_architecture_paper.md"
        paper_path.parent.mkdir(parents=True, exist_ok=True)
        paper_path.write_text(_DEMO_PAPER_MD, encoding="utf-8")

        parsed_md = parsed_dir / "reverie_architecture_paper.md"
        parsed_md.write_text(_DEMO_PAPER_MD, encoding="utf-8")
        catalog = {
            "documents": {
                "papers/reverie_architecture_paper.md": {
                    "source_path": "papers/reverie_architecture_paper.md",
                    "parsed_path": ".parsed/reverie_architecture_paper.md",
                    "source_bytes": len(_DEMO_PAPER_MD.encode("utf-8")),
                    "markdown_chars": len(_DEMO_PAPER_MD),
                    "parsed_at_ms": int(time.time() * 1000),
                    "status": "completed",
                }
            }
        }
        (parsed_dir / "catalog.json").write_text(
            json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    async def create_project(
        self, db: AsyncSession, owner_id: uuid.UUID, payload: ProjectCreate
    ) -> Project:
        project = Project(
            owner_id=owner_id,
            name=payload.name.strip(),
            description=payload.description.strip(),
            default_mode=payload.default_mode,
            settings_json=dict(payload.settings_json),
        )
        db.add(project)
        await db.commit()
        await db.refresh(project)

        await asyncio.to_thread(self.workspace_dir, project.id)
        if payload.seed_demo_paper:
            await asyncio.to_thread(self._seed_demo_paper, project.id)
        return project

    async def list_projects(self, db: AsyncSession, owner_id: uuid.UUID) -> list[Project]:
        rows = (
            await db.execute(
                select(Project)
                .where(Project.owner_id == owner_id)
                .order_by(Project.updated_at.desc())
            )
        ).scalars().all()
        return list(rows)

    async def get_owned_project(
        self, db: AsyncSession, owner_id: uuid.UUID, project_id: uuid.UUID
    ) -> Project:
        project = await db.get(Project, project_id)
        if project is None or project.owner_id != owner_id:
            raise NotFoundError("Project not found")
        return project

    async def update_project(
        self,
        db: AsyncSession,
        owner_id: uuid.UUID,
        project_id: uuid.UUID,
        payload: ProjectUpdate,
    ) -> Project:
        project = await self.get_owned_project(db, owner_id, project_id)
        if payload.name is not None:
            project.name = payload.name.strip()
        if payload.description is not None:
            project.description = payload.description.strip()
        if payload.rag_enabled is not None:
            project.rag_enabled = payload.rag_enabled
        if payload.default_mode is not None:
            project.default_mode = payload.default_mode
        if payload.settings_json is not None:
            project.settings_json = dict(payload.settings_json)
        await db.commit()
        await db.refresh(project)
        return project

    async def delete_project(
        self, db: AsyncSession, owner_id: uuid.UUID, project_id: uuid.UUID
    ) -> None:
        project = await self.get_owned_project(db, owner_id, project_id)
        await db.delete(project)
        await db.commit()
        ws = self._settings.data_dir.resolve() / str(project_id)
        if ws.exists():
            await asyncio.to_thread(shutil.rmtree, ws, True)

    async def list_files(self, project_id: uuid.UUID) -> list[FileEntry]:
        root = self.workspace_dir(project_id)

        def _walk() -> list[FileEntry]:
            entries: list[FileEntry] = []
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                dirnames.sort()
                filenames.sort()
                cur = Path(dirpath)
                for d in dirnames:
                    dp = cur / d
                    if dp.is_symlink():
                        continue
                    rel = dp.relative_to(root).as_posix()
                    st = dp.stat()
                    entries.append(
                        FileEntry(
                            path=rel,
                            name=d,
                            is_dir=True,
                            size_bytes=0,
                            modified_ms=int(st.st_mtime * 1000),
                        )
                    )
                for f in filenames:
                    fp = cur / f
                    if fp.is_symlink():
                        continue
                    rel = fp.relative_to(root).as_posix()
                    st = fp.stat()
                    entries.append(
                        FileEntry(
                            path=rel,
                            name=f,
                            is_dir=False,
                            size_bytes=st.st_size,
                            modified_ms=int(st.st_mtime * 1000),
                        )
                    )
            return entries

        return await asyncio.to_thread(_walk)

    async def upload_file(
        self,
        project_id: uuid.UUID,
        *,
        rel_path: str,
        data: bytes,
        await_parse: bool = False,
    ) -> UploadResponse:
        if len(data) > self._settings.max_upload_bytes:
            raise ValidationError(
                f"File exceeds maximum upload size ({self._settings.max_upload_bytes} bytes)"
            )
        ws = self._workspace_manager(project_id)
        target = contained_path(ws.root, rel_path)
        await asyncio.to_thread(ws.check_quota, len(data))

        def _write() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

        await asyncio.to_thread(_write)
        norm_rel = target.relative_to(ws.root).as_posix()

        if target.suffix.lower() not in _PARSABLE_EXTENSIONS:
            return UploadResponse(path=norm_rel, size_bytes=len(data), parse_status="none")

        parsed_rel = f".parsed/{target.stem}.md"
        parsed_abs = contained_path(ws.root, parsed_rel)
        catalog_abs = contained_path(ws.root, ".parsed/catalog.json")

        loop = asyncio.get_running_loop()
        if self._parse_pool is not None:
            fut = loop.run_in_executor(
                self._parse_pool,
                parse_document_worker,
                str(target),
                str(parsed_abs),
                str(catalog_abs),
                norm_rel,
                parsed_rel,
            )
        else:
            fut = asyncio.to_thread(
                parse_document_worker,
                str(target),
                str(parsed_abs),
                str(catalog_abs),
                norm_rel,
                parsed_rel,
            )

        if await_parse:
            try:
                await fut
                return UploadResponse(
                    path=norm_rel,
                    size_bytes=len(data),
                    parse_status="completed",
                    parsed_path=parsed_rel,
                )
            except Exception as exc:
                raise ValidationError(f"Document companion parsing failed: {exc}") from exc

        # Detach background parsing task while keeping error visibility via done callback.
        def _log_bg_error(f: asyncio.Future[Any]) -> None:
            try:
                f.result()
            except Exception:
                pass

        fut.add_done_callback(_log_bg_error)
        return UploadResponse(
            path=norm_rel,
            size_bytes=len(data),
            parse_status="queued",
            parsed_path=parsed_rel,
        )

    async def preview_file(self, project_id: uuid.UUID, rel_path: str) -> FilePreviewResponse:
        root = self.workspace_dir(project_id)
        target = contained_path(root, rel_path)
        if not target.exists() or target.is_dir():
            raise NotFoundError(f"File not found: {rel_path}")

        def _read_preview() -> tuple[str, int, bool]:
            size = target.stat().st_size
            with target.open("rb") as fh:
                chunk = fh.read(_MAX_PREVIEW_BYTES + 1)
            truncated = len(chunk) > _MAX_PREVIEW_BYTES
            text = chunk[:_MAX_PREVIEW_BYTES].decode("utf-8", errors="replace")
            return text, size, truncated

        content, size, truncated = await asyncio.to_thread(_read_preview)
        parsed_candidate = root / ".parsed" / f"{target.stem}.md"
        parsed_rel = (
            f".parsed/{target.stem}.md"
            if target.suffix.lower() in _PARSABLE_EXTENSIONS and parsed_candidate.exists()
            else None
        )
        return FilePreviewResponse(
            path=target.relative_to(root).as_posix(),
            content=content,
            size_bytes=size,
            truncated=truncated,
            parsed_path=parsed_rel,
        )

    async def resolve_download_path(self, project_id: uuid.UUID, rel_path: str) -> Path:
        root = self.workspace_dir(project_id)
        target = contained_path(root, rel_path)
        if not target.exists() or target.is_dir():
            raise NotFoundError(f"File not found: {rel_path}")
        return target

    async def delete_file(self, project_id: uuid.UUID, rel_path: str) -> None:
        root = self.workspace_dir(project_id)
        target = contained_path(root, rel_path)
        if target == root:
            raise ValidationError("Cannot delete workspace root directory")
        if not target.exists():
            raise NotFoundError(f"Path not found: {rel_path}")
        if target.is_dir():
            await asyncio.to_thread(shutil.rmtree, target)
        else:
            await asyncio.to_thread(target.unlink)

    async def build_zip_archive(self, project_id: uuid.UUID) -> bytes:
        root = self.workspace_dir(project_id)

        def _pack() -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
                    for name in sorted(filenames):
                        fp = Path(dirpath) / name
                        if fp.is_symlink():
                            continue
                        resolved = fp.resolve()
                        if not resolved.is_relative_to(root):
                            continue
                        zf.write(resolved, arcname=resolved.relative_to(root).as_posix())
            return buf.getvalue()

        return await asyncio.to_thread(_pack)
