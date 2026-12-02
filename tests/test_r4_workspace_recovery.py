"""R4 regressions for descriptor containment, upload limits, and recovery."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

import httpx
import pytest

from backend.core.paths import PathContainmentError, open_contained_file
from backend.core.redis import InMemoryCoordinator
from backend.main import create_app
from backend.models import Project
from backend.reverie_runtime.sandbox.workspace import WorkspaceQuotaManager
from backend.services.workspace_files import CATALOG_PATH, catalog_bytes, read_catalog
from test_b52_project_files_and_kb import workspace
from test_b32_sandbox_limits import worker


def test_contained_handle_keeps_the_open_file_after_replacement(tmp_path):
    file = tmp_path / "report.txt"
    file.write_bytes(b"original")
    with open_contained_file(tmp_path, "report.txt") as opened:
        file.rename(tmp_path / "old.txt")
        file.write_bytes(b"replacement")
        assert opened.read() == b"original"
    assert file.read_bytes() == b"replacement"


def test_contained_open_rejects_directories_and_traversal(tmp_path):
    (tmp_path / "folder").mkdir()
    with pytest.raises((ValueError, IsADirectoryError)):
        open_contained_file(tmp_path, "folder")
    for path in ("../file", "folder/../../file", str(tmp_path / "file"), "folder\\file:stream"):
        with pytest.raises(PathContainmentError):
            open_contained_file(tmp_path, path)


def test_contained_open_rejects_symlinks_at_every_component(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "inside").mkdir()
    (root / "inside" / "note.txt").touch()
    try:
        (root / "alias").symlink_to(root / "inside", target_is_directory=True)
        (root / "note.txt").symlink_to(root / "inside" / "note.txt")
        (root / "outside").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("requires filesystem symlink privileges")
    for path in ("alias/note.txt", "note.txt", "outside/workspace/inside/note.txt"):
        with pytest.raises(PathContainmentError):
            open_contained_file(root, path)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX named pipes")
def test_contained_open_rejects_fifo_without_waiting_for_a_writer(tmp_path):
    os.mkfifo(tmp_path / "pipe")
    with pytest.raises(ValueError, match="regular file"):
        open_contained_file(tmp_path, "pipe")


@pytest.mark.skipif(os.name != "posix", reason="requires directory descriptors")
def test_contained_open_cannot_follow_an_intermediate_directory_swap(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    inside = workspace / "inside"
    inside.mkdir(parents=True)
    (inside / "note").write_bytes(b"contained")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "note").write_bytes(b"outside workspace")
    original = os.open

    def swap_after_open(path, flags, *args, **kwargs):
        descriptor = original(path, flags, *args, **kwargs)
        if path == "inside":
            inside.rename(workspace / "old")
            inside.symlink_to(outside, target_is_directory=True)
        return descriptor

    monkeypatch.setattr(os, "open", swap_after_open)
    monkeypatch.setattr(os, "supports_dir_fd", {*os.supports_dir_fd, swap_after_open})
    with open_contained_file(workspace, "inside/note") as stream:
        assert stream.read() == b"contained"


@pytest.mark.skipif(os.name != "nt", reason="requires Windows junctions")
def test_contained_open_rejects_windows_junction(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "note").touch()
    linked = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(workspace / "link"), str(outside)], capture_output=True,
    )
    if linked.returncode:
        pytest.skip("filesystem does not allow junctions")
    with pytest.raises(PathContainmentError):
        open_contained_file(workspace, "link/note")


async def test_raw_stream_keeps_the_file_used_for_sniffing_and_etag(workspace, monkeypatch):
    client, project, root, *_ = workspace
    source = root / "report.pdf"
    source.write_bytes(b"%PDF-1.7\noriginal")
    from backend.services import project_service

    inspect = project_service.inspect_stream

    def substitute(stream, suffix, **kwargs):
        version = inspect(stream, suffix, **kwargs)
        source.rename(root / "previous.pdf")
        source.write_bytes(b"%PDF-1.7\nreplacement")
        return version

    monkeypatch.setattr(project_service, "inspect_stream", substitute)
    response = await client.get(f"{project}/files/raw", params={"path": source.name})
    assert response.status_code == 200
    assert response.content == b"%PDF-1.7\noriginal"


@pytest.mark.parametrize("project_quota", [False, True], ids=["file", "project"])
async def test_streaming_upload_replies_before_reading_full_body(workspace, project_quota):
    client, project, root, _, app, _ = workspace
    if project_quota:
        app.state.settings.max_workspace_bytes = 26_000
        (root / "existing.txt").write_bytes(b"x" * 10_000)
    files = f"{project}/files"
    sent = 0

    async def body():
        nonlocal sent
        if project_quota:
            yield b"--r4\r\nContent-Disposition: form-data; name=\"path\"\r\n\r\nbig.txt\r\n"
        yield b"--r4\r\nContent-Disposition: form-data; name=\"file\"; filename=\"big.txt\"\r\n\r\n"
        for _ in range(20):
            sent += 1
            yield b"x" * 10_000
        yield b"\r\n--r4--\r\n"

    response = await client.post(files, content=body(), headers={"Content-Type": "multipart/form-data; boundary=r4"})
    assert response.status_code == 413, response.text
    assert sent == (2 if project_quota else 14)
    assert not (root / "big.txt").exists()


async def test_streaming_upload_checks_late_path_and_replacement_credit(workspace):
    client, project, root, _, app, _ = workspace
    app.state.settings.max_workspace_bytes = 40
    (root / "existing.txt").write_bytes(b"x" * 40)

    async def body(path):
        yield b"--r4\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.txt\"\r\n\r\n"
        yield b"new contents"
        yield b"\r\n--r4\r\nContent-Disposition: form-data; name=\"path\"\r\n\r\n"
        yield path.encode() + b"\r\n--r4--\r\n"

    headers = {"Content-Type": "multipart/form-data; boundary=r4"}
    assert (await client.post(f"{project}/files", content=body("new.txt"), headers=headers)).status_code == 413
    assert (await client.post(f"{project}/files", content=body("existing.txt"), headers=headers)).status_code == 201
    assert (root / "existing.txt").read_text() == "new contents"


async def test_project_lock_serializes_independent_writer_and_stale_put(workspace):
    client, project, root, *_ = workspace
    target = root / "note.txt"
    target.write_text("original")
    files = f"{project}/files"
    etag = (await client.get(f"{files}/preview", params={"path": target.name})).json()["etag"]
    code = r"""
