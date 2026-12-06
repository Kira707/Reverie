"""Project CRUD, project-session tree, and sandboxed workspace file management endpoints."""

from __future__ import annotations

import mimetypes
import tempfile
import uuid
from collections.abc import Iterator
from email.utils import formatdate
from functools import partial
from typing import BinaryIO
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Receive, Scope, Send

from backend.core.errors import ValidationError
from backend.models import User
from backend.routers.deps import (
    get_current_user,
    get_db,
    get_project_service,
    get_turn_manager,
    get_session_service,
)
from backend.schemas.projects import (
    FileCreateRequest,
    FileEntry,
    FilePreviewResponse,
    FileRenameRequest,
    FileTreeResponse,
    FileUpdateRequest,
    FileUpdateResponse,
    ProjectCreate,
    ProjectOut,
    ProjectSkillOut,
    ProjectSkillsOut,
    ProjectSkillUpdate,
    ProjectUpdate,
    UploadResponse,
    WorkspaceInstructionOut,
    WorkspaceInstructionUpdate,
)
from backend.schemas.sessions import ProjectTreeResponse
from backend.services.project_service import ProjectService
from backend.services.turn_manager import TurnManager
from backend.services.session_service import SessionService
from backend.services.workspace_files import FILE_BLOCK_BYTES, FileVersion, receive_upload

router = APIRouter(prefix="/api/projects", tags=["projects"])


@router.get("/{project_id}/workspace-instruction", response_model=WorkspaceInstructionOut)
async def get_workspace_instruction(
    project_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
    service: ProjectService = Depends(get_project_service),
) -> WorkspaceInstructionOut:
    return (await service.workspace_instruction(db, user.id, project_id)).status


@router.patch("/{project_id}/workspace-instruction", response_model=WorkspaceInstructionOut)
async def review_workspace_instruction(
    project_id: uuid.UUID, payload: WorkspaceInstructionUpdate,
    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
    service: ProjectService = Depends(get_project_service),
) -> WorkspaceInstructionOut:
    return (await service.workspace_instruction(db, user.id, project_id, payload)).status


class WorkspaceFileResponse(StreamingResponse):
    """Stream an already validated and open file, including a single byte range."""

    def __init__(
        self, stream: BinaryIO, *, media_type: str, headers: dict[str, str],
        start: int, length: int, status_code: int,
    ) -> None:
        self._stream = stream

        def blocks() -> Iterator[bytes]:
            stream.seek(start)
            remaining = length
            while remaining and (block := stream.read(min(remaining, FILE_BLOCK_BYTES))):
                remaining -= len(block)
                yield block

        super().__init__(blocks(), media_type=media_type, headers=headers, status_code=status_code)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._stream.close()


def _byte_range(value: str, size: int) -> tuple[int, int] | None:
    unit, _, spec = value.partition("=")
    start, sep, end = spec.strip().partition("-")
    if unit.lower() != "bytes" or not sep or "," in spec:
        return None
    if not (start or end) or any(part and not (part.isascii() and part.isdecimal()) for part in (start, end)):
        return None
    try:
        first = int(start) if start else max(0, size - int(end))
        last = min(int(end), size - 1) if start and end else size - 1
    except ValueError:
        return None
    return first, last


