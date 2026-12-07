"""Project management, workspace file operations, and ProcessPool PDF/DOCX companion parsing."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from concurrent.futures import ProcessPoolExecutor
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, BinaryIO, TypeVar
from urllib.parse import urlencode
from weakref import WeakValueDictionary

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import load_only

from backend.core.config import Settings
from backend.core.errors import ConflictError, NotFoundError, ValidationError
from backend.core.paths import (
    PathContainmentError, WorkspaceQuotaError, WorkspaceQuotaManager, contained_path, open_contained_file,
)
from backend.core.redis import CoordinationBackend
from backend.models import KnowledgeChunk, Project, Session
from backend.services.event_bus import EventBus
from backend.reverie_runtime.context_engine.skills import (
    PROJECT_SKILLS_PATH, SkillRecord, project_skill_revision, project_skill_with_status, scan_project_skills,
)
from backend.reverie_runtime.sandbox.workspace import (
    ARTIFACT_RUNS, finish_workspace_operation, run_workspace_operation, workspace_relative_path,
)
from backend.reverie_runtime.tools.builtin.fs import scan_read_lines
from backend.schemas.projects import (
    FileEntry,
    FilePreviewResponse,
    FileTreeNode,
    FileUpdateRequest,
    FileUpdateResponse,
    ParseStatus,
    ProjectCreate,
    ProjectSkillOut,
    ProjectSkillsOut,
    ProjectSkillUpdate,
    ProjectUpdate,
    UploadResponse,
    WorkspaceInstructionUpdate,
)
from backend.services.workspace_files import (
    CATALOG_PATH, EDIT_BYTES, FILE_BLOCK_BYTES, PARSABLE_EXTENSIONS, PREVIEW_BYTES,
    FileVersion, WorkspaceChanges, catalog_bytes, companion_state, format_pdf_companion, inspect_file, inspect_stream, legacy_path,
    metadata_path, parsed_path, read_catalog,
    workspace_sources, write_catalog,
)
from backend.services.workspace_trust import (
    PROVENANCE, RESERVED, TRUST, WorkspaceInstruction, authored_rule, imported_rule, inspect_workspace, trust_settings,
)

_logger = logging.getLogger(__name__)
_TRASH_NAME = re.compile(r"\.trash_([a-f0-9]{32})_[a-f0-9]{32}")
_DEMO_PAPER_PATH = "papers/reverie_architecture_paper.md"
_PENDING_PARSE = frozenset({"queued", "parsing"})
_SKILL_APPROVALS = "project_skill_approvals"
_INTERNAL_SETTINGS = RESERVED | {_SKILL_APPROVALS}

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


def parse_document_worker(src_path_str: str) -> str:
    """Extract companion Markdown in the CPU pool. The gateway publishes it under quota."""
    src_path = Path(src_path_str)
    ext = src_path.suffix.lower()

    if ext == ".pdf":
        import pymupdf4llm

        pages = pymupdf4llm.to_markdown(str(src_path), page_chunks=True, page_separators=False)
        markdown_text = format_pdf_companion(pages)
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

    return markdown_text


if TYPE_CHECKING:
    from backend.services.turn_manager import TurnManager

_T = TypeVar("_T")


class ProjectService:
    """Project CRUD, sandboxed workspace file APIs, and companion document parsing."""

    def __init__(
        self,
        settings: Settings,
        parse_pool: ProcessPoolExecutor | None = None,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        publish_files_changed: Callable[[uuid.UUID, uuid.UUID, int], Awaitable[None]] | None = None,
        event_bus: EventBus | None = None,
        coordinator: CoordinationBackend | None = None,
    ) -> None:
        self._settings = settings
        self._parse_pool = parse_pool
        self._session_factory = session_factory
        self._bus = event_bus
        self._coordinator = coordinator
        self._publish_files_changed = event_bus.files_changed if event_bus else publish_files_changed
        self._locks: WeakValueDictionary[uuid.UUID, asyncio.Lock] = WeakValueDictionary()
        self._parsing: dict[tuple[uuid.UUID, str], asyncio.Task] = {}
        self._jobs: dict[asyncio.Task, uuid.UUID] = {}
        self._trash_tasks: set[asyncio.Task] = set()

    def project_lock(self, project_id: uuid.UUID) -> asyncio.Lock:
        return self._locks.setdefault(project_id, asyncio.Lock())

    @asynccontextmanager
    async def _mutating_project(
        self, project_id: uuid.UUID
    ) -> AsyncIterator[tuple[AsyncSession | None, Project | None, WorkspaceChanges]]:
        async with self.project_lock(project_id), AsyncExitStack() as stack:
            root = self.workspace_path(project_id)
            await stack.enter_async_context(WorkspaceQuotaManager(root).async_transaction())
            changes = WorkspaceChanges(root)
            db = project = None
            if self._session_factory is not None:
                db = await stack.enter_async_context(self._session_factory())
                project = await self.lock_project(db, project_id)
                self.require_active(project)
            try:
                yield db, project, changes
            finally:
                await changes.run(changes.finish)

    async def _commit_files(
        self, db: AsyncSession | None, project: Project | None, changes: WorkspaceChanges,
    ) -> int:
        if db is None or project is None:
            changes.committed = True
            return 0
        project.files_revision += 1
        task = asyncio.create_task(db.commit())
        cancelled = False
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
            await task
        changes.committed = True
        revision = project.files_revision
        if self._publish_files_changed is not None:
            try:
                await self._publish_files_changed(project.owner_id, project.id, revision)
            except Exception:
                _logger.exception("Could not publish workspace revision for project %s", project.id)
        if cancelled:
            raise asyncio.CancelledError
        return revision

    def start_job(
        self, project_id: uuid.UUID, work: Callable[[], Coroutine[Any, Any, _T]],
    ) -> asyncio.Task[_T]:
        task = asyncio.create_task(self._run_job(project_id, work))
        self._jobs[task] = project_id
        task.add_done_callback(lambda completed: self._jobs.pop(completed, None))
        return task

    async def _run_job(
        self, project_id: uuid.UUID, work: Callable[[], Coroutine[Any, Any, _T]],
    ) -> _T:
        coord = self._coordinator
        if coord is None or self._session_factory is None:
            return await work()
        pid = str(project_id)
        scope = f"project:{pid}"
        token = uuid.uuid4().hex
        ttl_s = 30
        task = asyncio.current_task()

        async def monitor() -> None:
            renew_at = time.monotonic() + ttl_s / 6
            while True:
                await asyncio.sleep(0.1)
                try:
                    async with asyncio.timeout(2):
                        if await coord.has_interrupt(scope) and not task.cancelling():
                            task.cancel()
                        if time.monotonic() >= renew_at:
                            if not await coord.renew_work(scope, token, ttl_s):
                                if not task.cancelling():
                                    task.cancel()
                                return
                            renew_at = time.monotonic() + ttl_s / 6
                except Exception:
                    _logger.exception("Project job lease check failed for %s", pid)
                    if not task.cancelling():
                        task.cancel()
                    return

        watcher = None
        registration_attempted = False
        try:
            async with self._session_factory() as db:
                self.require_active(await self.lock_project(db, project_id))
                registration_attempted = True
                await coord.register_work(scope, token, ttl_s)
                await db.commit()
            watcher = asyncio.create_task(monitor())
            return await work()
        finally:
            try:
                if watcher is not None:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)
            finally:
                if registration_attempted:
                    try:
                        async with asyncio.timeout(2):
                            await coord.release_work(scope, token)
                    except Exception:
                        _logger.exception("Could not release project job lease for %s", pid)

    async def shutdown(self) -> None:
        tasks = list(self._jobs)
        for task in tasks:
            if not task.cancelling():
                task.cancel()
        await asyncio.gather(*tasks, *self._trash_tasks, return_exceptions=True)

    @staticmethod
    def _writable_path(root: Path, rel: str) -> Path:
        target = contained_path(root, rel)
        lexical = PurePosixPath(rel.strip().replace("\\", "/")).as_posix()
        if target == root:
            raise ValidationError("Path must reference a workspace file or subdirectory")
        for path in (target.relative_to(root).as_posix(), lexical):
            key = path.casefold()
            if ":" in key or key.split("/")[0] == ".parsed" or key == ARTIFACT_RUNS or key.startswith(f"{ARTIFACT_RUNS}/"):
                raise ValidationError("Path is reserved for workspace metadata")
        return target

    @staticmethod
    async def lock_project(db: AsyncSession, project_id: uuid.UUID) -> Project:
        if db.get_bind().dialect.name == "sqlite":
            await db.execute(update(Project).where(Project.id == project_id).values(
                files_revision=Project.files_revision, updated_at=Project.updated_at,
            ).execution_options(synchronize_session=False))
        project = await db.get(Project, project_id, populate_existing=True, with_for_update=True)
        if project is None:
            raise NotFoundError("Project not found")
        return project

    @staticmethod
    def require_active(project: Project) -> None:
        if project.lifecycle != "active":
            raise ConflictError("Project is being deleted", code="resource_draining")

    def workspace_path(self, project_id: uuid.UUID) -> Path:
        root = self._settings.data_dir.resolve()
        workspace = contained_path(root, str(project_id))
        if workspace != root / str(project_id):
            raise PathContainmentError("Project workspace cannot be redirected")
        return workspace

    def workspace_dir(self, project_id: uuid.UUID) -> Path:
        root = self.workspace_path(project_id)
        if not root.is_dir():
            WorkspaceQuotaManager(root).ensure_exists()
            _logger.warning("Recreated missing workspace directory for project %s: %s", project_id, root)
        return root

    def _workspace_manager(self, project_id: uuid.UUID) -> WorkspaceQuotaManager:
        return WorkspaceQuotaManager(
            self.workspace_dir(project_id),
            max_bytes=self._settings.max_workspace_bytes,
        )

    def _seed_demo_paper(self, project_id: uuid.UUID) -> None:
        ws = self.workspace_dir(project_id)
        parsed_dir = contained_path(ws, ".parsed")
        parsed_dir.mkdir(parents=True, exist_ok=True)
        paper_path = contained_path(ws, _DEMO_PAPER_PATH)
        paper_path.parent.mkdir(parents=True, exist_ok=True)
        paper_path.write_text(_DEMO_PAPER_MD, encoding="utf-8")

        parsed_md = contained_path(ws, ".parsed/reverie_architecture_paper.md")
        parsed_md.write_text(_DEMO_PAPER_MD, encoding="utf-8")
        catalog = {
            "documents": {
                _DEMO_PAPER_PATH: {
                    "source_path": _DEMO_PAPER_PATH,
                    "parsed_path": ".parsed/reverie_architecture_paper.md",
                    "source_bytes": len(_DEMO_PAPER_MD.encode("utf-8")),
                    "markdown_chars": len(_DEMO_PAPER_MD),
                    "parsed_at_ms": int(time.time() * 1000),
                    "status": "completed",
                }
            }
        }
        contained_path(ws, ".parsed/catalog.json").write_text(
            json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    async def create_project(
        self, db: AsyncSession, owner_id: uuid.UUID, payload: ProjectCreate
    ) -> Project:
        project = Project(
            owner_id=owner_id,
            name=payload.name.strip(),
            description=payload.description.strip(),
            is_default=payload.is_default,
            default_mode=payload.default_mode,
            settings_json={
                **{key: value for key, value in payload.settings_json.items() if key not in _INTERNAL_SETTINGS},
                PROVENANCE: "authored",
            },
        )
        db.add(project)
        await db.flush()

        workspace = contained_path(self._settings.data_dir, str(project.id))
        await asyncio.to_thread(workspace.mkdir, parents=True)
        try:
            if payload.seed_demo_paper:
                await asyncio.to_thread(self._seed_demo_paper, project.id)
            await db.commit()
        except Exception:
            await asyncio.to_thread(shutil.rmtree, workspace, True)
            raise
        await db.refresh(project)
        return project

    async def ensure_default_project(
        self, db: AsyncSession, owner_id: uuid.UUID
    ) -> Project:
        """Return user's default project folder, creating one automatically if absent."""
        stmt = (
            select(Project)
            .where(Project.owner_id == owner_id, Project.is_default.is_(True))
            .order_by(Project.created_at.asc())
            .limit(1)
        )
        existing = (await db.execute(stmt)).scalar_one_or_none()
        if existing is not None:
            self.require_active(existing)
            return existing

        any_proj = (
            await db.execute(
                select(Project)
                .where(Project.owner_id == owner_id)
                .order_by(Project.created_at.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if any_proj is not None:
            any_proj = await self.lock_project(db, any_proj.id)
            self.require_active(any_proj)
            any_proj.is_default = True
            await db.commit()
            await db.refresh(any_proj)
            return any_proj

        return await self.create_project(
            db,
            owner_id,
            ProjectCreate(
                name="默认文件夹",
                description="Default workspace for quick-start conversations and tasks.",
                is_default=True,
            ),
        )

    async def list_projects(self, db: AsyncSession, owner_id: uuid.UUID) -> list[Project]:
        rows = (
            await db.execute(
                select(Project)
                .where(Project.owner_id == owner_id)
                .order_by(Project.is_default.desc(), Project.updated_at.desc())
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
        project = await self.lock_project(db, project_id)
        if project.owner_id != owner_id:
            raise NotFoundError("Project not found")
        self.require_active(project)
        if payload.name is not None:
            project.name = payload.name.strip()
        if payload.description is not None:
            project.description = payload.description.strip()
        if payload.rag_enabled is not None:
            project.rag_enabled = payload.rag_enabled
        if payload.default_mode is not None:
            project.default_mode = payload.default_mode
        if payload.settings_json is not None:
            project.settings_json = {
                **{key: value for key, value in payload.settings_json.items() if key not in _INTERNAL_SETTINGS},
                **{key: value for key, value in (project.settings_json or {}).items() if key in _INTERNAL_SETTINGS},
            }
        await db.commit()
        await db.refresh(project)
        return project

    async def inspect_instruction(self, project: Project) -> WorkspaceInstruction:
        return await run_workspace_operation(
            inspect_workspace, self.workspace_dir(project.id), project.settings_json or {},
        )

    async def workspace_instruction(
        self, db: AsyncSession, owner_id: uuid.UUID, project_id: uuid.UUID,
        change: WorkspaceInstructionUpdate | None = None,
    ) -> WorkspaceInstruction:
        project = await self.get_owned_project(db, owner_id, project_id)
        self.require_active(project)
        current = await self.inspect_instruction(project)
        settings = project.settings_json or {}
        trust = trust_settings(settings)
        pair = {"rel_path": current.status.rel_path, "content_hash": current.status.content_hash}
        discovered_external = settings.get(PROVENANCE) == "authored" and current.status.provenance == "external"
        if change is None and not discovered_external and (
            current.status.state != "applied" or trust.get("trusted") == pair
        ):
            return current

        # Re-read under the same project lock used by editor and upload mutations.
        project = await self.lock_project(db, project_id)
        self.require_active(project)
        current = await self.inspect_instruction(project)
        settings = project.settings_json or {}
        trust = dict(trust_settings(settings))
        discovered_external = settings.get(PROVENANCE) == "authored" and current.status.provenance == "external"
        pair = {"rel_path": current.status.rel_path, "content_hash": current.status.content_hash}
        if change is not None:
            if pair != change.model_dump(include={"rel_path", "content_hash"}):
                raise ConflictError("Workspace instructions changed. Review the current version.")
            if change.action == "enable":
                trust.update(trusted=pair, disabled=False)
            else:
                trust["disabled"] = True
        elif current.status.state == "applied":
            trust["trusted"] = pair
        elif not discovered_external:
            return current
        if discovered_external:
            settings = {**settings, PROVENANCE: "external"}
        project.settings_json = {**settings, TRUST: trust}
        updated = await self.inspect_instruction(project)
        await db.commit()
        return updated

    @staticmethod
    def _skill_approvals(project: Project) -> dict[str, str]:
        values = (project.settings_json or {}).get(_SKILL_APPROVALS)
        return values if isinstance(values, dict) else {}

    @classmethod
    def _skill_out(cls, project: Project, skill: SkillRecord) -> ProjectSkillOut:
        status = skill.status
        if status == "active" and cls._skill_approvals(project).get(skill.name) != skill.revision:
            status = "experimental"
        return ProjectSkillOut(
            name=skill.name, description=skill.description,
            path=f"{PROJECT_SKILLS_PATH}/{skill.source_path}", status=status,
            revision=skill.revision, document_sha256=skill.document_sha256,
            resources=[f"{PROJECT_SKILLS_PATH}/{skill.name}/{path}" for path in (*skill.references, *skill.scripts)],
        )

    async def list_project_skills(self, project: Project) -> ProjectSkillsOut:
        self.require_active(project)
        scan = await run_workspace_operation(scan_project_skills, self.workspace_dir(project.id))
        instruction = await self.inspect_instruction(project)
        suspended = instruction.status.provenance == "external" and instruction.status.state not in {"absent", "applied"}
        skills = [self._skill_out(project, skill) for skill in scan.skills]
        if suspended:
            for skill in skills:
                if skill.status == "active":
                    skill.status = "experimental"
        return ProjectSkillsOut(
            skills=skills,
            diagnostics=[f"{item.path}:{item.line_no} {item.message}" for item in scan.diagnostics],
        )

    async def resolve_project_skills(
        self, project: Project, owner_id: uuid.UUID, *, instruction: WorkspaceInstruction | None = None,
    ) -> list[SkillRecord]:
        if project.owner_id != owner_id or project.lifecycle != "active":
            return []
        approvals = self._skill_approvals(project)
        if not approvals:
            return []
        instruction = instruction or await self.inspect_instruction(project)
        if instruction.status.provenance == "external" and instruction.status.state not in {"absent", "applied"}:
            return []
        scan = await run_workspace_operation(scan_project_skills, self.workspace_dir(project.id))
        return [skill for skill in scan.skills if skill.status == "active" and approvals.get(skill.name) == skill.revision]

    async def update_project_skill(
        self, owner_id: uuid.UUID, project_id: uuid.UUID, name: str, payload: ProjectSkillUpdate,
    ) -> ProjectSkillOut:
        async with self._mutating_project(project_id) as (db, project, changes):
            if db is None or project is None or project.owner_id != owner_id:
                raise NotFoundError("Project not found")
            instruction = await self.inspect_instruction(project)
            if (payload.status == "active" and instruction.status.provenance == "external"
                    and instruction.status.state not in {"absent", "applied"}):
                raise ConflictError("Trust and enable the workspace instructions before activating project skills")
            workspace = self._workspace_manager(project_id)

            def update_skill() -> SkillRecord:
                with workspace.transaction():
                    scan = scan_project_skills(workspace.root)
                    skill = next((item for item in scan.skills if item.name == name), None)
                    if skill is None or skill.revision != payload.expected_revision:
                        raise ConflictError("Skill changed since review. Reopen it before updating.")
                    raw = project_skill_with_status(workspace.root, skill, payload.status)
                    rel = f"{PROJECT_SKILLS_PATH}/{skill.source_path}"
                    target = metadata_path(workspace.root, rel)
                    changes.preserve_file(target)
                    workspace.write_bytes(rel, raw)
                    expected = project_skill_revision(raw, skill.resource_hashes)
                    updated = next((item for item in scan_project_skills(workspace.root).skills if item.name == name), None)
                    if updated is None or updated.revision != expected:
                        raise ConflictError("Skill resources changed during review. Reopen the package.")
                    return updated

            try:
                skill = await changes.run(update_skill)
            except (WorkspaceQuotaError, ValueError) as exc:
                raise ValidationError(str(exc)) from exc
            approvals = dict(self._skill_approvals(project))
            if payload.status == "active":
                approvals[name] = skill.revision
            else:
                approvals.pop(name, None)
            project.settings_json = {**(project.settings_json or {}), _SKILL_APPROVALS: approvals}
            await self._commit_files(db, project, changes)
            return self._skill_out(project, skill)

    async def runtime_files_changed(self, project_id: uuid.UUID) -> None:
        if self._session_factory is None:
            return
        async with self._session_factory() as db:
            project = await self.lock_project(db, project_id)
            if project.lifecycle != "active":
                return
            project.files_revision += 1
            await db.commit()
            if self._publish_files_changed is not None:
                await self._publish_files_changed(project.owner_id, project.id, project.files_revision)

    async def delete_project(
        self, db: AsyncSession, owner_id: uuid.UUID, project_id: uuid.UUID,
        *, turn_manager: TurnManager, drain_timeout: float = 5,
    ) -> None:
        async def drain_jobs() -> None:
            tasks = [task for task, pid in self._jobs.items() if pid == project_id and not task.done()]
            for task in tasks:
                if not task.cancelling():
                    task.cancel()
            coord = self._coordinator
            if coord is not None:
                await coord.publish_interrupt(f"project:{project_id}")
            if tasks:
                await asyncio.wait(tasks)
            while coord is not None and await coord.has_work(f"project:{project_id}"):
                await asyncio.sleep(0.05)

        try:
            async with asyncio.timeout(drain_timeout):
                async with self.project_lock(project_id):
                    project = await self.lock_project(db, project_id)
                    if project.owner_id != owner_id:
                        raise NotFoundError("Project not found")
                    project.lifecycle = "deleting"
                    await db.execute(update(Session).where(Session.project_id == project_id).values(
                        lifecycle="deleting", updated_at=Session.updated_at,
                    ))
                    ids = list(await db.scalars(select(Session.id).where(Session.project_id == project_id)))
                    await db.commit()
                async with asyncio.TaskGroup() as drains:
                    drains.create_task(turn_manager.drain(ids, timeout=None))
                    drains.create_task(drain_jobs())
        except (TimeoutError, ExceptionGroup) as exc:
            await db.rollback()
            if isinstance(exc, ExceptionGroup):
                _logger.warning("Could not confirm project drain for %s", project_id, exc_info=True)
            raise ConflictError("Project is still draining; retry deletion", code="resource_draining") from exc

        workspace = self.workspace_path(project_id)
        async with self.project_lock(project_id), WorkspaceQuotaManager(workspace).async_transaction():
            project = await self.lock_project(db, project_id)
            sessions = list(await db.scalars(select(Session).where(Session.project_id == project_id)))
            trash = contained_path(self._settings.data_dir, f".trash_{project_id.hex}_{uuid.uuid4().hex}")
            moved = workspace.exists()
            if moved:
                try:
                    workspace.rename(trash)
                except PermissionError as exc:
                    raise ConflictError(
                        "Workspace is still in use; retry deletion", code="resource_draining",
                    ) from exc
            try:
                await db.execute(delete(Project).where(Project.id == project_id))
                if project.is_default:
                    remaining = await db.scalar(select(Project).where(
                        Project.owner_id == owner_id, Project.lifecycle == "active",
                    ).order_by(Project.updated_at.desc()).limit(1))
                    if remaining is not None:
                        remaining.is_default = True
                commit = asyncio.create_task(db.commit())
                try:
                    await asyncio.shield(commit)
                except asyncio.CancelledError:
                    await commit
            except BaseException:
                if moved:
                    trash.rename(workspace)
                raise

        try:
            if self._bus is not None:
                await self._bus.files_changed(owner_id, project_id, project.files_revision + 1, op="deleted")
                for session in sessions:
                    await self._bus.session_changed(session, "project_deleted", op="deleted")
                    await self._bus.wake_session(session.id)
        finally:
            if moved:
                task = asyncio.create_task(self._remove_trash(trash))
                self._trash_tasks.add(task)
                task.add_done_callback(self._trash_tasks.discard)

    @staticmethod
    async def _remove_trash(trash: Path) -> None:
        try:
            await asyncio.to_thread(shutil.rmtree, trash)
        except FileNotFoundError:
            pass
        except OSError:
            _logger.exception("Could not remove workspace trash %s", trash.name)

    async def recover_project_workspaces(self) -> None:
        """Reconcile interrupted deletions before re-enqueuing durable parse work."""
        if self._session_factory is None:
            return
        base = self._settings.data_dir.resolve()
        if base.is_dir():
            for trash in base.iterdir():
                match = _TRASH_NAME.fullmatch(trash.name)
                if match is None:
                    continue
                project_id = uuid.UUID(hex=match[1])
                workspace = self.workspace_path(project_id)
                async with WorkspaceQuotaManager(workspace).async_transaction(), self._session_factory() as db:
                    if (trash.is_symlink() or trash.is_junction()
                            or contained_path(base, trash.name) != trash or not trash.is_dir()):
                        continue
                    project = await db.get(Project, project_id)
                    if project is None or project.lifecycle == "deleting":
                        await self._remove_trash(trash)
                    elif project.lifecycle == "active" and not workspace.exists():
                        await run_workspace_operation(trash.rename, workspace)

        async with self._session_factory() as db:
            active = list(await db.scalars(select(Project.id).where(Project.lifecycle == "active")))
        for project_id in active:
            try:
                await self.recover_pending_parses(project_id)
            except (OSError, PathContainmentError, WorkspaceQuotaError):
                _logger.exception("Could not recover workspace parses for %s", project_id)

    async def list_file_tree(
        self, project_id: uuid.UUID
    ) -> tuple[list[FileTreeNode], list[FileEntry]]:
        """Return both a hierarchical tree and flat entries of the full workspace (no hidden filter)."""
        root = self.workspace_dir(project_id)
        await self.recover_pending_parses(project_id)

        example_digests = {
            hashlib.sha256(content.encode("utf-8")).hexdigest()
            for content in (_DEMO_PAPER_MD, _DEMO_PAPER_MD.replace("\n", "\r\n"))
        }

        def _build_node(
            directory: Path, catalog: dict[str, dict[str, Any]],
        ) -> tuple[list[FileTreeNode], list[FileEntry]]:
            nodes: list[FileTreeNode] = []
            flat: list[FileEntry] = []
            try:
                children = list(directory.iterdir())
            except OSError:
                return nodes, flat

            dirs = sorted(
                (p for p in children if not p.is_symlink() and not p.is_junction() and p.is_dir()),
                key=lambda p: p.name.lower(),
            )
            files = sorted(
                (p for p in children if p.is_file() and not p.is_symlink()),
                key=lambda p: p.name.lower(),
            )

            for dp in dirs:
                rel = dp.relative_to(root).as_posix()
                st = dp.stat()
                mod_ms = int(st.st_mtime * 1000)
                sub_nodes, sub_flat = _build_node(dp, catalog)
                nodes.append(
                    FileTreeNode(
                        path=rel,
                        name=dp.name,
                        is_dir=True,
                        size_bytes=0,
                        modified_ms=mod_ms,
                        children=sub_nodes,
                    )
                )
                flat.append(
                    FileEntry(
                        path=rel,
                        name=dp.name,
                        is_dir=True,
                        size_bytes=0,
                        modified_ms=mod_ms,
                    )
                )
                flat.extend(sub_flat)

            for fp in files:
                rel = fp.relative_to(root).as_posix()
                st = fp.stat()
                mod_ms = int(st.st_mtime * 1000)
                status: ParseStatus = "none"
                is_example = False
                if rel == _DEMO_PAPER_PATH or rel in catalog or fp.suffix.lower() in PARSABLE_EXTENSIONS:
                    try:
                        version = inspect_file(root, rel)
                        is_example = rel == _DEMO_PAPER_PATH and version.sha256 in example_digests
                        status, _, _ = companion_state(root, rel, version, catalog)
                    except (OSError, ValueError):
                        continue
                nodes.append(
                    FileTreeNode(
                        path=rel,
                        name=fp.name,
                        is_dir=False,
                        size_bytes=st.st_size,
                        modified_ms=mod_ms,
                        parse_status=status,
                        is_example=is_example,
                        children=[],
                    )
                )
                flat.append(
                    FileEntry(
                        path=rel,
                        name=fp.name,
                        is_dir=False,
                        size_bytes=st.st_size,
                        modified_ms=mod_ms,
                        parse_status=status,
                    )
                )
            return nodes, flat

        async with self.project_lock(project_id), WorkspaceQuotaManager(root).async_transaction():
            def build() -> tuple[list[FileTreeNode], list[FileEntry]]:
                return _build_node(root, read_catalog(root))

            return await asyncio.to_thread(build)

    async def list_files(self, project_id: uuid.UUID) -> list[FileEntry]:
        _, entries = await self.list_file_tree(project_id)
        return entries

    async def create_file_or_dir(
        self,
        project_id: uuid.UUID,
        *,
        rel_path: str,
        is_dir: bool,
        content: str = "",
    ) -> FileEntry:
        async with self._mutating_project(project_id) as (db, project, changes):
            ws = self._workspace_manager(project_id)
            target = self._writable_path(ws.root, rel_path)

            def create() -> None:
                with ws.transaction():
                    if target.exists():
                        raise FileExistsError(rel_path)
                    if is_dir:
                        changes.mkdir(target)
                    else:
                        norm = target.relative_to(ws.root).as_posix()
                        changes.mkdir(target.parent)
                        changes.preserve_file(target)
                        ws.write_bytes(norm, content.encode("utf-8"), create_only=True)

            try:
                await changes.run(create)
            except FileExistsError as exc:
                raise ConflictError(f"Path already exists: {rel_path}") from exc
            except WorkspaceQuotaError as exc:
                raise ValidationError(str(exc)) from exc
            if project is not None and not is_dir:
                project.settings_json = authored_rule(
                    project.settings_json or {}, target.relative_to(ws.root).as_posix(), content.encode("utf-8"),
                )
            await self._commit_files(db, project, changes)
            return self._entry(ws.root, target)

    @property
    def max_upload_bytes(self) -> int:
        return self._settings.max_upload_bytes

    def upload_capacity(self, project_id: uuid.UUID, rel_path: str | None) -> int:
        root = self.workspace_dir(project_id)
        ws = WorkspaceQuotaManager(root, self._settings.max_workspace_bytes)
        # This is an admission estimate. Publication rechecks the quota under the write lock.
        # Until a late path part arrives, allow for the largest possible replacement.
        if rel_path is None:
            free, largest = ws.upload_budget()
            return max(0, free + largest)
        free = ws.max_bytes - ws.usage_bytes()
        target = self._writable_path(root, rel_path)
        try:
            with open_contained_file(root, workspace_relative_path(rel_path).as_posix()) as stream:
                info = os.fstat(stream.fileno())
                if info.st_nlink == 1:
                    free += info.st_size
        except FileNotFoundError:
            pass
        except PathContainmentError:
            raise
        except ValueError as exc:
            raise ConflictError(f"Target is not a regular file: {target.name}") from exc
        return max(0, free)

    def check_upload_size(self, size: int) -> None:
        if size > self._settings.max_upload_bytes:
            raise ValidationError(
                f"File exceeds maximum upload size ({self._settings.max_upload_bytes} bytes)",
                status_code=413, code="payload_too_large",
            )

    async def upload_file(
        self, project_id: uuid.UUID, *, rel_path: str, data: bytes, await_parse: bool = False,
    ) -> UploadResponse:
        # Keep the in-process upload API for callers that already have bytes.
        return await self.upload_stream(
            project_id, rel_path=rel_path, stream=io.BytesIO(data),
            size=len(data), await_parse=await_parse,
        )

    async def upload_stream(
        self, project_id: uuid.UUID, *, rel_path: str, stream: BinaryIO, size: int,
        await_parse: bool = False,
    ) -> UploadResponse:
        self.check_upload_size(size)
        task = None
        async with self._mutating_project(project_id) as (db, project, changes):
            ws = self._workspace_manager(project_id)
            target = self._writable_path(ws.root, rel_path)
            norm = target.relative_to(ws.root).as_posix()
            if target.exists() and not target.is_file():
                raise ConflictError(f"Target is not a regular file: {norm}")

            def publish() -> tuple[dict[str, Any] | None, str | None]:
                with ws.transaction():
                    entries = read_catalog(ws.root)
                    legacy = self._legacy_companion(ws.root, target, entries)
                    old = target.stat() if target.is_file() else None
                    old_size = old.st_size if old is not None and old.st_nlink == 1 else 0
                    catalog = metadata_path(ws.root, CATALOG_PATH)
                    metadata_path(ws.root, parsed_path(norm))
                    old_catalog_size = catalog.stat().st_size if catalog.is_file() else 0
                    entry = None
                    if target.suffix.lower() in PARSABLE_EXTENSIONS:
                        digest = hashlib.sha256()
                        for block in iter(lambda: stream.read(FILE_BLOCK_BYTES), b""):
                            digest.update(block)
                        stream.seek(0)
                        entry = self._parse_entry(norm, digest.hexdigest(), 0)
                        entries[norm] = entry
                        # Include the longest possible millisecond timestamp in the quota estimate.
                        entry["modified_ms"] = 9_999_999_999_999_999
                        ws.check_quota(size - old_size + len(catalog_bytes(entries)) - old_catalog_size)
                    else:
                        entries.pop(norm, None)
                    changes.mkdir(target.parent)
                    changes.preserve_file(target)
                    ws.write_stream(norm, size, stream)
                    self._remove_companion(ws, norm, legacy, changes)
                    if entry is not None:
                        entry["modified_ms"] = target.stat().st_mtime_ns // 1_000_000
                    if catalog.is_file() or entry is not None:
                        write_catalog(ws, entries, changes)
                    return entry, legacy

            try:
                entry, legacy = await changes.run(publish)
            except WorkspaceQuotaError as exc:
                raise ValidationError(str(exc), status_code=413, code="payload_too_large") from exc
            await self._sync_chunks(db, project_id, norm, {norm: legacy}, {})
            if project is not None:
                project.settings_json = imported_rule(project.settings_json or {}, norm)
            await self._commit_files(db, project, changes)
            if entry is not None:
                task = self._start_parse(project_id, norm, entry)

        if task is None:
            return UploadResponse(path=norm, size_bytes=size)
        if await_parse:
            # The upload remains committed even if its HTTP client disconnects.
            try:
                status, error = await asyncio.shield(task)
            except asyncio.CancelledError as exc:
                if asyncio.current_task().cancelling():
                    raise
                raise ConflictError("Workspace parse was cancelled", code="resource_draining") from exc
            return UploadResponse(
                path=norm, size_bytes=size, parse_status=status, parse_error=error,
                parsed_path=parsed_path(norm) if status == "ready" else None,
            )
        return UploadResponse(
            path=norm, size_bytes=size, parse_status="queued", parsed_path=parsed_path(norm),
        )

    @staticmethod
    def _parse_entry(norm: str, sha256: str, modified_ms: int) -> dict[str, Any]:
        return {
            "source_path": norm, "source_sha256": sha256, "modified_ms": modified_ms,
            "parse_status": "queued", "parse_error": None, "parsed_path": parsed_path(norm),
        }

    def _start_parse(
        self, project_id: uuid.UUID, norm: str, entry: dict[str, Any],
    ) -> asyncio.Task:
        key = (project_id, norm)
        task = self.start_job(project_id, lambda: self._parse_and_publish(project_id, norm, entry))
        self._parsing[key] = task

        def done(completed: asyncio.Task) -> None:
            if self._parsing.get(key) is completed:
                self._parsing.pop(key, None)
            if not completed.cancelled() and (exc := completed.exception()) is not None:
                _logger.error("Could not commit companion parse for %s", norm, exc_info=exc)

        task.add_done_callback(done)
        return task

    def _refresh_parse_entry(
        self, ws: WorkspaceQuotaManager, norm: str, entry: dict[str, Any], changes: WorkspaceChanges,
    ) -> dict[str, Any] | None:
        try:
            if Path(norm).suffix.lower() not in PARSABLE_EXTENSIONS:
                raise ValueError("Source is not a parsable document")
            version = inspect_file(ws.root, norm)
        except (FileNotFoundError, ValueError):
            changes.remove(metadata_path(ws.root, parsed_path(norm)))
            return None
        if version.sha256 == entry.get("source_sha256") and entry.get("parse_status") == "queued":
            return entry
        changes.remove(metadata_path(ws.root, parsed_path(norm)))
        return self._parse_entry(norm, version.sha256, version.modified_ms)

    async def recover_pending_parses(self, project_id: uuid.UUID) -> None:
        root = self.workspace_path(project_id)
        if not any(
            entry.get("parse_status") in _PENDING_PARSE and (
                (task := self._parsing.get((project_id, norm))) is None or task.done()
            )
            for norm, entry in (await run_workspace_operation(read_catalog, root)).items()
        ):
            return

        def reconcile(ws: WorkspaceQuotaManager, changes: WorkspaceChanges) -> dict[str, dict[str, Any]]:
            entries = read_catalog(root)
            original = dict(entries)
            pending = {}
            for norm, entry in original.items():
                if entry.get("parse_status") not in _PENDING_PARSE:
                    continue
                task = self._parsing.get((project_id, norm))
                if task is not None and not task.done():
                    continue
                updated = self._refresh_parse_entry(ws, norm, entry, changes)
                if updated is None:
                    entries.pop(norm)
                else:
                    entries[norm] = pending[norm] = updated
            if entries != original:
                write_catalog(ws, entries, changes)
            return pending

        try:
            async with self._mutating_project(project_id) as (db, project, changes):
                ws = self._workspace_manager(project_id)
                pending = await changes.run(reconcile, ws, changes)
                if changes.modified:
                    await self._commit_files(db, project, changes)
                for norm, entry in pending.items():
                    self._start_parse(project_id, norm, entry)
        except (NotFoundError, ConflictError):
            return

    async def _parse_and_publish(
        self, project_id: uuid.UUID, norm: str, entry: dict[str, Any],
    ) -> tuple[ParseStatus, str | None]:
        root = self.workspace_path(project_id)
        ws = WorkspaceQuotaManager(root, self._settings.max_workspace_bytes)
        key = hashlib.sha256(norm.encode("utf-8")).hexdigest()
        async with ws.parse_claim(key):
            result, retry = await self._parse_claimed(project_id, ws, norm, entry)
        if retry is not None:
            self._start_parse(project_id, norm, retry)
        return result

    async def _parse_claimed(
        self, project_id: uuid.UUID, ws: WorkspaceQuotaManager, norm: str, entry: dict[str, Any],
    ) -> tuple[tuple[ParseStatus, str | None], dict[str, Any] | None]:
        root = ws.root
        markdown = None
        parse_error = None

        def copy_source(target: Path) -> bool:
            digest = hashlib.sha256()
            with open_contained_file(root, norm) as source, target.open("xb") as snapshot:
                for block in iter(lambda: source.read(FILE_BLOCK_BYTES), b""):
                    digest.update(block)
                    snapshot.write(block)
            return digest.hexdigest() == entry["source_sha256"]

        try:
            with tempfile.TemporaryDirectory(prefix="reverie-parse-") as temporary:
                target = contained_path(temporary, f"source{Path(norm).suffix.lower()}")
                async with ws.async_transaction():
                    current = (await run_workspace_operation(read_catalog, root)).get(norm, {})
                    if current != entry:
                        if current.get("source_sha256") == entry["source_sha256"]:
                            status = current.get("parse_status")
                            if status in ("ready", "failed"):
                                return (status, current.get("parse_error")), None
                        return ("failed", "Source file changed before parsing started"), None
                    copied = await run_workspace_operation(copy_source, target)
                if copied:
                    work = asyncio.get_running_loop().run_in_executor(
                        self._parse_pool, parse_document_worker, str(target),
                    )
                    markdown = await finish_workspace_operation(work)
        except Exception as exc:
            parse_error = self._parse_error(exc)

        try:
            async with self._mutating_project(project_id) as (db, project, changes):
                if self._parsing.get((project_id, norm)) is not asyncio.current_task():
                    return ("failed", "Source file changed before parsing completed"), None

                def publish() -> tuple[ParseStatus, str | None, dict[str, Any] | None] | None:
                    with ws.transaction():
                        entries = read_catalog(root)
                        if entries.get(norm) != entry:
                            return None
                        updated = self._refresh_parse_entry(ws, norm, entry, changes)
                        if updated != entry:
                            if updated is not None:
                                entries[norm] = updated
                            else:
                                entries.pop(norm)
                            write_catalog(ws, entries, changes)
                            return "failed", "Source file changed before parsing completed", updated
                        rel = parsed_path(norm)
                        error = parse_error
                        if markdown is not None:
                            ready = {**entry, "parse_status": "ready"}
                            entries[norm] = ready
                            raw = markdown.encode("utf-8")
                            try:
                                old_catalog_size = metadata_path(ws.root, CATALOG_PATH).stat().st_size
                                metadata_path(ws.root, rel)
                                ws.check_quota(len(raw) + len(catalog_bytes(entries)) - old_catalog_size)
                                write_catalog(ws, entries, changes)
                                companion = metadata_path(ws.root, rel)
                                changes.mkdir(companion.parent)
                                changes.preserve_file(companion)
                                ws.write_bytes(rel, raw)
                                return "ready", None, None
                            except (OSError, WorkspaceQuotaError) as exc:
                                error = self._parse_error(exc)
                        changes.remove(metadata_path(ws.root, rel))
                        entries[norm] = {**entry, "parse_status": "failed", "parse_error": error, "parsed_path": None}
                        write_catalog(ws, entries, changes)
                        return "failed", error, None

                result = await changes.run(publish)
                if result is None:
                    return ("failed", "Source file changed before parsing completed"), None
                await self._commit_files(db, project, changes)
                status, error, retry = result
                return (status, error), retry
        except (NotFoundError, ConflictError):
            return ("failed", "Project was deleted before parsing completed"), None

    @staticmethod
    def _parse_error(exc: Exception) -> str:
        message = " ".join(str(exc).split()) or type(exc).__name__
        printable = "".join(c for c in message if c.isprintable())
        return printable.encode("utf-8")[:200].decode("utf-8", errors="ignore") or type(exc).__name__

    @staticmethod
    def _legacy_companion(root: Path, target: Path, entries: dict[str, dict[str, Any]]) -> str | None:
        legacy = legacy_path(target)
        norm = target.relative_to(root).as_posix()
        claims = {key for key, entry in entries.items() if entry.get("parsed_path") == legacy}
        if norm in claims:
            metadata_path(root, legacy)
            return legacy
        # Removing an ambiguous unclaimed legacy file prevents its contents from
        # being assigned to the wrong document after one candidate disappears.
        if (not claims and target.is_file() and target.suffix.lower() in PARSABLE_EXTENSIONS
                and metadata_path(root, legacy).is_file()):
            return legacy
        return None

    @staticmethod
    def _remove_companion(
        ws: WorkspaceQuotaManager, norm: str, legacy: str | None, changes: WorkspaceChanges,
    ) -> None:
        changes.remove(metadata_path(ws.root, parsed_path(norm)))
        if legacy is not None:
            changes.remove(metadata_path(ws.root, legacy))

    @staticmethod
    async def _sync_chunks(
        db: AsyncSession | None, project_id: uuid.UUID, norm: str,
        legacy: dict[str, str | None], moved: dict[str, tuple[str, str, str]],
    ) -> None:
        if db is None:
            return
        # Older chunks predate source_path and use their catalog companion as identity.
        by_legacy = {value: key for key, value in legacy.items() if value is not None}
        criteria = [
            KnowledgeChunk.source_path == norm,
            KnowledgeChunk.source_path.startswith(f"{norm}/", autoescape=True),
        ]
        if by_legacy:
            criteria.append(KnowledgeChunk.source_path == "")
        chunks = (await db.scalars(select(KnowledgeChunk).where(
            KnowledgeChunk.project_id == project_id, or_(*criteria),
        ).options(load_only(
            KnowledgeChunk.source_path, KnowledgeChunk.source_sha256,
            KnowledgeChunk.doc_name, KnowledgeChunk.metadata_json,
        )))).all()
        for chunk in chunks:
            meta = dict(chunk.metadata_json)
            source = chunk.source_path or by_legacy.get(meta.get("parsed_path"))
            if not source or (source != norm and not source.startswith(f"{norm}/")):
                continue
            if source in moved:
                new_source, new_companion, sha = moved[source]
                if chunk.source_sha256 and chunk.source_sha256 != sha:
                    await db.delete(chunk)
                    continue
                chunk.source_path = new_source
                chunk.source_sha256 = sha
                chunk.doc_name = Path(new_source).name
                meta.update(doc_name=chunk.doc_name, parsed_path=new_companion)
                chunk.metadata_json = meta
            else:
                await db.delete(chunk)

    async def rename_path(
        self, project_id: uuid.UUID, *, old_path: str, new_path: str,
    ) -> FileEntry:
        async with self._mutating_project(project_id) as (db, project, changes):
            ws = self._workspace_manager(project_id)
            src = self._writable_path(ws.root, old_path)
            dst = self._writable_path(ws.root, new_path)
            if not src.exists():
                raise NotFoundError(f"Path not found: {old_path}")
            if dst.exists():
                raise ConflictError(f"Target path already exists: {new_path}")
            if dst.is_relative_to(src):
                raise ValidationError("Cannot move a directory into itself")
            old_norm = src.relative_to(ws.root).as_posix()
            new_norm = dst.relative_to(ws.root).as_posix()

            def rename() -> tuple[dict, dict, dict]:
                with ws.transaction():
                    original_entries = read_catalog(ws.root)
                    entries = dict(original_entries)
                    legacy, moved, queued = {}, {}, {}
                    rel_paths = self._affected_paths(ws.root, src, entries)
                    companions = []
                    for rel in rel_paths:
                        source = contained_path(ws.root, rel)
                        entries.pop(rel, None)
                        legacy[rel] = self._legacy_companion(ws.root, source, original_entries)
                        metadata_path(ws.root, parsed_path(rel))
                        if not source.is_file():
                            continue
                        version = inspect_file(ws.root, rel)
                        # Replace the directory prefix while retaining the original child path.
                        new_rel = new_norm + rel[len(old_norm):]
                        new_suffix = Path(new_rel).suffix.lower()
                        status, companion, error = companion_state(ws.root, rel, version, original_entries)
                        if companion and source.suffix.lower() == new_suffix:
                            new_companion = parsed_path(new_rel)
                            metadata_path(ws.root, new_companion)
                            entries[new_rel] = {
                                **self._parse_entry(new_rel, version.sha256, version.modified_ms),
                                "parse_status": "ready", "parsed_path": new_companion,
                            }
                            companions.append((companion, new_companion))
                            moved[rel] = (new_rel, new_companion, version.sha256)
                        elif new_suffix in PARSABLE_EXTENSIONS:
                            entry = self._parse_entry(new_rel, version.sha256, version.modified_ms)
                            if status == "failed" and source.suffix.lower() == new_suffix:
                                entry.update(parse_status="failed", parse_error=error, parsed_path=None)
                            else:
                                queued[new_rel] = entry
                            entries[new_rel] = entry
                        elif version.is_text:
                            moved[rel] = (new_rel, new_rel, version.sha256)

                    catalog = metadata_path(ws.root, CATALOG_PATH)
                    if entries or catalog.exists():
                        ws.check_quota(len(catalog_bytes(entries)) - (catalog.stat().st_size if catalog.exists() else 0))
                    changes.mkdir(dst.parent)
                    if dst.exists():
                        raise ConflictError(f'Target path already exists: {new_path}')
                    changes.move(src, dst)
                    for old_companion, new_companion in companions:
                        target = metadata_path(ws.root, new_companion)
                        changes.mkdir(target.parent)
                        changes.move(metadata_path(ws.root, old_companion), target)
                    for rel, old_legacy in legacy.items():
                        self._remove_companion(ws, rel, old_legacy, changes)
                    if entries or catalog.exists():
                        write_catalog(ws, entries, changes)
                    for old_rel, (new_rel, content_rel, _) in list(moved.items()):
                        if (content_rel == new_rel and Path(old_rel).suffix.lower() != Path(new_rel).suffix.lower()
                                and not inspect_file(ws.root, new_rel).is_text):
                            del moved[old_rel]
                    return legacy, moved, queued

            try:
                legacy, moved, queued = await changes.run(rename)
            except WorkspaceQuotaError as exc:
                raise ValidationError(str(exc)) from exc
            await self._sync_chunks(db, project_id, old_norm, legacy, moved)
            if project is not None:
                project.settings_json = imported_rule(project.settings_json or {}, dst.relative_to(ws.root).as_posix())
            await self._commit_files(db, project, changes)
            for rel, entry in queued.items():
                self._start_parse(project_id, rel, entry)
            return self._entry(ws.root, dst)

    @staticmethod
    def _affected_paths(root: Path, target: Path, entries: dict[str, dict[str, Any]]) -> set[str]:
        norm = target.relative_to(root).as_posix()
        affected = {key for key in entries if key == norm or key.startswith(f"{norm}/")}
        if target.is_dir():
            affected.update(
                rel for rel, _ in workspace_sources(root, target, include_hidden=True)
            )
        else:
            affected.add(norm)
        return affected

    @staticmethod
    def _entry(root: Path, target: Path) -> FileEntry:
        info = target.stat()
        is_dir = target.is_dir()
        return FileEntry(
            path=target.relative_to(root).as_posix(), name=target.name, is_dir=is_dir,
            size_bytes=0 if is_dir else info.st_size, modified_ms=info.st_mtime_ns // 1_000_000,
        )

    async def preview_file(
        self, project_id: uuid.UUID, rel_path: str, *, full: bool = False,
        line_window: tuple[int, int] | None = None,
    ) -> FilePreviewResponse:
        await self.recover_pending_parses(project_id)
        root = self.workspace_dir(project_id)
        async with self.project_lock(project_id), WorkspaceQuotaManager(root).async_transaction():
            norm = workspace_relative_path(rel_path).as_posix()

            def preview() -> FilePreviewResponse:
                with self._open_existing_file(root, norm) as stream:
                    size = os.fstat(stream.fileno()).st_size
                    limit = 0 if line_window else EDIT_BYTES if full and size <= EDIT_BYTES else PREVIEW_BYTES
                    version = inspect_stream(stream, Path(norm).suffix, preview_limit=limit)
                if line_window is not None:
                    if not version.is_text:
                        raise ValidationError("Line previews require a text file", status_code=415)
                    start, end = line_window
                    total, lines, _ = scan_read_lines(root, norm, start, end, stop=threading.Event(), numbered=False)
                    if start > total:
                        raise ValidationError("These lines no longer exist in the file", status_code=416)
                    return FilePreviewResponse(
                        path=norm, content="\n".join(lines), size_bytes=size, truncated=True,
                        preview_kind=version.kind, editable=False, etag=version.etag,
                        first_line=start, last_line=start + len(lines) - 1, total_lines=total,
                    )
                size = version.stat.st_size
                truncated = version.is_text and size > limit
                status, companion, error = companion_state(root, norm, version, read_catalog(root))
                parsed_content = None
                if companion is not None:
                    with io.TextIOWrapper(open_contained_file(root, companion), encoding="utf-8") as stream:
                        parsed_content = stream.read(PREVIEW_BYTES)
                inline_url = None
                if version.inline_type:
                    inline_url = f"/api/projects/{project_id}/files/raw?{urlencode({'path': norm})}"
                return FilePreviewResponse(
                    path=norm, content=version.content, size_bytes=size, truncated=truncated,
                    preview_kind=version.kind, editable=version.is_text and not truncated
                    and size <= EDIT_BYTES and not norm.casefold().startswith(".parsed/"),
                    etag=version.etag, inline_url=inline_url, parse_status=status,
                    parse_error=error, parsed_path=companion, parsed_content=parsed_content,
                )

            return await asyncio.to_thread(preview)

    @staticmethod
    def _open_existing_file(root: Path, rel_path: str) -> BinaryIO:
        try:
            return open_contained_file(root, rel_path)
        except PathContainmentError:
            raise
        except (FileNotFoundError, IsADirectoryError, ValueError) as exc:
            raise NotFoundError(f"File not found: {rel_path}") from exc

    async def open_file_for_response(
        self, project_id: uuid.UUID, rel_path: str, *, inline: bool,
    ) -> tuple[BinaryIO, str, FileVersion]:
        root = self.workspace_dir(project_id)
        async with self.project_lock(project_id), WorkspaceQuotaManager(root).async_transaction():
            norm = workspace_relative_path(rel_path).as_posix()
            target = Path(norm)
            stream = self._open_existing_file(root, norm)
            try:
                version = await run_workspace_operation(inspect_stream, stream, target.suffix)
                if inline and version.inline_type is None:
                    raise ValidationError("File type cannot be served inline", status_code=415, code="unsupported_media_type")
            except BaseException:
                stream.close()
                raise
            return stream, target.name, version

    async def update_file(self, project_id: uuid.UUID, payload: FileUpdateRequest) -> FileUpdateResponse:
        async with self._mutating_project(project_id) as (db, project, changes):
            ws = self._workspace_manager(project_id)
            target = self._writable_path(ws.root, payload.path)
            norm = workspace_relative_path(payload.path).as_posix()
            raw = payload.content.encode("utf-8")

            def update():
                # Agent filesystem tools share this quota lock. Keep the version check and
                # replacement in the same critical section as competing managed writes.
                with ws.transaction():
                    try:
                        with self._open_existing_file(ws.root, norm) as stream:
                            previous = inspect_stream(stream, target.suffix)
                    except NotFoundError as exc:
                        if payload.expected_etag is None:
                            raise
                        raise ValidationError(
                            "File changed since it was opened", status_code=412, code="precondition_failed",
                            details={"current_etag": None},
                        ) from exc
                    if payload.expected_etag is not None and payload.expected_etag != previous.etag:
                        raise ValidationError(
                            "File changed since it was opened", status_code=412, code="precondition_failed",
                            details={"current_etag": previous.etag},
                        )
                    if not previous.is_text:
                        raise ValidationError("Only text files can be edited", status_code=415, code="unsupported_media_type")
                    if max(len(raw), previous.stat.st_size) > EDIT_BYTES:
                        raise ValidationError("File exceeds the 2 MiB online editing limit", status_code=413, code="payload_too_large")
                    entries = read_catalog(ws.root)
                    legacy = self._legacy_companion(ws.root, target, entries)
                    metadata_path(ws.root, parsed_path(norm))
                    changes.preserve_file(target)
                    ws.write_bytes(norm, raw)
                    self._remove_companion(ws, norm, legacy, changes)
                    if entries.pop(norm, None) is not None:
                        write_catalog(ws, entries, changes)
                    return inspect_file(ws.root, norm), legacy

            try:
                version, legacy = await changes.run(update)
            except WorkspaceQuotaError as exc:
                raise ValidationError(str(exc)) from exc
            await self._sync_chunks(db, project_id, norm, {norm: legacy}, {})
            if project is not None:
                project.settings_json = authored_rule(project.settings_json or {}, norm, raw)
            revision = await self._commit_files(db, project, changes)
            return FileUpdateResponse(
                path=norm, size_bytes=version.stat.st_size, modified_ms=version.modified_ms,
                etag=version.etag, files_revision=revision,
            )

    async def delete_file(self, project_id: uuid.UUID, rel_path: str) -> None:
        async with self._mutating_project(project_id) as (db, project, changes):
            ws = self._workspace_manager(project_id)
            target = self._writable_path(ws.root, rel_path)
            norm = target.relative_to(ws.root).as_posix()
            if not target.exists():
                raise NotFoundError(f"Path not found: {rel_path}")

            def remove() -> dict[str, str | None]:
                with ws.transaction():
                    entries = read_catalog(ws.root)
                    legacy = {
                        rel: self._legacy_companion(ws.root, contained_path(ws.root, rel), entries)
                        for rel in self._affected_paths(ws.root, target, entries)
                    }
                    for rel in legacy:
                        metadata_path(ws.root, parsed_path(rel))
                    changes.remove(target)
                    for rel, old_legacy in legacy.items():
                        self._remove_companion(ws, rel, old_legacy, changes)
                        entries.pop(rel, None)
                    if metadata_path(ws.root, CATALOG_PATH).is_file():
                        write_catalog(ws, entries, changes)
                    return legacy

            legacy = await changes.run(remove)
            await self._sync_chunks(db, project_id, norm, legacy, {})
            await self._commit_files(db, project, changes)