import sys
from pathlib import Path
from backend.reverie_runtime.sandbox.workspace import WorkspaceQuotaManager

ws = WorkspaceQuotaManager(Path(sys.argv[1]))
with ws.transaction():
    print("locked", flush=True)
    assert sys.stdin.readline() == "write\n"
    ws.write_bytes("note.txt", b"from another process")
"""
    writer = await asyncio.create_subprocess_exec(
        sys.executable, "-B", "-c", code, str(root), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        assert (await asyncio.wait_for(writer.stdout.readline(), 5)).strip() == b"locked"
        put = asyncio.create_task(client.put(
            files, json={"path": target.name, "content": "stale edit", "expected_etag": etag},
        ))
        await asyncio.sleep(0.15)
        assert not put.done()
        writer.stdin.write(b"write\n")
        await writer.stdin.drain()
        assert (await asyncio.wait_for(put, 5)).status_code == 412
        assert target.read_text() == "from another process"
        update = {"path": target.name, "content": "stale edit", "expected_etag": etag}
        target.write_bytes(b"\x00new binary content")
        assert (await client.put(files, json=update)).status_code == 412
        target.unlink()
        assert (await client.put(files, json=update)).status_code == 412
    finally:
        if writer.returncode is None:
            writer.kill()
        await writer.wait()


@pytest.mark.parametrize("where", ["ordinary", "stage"])
async def test_worker_terminates_and_rolls_back_total_project_growth(tmp_path, where):
    root = tmp_path / "project"
    root.mkdir()
    (root / "existing").write_bytes(b"original")
    identifier = uuid.uuid4().hex
    stage = root / ".artifacts" / ".runs" / identifier
    stage.mkdir(parents=True)
    code = """
import os
import time
from pathlib import Path

directory = Path(os.environ['REVERIE_ARTIFACTS_DIR']) if {staged} else Path('.')
Path('existing').write_bytes(b'changed')
for index in range(8):
    (directory / str(index)).write_bytes(b'x' * 4000)
    time.sleep(0.04)