@router.get("", response_model=list[ProjectOut])
async def list_projects(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> list[ProjectOut]:
    projects = await project_service.list_projects(db, user.id)
    return [ProjectOut.model_validate(p) for p in projects]


@router.get("/tree", response_model=ProjectTreeResponse)
async def get_project_session_tree(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
    session_service: SessionService = Depends(get_session_service),
) -> ProjectTreeResponse:
    return await session_service.list_project_tree(
        db, user.id, project_service=project_service
    )


@router.post("", response_model=ProjectOut, status_code=201)
async def create_project(
    payload: ProjectCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> ProjectOut:
    project = await project_service.create_project(db, user.id, payload)
    return ProjectOut.model_validate(project)


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(
    project_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> ProjectOut:
    project = await project_service.get_owned_project(db, user.id, project_id)
    return ProjectOut.model_validate(project)


@router.patch("/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: uuid.UUID,
    payload: ProjectUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> ProjectOut:
    project = await project_service.update_project(db, user.id, project_id, payload)
    return ProjectOut.model_validate(project)


@router.delete("/{project_id}", status_code=204)
async def delete_project(
    project_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
    turn_manager: TurnManager = Depends(get_turn_manager),
) -> Response:
    await project_service.delete_project(db, user.id, project_id, turn_manager=turn_manager)
    return Response(status_code=204)


@router.get("/{project_id}/files", response_model=FileTreeResponse)
async def list_files(
    project_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> FileTreeResponse:
    project = await project_service.get_owned_project(db, user.id, project_id)
    tree, entries = await project_service.list_file_tree(project_id)
    return FileTreeResponse(project_id=project_id, files_revision=project.files_revision, tree=tree, entries=entries)


@router.get("/{project_id}/skills", response_model=ProjectSkillsOut)
async def list_project_skills(
    project_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> ProjectSkillsOut:
    project = await project_service.get_owned_project(db, user.id, project_id)
    return await project_service.list_project_skills(project)


@router.patch("/{project_id}/skills/{name}", response_model=ProjectSkillOut)
async def update_project_skill(
    project_id: uuid.UUID,
    name: str,
    payload: ProjectSkillUpdate,
    user: User = Depends(get_current_user),
    project_service: ProjectService = Depends(get_project_service),
) -> ProjectSkillOut:
    return await project_service.update_project_skill(user.id, project_id, name, payload)


@router.post(
    "/{project_id}/files", response_model=UploadResponse, status_code=201,
    openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {
        "schema": {"type": "object", "required": ["file"], "properties": {
            "file": {"type": "string", "format": "binary"}, "path": {"type": "string"},
        }},
    }}}},
)
async def upload_file(
    project_id: uuid.UUID,
    request: Request,
    await_parse: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> UploadResponse:
    project = await project_service.get_owned_project(db, user.id, project_id)
    project_service.require_active(project)
    with tempfile.TemporaryFile() as stream:
        rel_path, size = await receive_upload(
            request.stream(), request.headers.get("content-type", ""), request.headers.get("content-length"),
            stream, project_service.max_upload_bytes, partial(project_service.upload_capacity, project_id),
        )
        return await project_service.upload_stream(
            project_id, rel_path=rel_path, stream=stream, size=size, await_parse=await_parse
        )


@router.put("/{project_id}/files", response_model=FileUpdateResponse)
async def update_file(
    project_id: uuid.UUID,
    payload: FileUpdateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> FileUpdateResponse:
    await project_service.get_owned_project(db, user.id, project_id)
    return await project_service.update_file(project_id, payload)


@router.post("/{project_id}/files/create", response_model=FileEntry, status_code=201)
async def create_file_or_dir(
    project_id: uuid.UUID,
    payload: FileCreateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> FileEntry:
    await project_service.get_owned_project(db, user.id, project_id)
    return await project_service.create_file_or_dir(
        project_id, rel_path=payload.path, is_dir=payload.is_dir, content=payload.content
    )


@router.patch("/{project_id}/files/rename", response_model=FileEntry)
async def rename_file_or_dir(
    project_id: uuid.UUID,
    payload: FileRenameRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> FileEntry:
    await project_service.get_owned_project(db, user.id, project_id)
    return await project_service.rename_path(
        project_id, old_path=payload.old_path, new_path=payload.new_path
    )


@router.get("/{project_id}/files/preview", response_model=FilePreviewResponse)
async def preview_file(
    project_id: uuid.UUID,
    path: str = Query(..., min_length=1),
    full: bool = Query(default=False),
    start_line: int | None = Query(default=None, ge=1),
    end_line: int | None = Query(default=None, ge=1),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> FilePreviewResponse:
    await project_service.get_owned_project(db, user.id, project_id)
    line_window = None
    if start_line is not None or end_line is not None:
        start = start_line or 1
        end = end_line if end_line is not None else start + 249
        if end < start or end - start >= 2000:
            raise ValidationError("Line preview must span between 1 and 2000 lines")
        line_window = (start, end)
    return await project_service.preview_file(project_id, path, full=full, line_window=line_window)


@router.get("/{project_id}/files/raw")
async def raw_file(
    project_id: uuid.UUID,
    request: Request,
    path: str = Query(..., min_length=1),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> Response:
    await project_service.get_owned_project(db, user.id, project_id)
    stream, name, version = await project_service.open_file_for_response(project_id, path, inline=True)
    return _file_response(request, stream, name, version, inline=True)


def _file_response(
    request: Request, stream: BinaryIO, name: str, version: FileVersion, *, inline: bool,
) -> Response:
    etag = version.etag
    modified = formatdate(version.stat.st_mtime, usegmt=True)
    size = version.stat.st_size
    disposition = "inline" if inline else "attachment"
    headers = {
        "ETag": etag, "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache",
        "Accept-Ranges": "bytes", "Last-Modified": modified,
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(name, safe='')}",
    }
    if any(
        token.strip().removeprefix("W/") in ("*", etag)
        for token in request.headers.get("if-none-match", "").split(",")
    ):
        stream.close()
        return Response(status_code=304, headers=headers)
    status, start, length = 200, 0, size
    if request.headers.get("if-range") in (None, etag, modified):
        selected = _byte_range(request.headers.get("range", ""), size)
        if selected is not None:
            start, end = selected
            if start > end:
                stream.close()
                return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
            status, length = 206, end - start + 1
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(length)
    media_type = version.inline_type if inline else mimetypes.guess_type(name)[0]
    return WorkspaceFileResponse(
        stream, media_type=media_type or "application/octet-stream", headers=headers,
        start=start, length=length, status_code=status,
    )


@router.get("/{project_id}/files/download")
async def download_file(
    project_id: uuid.UUID,
    request: Request,
    path: str = Query(..., min_length=1),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> Response:
    await project_service.get_owned_project(db, user.id, project_id)
    stream, name, version = await project_service.open_file_for_response(project_id, path, inline=False)
    return _file_response(request, stream, name, version, inline=False)


@router.delete("/{project_id}/files", status_code=204)
async def delete_file(
    project_id: uuid.UUID,
    path: str = Query(..., min_length=1),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> Response:
    await project_service.get_owned_project(db, user.id, project_id)
    await project_service.delete_file(project_id, path)
    return Response(status_code=204)
