"""Project Hybrid RAG indexing and search debug endpoints (/api/projects/{pid}/kb/*)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import User
from backend.routers.deps import (
    get_current_user,
    get_db,
    get_project_service,
    get_rag_service,
)
from backend.schemas.kb import (
    CitationOut,
    KBIndexRequest,
    KBIndexResponse,
    KBSearchRequest,
    KBSearchResponse,
    KBStatusResponse,
)
from backend.services.project_service import ProjectService
from backend.services.rag_service import RAGService

router = APIRouter(prefix="/api/projects/{project_id}/kb", tags=["kb"])


@router.get("", response_model=KBStatusResponse)
async def project_kb_status(
    project_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    rag_service: RAGService = Depends(get_rag_service),
) -> KBStatusResponse:
    enabled, generation, docs, chunks = await rag_service.status(db, user.id, project_id)
    return KBStatusResponse(
        enabled=enabled, active_generation=generation, docs_count=docs, chunks_count=chunks,
    )


@router.post("/index", response_model=KBIndexResponse)
async def index_project_kb(
    project_id: uuid.UUID,
    payload: KBIndexRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    rag_service: RAGService = Depends(get_rag_service),
) -> KBIndexResponse:
    docs_indexed, chunks_indexed, rag_enabled = await rag_service.index_project(
        db, user.id, project_id, mode=payload.mode if payload else "incremental",
    )
    return KBIndexResponse(
        project_id=project_id,
        docs_indexed=docs_indexed,
        chunks_indexed=chunks_indexed,
        rag_enabled=rag_enabled,
    )


@router.post("/search", response_model=KBSearchResponse)
async def search_project_kb(
    project_id: uuid.UUID,
    payload: KBSearchRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
    rag_service: RAGService = Depends(get_rag_service),
) -> KBSearchResponse:
    # Enforce project ownership before querying knowledge_chunks.
    await project_service.get_owned_project(db, user.id, project_id)
    chunks = await rag_service.search(str(project_id), payload.query, payload.top_k)
    return KBSearchResponse(
        project_id=project_id,
        query=payload.query,
        citations=[CitationOut(**c.to_citation_dict()) for c in chunks],
    )


@router.delete("", status_code=204)
async def clear_project_kb(
    project_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    rag_service: RAGService = Depends(get_rag_service),
) -> Response:
    await rag_service.clear_project(db, user.id, project_id)
    return Response(status_code=204)
