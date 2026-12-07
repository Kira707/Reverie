"""Regression coverage for B5.2 workspace HTTP and index publication."""

from __future__ import annotations

import asyncio
import hashlib
import sys
import threading
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from backend.core.config import Settings
from backend.core.database import DatabaseManager
from backend.core.errors import UpstreamError
from backend.core.redis import InMemoryCoordinator
from backend.core.security import hash_invite_code
from backend.main import create_app
from backend.models import Base, InviteCode, KnowledgeChunk, Project
from backend.reverie_runtime.context_engine.skills import read_skill_resource, scan_project_skills
from backend.services.rag_service import OpenAIEmbeddingClient


@pytest.fixture
async def workspace(tmp_path):
    db = DatabaseManager.from_url(f"sqlite+aiosqlite:///{(tmp_path / 'db.sqlite').as_posix()}")
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with db.session_factory() as session:
        session.add(InviteCode(code_hash=hash_invite_code("INV-B52"), max_uses=1))
        await session.commit()
    coordinator = InMemoryCoordinator()
    changes = []

    async def record(owner_id, project_id, revision, **kwargs):
        changes.append((owner_id, project_id, revision))

    app = create_app(
        settings=Settings(env="test", data_dir=tmp_path / "workspace", max_upload_bytes=130_000),
        db=db, coordinator=coordinator, enable_process_pool=False,
    )
    try:
        async with app.router.lifespan_context(app):
            publish = app.state.event_bus.files_changed

            async def track(owner_id, project_id, revision, **kwargs):
                await record(owner_id, project_id, revision, **kwargs)
                await publish(owner_id, project_id, revision, **kwargs)

            app.state.project_service._publish_files_changed = track
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
                user = await client.post("/api/auth/register", json={
                    "username": "b52tester", "email": "b52@example.test",
                    "password": "StrongPassword123!", "invite_code": "INV-B52",
                })
                assert user.status_code == 201, user.text
                client.headers["X-CSRF-Token"] = user.json()["csrf_token"]
                project = await client.post("/api/projects", json={"name": "B5.2"})
                assert project.status_code == 201, project.text
                pid = uuid.UUID(project.json()["id"])
                root = app.state.project_service.workspace_dir(pid)
                yield client, f"/api/projects/{pid}", root, db, app, changes
    finally:
        await db.dispose()


async def test_upload_limits_and_text_edit_cas(workspace):
    client, project, root, _, _, changes = workspace
    files = f"{project}/files"
    (root / "note.txt").write_text("existing", encoding="utf-8")
    before = sorted(path.name for path in root.iterdir())
    rejected = await client.post(files, files={"file": ("note.txt", b"a" * 150_000)})
    assert rejected.status_code == 413
    assert sorted(path.name for path in root.iterdir()) == before
    assert (root / "note.txt").read_text(encoding="utf-8") == "existing"

    text = "a" * (256 * 1024 - 1) + "汉字\n"
    (root / "note.txt").write_bytes(text.encode())
    params = {"path": "note.txt"}
    preview = (await client.get(f"{files}/preview", params=params)).json()
    assert preview["truncated"] is True and preview["editable"] is False
    assert preview["content"] == "a" * (256 * 1024 - 1)
    full = (await client.get(f"{files}/preview", params={**params, "full": True})).json()
    assert full["content"] == text and full["editable"] is True and full["truncated"] is False
    assert full["etag"] == preview["etag"]

    responses = await asyncio.gather(*(
        client.put(files, json={**params, "content": value, "expected_etag": full["etag"]})
        for value in ("first replacement", "second replacement")
    ))
    updated = next(response.json() for response in responses if response.status_code == 200)
    conflict = next(response.json() for response in responses if response.status_code == 412)
    assert conflict["error"]["details"]["current_etag"] == updated["etag"] != full["etag"]
    assert updated["files_revision"] == 1 == changes[-1][2]
    assert (await client.put(files, json={"path": "missing.txt", "content": "x"})).status_code == 404
    assert (await client.put(files, json={**params, "content": "x" * (2 * 1024 * 1024 + 1)})).status_code == 413

    (root / "large.txt").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    large = (await client.get(f"{files}/preview", params={"path": "large.txt", "full": True})).json()
    assert large["editable"] is False and large["truncated"] is True
    assert (await client.put(files, json={"path": "large.txt", "content": "x"})).status_code == 413

    (root / "handbook.md").write_bytes(b"long line\r\n" * 200_000 + "Evidence\nConclusion\n".encode())
    window = await client.get(f"{files}/preview", params={
        "path": "handbook.md", "start_line": 200_001, "end_line": 200_002,
    })
    assert window.status_code == 200
    body = window.json()
    assert body["first_line"] == 200_001 and body["last_line"] == body["total_lines"] == 200_002
    assert body["content"] == "Evidence\nConclusion" and not body["editable"]


