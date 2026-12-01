"""Hybrid RAG knowledge base indexing and retrieval debug schemas."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, Field


class KBStatusResponse(BaseModel):
    enabled: bool
    active_generation: int
    docs_count: int
    chunks_count: int


class KBIndexRequest(BaseModel):
    mode: Literal["incremental", "rebuild"] = "incremental"


class KBIndexResponse(BaseModel):
    project_id: uuid.UUID
    docs_indexed: int
    chunks_indexed: int
    rag_enabled: bool


class KBSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=6, ge=1, le=20)


class CitationOut(BaseModel):
    chunk_id: str
    doc_name: str
    page_no: int | None = None
    parsed_path: str
    start_line: int
    end_line: int
    snippet: str
    vector_score: float
    fts_score: float
    rrf_score: float
    rerank_score: float


class KBSearchResponse(BaseModel):
    project_id: uuid.UUID
    query: str
    citations: list[CitationOut]
