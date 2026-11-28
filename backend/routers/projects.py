"""Project CRUD, project-session tree, and sandboxed workspace file management endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import User
from backend.routers.deps import (
    get_current_user,
    get_db,
    get_project_service,
    get_session_service,
)
from backend.schemas.projects import (
    FileCreateRequest,
    FileEntry,
    FilePreviewResponse,
    FileRenameRequest,
    FileTreeResponse,
    ProjectCreate,
    ProjectOut,
    ProjectUpdate,
    UploadResponse,
)
from backend.schemas.sessions import ProjectTreeResponse
from backend.services.project_service import ProjectService
from backend.services.session_service import SessionService

router = APIRouter(prefix="/api/projects", tags=["projects"])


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
) -> Response:
    await project_service.delete_project(db, user.id, project_id)
    return Response(status_code=204)


@router.get("/{project_id}/files", response_model=FileTreeResponse)
async def list_files(
    project_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> FileTreeResponse:
    await project_service.get_owned_project(db, user.id, project_id)
    tree, entries = await project_service.list_file_tree(project_id)
    return FileTreeResponse(project_id=project_id, tree=tree, entries=entries)


@router.post("/{project_id}/files", response_model=UploadResponse, status_code=201)
async def upload_file(
    project_id: uuid.UUID,
    file: UploadFile = File(...),
    path: str | None = Form(default=None),
    await_parse: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> UploadResponse:
    await project_service.get_owned_project(db, user.id, project_id)
    rel_path = (path or file.filename or "uploaded_file").strip()
    data = await file.read()
    return await project_service.upload_file(
        project_id, rel_path=rel_path, data=data, await_parse=await_parse
    )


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
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> FilePreviewResponse:
    await project_service.get_owned_project(db, user.id, project_id)
    return await project_service.preview_file(project_id, path)


@router.get("/{project_id}/files/download")
async def download_file(
    project_id: uuid.UUID,
    path: str = Query(..., min_length=1),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
) -> FileResponse:
    await project_service.get_owned_project(db, user.id, project_id)
    target = await project_service.resolve_download_path(project_id, path)
    return FileResponse(path=str(target), filename=target.name)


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
