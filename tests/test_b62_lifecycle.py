"""Regression coverage for lease fencing, deletion, recovery, and cursor streams."""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import aclosing

import httpx
import pytest

from backend.core.config import Settings
from backend.core.errors import ConflictError
from backend.core.redis import InMemoryCoordinator
from backend.main import create_app
from backend.models import Project, Session
from backend.reverie_runtime.loop.interrupt import InterruptController
from backend.reverie_runtime.session.memory_store import MemoryEventStore
from backend.reverie_runtime.session.projection import derive_messages
from backend.services.pg_event_store import PgEventStore
from backend.services.turn_manager import TurnExecution

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def workspace(tmp_path):
    app = create_app(
        settings=Settings(
            _env_file=None, env="test", database_url=f"sqlite+aiosqlite:///{(tmp_path / 'b62.db').as_posix()}",
            data_dir=tmp_path / "workspaces", default_llm_base_url="https://mock.local/v1",
            default_llm_api_key="test-key",
        ),
        coordinator=InMemoryCoordinator(), enable_process_pool=False,
    )
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver",
    ) as client:
        signup = await client.post("/api/auth/register", json={
            "username": "b62tester", "email": "b62@example.test", "password": "StrongPassword123!",
        })
        assert signup.status_code == 201, signup.text
        client.headers["X-CSRF-Token"] = signup.json()["csrf_token"]
        project = (await client.get("/api/projects")).json()[0]
        session = await client.post("/api/sessions", json={"project_id": project["id"]})
        assert session.status_code == 201, session.text
        yield app, client, uuid.UUID(project["id"]), uuid.UUID(session.json()["id"])


async def test_memory_lease_expiry_cannot_be_renewed():
    coordinator = InMemoryCoordinator()
    assert await coordinator.acquire_turn_lock("session", "old", ttl_s=0)
    assert not await coordinator.renew_turn_lock("session", "old")
    assert await coordinator.acquire_turn_lock("session", "new")
    await coordinator.release_turn_lock("session", "old")
    assert await coordinator.get_turn_owner("session") == "new"


async def test_heartbeat_loss_interrupts_the_running_model(workspace, monkeypatch):
    app, _, _, sid = workspace
    manager = app.state.turn_manager
    coordinator = app.state.coordinator
    store = app.state.event_store
    started, stopped = asyncio.Event(), asyncio.Event()
    released = coordinator.release_turn_lock

    class BlockingModel:
        model_id = "deepseek-chat"
        context_window = 8192

        async def stream(self, *_args, **_kwargs):
            try:
                started.set()
                await asyncio.Future()
                if False:
                    yield
            finally:
                stopped.set()

    async def lose_lease(session_id, owner_token, ttl_s):
        await released(session_id, owner_token)
        return False

    monkeypatch.setattr(manager._settings, "turn_lock_ttl_seconds", 1)
    monkeypatch.setattr(manager, "_model_factory", lambda *_args: BlockingModel())
    monkeypatch.setattr(coordinator, "renew_turn_lock", lose_lease)
    async with app.state.db.session_factory() as db:
        user_id = (await db.get(Session, sid)).user_id
    await manager.start_turn(user_id=user_id, session_id=sid, content="begin")
    handle = manager._executions[str(sid)]
    async with asyncio.timeout(3):
        await started.wait()
        await asyncio.gather(handle.task, return_exceptions=True)
    assert stopped.is_set()
    assert handle.interrupt.reason == "lease_lost"
    assert not manager.is_running_locally(str(sid))
    terminal = (await store.read(str(sid)))[-2:]
    assert terminal[0].data["reason"] == "worker_lost"
    assert terminal[1].data["outcome"] == "incomplete"


