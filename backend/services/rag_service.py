"""Hybrid RAG service: line-aware chunking, cloud/local Embedding+Rerank, pgvector+tsvector RRF."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.core.config import Settings
from backend.core.errors import NotFoundError, UpstreamError
from backend.core.redis import CoordinationBackend
from backend.models import KnowledgeChunk, Project
from backend.reverie_runtime.protocols import RetrievedChunk
from backend.services.project_service import ProjectService

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]")
_PAGE_MARKER_RE = re.compile(r"^(?:-----+|<!--\s*page\s*(\d+)\s*-->)$", re.IGNORECASE)
_RRF_K = 60.0


@dataclass(frozen=True, slots=True)
class MarkdownChunk:
    doc_name: str
    parsed_path: str
    page_no: int | None
    chunk_index: int
    start_line: int
    end_line: int
    content: str


def _tokenize(text_str: str) -> list[str]:
    return [tok.lower() for tok in _TOKEN_RE.findall(text_str)]


def chunk_parsed_markdown(
    markdown_text: str,
    *,
    doc_name: str,
    parsed_path: str,
    max_chars: int = 800,
    overlap_lines: int = 2,
) -> list[MarkdownChunk]:
    """Split a `.parsed/*.md` file into semantic chunks with exact 1-based line ranges & page numbers."""
    lines = markdown_text.splitlines()
    if not lines:
        return []

    chunks: list[MarkdownChunk] = []
    cur_lines: list[tuple[int, str, int]] = []  # (1-based line_no, text, page_no)
    cur_chars = 0
    page_no = 1

    def _flush() -> None:
        nonlocal cur_lines, cur_chars
        non_empty = [item for item in cur_lines if item[1].strip()]
        if not non_empty:
            cur_lines = []
            cur_chars = 0
            return
        start_line = cur_lines[0][0]
        end_line = cur_lines[-1][0]
        chunk_page = cur_lines[0][2]
        body = "\n".join(item[1] for item in cur_lines).strip()
        chunks.append(
            MarkdownChunk(
                doc_name=doc_name,
                parsed_path=parsed_path,
                page_no=chunk_page,
                chunk_index=len(chunks),
                start_line=start_line,
                end_line=end_line,
                content=body,
            )
        )
        if overlap_lines > 0 and len(cur_lines) > overlap_lines:
            cur_lines = cur_lines[-overlap_lines:]
            cur_chars = sum(len(item[1]) + 1 for item in cur_lines)
        else:
            cur_lines = []
            cur_chars = 0

    for idx, line in enumerate(lines, start=1):
        m = _PAGE_MARKER_RE.match(line.strip())
        if m:
            _flush()
            page_no = int(m.group(1)) if m.group(1) else page_no + 1
            continue

        # Flush cleanly before a major Markdown heading when buffer already holds substantial text.
        if line.startswith("#") and cur_chars >= max_chars // 3:
            _flush()

        cur_lines.append((idx, line, page_no))
        cur_chars += len(line) + 1

        if cur_chars >= max_chars and (not line.strip() or cur_chars >= int(max_chars * 1.25)):
            _flush()

    if cur_lines:
        _flush()
    return chunks


class EmbeddingClient(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class RerankClient(Protocol):
    async def rerank(
        self, query: str, documents: list[str], top_n: int
    ) -> list[tuple[int, float]]: ...


class OpenAIEmbeddingClient:
    """OpenAI-compatible cloud `/embeddings` HTTP client."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 60.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._client = client
        self._timeout_s = timeout_s

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        endpoint = (
            self._base_url
            if self._base_url.endswith("/embeddings")
            else f"{self._base_url}/embeddings"
        )
        owns = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self._timeout_s)
        try:
            resp = await client.post(
                endpoint,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={"model": self._model, "input": texts},
            )
            if resp.status_code >= 400:
                raise UpstreamError(f"Embedding API HTTP {resp.status_code}: {resp.text[:300]}")
            data = resp.json().get("data") or []
            ordered = sorted(data, key=lambda item: int(item.get("index", 0)))
            return [[float(x) for x in item["embedding"]] for item in ordered]
        except httpx.HTTPError as exc:
            raise UpstreamError(f"Embedding API transport error: {exc}") from exc
        finally:
            if owns:
                await client.aclose()


