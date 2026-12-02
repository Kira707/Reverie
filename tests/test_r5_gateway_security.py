"""Production ASGI regressions for provider egress and MCP diagnostics."""

import json
import sys
import uuid
from decimal import Decimal

import httpx
import pytest

from backend.core.config import Settings
from backend.core.database import DatabaseManager
from backend.core.redis import InMemoryCoordinator
from backend.core.security import create_access_token
from backend.main import create_app
from backend.models import RuntimeConfig, User, UserQuota
from backend.reverie_runtime.llm.types import LLMError
from backend.reverie_runtime.tools import mcp_bridge
from backend.reverie_runtime.tools.builtin.web import SSRFSafeAsyncHTTPTransport
from backend.services import quota_service


@pytest.fixture
async def gateway(tmp_path):
    db = DatabaseManager.from_url(f"sqlite+aiosqlite:///{(tmp_path / 'gateway.db').as_posix()}")
    settings = Settings(
        _env_file=None, env="prod", jwt_secret="j" * 40, byok_master_key="a" * 64,
        cookie_secure=True, admin_bootstrap_invite="test-bootstrap", data_dir=tmp_path / "workspaces",
        default_llm_base_url="http://10.0.0.10/v1", default_llm_api_key="platform-fixture",
    )
    app = create_app(settings=settings, db=db, coordinator=InMemoryCoordinator(), enable_process_pool=False)
    try:
        yield app, db, settings
    finally:
        await db.dispose()


async def _user_and_token(db, settings, name):
    async with db.session_factory.begin() as tx:
        user = User(username=name, email=f"{name}@example.test", password_hash="fixture", role="user")
        tx.add(user)
        await tx.flush()
        tx.add(UserQuota(user_id=user.id, quota_usd_limit=Decimal("5")))
        token = create_access_token(user_id=str(user.id), role=user.role, secret=settings.jwt_secret)
    return user.id, {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
@pytest.mark.parametrize(("case", "url", "expected_dns", "expected_wire"), [
    ("private", "http://10.0.0.1/v1", 0, 0),
    ("metadata", "http://169.254.169.254/v1", 0, 0),
    ("mixed", "https://provider.example.test/v1", 1, 0),
    ("rebind", "https://provider.example.test/v1", 2, 1),
    ("redirect", "https://provider.example.test/v1", 1, 1),
])
async def test_prod_provider_discovery_and_byok_turn_use_pinned_transport(
    gateway, monkeypatch, protocol, case, url, expected_dns, expected_wire,
):
    app, db, settings = gateway
    dns_calls, wire_requests = [], []

    async def resolve(host, port):
        assert host == "provider.example.test" and port == 443
        dns_calls.append(host)
        if case == "mixed":
            return ["93.184.216.34", "fd00::1"]
        if case == "rebind" and len(dns_calls) > 1:
            return ["10.0.0.1"]
        return ["93.184.216.34"]

    def wire(request):
        wire_requests.append(request)
        assert request.url.host == "93.184.216.34"
        assert request.headers["Host"] == "provider.example.test"
        assert request.extensions["sni_hostname"] == b"provider.example.test"
        location = "/moved" if case == "rebind" else "http://10.0.0.1/moved"
        return httpx.Response(307, headers={"Location": location})

    def reject_actual_http(*_args, **_kwargs):
        pytest.fail("A real HTTP transport was invoked")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", reject_actual_http)
    monkeypatch.setattr(quota_service, "SSRFSafeAsyncHTTPTransport", lambda: SSRFSafeAsyncHTTPTransport(
        resolver=resolve, inner_transport=httpx.MockTransport(wire),
    ))
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://gateway.test",
    ) as client:
        user_id, headers = await _user_and_token(db, settings, "owner")
        provider = {"base_url": url, "api_key": "provider-fixture", "protocol": protocol}
        created = await client.post(
            "/api/providers", headers=headers,
            json={**provider, "name": "fixture", "enabled_models": ["fixture-model"]},
        )
        assert created.status_code == 201, created.text
        provider_id = created.json()["id"]

        for payload in (provider, {"provider_id": provider_id}):
            response = await client.post("/api/providers/discover-models", headers=headers, json=payload)
            assert response.status_code == 200, response.text
            assert response.json()["reachable"] is False and "SSRF protection blocked" in response.json()["error"]
            assert len(dns_calls) == expected_dns and len(wire_requests) == expected_wire
            dns_calls.clear()
            wire_requests.clear()

        project = await client.post("/api/projects", headers=headers, json={"name": "fixture"})
        session = await client.post("/api/sessions", headers=headers, json={"project_id": project.json()["id"]})
        assert session.status_code == 201, session.text
        response = await client.post(
            f"/api/sessions/{session.json()['id']}/messages", headers=headers,
            json={"content": "Synthetic request", "provider_id": provider_id, "model_id": "fixture-model"},
        )
        assert response.status_code == 200, response.text
        events = [
            json.loads(line.removeprefix("data: ")) for line in response.text.splitlines()
            if line.startswith("data: {")
        ]
        assert [event["data"]["kind"] for event in events if event["type"] == "agent/error"] == ["policy_blocked"]
        assert len(dns_calls) == expected_dns and len(wire_requests) == expected_wire
        dns_calls.clear()
        wire_requests.clear()

        async with db.session_factory() as tx:
            model, _ = await app.state.turn_manager.build_model_adapter(tx, user_id, provider_id=provider_id)
        with pytest.raises(LLMError) as error:
            await model.complete([])
        assert error.value.kind == "policy_blocked"
        assert len(dns_calls) == expected_dns and len(wire_requests) == expected_wire