async def test_recovery_pairs_turn_ids_and_fences_old_writes(workspace):
    app, client, _, sid = workspace
    factory = app.state.db.session_factory
    store = app.state.event_store
    async with factory() as db:
        row = await store.lock_session(db, sid)
        row.status, row.active_turn_id, row.lease_epoch = "running", "lost", 4
        await store.append_many_in_tx(db, str(sid), [
            ("turn/start", {"turn_id": "older"}),
            ("turn/start", {"turn_id": "lost"}),
            ("tool/call", {"turn_id": "lost", "tool_call_id": "already-done"}),
            ("tool/result", {"turn_id": "lost", "tool_call_id": "already-done"}),
            ("tool/call", {"turn_id": "lost", "tool_call_id": "outstanding"}),
            ("turn/end", {"turn_id": "older", "outcome": "completed"}),
        ])
        user_id = row.user_id
        await db.commit()

    async with app.state.event_bus.user_subscription(user_id) as queue:
        response = await client.get(f"/api/sessions/{sid}")
        assert response.json()["status"] == "error"
        assert response.json()["has_unread"] is True
        kind, data = queue.get_nowait()
        assert kind == "session.status_changed" and data["reason"] == "worker_lost"
        assert data["task_state"] == "unread"
    await client.get(f"/api/sessions/{sid}")
    log = await store.read(str(sid))
    assert [e.type for e in log[-2:]] == ["agent/interrupt", "turn/end"]
    assert log[-2].data["unresolved_call_ids"] == ["outstanding"]
    assert log[-1].data == {
        "turn_id": "lost", "outcome": "incomplete", "stop_reason": "interrupted", "recovered": True,
    }
    async with factory() as db:
        assert (await db.get(Session, sid)).lease_epoch == 5
    stale = PgEventStore(factory, expected_lease_epoch=4)
    with pytest.raises(ConflictError, match="lease changed"):
        await stale.append(str(sid), "assistant/chunk", {"delta": "late"})
    assert await store.read(str(sid)) == log


async def test_startup_preserves_a_valid_suspension_and_recovers_an_open_turn(workspace):
    app, client, pid, pending_id = workspace
    target = await client.post("/api/sessions", json={"project_id": str(pid)})
    lost_id = uuid.UUID(target.json()["id"])
    store = app.state.event_store
    async with app.state.db.session_factory.begin() as db:
        pending = await store.lock_session(db, pending_id)
        pending.status, pending.active_turn_id = "awaiting_approval", "paused"
        await store.append_many_in_tx(db, str(pending_id), [
            ("turn/start", {"turn_id": "paused", "mode_epoch_id": "epoch"}),
            ("tool/approval", {"turn_id": "paused", "mode_epoch_id": "epoch", "call_id": "call"}),
        ])
        lost = await store.lock_session(db, lost_id)
        lost.status, lost.active_turn_id = "running", "lost"
        await store.append_many_in_tx(db, str(lost_id), [("turn/start", {"turn_id": "lost"})])

    restarted = create_app(
        settings=app.state.settings, db=app.state.db, coordinator=InMemoryCoordinator(), enable_process_pool=False,
    )
    async with restarted.router.lifespan_context(restarted), app.state.db.session_factory() as db:
        assert (await db.get(Session, pending_id)).status == "awaiting_approval"
        assert (await db.get(Session, lost_id)).status == "error"
    assert (await store.read(str(pending_id)))[-1].type == "tool/approval"
    assert (await store.read(str(lost_id)))[-1].data["recovered"] is True