class DeterministicHashEmbeddingClient:
    """Deterministic local unit-vector projection for offline tests and keyless dev runs."""

    def __init__(self, dim: int = 1536) -> None:
        self._dim = dim

    def _embed_one(self, text_str: str) -> list[float]:
        vec = [0.0] * self._dim
        tokens = _tokenize(text_str)
        if not tokens:
            return vec
        for tok in tokens:
            digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "big") % self._dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [round(v / norm, 6) for v in vec]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]


class HTTPRerankClient:
    """Cloud Rerank API client compatible with Jina / BGE / Cohere `/rerank` endpoints."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 30.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._client = client
        self._timeout_s = timeout_s

    async def rerank(
        self, query: str, documents: list[str], top_n: int
    ) -> list[tuple[int, float]]:
        if not documents:
            return []
        endpoint = (
            self._base_url
            if self._base_url.endswith("/rerank")
            else f"{self._base_url}/rerank"
        )
        owns = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self._timeout_s)
        try:
            resp = await client.post(
                endpoint,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={
                    "model": self._model,
                    "query": query,
                    "documents": documents,
                    "top_n": min(top_n, len(documents)),
                },
            )
            if resp.status_code >= 400:
                raise UpstreamError(f"Rerank API HTTP {resp.status_code}: {resp.text[:300]}")
            results = resp.json().get("results") or []
            return [
                (int(r["index"]), float(r.get("relevance_score", r.get("score", 0.0))))
                for r in results
            ]
        except httpx.HTTPError as exc:
            raise UpstreamError(f"Rerank API transport error: {exc}") from exc
        finally:
            if owns:
                await client.aclose()


class LexicalRerankClient:
    """Deterministic lexical overlap + exact-phrase reranker for offline tests."""

    async def rerank(
        self, query: str, documents: list[str], top_n: int
    ) -> list[tuple[int, float]]:
        q_tokens = set(_tokenize(query))
        q_lower = query.strip().lower()
        scored: list[tuple[int, float]] = []
        for idx, doc in enumerate(documents):
            d_tokens = set(_tokenize(doc))
            overlap = len(q_tokens & d_tokens) / max(1, len(q_tokens))
            phrase_bonus = 0.35 if q_lower and q_lower in doc.lower() else 0.0
            scored.append((idx, round(min(1.0, overlap * 0.65 + phrase_bonus), 6)))
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[:top_n]


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return max(0.0, dot / (na * nb))


def _lexical_fts_score(query: str, content: str) -> float:
    q_tokens = _tokenize(query)
    if not q_tokens:
        return 0.0
    d_tokens = _tokenize(content)
    if not d_tokens:
        return 0.0
    counts: dict[str, int] = {}
    for tok in d_tokens:
        counts[tok] = counts.get(tok, 0) + 1
    tf_sum = sum(counts.get(tok, 0) / (counts.get(tok, 0) + 1.5) for tok in set(q_tokens))
    return tf_sum / max(1, len(set(q_tokens)))


def _make_snippet(content: str, query: str, max_len: int = 240) -> str:
    compact = " ".join(content.split())
    if len(compact) <= max_len:
        return compact
    q_tokens = _tokenize(query)
    lower = compact.lower()
    pos = -1
    for tok in q_tokens:
        idx = lower.find(tok)
        if idx >= 0:
            pos = idx
            break
    if pos < 0:
        return compact[:max_len] + "..."
    start = max(0, pos - max_len // 3)
    end = min(len(compact), start + max_len)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(compact) else ""
    return f"{prefix}{compact[start:end]}{suffix}"


class RAGService:
    """Hybrid RAG indexing & retrieval implementing ``reverie_runtime.protocols.KnowledgeRetriever``."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        project_service: ProjectService,
        coordinator: CoordinationBackend,
        embedding_client: EmbeddingClient | None = None,
        rerank_client: RerankClient | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._projects = project_service
        self._coordinator = coordinator

        if embedding_client is not None:
            self._embedder: EmbeddingClient = embedding_client
        elif settings.embedding_base_url and settings.embedding_api_key:
            self._embedder = OpenAIEmbeddingClient(
                base_url=settings.embedding_base_url,
                api_key=settings.embedding_api_key,
                model=settings.embedding_model,
                client=http_client,
            )
        else:
            self._embedder = DeterministicHashEmbeddingClient(dim=settings.embedding_dim)

        if rerank_client is not None:
            self._reranker: RerankClient = rerank_client
        elif settings.rerank_base_url and settings.rerank_api_key:
            self._reranker = HTTPRerankClient(
                base_url=settings.rerank_base_url,
                api_key=settings.rerank_api_key,
                model=settings.rerank_model,
                client=http_client,
            )
        else:
            self._reranker = LexicalRerankClient()

    async def _embed_query_cached(self, query: str) -> list[float]:
        key_hash = hashlib.sha256(
            f"{self._settings.embedding_model}:{query.strip()}".encode("utf-8")
        ).hexdigest()
        cached = await self._coordinator.get_embedding_cache(key_hash)
        if cached is not None:
            return cached
        vectors = await self._embedder.embed([query])
        vec = vectors[0] if vectors else []
        if vec:
            await self._coordinator.set_embedding_cache(key_hash, vec, ttl_s=3600)
        return vec

    async def index_project(
        self, db: AsyncSession, owner_id: uuid.UUID, project_id: uuid.UUID
    ) -> tuple[int, int, bool]:
        """Scan `.parsed/*.md` files, build embeddings + tsvector, and persist to knowledge_chunks."""
        project = await self._projects.get_owned_project(db, owner_id, project_id)
        ws = self._projects.workspace_dir(project_id)
        parsed_dir = ws / ".parsed"

        def _read_parsed_files() -> list[tuple[str, str, str]]:
            if not parsed_dir.exists():
                return []
            source_map: dict[str, str] = {}
            catalog_fp = parsed_dir / "catalog.json"
            if catalog_fp.exists():
                try:
                    cat = json.loads(catalog_fp.read_text(encoding="utf-8"))
                    for src_rel, entry in (cat.get("documents") or {}).items():
                        p_rel = str(entry.get("parsed_path") or "")
                        if p_rel:
                            source_map[p_rel] = str(src_rel)
                except json.JSONDecodeError:
                    pass

            files: list[tuple[str, str, str]] = []
            for fp in sorted(parsed_dir.glob("*.md"), key=lambda p: p.name):
                rel = f".parsed/{fp.name}"
                doc_name = Path(source_map.get(rel, fp.name)).name
                files.append((doc_name, rel, fp.read_text(encoding="utf-8", errors="replace")))
            return files

        parsed_files = await asyncio.to_thread(_read_parsed_files)
        all_chunks: list[MarkdownChunk] = []
        for doc_name, parsed_path, md_text in parsed_files:
            all_chunks.extend(
                chunk_parsed_markdown(md_text, doc_name=doc_name, parsed_path=parsed_path)
            )

        vectors = (
            await self._embedder.embed([c.content for c in all_chunks])
            if all_chunks
            else []
        )

        is_pg = bool(db.bind and db.bind.dialect.name == "postgresql")
        await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.project_id == project_id))

        for chunk, vec in zip(all_chunks, vectors):
            record = KnowledgeChunk(
                project_id=project_id,
                doc_name=chunk.doc_name,
                page_no=chunk.page_no,
                chunk_index=chunk.chunk_index,
                content=chunk.content,
                embedding=vec,
                tsv=func.to_tsvector("simple", chunk.content) if is_pg else chunk.content.lower(),
                metadata_json={
                    "doc_name": chunk.doc_name,
                    "parsed_path": chunk.parsed_path,
                    "page_no": chunk.page_no,
                    "start_line": chunk.start_line,
                    "end_line": chunk.end_line,
                },
            )
            db.add(record)

        project.rag_enabled = True
        await db.commit()
        return len(parsed_files), len(all_chunks), project.rag_enabled

    async def search(
        self, project_id: str, query: str, top_k: int = 6
    ) -> list[RetrievedChunk]:
        """Hybrid vector + FTS recall -> RRF fusion -> Rerank, enforcing project_id scoping."""
        pid = uuid.UUID(str(project_id))
        clamped_k = max(1, min(20, int(top_k)))
        candidate_k = max(20, clamped_k * 3)
        q_vec = await self._embed_query_cached(query)

        async with self._session_factory() as db:
            project = await db.get(Project, pid)
            if project is None:
                raise NotFoundError("Project not found")

            is_pg = bool(db.bind and db.bind.dialect.name == "postgresql")
            if is_pg:
                candidates = await self._hybrid_recall_pg(db, pid, query, q_vec, candidate_k)
            else:
                candidates = await self._hybrid_recall_local(db, pid, query, q_vec, candidate_k)

        if not candidates:
            return []

        # Rerank top RRF candidates.
        rerank_pairs = await self._reranker.rerank(
            query, [c["row"].content for c in candidates], top_n=clamped_k
        )
        rerank_map = {idx: score for idx, score in rerank_pairs}

        ranked: list[RetrievedChunk] = []
        ordered_indices = [idx for idx, _ in rerank_pairs]
        for idx in ordered_indices:
            item = candidates[idx]
            row: KnowledgeChunk = item["row"]
            meta = dict(row.metadata_json or {})
            rr_score = float(rerank_map.get(idx, 0.0))
            ranked.append(
                RetrievedChunk(
                    chunk_id=str(row.id),
                    doc_name=row.doc_name,
                    page_no=row.page_no,
                    content=row.content,
                    score=rr_score,
                    parsed_path=str(meta.get("parsed_path") or f".parsed/{Path(row.doc_name).stem}.md"),
                    start_line=int(meta.get("start_line") or 1),
                    end_line=int(meta.get("end_line") or 1),
                    snippet=_make_snippet(row.content, query),
                    vector_score=float(item["vector_score"]),
                    fts_score=float(item["fts_score"]),
                    rrf_score=float(item["rrf_score"]),
                    rerank_score=rr_score,
                    metadata=meta,
                )
            )
        return ranked

    async def _hybrid_recall_pg(
        self,
        db: AsyncSession,
        project_id: uuid.UUID,
        query: str,
        q_vec: list[float],
        candidate_k: int,
    ) -> list[dict[str, Any]]:
        vec_dist = KnowledgeChunk.embedding.cosine_distance(q_vec)
        vec_rows = (
            await db.execute(
                select(KnowledgeChunk, (1.0 - vec_dist).label("vscore"))
                .where(KnowledgeChunk.project_id == project_id)
                .order_by(vec_dist.asc())
                .limit(candidate_k)
            )
        ).all()

        ts_q = func.plainto_tsquery("simple", query)
        fts_score_col = func.ts_rank_cd(KnowledgeChunk.tsv, ts_q)
        fts_rows = (
            await db.execute(
                select(KnowledgeChunk, fts_score_col.label("fscore"))
                .where(
                    KnowledgeChunk.project_id == project_id,
                    text("tsv @@ plainto_tsquery('simple', :q)").bindparams(q=query),
                )
                .order_by(fts_score_col.desc())
                .limit(candidate_k)
            )
        ).all()

        return self._fuse_rrf(vec_rows, fts_rows, candidate_k)

    async def _hybrid_recall_local(
        self,
        db: AsyncSession,
        project_id: uuid.UUID,
        query: str,
        q_vec: list[float],
        candidate_k: int,
    ) -> list[dict[str, Any]]:
        rows = list(
            (
                await db.execute(
                    select(KnowledgeChunk).where(KnowledgeChunk.project_id == project_id)
                )
            )
            .scalars()
            .all()
        )
        if not rows:
            return []

        vec_scored = sorted(
            ((r, _cosine_similarity(q_vec, list(r.embedding or []))) for r in rows),
            key=lambda x: -x[1],
        )[:candidate_k]
        fts_scored = sorted(
            (
                (r, score)
                for r in rows
                if (score := _lexical_fts_score(query, r.content)) > 0.0
            ),
            key=lambda x: -x[1],
        )[:candidate_k]

        return self._fuse_rrf(vec_scored, fts_scored, candidate_k)

    @staticmethod
    def _fuse_rrf(
        vec_rows: list[tuple[KnowledgeChunk, float]],
        fts_rows: list[tuple[KnowledgeChunk, float]],
        candidate_k: int,
    ) -> list[dict[str, Any]]:
        merged: dict[uuid.UUID, dict[str, Any]] = {}

        for rank, (row, vscore) in enumerate(vec_rows, start=1):
            entry = merged.setdefault(
                row.id,
                {"row": row, "vector_score": 0.0, "fts_score": 0.0, "rrf_score": 0.0},
            )
            entry["vector_score"] = float(vscore or 0.0)
            entry["rrf_score"] += 1.0 / (_RRF_K + rank)

        for rank, (row, fscore) in enumerate(fts_rows, start=1):
            entry = merged.setdefault(
                row.id,
                {"row": row, "vector_score": 0.0, "fts_score": 0.0, "rrf_score": 0.0},
            )
            entry["fts_score"] = float(fscore or 0.0)
            entry["rrf_score"] += 1.0 / (_RRF_K + rank)

        fused = sorted(merged.values(), key=lambda x: -x["rrf_score"])
        return fused[:candidate_k]
