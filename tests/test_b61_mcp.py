"""Regression coverage for MCP credentials, transport policy and Task ownership."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import anyio
import httpx
import pytest

from backend.core.config import Settings
from backend.core.database import DatabaseManager
from backend.core.redis import InMemoryCoordinator
from backend.main import create_app
from backend.models import RuntimeConfig, User
from backend.reverie_runtime.tools import MCPBridge, MCPServerConfig
from backend.reverie_runtime.tools import mcp_bridge
from backend.reverie_runtime.tools.builtin.web import SSRFSafeAsyncHTTPTransport
from backend.routers.deps import get_current_user
from backend.schemas.extensions import MCP_SECRET_MASK
from backend.services.turn_manager import TurnManager

_STDIO_SERVER = """
import json
import os
import sys

for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    if request["method"] == "initialize":
        result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "test", "version": "1"}}
    else:
        assert os.path.basename(os.getcwd()) == "server"
        assert os.environ["PADDED"] == "  value  " and os.environ["EMPTY"] == ""
        result = {"tools": [{"name": name, "inputSchema": {"type": "object"}}
                            for name in ("hello", os.environ["TOKEN"])]}
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
"""


@pytest.mark.parametrize("transport", ["sse", "streamable_http"])
async def test_remote_sdk_requests_are_pinned_and_scoped(monkeypatch, transport):
    requests = []
    sse_events = asyncio.Queue()
    await sse_events.put(b"event: endpoint\ndata: /messages\n\n")

    class EventStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                yield await sse_events.get()

    async def wire(request):
        requests.append(request)
        assert request.url.host == "93.184.216.34"
        assert request.headers["host"] == "mcp.example.com"
        assert request.headers["authorization"] == "Bearer stub"
        assert request.extensions["sni_hostname"] == b"mcp.example.com"
        if request.method == "GET" and transport == "sse":
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=EventStream())
        if request.method != "POST":
            return httpx.Response(405)
        message = json.loads(request.content)
        if "id" not in message:
            return httpx.Response(202)
        if message["method"] == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                      "serverInfo": {"name": "test", "version": "1"}}
        else:
            result = {"tools": [{"name": "hello", "inputSchema": {"type": "object"}}]}
        response = {"jsonrpc": "2.0", "id": message["id"], "result": result}
        if transport == "sse":
            await sse_events.put(f"event: message\ndata: {json.dumps(response)}\n\n".encode())
            return httpx.Response(202)
        return httpx.Response(200, json=response, headers={"Mcp-Session-Id": "test-session"})

    async def resolve(_host, _port):
        return ["93.184.216.34"]

    monkeypatch.setattr(mcp_bridge, "SSRFSafeAsyncHTTPTransport", lambda: SSRFSafeAsyncHTTPTransport(
        resolver=resolve, inner_transport=httpx.MockTransport(wire),
    ))
    cfg = MCPServerConfig(
        name="remote", transport=transport, url="https://mcp.example.com/mcp",
        headers={"Authorization": "Bearer stub"},
    )
    bridge = MCPBridge()
    try:
        session = await bridge.connect(cfg)
        assert [tool.name for tool in await bridge.discover_tools(session)] == ["hello"]
    finally:
        assert await bridge.close_safely()
    assert {"POST", "GET"} <= {request.method for request in requests}
    if transport == "streamable_http":
        assert requests[-1].method == "DELETE"


async def test_mcp_routes_mask_migrate_and_enforce_policy(tmp_path, monkeypatch):
    db = DatabaseManager.from_url("sqlite+aiosqlite:///:memory:")
    await db.init_schema()
    admin = User(username="admin", email="admin@example.org", password_hash="test", role="admin")
    outsider = User(username="other", email="other@example.org", password_hash="test", role="user")
    old_id = uuid.uuid4()
    (tmp_path / "server").mkdir()
    async with db.session_factory.begin() as tx:
        tx.add_all([admin, outsider])
        await tx.flush()
        tx.add(RuntimeConfig(
            id=old_id, owner_id=admin.id, name="legacy", kind="mcp_server", is_public=True,
            payload={"transport": "stdio", "command": [sys.executable, "-c", _STDIO_SERVER],
                     "cwd": "server", "env": {"TOKEN": "old-secret", "PADDED": "  value  ", "EMPTY": ""}},
        ))

    settings = Settings(_env_file=None, env="test", data_dir=tmp_path)
    app = create_app(settings=settings, db=db, coordinator=InMemoryCoordinator(), enable_process_pool=False)
    current = admin
    app.dependency_overrides[get_current_user] = lambda: current
    base = "/api/extensions/mcps"
    generic = "/api/runtime/configs"

    async def stored(config_id, group):
        async with db.session_factory() as tx:
            row = await tx.get(RuntimeConfig, uuid.UUID(str(config_id)))
            assert not row.is_public
            assert group not in row.payload
            return row.payload["encrypted_credentials"].get(group, {})

    try:
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver",
        ) as client:
            legacy = (await client.get(f"{base}/{old_id}")).json()
            assert legacy["command"] == sys.executable and legacy["args"] == ["-c", _STDIO_SERVER]
            assert legacy["env"] == dict.fromkeys(("TOKEN", "PADDED", "EMPTY"), MCP_SECRET_MASK)
            assert "old-secret" not in str(await stored(old_id, "env"))
            assert (await client.get(generic)).json() == []
            assert (await client.patch(f"{generic}/{old_id}", json={"is_public": True})).status_code == 404
            assert (await client.post(generic, json={
                "name": "unsafe", "kind": "mcp_server", "is_public": True,
                "payload": {"headers": {"Authorization": "rejected-secret"}},
            })).status_code == 400
            current = outsider
            assert (await client.get(base)).json() == []
            assert (await client.get(f"{base}/{old_id}")).status_code == 404
            assert (await client.post(f"{base}/{old_id}/test")).status_code == 404
            current = admin
            diagnostic = await client.post(f"{base}/{old_id}/test")
            assert diagnostic.status_code == 200 and diagnostic.json()["status"] == "ok", diagnostic.text
            assert diagnostic.json()["tools"] == ["hello"] and "old-secret" not in diagnostic.text

            remote = {"name": "remote", "transport": "streamable_http", "url": "https://mcp.example.org",
                      "headers": {"Authorization": "Bearer example-secret", "x-extra": "other-secret"}}
            response = await client.post(base, json=remote)
            assert response.status_code == 201, response.text
            assert response.json()["headers"] == dict.fromkeys(remote["headers"], MCP_SECRET_MASK)
            rejected = await client.post(base, json={**remote, "url": None})
            assert rejected.status_code == 422 and "example-secret" not in rejected.text
            config_id = response.json()["id"]
            endpoint = f"{base}/{config_id}"
            before = await stored(config_id, "headers")
            assert "example-secret" not in str(before)
            assert (await client.patch(endpoint, json={"name": "renamed", "headers": {
                "authorization": MCP_SECRET_MASK,
            }})).status_code == 200
            assert await stored(config_id, "headers") == before
            origin = {"url": "https://other.example.org/mcp"}
            assert (await client.patch(endpoint, json={**origin, "headers": {"Authorization": "new-secret"}})).status_code == 400
            assert (await client.patch(endpoint, json={**origin, "confirm_header_reuse": True})).status_code == 200
            assert await stored(config_id, "headers") == before
            assert (await client.patch(endpoint, json={"headers": {
                "Authorization": "new-secret", "x-extra": None,
            }})).status_code == 200
            after = await stored(config_id, "headers")
            assert set(after) == {"Authorization"} and after["Authorization"] != before["Authorization"]
            async with db.session_factory() as tx:
                resolved = await app.state.extension_service.resolve_enabled_mcp_configs(tx, admin.id)
            assert next(config for config in resolved if config.name == "renamed").headers == {
                "Authorization": "new-secret",
            }

            for transport in ("sse", "streamable_http"):
                blocked = await client.post(base, json={
                    "name": "private", "transport": transport, "url": "http://169.254.169.254/mcp",
                })
                diagnostic = await client.post(f"{base}/{blocked.json()['id']}/test")
                assert diagnostic.status_code == 200, diagnostic.text
                assert diagnostic.json()["status"] == "failed"
                assert diagnostic.json()["error_code"] == "policy_blocked"
                assert "169.254" not in diagnostic.text

            invalid_cwd = await client.post(base, json={
                "name": "local", "transport": "stdio", "command": sys.executable, "cwd": "..",
            })
            assert invalid_cwd.status_code == 400
            monkeypatch.setattr(app.state.extension_service, "_settings", settings.model_copy(update={"env": "prod"}))
            local = await client.post(base, json={"name": "local", "transport": "stdio", "command": sys.executable})
            assert local.status_code == 403
            assert (await client.post(f"{base}/{old_id}/test")).status_code == 403
    finally:
        await db.dispose()


async def test_background_exits_each_server_on_same_task_in_lifo_order(monkeypatch):
    observed = []
    release_calls = []
    session_id = uuid.uuid4()
    session = SimpleNamespace(lease_epoch=1, status="running")
    owner = None

    @asynccontextmanager
    async def transport(name):
        assert asyncio.current_task() is owner
        observed.append(f"enter {name}")
        with anyio.CancelScope():
            try:
                yield
            finally:
                assert asyncio.current_task() is owner
                observed.append(f"exit {name}")
        if name == "last":
            raise RuntimeError("close failed")

    async def attach(bridge, config, _registry):
        await bridge._stack.enter_async_context(transport(config.name))
        if config.name == "bad":
            async def fail():
                raise RuntimeError("child failed")
            group = await bridge._stack.enter_async_context(anyio.create_task_group())
            group.start_soon(fail)
            await asyncio.sleep(10)

    async def events():
        observed.append("events")
        if False:
            yield

    async def release(*args):
        release_calls.append(args)

    async def get_owner(*_args):
        return manager._executions[str(session_id)].owner_token

    async def has_interrupt(*_args):
        return False

    async def get_session(*_args):
        return session

    async def notify(*_args):
        pass

    async def append_many(_session_id, entries):
        assert entries[-1][0] == "turn/end"
        observed.append("commit")

    @asynccontextmanager
    async def transaction():
        yield SimpleNamespace(get=get_session)

    monkeypatch.setattr(MCPBridge, "connect_and_register", attach)
    manager = SimpleNamespace(
        _settings=Settings(_env_file=None),
        _coordinator=SimpleNamespace(
            get_turn_owner=get_owner, has_interrupt=has_interrupt, release_turn_lock=release,
        ),
        _bus=SimpleNamespace(session_changed=notify, wake_session=notify),
        _session_factory=transaction, _executions={},
        is_running_locally=lambda _sid: False,
    )
    session.lifecycle = "active"

    async def execute(*, session_id, handle, ready, **_kwargs):
        nonlocal owner
        owner = asyncio.current_task()
        ctx = SimpleNamespace(
            interrupt=handle.interrupt, tools=None, store=SimpleNamespace(append_many=append_many),
        )
        await TurnManager._run_background(
            manager, session_id=session_id, ctx=ctx, event_stream=events(),
            mcp_configs=[MCPServerConfig(name=name) for name in ("first", "bad", "last")],
            handle=handle, ready=ready, turn_id="turn", cursor=0, admitted=session,
        )

    for name in (
        "_make_handle", "_register_handle", "_release_execution", "_monitor_lease",
    ):
        setattr(manager, name, getattr(TurnManager, name).__get__(manager))
    manager._stop_monitors = TurnManager._stop_monitors
    manager._execute_turn = execute
    assert await TurnManager._prepare_turn(manager, session_id=session_id, user_id=uuid.uuid4()) == 0
    await owner
    assert observed == ["enter first", "enter bad", "exit bad", "enter last", "events",
                        "exit last", "exit first", "commit"]
    assert release_calls and not manager._executions