@pytest.mark.parametrize("commit_between_reads", [False, True])
async def test_session_stream_replays_slow_consumer_through_own_pause(
    workspace, monkeypatch, commit_between_reads,
):
    app, _, _, sid = workspace
    store = app.state.event_store
    async with app.state.db.session_factory() as db:
        row = await store.lock_session(db, sid)
        row.status = "running"
        (started,) = await store.append_many_in_tx(db, str(sid), [("turn/start", {"turn_id": "paused"})])
        await db.commit()

    entries = [("assistant/chunk", {"delta": str(i)}) for i in range(600)]
    entries += [
        ("turn/end", {"turn_id": "unrelated"}),
        ("interaction/question", {"turn_id": "paused"}),
        ("step/end", {"turn_id": "paused", "suspended": True}),
        ("interaction/resolved", {"turn_id": "paused", "resolution": "answered"}),
        ("turn/end", {"turn_id": "paused"}),
    ]
    appended = []
    if commit_between_reads:
        query = store.stream_attempt

        async def commit_after_boundary_lookup(*args, **kwargs):
            result = await query(*args, **kwargs)
            if not appended:
                appended.extend(await store.append_many(str(sid), entries))
            return result

        monkeypatch.setattr(store, "stream_attempt", commit_after_boundary_lookup)

    async with aclosing(app.state.turn_manager.stream_sse(sid, after_seq=started.seq - 1)) as stream:
        first = await anext(stream)
        assert first.startswith(f"id: {started.seq}\n")
        if not commit_between_reads:
            appended.extend(await store.append_many(str(sid), entries))
        async with asyncio.timeout(3):
            frames = [frame async for frame in stream]
        assert frames[-1] == "data: [DONE]\n\n"
        ids = [int(frame.partition("\n")[0].removeprefix("id: ")) for frame in frames[:-1]]
        assert ids == list(range(started.seq + 1, appended[-4].seq + 1))


async def test_project_delete_waits_for_cancelled_handle_and_blocks_writes(workspace):
    app, client, pid, sid = workspace
    manager = app.state.turn_manager
    factory = app.state.db.session_factory
    root = app.state.project_service.workspace_path(pid)
    started, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def slow_cleanup():
        try:
            started.set()
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            await release.wait()

    handle = TurnExecution(InterruptController())
    handle.task = asyncio.create_task(slow_cleanup())
    manager._executions[str(sid)] = handle
    await started.wait()
    try:
        async with factory() as db:
            project = await db.get(Project, pid)
            with pytest.raises(ConflictError) as error:
                await app.state.project_service.delete_project(
                    db, project.owner_id, pid, turn_manager=manager, drain_timeout=0.1,
                )
            assert error.value.code == "resource_draining"
        assert cancelled.is_set() and not handle.task.done()
        assert root.is_dir()
        blocked = await client.post(f"/api/projects/{pid}/files/create", json={"path": "blocked.txt"})
        assert blocked.status_code == 409
        blocked = await client.post(f"/api/sessions/{sid}/messages", json={"content": "blocked"})
        assert blocked.status_code == 409
        blocked = await client.post(f"/api/sessions/{sid}/rollback")
        assert blocked.status_code == 409
    finally:
        release.set()
        await handle.task
        manager._executions.pop(str(sid), None)
    assert (await client.delete(f"/api/projects/{pid}")).status_code == 204
    assert not root.exists()
    assert (await client.get(f"/api/sessions/{sid}")).status_code == 404


async def test_delete_waits_for_remote_cleanup_even_after_turn_lease_loss(workspace):
    app, client, pid, sid = workspace
    coordinator = app.state.coordinator
    scope = f"turn:{sid}"
    await coordinator.register_work(scope, "remote-cleanup", ttl_s=60)
    assert await coordinator.get_turn_owner(str(sid)) is None
    async with app.state.db.session_factory() as db:
        owner = (await db.get(Session, sid)).user_id
        with pytest.raises(ConflictError) as error:
            await app.state.session_service.delete_session(
                db, owner, sid, turn_manager=app.state.turn_manager, drain_timeout=0.1,
            )
        assert error.value.code == "resource_draining"
    assert await coordinator.has_interrupt(str(sid))
    assert (await client.get(f"/api/sessions/{sid}")).status_code == 200

    await coordinator.release_work(scope, "remote-cleanup")
    assert (await client.delete(f"/api/sessions/{sid}")).status_code == 204
    assert app.state.project_service.workspace_path(pid).is_dir()