time.sleep(1)
Path('completed').touch()
"""
    async with worker(root) as (client, _):
        result = await client.exec(
            [sys.executable, "-c", code.format(staged=where == "stage")], ".", 8,
            execution_id=identifier, max_workspace_bytes=11_000,
        )
    assert result.error_kind == "workspace_quota" and not result.timed_out
    assert "disk quota" in result.stderr and not (root / "completed").exists()
    assert WorkspaceQuotaManager(root).usage_bytes() == len(b"original")
    assert (root / "existing").read_bytes() == b"original"
    assert not list(stage.iterdir())


def test_project_quota_counts_staging_and_cannot_credit_retained_hard_links(tmp_path):
    root = tmp_path / "project"
    stage = root / ".artifacts" / ".runs" / "test"
    stage.mkdir(parents=True)
    (root / "regular").write_bytes(b"1234")
    os.link(root / "regular", stage / "alias")
    (stage / "artifact").write_bytes(b"5678")
    quota = WorkspaceQuotaManager(root, 8)
    assert quota.usage_bytes() == 8
    from backend.reverie_runtime.sandbox.workspace import WorkspaceQuotaError

    with pytest.raises(WorkspaceQuotaError):
        quota.write_bytes("regular", b"x")


@pytest.mark.parametrize(("entry_state", "source_state", "trigger"), [
    ("queued", "same", "restart"),
    ("parsing", "changed", "restart"),
    ("queued", "deleted", "list"),
    ("queued", "same", "preview"),
])
async def test_pending_parse_is_recovered_or_retired(workspace, monkeypatch, entry_state, source_state, trigger):
    client, project, root, db, app, _ = workspace
    service = app.state.project_service
    project_id = uuid.UUID(project.rsplit("/", 1)[1])
    with monkeypatch.context() as patch:
        patch.setattr(service, "_start_parse", lambda *args: None)
        # Use the normal publication path and suppress scheduling to simulate a crash.
        await service.upload_file(project_id, rel_path="notes.pdf", data=b"original")
    entries = read_catalog(root)
    entries["notes.pdf"]["parse_status"] = entry_state
    (root / CATALOG_PATH).write_bytes(catalog_bytes(entries))
    source = root / "notes.pdf"
    if source_state == "changed":
        source.write_bytes(b"new source")
    if source_state == "deleted":
        source.unlink()

    calls = []

    def parse(path):
        raw = Path(path).read_text()
        calls.append(raw)
        return f"Parsed {raw}"

    monkeypatch.setattr("backend.services.project_service.parse_document_worker", parse)
    if trigger == "restart":
        restarted = create_app(
            settings=app.state.settings, db=db, coordinator=InMemoryCoordinator(), enable_process_pool=False,
        )
        async with restarted.router.lifespan_context(restarted):
            recovered = restarted.state.project_service
            assert recovered._parsing
            await asyncio.gather(*recovered._parsing.values())
            assert not recovered._parsing
    else:
        suffix = "/preview" if trigger == "preview" else ""
        response = await client.get(f"{project}/files{suffix}", params={"path": source.name})
        assert response.status_code == 200
        await asyncio.gather(*service._parsing.values())

    if source_state == "deleted":
        assert source.name not in read_catalog(root)
        assert not calls
    else:
        preview = await service.preview_file(project_id, source.name)
        assert preview.parse_status == "ready"
        assert preview.parsed_content == f"Parsed {source.read_text()}"
        assert calls == [source.read_text()]


@pytest.mark.parametrize("db_state", ["active", "deleted", "deleting"])
async def test_trash_is_reconciled_at_startup(workspace, db_state):
    _, project, root, db, app, _ = workspace
    project_id = uuid.UUID(project.rsplit("/", 1)[1])
    (root / "private").write_bytes(b"private file")
    trash = root.with_name(f".trash_{project_id.hex}_{uuid.uuid4().hex}")
    root.rename(trash)
    async with db.session_factory.begin() as session:
        row = await session.get(Project, project_id)
        if db_state == "deleted":
            await session.delete(row)
        elif db_state == "deleting":
            row.lifecycle = "deleting"
    restarted = create_app(
        settings=app.state.settings, db=db, coordinator=InMemoryCoordinator(), enable_process_pool=False,
    )
    async with restarted.router.lifespan_context(restarted):
        assert not trash.exists()
        if db_state == "active":
            assert (root / "private").read_bytes() == b"private file"
        else:
            assert not root.exists()
        await restarted.state.project_service.recover_project_workspaces()
