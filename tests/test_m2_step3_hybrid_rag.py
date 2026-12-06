"""M2 Step 3 verification: Hybrid RAG chunking, RRF+Rerank retrieval, kb_search tool, and /kb routes."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from backend.core.config import Settings
from backend.core.database import DatabaseManager
from backend.core.redis import InMemoryCoordinator
from backend.core.security import hash_invite_code
from backend.main import create_app
from backend.models import Base, InviteCode, Project, User
from backend.reverie_runtime.protocols import ToolContext
from backend.reverie_runtime.tools import build_runtime_registry
from backend.services.rag_service import chunk_parsed_markdown

_REQUIRED_CITATION_KEYS = {
    "chunk_id",
    "doc_name",
    "page_no",
    "parsed_path",
    "start_line",
    "end_line",
    "snippet",
    "vector_score",
    "fts_score",
    "rrf_score",
    "rerank_score",
}


def test_chunk_parsed_markdown_tracks_exact_line_ranges_and_pages() -> None:
    md = "\n".join(
        [
            "# Title",
            "Intro paragraph about Reverie event sourcing.",
            "--- end of page=0 ---",
            "## Section 2",
            "Prefix cache hit rate reaches 94.2% on long trajectories.",
            "Gold Document Recall is 88.5%.",
        ]
    )
    chunks = chunk_parsed_markdown(
        md,
        doc_name="paper.pdf",
        parsed_path=".parsed/paper.md",
        max_chars=120,
        overlap_lines=0,
    )
    assert len(chunks) == 2
    assert chunks[0].page_no == 1
    assert chunks[0].start_line == 1 and chunks[0].end_line == 2
    assert chunks[1].page_no == 2
    assert chunks[1].start_line == 4 and chunks[1].end_line == 6
    assert "94.2%" in chunks[1].content


async def test_hybrid_rag_index_search_citations_and_kb_tool(tmp_path: Path) -> None:
    db = DatabaseManager.from_url("sqlite+aiosqlite:///:memory:")
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with db.session_factory() as s:
        s.add(InviteCode(code_hash=hash_invite_code("INV-RAG"), initial_quota_usd=5, max_uses=5))
        await s.commit()

    app = create_app(
        settings=Settings(env="test", data_dir=tmp_path / "ws_rag"),
        db=db,
        coordinator=InMemoryCoordinator(),
        enable_process_pool=False,
    )

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            r_reg = await client.post(
                "/api/auth/register",
                json={
                    "username": "raguser",
                    "email": "rag@reverie.dev",
                    "password": "StrongPassword123!",
                    "invite_code": "INV-RAG",
                },
            )
            assert r_reg.status_code == 201
            headers = {"X-CSRF-Token": r_reg.json()["csrf_token"]}
            project_id = (await client.get("/api/projects")).json()[0]["id"]
            async with db.session_factory() as session:
                outsider = User(username="outsider", email="outsider@reverie.dev", password_hash="unused")
                session.add(outsider)
                await session.flush()
                foreign_project = Project(owner_id=outsider.id, name="Private")
                session.add(foreign_project)
                await session.commit()
                foreign_kb = f"/api/projects/{foreign_project.id}/kb"

            assert (await client.get(foreign_kb)).status_code == 404
            assert (await client.post(f"{foreign_kb}/index", headers=headers)).status_code == 404
            assert (await client.post(f"{foreign_kb}/search", headers=headers, json={"query": "prefix cache"})).status_code == 404
            assert (await client.delete(foreign_kb, headers=headers)).status_code == 404

            kb = f"/api/projects/{project_id}/kb"
            initial = (await client.get(kb)).json()
            assert initial == {"enabled": False, "active_generation": 1, "docs_count": 0, "chunks_count": 0}
            response = await client.post(f"{kb}/index", headers=headers, json={"mode": "rebuild"})
            assert response.status_code == 200, response.text
            assert response.json()["docs_indexed"] >= 1
            assert response.json()["chunks_indexed"] >= 1
            assert response.json()["rag_enabled"] is True
            active = (await client.get(kb)).json()
            assert active["active_generation"] == initial["active_generation"] + 1
            assert active["chunks_count"] == response.json()["chunks_indexed"]

            # 2. Query backend RAGService and verify full 11-field citation contract.
            response = await client.post(f"{kb}/search", headers=headers, json={
                "query": "prefix cache hit rate 94.2%", "top_k": 3,
            })
            assert response.status_code == 200, response.text
            citations = response.json()["citations"]
            assert len(citations) >= 1
            top = citations[0]
            assert _REQUIRED_CITATION_KEYS <= set(top.keys())
            assert top["parsed_path"] == ".parsed/reverie_architecture_paper.md"
            assert top["start_line"] >= 1 and top["end_line"] >= top["start_line"]
            assert top["rrf_score"] > 0 and top["rerank_score"] > 0

            # Verify line range actually resolves back to the source .parsed/ file.
            preview = (
                await client.get(
                    f"/api/projects/{project_id}/files/preview",
                    params={"path": top["parsed_path"]},
                )
            ).json()["content"]
            lines = preview.splitlines()
            highlighted_span = "\n".join(lines[top["start_line"] - 1 : top["end_line"]])
            assert "94.2%" in highlighted_span or "Prefix Cache" in highlighted_span

            # 3. Verify kb_search builtin tool formats [ref:...] and returns structured citations[].
            reg = build_runtime_registry(include_sandbox=False, include_workflow=False, include_rag=True)
            tctx = ToolContext(
                session_id="s-rag",
                project_id=project_id,
                workspace_root=app.state.project_service.workspace_dir(project_id),
                call_id="c_kb_1",
                retriever=app.state.rag_service,
            )
            out = await reg.execute(
                "kb_search",
                json.dumps({"query": "Gold Document Recall 88.5%", "top_k": 3}),
                tctx,
            )
            assert not out.is_error
            assert f"[ref:{out.citations[0]['chunk_id']}" in out.content
            assert _REQUIRED_CITATION_KEYS <= set(out.citations[0].keys())

            response = await client.post(f"{kb}/index", headers=headers, json={"mode": "incremental"})
            assert response.json()["chunks_indexed"] == 0
            assert (await client.get(kb)).json() == active
            assert (await client.delete(kb, headers=headers)).status_code == 204
            cleared = (await client.get(kb)).json()
            assert cleared == {
                "enabled": False, "active_generation": active["active_generation"] + 1,
                "docs_count": 0, "chunks_count": 0,
            }

    await db.dispose()