async def test_user_event_stream_auth_and_workspace_notifications(workspace):
    app, client, pid, sid = workspace
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as anonymous:
        assert (await anonymous.get("/api/events")).status_code == 401

    request = client.build_request("GET", "/api/events")
    sent = asyncio.Queue()
    disconnect = asyncio.Event()

    async def receive():
        await disconnect.wait()
        return {"type": "http.disconnect"}

    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "method": "GET", "http_version": "1.1", "scheme": "http", "path": "/api/events",
        "raw_path": b"/api/events", "query_string": b"", "root_path": "",
        "server": ("testserver", 80), "client": ("127.0.0.1", 123), "headers": [(key.lower(), value) for key, value in request.headers.raw],
    }
    streaming = asyncio.create_task(app(scope, receive, sent.put))

    async def next_frame():
        message = await asyncio.wait_for(sent.get(), timeout=2)
        event, data, *_ = message["body"].decode().splitlines()
        return event.removeprefix("event: "), json.loads(data.removeprefix("data: "))

    try:
        response = await asyncio.wait_for(sent.get(), timeout=2)
        headers = dict(response["headers"])
        assert response["status"] == 200
        assert headers[b"cache-control"] == b"no-cache, no-transform"
        assert headers[b"x-accel-buffering"] == b"no"
        assert (await next_frame())[0] == "stream/ready"

        await app.state.event_bus.files_changed(uuid.uuid4(), pid, 999)
        created = await client.post(f"/api/projects/{pid}/files/create", json={"path": "notes.md"})
        assert created.status_code == 201, created.text
        assert await next_frame() == (
            "project.files_changed", {"v": 1, "project_id": str(pid), "files_revision": 1, "op": "invalidate"},
        )
        assert (await client.get(f"/api/projects/{pid}/files")).json()["files_revision"] == 1
        tree = (await client.get("/api/projects/tree")).json()["projects"]
        assert next(item for item in tree if item["id"] == str(pid))["files_revision"] == 1
        assert (await client.post(f"/api/sessions/{sid}/read")).status_code == 200
        kind, status = await next_frame()
        assert kind == "session.status_changed"
        assert status["session_id"] == str(sid) and status["reason"] == "read"
        assert status["has_unread"] is False
    finally:
        disconnect.set()
        await asyncio.wait_for(streaming, timeout=2)


async def test_context_query_preserves_projection_after_rollback_and_compaction(workspace):
    app, _, _, sid = workspace
    stores = [app.state.event_store, MemoryEventStore()]
    entries = [
        ("config/snapshot", {"system_prompt": "original"}),
        ("user/message", {"content": "pinned user"}),
        ("assistant/message", {"content": "covered response"}),
        ("assistant/chunk", {"delta": "covered orphan"}),
        ("compaction/summary", {"covers_to_seq": 4, "pinned_user_seq": 2, "summary": "coverage"}),
        ("user/message", {"content": "rolled back"}),
        ("config/snapshot", {"system_prompt": "invalidated"}),
        ("compaction/summary", {"covers_to_seq": 6, "summary": "invalidated"}),
        ("turn/rolled_back", {"target_user_seq": 6, "reverted_to_seq": 5}),
        ("user/message", {"content": "current"}),
        ("assistant/chunk", {"delta": "high frequency"}),
        ("assistant/message", {"content": "visible"}),
    ]
    for store in stores:
        if isinstance(store, MemoryEventStore):
            await store.append(str(sid), "session/start", {})
        await store.append_many(str(sid), entries)
        full = await store.read(str(sid))
        context = await store.read_context(str(sid))
        assert all(event.type != "assistant/chunk" for event in context)
        assert 3 not in {event.seq for event in context}
        assert json.dumps(derive_messages(full), ensure_ascii=False) == json.dumps(
            derive_messages(context), ensure_ascii=False,
        )