@pytest.mark.parametrize("prefix", [".agents/skills", ".reverie/skills"])
async def test_project_skill_status_is_versioned_and_isolated(workspace, prefix):
    client, project, root, db, app, _ = workspace
    project_id = uuid.UUID(project.rsplit("/", 1)[1])
    service = app.state.project_service
    package = root / prefix / "release-check"
    (package / "references").mkdir(parents=True)
    skill_file = package / "SKILL.md"
    skill_file.write_text(
        "---\nname: release-check\ndescription: Verify a release\nmode: pull\n"
        "---\nRead the release notes.\n", encoding="utf-8",
    )
    resource = package / "references" / "checks.md"
    resource.write_text("Check the published note.\n", encoding="utf-8")
    skills_path = f"{project}/skills"
    action = f"{skills_path}/release-check"

    async def active(owner_override=None):
        async with db.session_factory() as session:
            row = await session.get(Project, project_id)
            return await service.resolve_project_skills(row, owner_override or row.owner_id)

    async def listed():
        response = await client.get(skills_path)
        assert response.status_code == 200
        return response.json()["skills"][0]

    current = await listed()
    assert current["status"] == "active"
    assert current["path"] == f"{prefix}/release-check/SKILL.md"
    assert current["resources"] == [f"{prefix}/release-check/references/checks.md"]
    (record,) = await active()
    assert record.name == "release-check" and await active(uuid.uuid4()) == []
    assert read_skill_resource(record, "references/checks.md", 1)[0] == "Check the published note.\n"
    second = await client.post("/api/projects", json={"name": "Other project"})
    other_project = f"/api/projects/{second.json()['id']}"
    assert (await client.get(f"{other_project}/skills")).json()["skills"] == []

    resource.write_text("Edited after scanning.\n", encoding="utf-8")
    assert (await listed())["status"] == "active" and (await active())[0].revision != record.revision
    assert (await client.patch(action, json={
        "status": "disabled", "expected_revision": current["revision"],
    })).status_code == 409
    with pytest.raises(ValueError, match="changed after scanning"):
        read_skill_resource(record, "references/checks.md", 1)
    for status in ("disabled", "active"):
        updated = await client.patch(action, json={"status": status, "expected_revision": (await listed())["revision"]})
        assert updated.status_code == 200 and updated.json()["status"] == status
        assert f"status: {status}" in skill_file.read_text(encoding="utf-8")
        assert bool(await active()) == (status == "active")


def test_project_skill_scan_prefers_primary_paths_and_bounds_package_files(tmp_path):
    def write(prefix, slug, document):
        path = tmp_path / prefix / slug / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(document)
        return path

    shared = b"---\nname: shared\ndescription: Both paths\n---\nSame name."
    legacy = write(".reverie/skills", "shared", shared)
    primary = write(".agents/skills", "shared", shared.replace(b"Both paths", b"Primary path"))
    write(".agents/skills", "oversize", b"x" * (2 * 1024 * 1024 + 1))
    scan = scan_project_skills(tmp_path)
    [skill] = scan.skills
    [error] = scan.diagnostics
    assert skill.source_path == primary.relative_to(tmp_path).as_posix() and skill.description == "Primary path"
    assert error.path == ".agents/skills/oversize/SKILL.md" and "2 MiB" in error.message

    primary.write_bytes(shared.replace(b"---\nSame name.", b"status: disabled\n---\nSame name."))
    [skill] = scan_project_skills(tmp_path).skills
    assert skill.source_path == primary.relative_to(tmp_path).as_posix() and skill.status == "disabled"
    primary.unlink()
    [skill] = scan_project_skills(tmp_path).skills
    assert skill.source_path == legacy.relative_to(tmp_path).as_posix() and skill.status == "active"