async def test_prod_platform_model_uses_its_own_trusted_client(gateway, monkeypatch):
    app, db, settings = gateway

    async def platform_response(_transport, request):
        assert request.url.host == "10.0.0.10"
        assert request.headers["Authorization"] == "Bearer platform-fixture"
        return httpx.Response(200, json={"choices": [{"message": {"content": "platform ok"}}]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", platform_response)
    async with app.router.lifespan_context(app):
        user_id, _ = await _user_and_token(db, settings, "owner")
        async with db.session_factory() as tx:
            model, _ = await app.state.turn_manager.build_model_adapter(tx, user_id, provider_id="platform")
        assert (await model.complete([])).content == "platform ok"


async def test_user_provider_public_redirect_repins_and_scopes_credentials(monkeypatch):
    async def resolve(host, _port):
        return {"first.example.test": ["93.184.216.34"], "next.example.test": ["8.8.8.8"]}[host]

    seen = []

    def wire(request):
        seen.append(request.url.host)
        assert request.content == b'{"stream":true}'
        if request.url.host == "93.184.216.34":
            assert request.headers["x-api-key"] == "fixture"
            assert "cookie" not in request.headers
            return httpx.Response(307, headers={
                "Location": "https://next.example.test/v1/messages",
                "Set-Cookie": "session=fixture; Path=/",
            })
        assert request.extensions["sni_hostname"] == b"next.example.test"
        assert "x-api-key" not in request.headers and "authorization" not in request.headers
        return httpx.Response(200)

    monkeypatch.setattr(quota_service, "SSRFSafeAsyncHTTPTransport", lambda: SSRFSafeAsyncHTTPTransport(
        resolver=resolve, inner_transport=httpx.MockTransport(wire),
    ))
    async with quota_service.create_user_provider_client(timeout=5) as client:
        response = await client.post(
            "https://first.example.test/v1/messages", json={"stream": True},
            headers={"x-api-key": "fixture", "Authorization": "Bearer fixture"},
        )
        assert response.status_code == 200 and not client.cookies
    assert seen == ["93.184.216.34", "8.8.8.8"]


async def test_prod_user_mcp_diagnostics_preserve_ownership_and_egress(gateway, monkeypatch):
    app, db, settings = gateway
    wire_requests = []

    async def resolve(host, port):
        assert host == "mcp.example.test" and port == 443
        return ["93.184.216.34"]

    def mcp_response(request):
        wire_requests.append(request)
        assert request.url.host == "93.184.216.34"
        assert request.headers["Host"] == "mcp.example.test"
        assert request.extensions["sni_hostname"] == b"mcp.example.test"
        if request.method != "POST":
            return httpx.Response(405)
        message = json.loads(request.content)
        if "id" not in message:
            return httpx.Response(202)
        if message["method"] == "initialize":
            result = {
                "protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                "serverInfo": {"name": "fixture", "version": "1"},
            }
        else:
            assert message["method"] == "tools/list"
            result = {"tools": [{"name": "lookup", "inputSchema": {"type": "object"}}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})

    monkeypatch.setattr(mcp_bridge, "SSRFSafeAsyncHTTPTransport", lambda: SSRFSafeAsyncHTTPTransport(
        resolver=resolve, inner_transport=httpx.MockTransport(mcp_response),
    ))
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://gateway.test",
    ) as client:
        owner, headers = await _user_and_token(db, settings, "owner")
        _, other_headers = await _user_and_token(db, settings, "other")
        endpoint = "/api/extensions/mcps"
        payload = {"name": "remote", "transport": "streamable_http", "url": "https://mcp.example.test/mcp"}
        created = await client.post(endpoint, headers=headers, json=payload)
        assert created.status_code == 201, created.text
        diagnostic_url = f"{endpoint}/{created.json()['id']}/test"
        assert (await client.post(diagnostic_url)).status_code == 401
        assert (await client.post(diagnostic_url, headers=other_headers)).status_code == 404
        assert not wire_requests
        diagnostic = await client.post(diagnostic_url, headers=headers)
        assert diagnostic.status_code == 200, diagnostic.text
        assert diagnostic.json()["status"] == "ok"
        assert diagnostic.json()["tools"] == ["lookup"]
        assert diagnostic.json()["elapsed_ms"] >= 0
        assert wire_requests
        wire_requests.clear()

        legacy_id = uuid.uuid4()
        stdio = {"transport": "stdio", "command": sys.executable}
        async with db.session_factory.begin() as tx:
            tx.add(RuntimeConfig(id=legacy_id, owner_id=owner, name="legacy", kind="mcp_server", payload=stdio))
        assert (await client.post(endpoint, headers=headers, json={"name": "local", **stdio})).status_code == 403
        assert (await client.post(f"{endpoint}/{legacy_id}/test", headers=headers)).status_code == 403

        internal = await client.post(
            endpoint, headers=headers, json={**payload, "url": "http://127.0.0.1/mcp"},
        )
        assert internal.status_code == 201, internal.text
        blocked = await client.post(f"{endpoint}/{internal.json()['id']}/test", headers=headers)
        assert blocked.status_code == 200, blocked.text
        assert blocked.json()["status"] == "failed" and blocked.json()["error_code"] == "policy_blocked"
        assert not wire_requests