def test_project_skill_scan_rejects_linked_skill_roots(tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    (workspace / ".agents").mkdir(parents=True)
    (outside / "linked-skill").mkdir(parents=True)
    (outside / "linked-skill" / "SKILL.md").write_text(
        "---\nname: linked-skill\ndescription: Escaped package\n---\nExternal instructions.", encoding="utf-8",
    )
    link = workspace / ".agents" / "skills"
    if sys.platform == "win32":
        from _winapi import CreateJunction

        CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    assert scan_project_skills(workspace).skills == ()


async def test_companions_inline_media_and_index_cleanup(workspace, monkeypatch):
    client, project, root, db, _, changes = workspace
    files, kb = f"{project}/files", f"{project}/kb"

    def parse(path):
        raw = Path(path).read_bytes()
        if b"invalid" in raw:
            raise ValueError("could not parse this document")
        return raw.splitlines()[1].decode()

    monkeypatch.setattr("backend.services.project_service.parse_document_worker", parse)
    parsed = {}
    for rel, content in (("alpha/report.pdf", "Alpha research"), ("beta/report.pdf", "Beta research")):
        raw = f"%PDF-1.7\n{content}".encode()
        response = await client.post(
            files, params={"await_parse": True}, data={"path": rel.replace("/", "\\")},
            files={"file": ("report.pdf", raw)},
        )
        assert response.status_code == 201, response.text
        assert response.json()["parse_status"] == "ready"
        expected = f".parsed/v2/{hashlib.sha256(rel.encode()).hexdigest()[:32]}.md"
        assert response.json()["parsed_path"] == expected
        parsed[rel] = expected
        preview = (await client.get(f"{files}/preview", params={"path": rel})).json()
        assert preview["preview_kind"] == "pdf" and not preview["editable"]
        assert preview["content"] == "" and preview["parsed_content"] == content
        assert preview["parse_status"] == "ready" and preview["parsed_path"] == expected
        entries = (await client.get(files)).json()["entries"]
        assert next(entry for entry in entries if entry["path"] == rel)["parse_status"] == "ready"
        inline = await client.get(preview["inline_url"], headers={"Range": "bytes=0-7"})
        assert inline.status_code == 206 and inline.content == b"%PDF-1.7"
        assert inline.headers["ETag"] == preview["etag"]
        assert inline.headers["Content-Disposition"].startswith("inline")
        assert inline.headers["X-Content-Type-Options"] == "nosniff"
        assert (await client.get(preview["inline_url"], headers={"If-None-Match": preview["etag"]})).status_code == 304
        assert (await client.put(files, json={"path": rel, "content": "replacement"})).status_code == 415
    assert len({revision for _, _, revision in changes}) == 4

    (root / "unsafe.svg").write_text("<svg/>", encoding="utf-8")
    for rel in ("unsafe.svg", "fake.png"):
        (root / rel).write_bytes(b"non-image text")
        assert (await client.get(f"{files}/raw", params={"path": rel})).status_code == 415
    (root / "raster.gif").write_bytes(b"GIF89a" + bytes(20))
    assert (await client.get(f"{files}/raw", params={"path": "raster.gif"})).headers["Content-Type"] == "image/gif"

    (root / "note.md").write_text("Working notes", encoding="utf-8")
    (root / ".parsed" / "orphan.md").write_text("Never index this", encoding="utf-8")
    response = await client.post(f"{kb}/index", json={"mode": "rebuild"})
    assert response.status_code == 200, response.text
    assert response.json()["docs_indexed"] == 3
    assert (await client.patch(f"{files}/rename", json={"old_path": "alpha", "new_path": "moved"})).status_code == 200
    assert not (root / parsed["alpha/report.pdf"]).exists()
    assert (await client.delete(files, params={"path": "beta/report.pdf"})).status_code == 204
    assert not (root / parsed["beta/report.pdf"]).exists()
    assert (await client.put(files, json={"path": "note.md", "content": "Revised notes"})).status_code == 200
    async with db.session_factory() as session:
        rows = (await session.scalars(select(KnowledgeChunk))).all()
    assert {row.source_path for row in rows} == {"moved/report.pdf"}
    moved = (await client.get(f"{files}/preview", params={"path": "moved/report.pdf"})).json()
    assert moved["parsed_content"] == "Alpha research"
    assert {row.metadata_json["parsed_path"] for row in rows} == {moved["parsed_path"]}
    assert {row.source_sha256 for row in rows} == {hashlib.sha256(b"%PDF-1.7\nAlpha research").hexdigest()}

    failure = await client.post(
        files, params={"await_parse": True}, files={"file": ("bad.pdf", b"%PDF-1.7\ninvalid")},
    )
    assert failure.json()["parse_status"] == "failed"
    bad = (await client.get(f"{files}/preview", params={"path": "bad.pdf"})).json()
    assert bad["parse_status"] == "failed" and "could not parse" in bad["parse_error"]
    assert bad["parsed_content"] is None and (await client.get(bad["inline_url"])).status_code == 200


async def test_stale_background_parse_cannot_restore_deleted_companion(workspace, monkeypatch):
    client, project, root, _, app, _ = workspace
    files = f"{project}/files"
    entered, release = threading.Event(), threading.Event()

    def parse(_):
        entered.set()
        if not release.wait(5):
            raise TimeoutError("test parser was not released")
        return "stale result"

    monkeypatch.setattr("backend.services.project_service.parse_document_worker", parse)
    response = await client.post(files, files={"file": ("queued.docx", b"document")})
    assert response.json()["parse_status"] == "queued"
    task, = app.state.project_service._jobs
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        preview = (await client.get(f"{files}/preview", params={"path": "queued.docx"})).json()
        assert preview["parse_status"] == "queued" and preview["content"] == ""
        assert (await client.delete(files, params={"path": "queued.docx"})).status_code == 204
    finally:
        release.set()
    await task
    assert not (root / response.json()["parsed_path"]).exists()


async def test_index_clear_cannot_be_undone_by_an_inflight_rebuild(workspace, monkeypatch):
    client, project, root, _, app, _ = workspace
    kb = f"{project}/kb"
    (root / "notes.md").write_text("Index input", encoding="utf-8")
    assert (await client.post(f"{kb}/index")).status_code == 200
    before = (await client.get(kb)).json()
    entered, release = asyncio.Event(), asyncio.Event()
    embedder = app.state.rag_service._embedder
    original = embedder.embed

    async def paused_embed(texts):
        entered.set()
        await release.wait()
        return await original(texts)

    monkeypatch.setattr(embedder, "embed", paused_embed)
    rebuild = asyncio.create_task(client.post(f"{kb}/index", json={"mode": "rebuild"}))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        assert (await client.get(kb)).json() == before
        assert (await client.delete(kb)).status_code == 204
    finally:
        release.set()
    assert (await rebuild).status_code == 409
    assert (await client.get(kb)).json()["chunks_count"] == 0


async def test_file_update_restores_original_when_index_sync_fails(workspace, monkeypatch):
    client, project, root, _, app, changes = workspace
    (root / "notes.md").write_text("Index input", encoding="utf-8")
    assert (await client.post(f"{project}/kb/index")).status_code == 200
    before = (await client.get(f"{project}/kb")).json()

    async def fail_sync(*_):
        raise UpstreamError("Index write unavailable")

    monkeypatch.setattr(app.state.project_service, "_sync_chunks", fail_sync)
    result = await client.put(f"{project}/files", json={"path": "notes.md", "content": "failed edit"})
    assert result.status_code == 502
    assert (root / "notes.md").read_text(encoding="utf-8") == "Index input"
    assert (await client.get(f"{project}/kb")).json() == before
    assert not changes
    assert not list(root.parent.glob(".workspace-change-*"))


@pytest.mark.parametrize("fault", ("short", "dimension", "nonfinite"))
async def test_bad_embedding_preserves_active_generation(workspace, monkeypatch, fault):
    client, project, root, _, app, _ = workspace
    kb = f"{project}/kb"
    (root / "notes.md").write_text("Reverie published notes", encoding="utf-8")
    assert (await client.post(f"{kb}/index", json={"mode": "rebuild"})).status_code == 200
    active = (await client.get(kb)).json()
    published = (await client.post(f"{kb}/search", json={"query": "published"})).json()["citations"]
    assert published
    embedder = app.state.rag_service._embedder
    original = embedder.embed

    async def bad_embed(texts):
        vectors = await original(texts)
        if fault == "short":
            return vectors[:-1]
        if fault == "dimension":
            return [vectors[0][:-1], *vectors[1:]]
        vectors[0][0] = float("nan")
        return vectors

    with monkeypatch.context() as patch:
        patch.setattr(embedder, "embed", bad_embed)
        failure = await client.post(f"{kb}/index", json={"mode": "rebuild"})
        assert failure.status_code == 502, failure.text
    assert (await client.get(kb)).json() == active
    assert (await client.post(f"{kb}/search", json={"query": "published"})).json()["citations"] == published


@pytest.mark.parametrize("indices", ([0, 0], [1, 0], [0, 2], [0], [0, 1, 2]))
async def test_embedding_http_rejects_invalid_batch_indices(indices):
    def respond(_):
        return httpx.Response(200, json={"data": [{"index": i, "embedding": [0.0]} for i in indices]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        embedder = OpenAIEmbeddingClient(base_url="https://embedding.example.test", api_key="unused", model="test", client=http)
        with pytest.raises(UpstreamError):
            await embedder.embed(["first", "second"])
