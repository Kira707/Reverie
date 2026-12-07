"""Wave B5.1 web tool contract tests using deterministic DNS and streamed responses."""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from backend.core.config import Settings
from backend.models import User
from backend.reverie_runtime.loop.interrupt import InterruptController
from backend.reverie_runtime.protocols import ToolContext
from backend.reverie_runtime.tools.builtin import web
from backend.schemas.auth import UserSettingsUpdate
from backend.services.quota_service import QuotaService

PUBLIC_IP = "93.184.216.34"
PRIVATE_IP = "10.20.0.10"
QUERY = "Reverie 中文"


async def _resolve(host: str, port: int) -> list[str]:
    return [PRIVATE_IP if host == "searx.internal" else PUBLIC_IP]


def _transport(handler):
    return web.SSRFSafeAsyncHTTPTransport(
        resolver=_resolve, inner_transport=httpx.MockTransport(handler)
    )


def _context(tmp_path: Path, handler, **metadata) -> ToolContext:
    return ToolContext(
        "session", "project", tmp_path, "call",
        metadata={"web_search_transport": _transport(handler), **metadata},
    )


@pytest.mark.parametrize("failure", [httpx.ConnectTimeout, httpx.ConnectError, httpx.ReadTimeout])
async def test_fetch_retries_only_connect_failures_on_validated_ips(tmp_path, failure):
    ips = [PUBLIC_IP, "8.8.8.8", "1.1.1.1", "9.9.9.9"]
    resolver = AsyncMock(return_value=ips)
    seen = []

    def respond(request):
        seen.append(request.url.host)
        assert request.headers["host"] == "example.org"
        assert request.extensions["sni_hostname"] == "example.org"
        assert request.extensions["timeout"] == {"connect": 5.0, "read": 15.0, "write": 10.0, "pool": 5.0}
        if request.url.host != ips[1]:
            raise failure("")
        return httpx.Response(200, text="Found the page.")

    transport = web.SSRFSafeAsyncHTTPTransport(resolver=resolver, inner_transport=httpx.MockTransport(respond))
    ctx = _context(tmp_path, respond, web_transport=transport)
    result = await web.tool_web_fetch({"url": "https://example.org/"}, ctx)
    resolver.assert_awaited_once_with("example.org", 443)
    if failure is httpx.ReadTimeout:
        assert seen == ips[:1]
        assert result.is_error
        assert result.content == "web_fetch transport error (ReadTimeout): request timed out or connection failed"
    else:
        assert seen == ips[:2] and not result.is_error and "Found the page." in result.content

    seen.clear()
    resolver.return_value = [ips[0], ips[2], ips[3], ips[1]]
    result = await web.tool_web_fetch({"url": "https://example.org/"}, ctx)
    assert seen == resolver.return_value[:(1 if failure is httpx.ReadTimeout else 3)]
    assert result.is_error and failure.__name__ in result.content

    seen.clear()
    resolver.return_value.append(PRIVATE_IP)
    result = await web.tool_web_fetch({"url": "https://example.org/"}, ctx)
    assert result.is_error and "SSRF blocked" in result.content and not seen


async def test_fetch_saves_complete_decoded_source_without_markdown_conversion(tmp_path):
    lines = ["  <!DOCTYPE html>", "<p>Header &amp; body</p>", *[f"line {i}" for i in range(3, 22)], "é" * 900]
    body = "\r\n".join(lines) + "\r\n"
    respond = lambda _: httpx.Response(201, headers={"content-type": "text/html; charset=iso-8859-1"},
                                       content=body.encode("latin-1"))
    ctx = _context(tmp_path, respond, web_transport=_transport(respond))
    path = ".agents/skills/grilling/SKILL.md"
    result = await web.tool_web_fetch({"url": "https://example.org/", "save_to": path, "max_chars": 500}, ctx)
    data = body.encode()
    assert not result.is_error
    assert (tmp_path / path).read_bytes() == data
    assert f"{len(data)} bytes, 22 lines" in result.content
    assert hashlib.sha256(data).hexdigest() in result.content
    assert "line 20" in result.content and "line 21" not in result.content
    assert result.source == {
        "source_kind": "web_fetch", "final_url": "https://example.org/",
        "saved_path": path, "saved_sha256": hashlib.sha256(data).hexdigest(),
    }


@pytest.mark.parametrize(("path", "status", "mime", "body", "diagnostic"), [
    ("../outside.md", 200, "text/plain", b"text", "Parent traversal"),
    ("C:/outside.md", 200, "text/plain", b"text", "absolute paths"),
    (".parsed/catalog.json", 200, "text/plain", b"text", "reserved"),
    (".reverie/state.json", 200, "text/plain", b"text", "reserved"),
    (".git/config", 200, "text/plain", b"text", "reserved"),
    ("output.md", 304, "text/plain", b"", "HTTP 304"),
    ("output.md", 404, "text/plain", b"missing", "HTTP 404"),
    ("output.md", 200, "application/octet-stream", b"\x00", "binary"),
    ("output.md", 200, "text/plain", b"hello\x00world", "binary"),
    ("output.md", 200, "text/plain", b"\x01\x02\x03\x04", "binary"),
    ("output.md", 200, "text/plain", b"\xff", "losslessly"),
    pytest.param("output.md", 200, "text/plain", b"x" * (web._MAX_FETCH_BYTES + 1), "2 MiB",
                 id="oversize-response"),
])
async def test_fetch_save_failures_leave_workspace_untouched(tmp_path, path, status, mime, body, diagnostic):
    respond = lambda _: httpx.Response(status, headers={"content-type": mime}, content=body)
    ctx = _context(tmp_path, respond, web_transport=_transport(respond))
    result = await web.tool_web_fetch({"url": "https://example.org/", "save_to": path}, ctx)
    assert result.is_error and diagnostic in result.content
    assert not list(tmp_path.iterdir())


async def test_fetch_save_rejects_redirected_paths_and_quota_overflow(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    respond = lambda _: httpx.Response(200, text="longer than the quota")
    ctx = _context(root, respond, web_transport=_transport(respond))
    ctx.max_workspace_bytes = 10
    result = await web.tool_web_fetch({"url": "https://example.org/", "save_to": "quota.md"}, ctx)
    assert result.is_error and "quota exceeded" in result.content
    assert not list(root.iterdir())
    link = root / "linked"
    if sys.platform == "win32":
        from _winapi import CreateJunction

        CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    result = await web.tool_web_fetch({"url": "https://example.org/", "save_to": "linked/page.md"}, ctx)
    assert result.is_error and "escapes workspace" in result.content
    assert not list(outside.iterdir())


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks
        self.yielded = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.yielded += 1
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize("winner", ["bocha", "tavily", "searxng", "exa", "bing_cn"])
async def test_search_provider_order_and_result_normalization(tmp_path, winner):
    hosts = [
        "api.bochaai.com", "api.tavily.com", "searx.internal:8080",
        "api.exa.ai", "cn.bing.com",
    ]
    providers = ["bocha", "tavily", "searxng", "exa", "bing_cn"]
    seen = []
    redirect = base64.urlsafe_b64encode(b"https://EXAMPLE.org/one#tracker").decode().rstrip("=")
    bing_html = f"""
        <ol id='b_results'>
         <li class='b_algo'><h2><a href='/ck/a?u=a1{redirect}'>Result &amp; One</a></h2></li>
         <li class='other'><p>Unrelated</p></li>
         <li class='b_algo'><p>Orphan summary</p></li>
         <li class='b_algo'><h2><a href='https://example.org/one'>Duplicate</a></h2></li>
         <li class='b_algo'><h2><a href='javascript:void(0)'>Unsafe</a></h2></li>
         <li data-info='x' class='wide b_algo'>
          <h2><a data-link='x' href='https://example.org/two'>Second <b>title</b></a></h2>
          <div class='b_caption'><p>Second <em>summary</em>.</p></div>
         </li>
        </ol>"""
    expected = {"title": "Result & One", "url": "https://EXAMPLE.org/one#tracker", "content": "Summary"}

    def respond(request):
        host = request.headers["Host"]
        seen.append(host)
        provider = providers[hosts.index(host)]
        assert request.url.host == (PRIVATE_IP if provider == "searxng" else PUBLIC_IP)
        if request.url.scheme == "https":
            assert isinstance(request.extensions["sni_hostname"], str)
            assert request.extensions["sni_hostname"] == host.split(":", 1)[0]
        if provider in {"bocha", "tavily", "exa"}:
            assert request.method == "POST" and json.loads(request.content)["query"] == QUERY
            if provider == "bocha":
                assert request.url.path == "/v1/web-search"
                assert request.headers["authorization"] == "Bearer bocha-test-key"
            if provider == "exa":
                assert request.headers["x-api-key"] == "exa-test-key"
        elif provider == "searxng":
            assert request.url.path == "/instance/search"
            assert request.url.params == httpx.QueryParams({"q": QUERY, "format": "json"})
        else:
            assert request.url.params == httpx.QueryParams({"q": QUERY, "ensearch": "0"})

        if provider != winner:
            return httpx.Response(503)
        if provider == "bocha":
            row = {"name": expected["title"], "url": expected["url"], "snippet": "Summary"}
            return httpx.Response(200, json={"code": 200, "data": {"webPages": {"value": [row]}}})
        if provider == "bing_cn":
            return httpx.Response(200, text=bing_html)
        return httpx.Response(200, json={"results": [expected]})

    searxng = "http://searx.internal:8080/instance/"
    ctx = _context(
        tmp_path, respond,
        bocha_api_key="bocha-test-key", tavily_api_key="tavily-test-key",
        searxng_url=searxng, searxng_admin_url=searxng, exa_api_key="exa-test-key",
    )
    output = await web.tool_web_search({"query": QUERY, "max_results": 2}, ctx)

    assert seen == hosts[:providers.index(winner) + 1]
    assert not output.is_error
    assert f"[Provider: {winner}] **Result & One**" in output.content
    assert "https://example.org/one\n" in output.content
    assert "#tracker" not in output.content
    if winner == "bing_cn":
        first, second = output.content.split("\n\n")
        assert "summary" not in first
        assert "**Second title**" in second and "Second summary." in second
        assert all(word not in output.content for word in ("Duplicate", "Unrelated", "Orphan", "Unsafe"))
    else:
        assert "Summary" in output.content


@pytest.mark.parametrize("status", [200, 202, 403, 429, 503])
async def test_challenge_closes_without_retry_before_next_source(tmp_path, status):
    challenge = _Chunks([b'<html><form id="challenge-form">', b"never read this"])
    requests = []

    def respond(request):
        host = request.headers["host"]
        requests.append(host)
        if host == "cn.bing.com":
            return httpx.Response(status, stream=challenge)
        assert challenge.closed
        return httpx.Response(
            200, text="<a href='https://example.org/' class='result-link'>DDG result</a>"
        )

    output = await web.tool_web_search({"query": QUERY}, _context(tmp_path, respond))

    assert requests == ["cn.bing.com", "lite.duckduckgo.com"]
    assert challenge.yielded == (1 if status == 200 else 0)
    assert "[Provider: ddg_lite]" in output.content


@pytest.mark.parametrize("explicit_empty", [True, False])
async def test_search_exhaustion_diagnostics_are_redacted(tmp_path, explicit_empty):
    def respond(request):
        host = request.headers["host"]
        if host == "api.bochaai.com":
            raise httpx.ConnectError("private details: secret-key", request=request)
        if host == "cn.bing.com":
            return httpx.Response(200, text='<li class="b_no">No results found</li>' if explicit_empty else "unrecognized")
        return httpx.Response(403)

    output = await web.tool_web_search(
        {"query": QUERY}, _context(tmp_path, respond, bocha_api_key="secret-key")
    )

    assert output.is_error is not explicit_empty
    assert ("web_search no_results" if explicit_empty else "all_providers_failed") in output.content
    assert "bocha: network_error" in output.content and "ddg_lite: http_403" in output.content
    assert ("bing_cn: no_results" if explicit_empty else "bing_cn: unrecognized_response") in output.content
    assert "secret-key" not in output.content and QUERY not in output.content


@pytest.mark.parametrize("admin", [True, False])
async def test_searxng_private_exception_is_admin_only_and_never_follows_redirects(tmp_path, admin):
    visited = []
    expected = "searx.internal:8080"
    endpoint = f"http://{expected}/instance"

    def respond(request):
        host = request.headers["host"]
        visited.append((host, request.url.path))
        if host == expected:
            return httpx.Response(302, headers={"location": "/unrelated"})
        return httpx.Response(502)

    output = await web.tool_web_search(
        {"query": QUERY}, _context(
            tmp_path, respond, searxng_url=endpoint, searxng_admin_url=endpoint if admin else "",
        ),
    )

    assert visited == (
        ([(expected, "/instance/search")] if admin else [])
        + [("cn.bing.com", "/search"), ("lite.duckduckgo.com", "/lite/")]
    )
    assert ("searxng: http_302" if admin else "searxng: ssrf_blocked") in output.content
    with pytest.raises(web.SSRFBlockedError):
        await web.fetch_url_safely(f"{endpoint}/search", transport=_transport(respond))


async def test_private_searxng_configuration_cannot_allow_metadata(tmp_path):
    requested = []

    def respond(request):
        requested.append(request.headers["host"])
        return httpx.Response(502)

    endpoint = "http://[fd00:ec2::254]"
    output = await web.tool_web_search(
        {"query": QUERY}, _context(tmp_path, respond, searxng_url=endpoint, searxng_admin_url=endpoint)
    )
    assert "searxng: ssrf_blocked" in output.content
    assert requested == ["cn.bing.com", "lite.duckduckgo.com"]


async def test_connection_probe_uses_only_selected_source():
    visited = []

    def respond(request):
        visited.append(request.headers["host"])
        return httpx.Response(200, json={"results": []})

    metadata = {"tavily_api_key": "test-key", "web_search_transport": _transport(respond)}
    assert await web.probe_web_search_provider("bocha", metadata) == "not_configured"
    assert await web.probe_web_search_provider("tavily", metadata) == "no_results"
    assert visited == ["api.tavily.com"]


async def test_raw_mock_transport_still_uses_ssrf_boundary(tmp_path, monkeypatch):
    visited = []
    monkeypatch.setattr(web, "default_dns_resolver", _resolve)

    def respond(request):
        visited.append((request.url.host, request.headers["host"]))
        return httpx.Response(200, text="plain text")

    mock = httpx.MockTransport(respond)
    ctx = ToolContext("session", "project", tmp_path, "call", metadata={"web_search_transport": mock})
    await web.tool_web_search({"query": QUERY}, ctx)
    with pytest.raises(web.SSRFBlockedError):
        await web.fetch_url_safely("http://searx.internal/", transport=mock)
    assert visited == [(PUBLIC_IP, "cn.bing.com"), (PUBLIC_IP, "lite.duckduckgo.com")]


@pytest.mark.parametrize("timeout_source", ["budget", "provider", "early_budget_wakeup"])
async def test_search_budget_and_provider_timeout(tmp_path, monkeypatch, timeout_source):
    total_shorter_than_provider = timeout_source != "provider"
    monkeypatch.setattr(web, "_SEARCH_BUDGET_S", 0.08 if total_shorter_than_provider else 2.0)
    monkeypatch.setattr(web, "_PROVIDER_TIMEOUT_S", 2.0 if total_shorter_than_provider else 0.08)
    requests = []
    if timeout_source == "early_budget_wakeup":
        now = asyncio.get_running_loop().time()
        monkeypatch.setattr(web, "asyncio", SimpleNamespace(
            get_running_loop=lambda: SimpleNamespace(time=lambda: now),
            timeout_at=asyncio.timeout_at,
        ))

    async def respond(request):
        requests.append(request.headers["host"])
        if request.headers["host"] == "api.bochaai.com":
            if timeout_source == "early_budget_wakeup":
                # Model a timeout delivered while the coarse clock still reports spare budget.
                raise TimeoutError
            await asyncio.Event().wait()
        return httpx.Response(502)

    output = await asyncio.wait_for(
        web.tool_web_search({"query": QUERY}, _context(tmp_path, respond, bocha_api_key="test-key")),
        timeout=1.5,
    )
    assert "bocha: timeout" in output.content
    if total_shorter_than_provider:
        assert requests == ["api.bochaai.com"]
        assert "bing_cn: budget_exhausted" in output.content
        assert "ddg_lite: budget_exhausted" in output.content
    else:
        assert requests == ["api.bochaai.com", "cn.bing.com", "lite.duckduckgo.com"]


async def test_search_interrupt_cancels_inflight_provider(tmp_path):
    started = asyncio.Event()
    stopped = asyncio.Event()
    requests = []

    async def respond(request):
        requests.append(request.headers["host"])
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    ctx = _context(tmp_path, respond)
    ctx.interrupt = InterruptController()
    search = asyncio.create_task(web.tool_web_search({"query": QUERY}, ctx))
    await asyncio.wait_for(started.wait(), timeout=1)
    ctx.interrupt.request()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(search, timeout=1)
    assert stopped.is_set() and requests == ["cn.bing.com"]


@pytest.mark.parametrize("compressed", [False, True])
async def test_fetch_stops_at_byte_cap_and_closes_stream(compressed):
    limit = web._MAX_FETCH_BYTES
    if compressed:
        stream = _Chunks([gzip.compress(b"x" * (limit + 100)), b"never read"])
        headers = {"content-encoding": "gzip"}
    else:
        stream = _Chunks([b"x" * (limit - 10), b"y" * 20, b"never read"])
        headers = {}
    transport = _transport(lambda _: httpx.Response(200, headers=headers, stream=stream))

    _, status, body = await web.fetch_url_safely(
        "https://example.org/large", transport=transport, max_chars=limit + 1,
    )

    assert status == 200 and stream.closed
    assert stream.yielded == (1 if compressed else 2)
    assert body.endswith("[truncated at 2 MiB response limit]")
    assert len(body.splitlines()[0]) == limit


@pytest.mark.parametrize("header,meta", [("", ""), ("invalid-codec", "gb2312"), ("gbk", "utf-8")])
async def test_fetch_decodes_chinese_and_keeps_readable_main_content(header, meta):
    meta_tag = f"<meta charset='{meta}'>" if meta else ""
    markup = f"""{meta_tag}
    <html><head><title>Old title</title></head><body>
      <div>Page furniture</div><nav>Navigation</nav>
      <main><article><h1>中文气象</h1><p>今日预报：晴朗𠀀</p><p>正文 <b>保留</b></p>
      <ul><li>明日有风</li><li>后日有雨</li></ul>
      <table><tr><th>地区</th><th>气温</th></tr><tr><td>北京</td><td>22℃</td></tr></table>
      <script>bad()</script><style>styles</style><svg><text>logo</text></svg>
      <aside>Advert</aside></article></main><footer>Copyright</footer>
    </body></html>"""
    content_type = f"text/html; charset={header}" if header else "text/html"
    transport = _transport(lambda _: httpx.Response(
        200, headers={"content-type": content_type}, content=markup.encode("gb18030"),
    ))

    _, _, body = await web.fetch_url_safely("https://example.org/chinese", transport=transport)

    for text in ("# 中文气象", "今日预报：晴朗𠀀", "正文 保留", "- 明日有风", "地区 | 气温", "北京 | 22℃"):
        assert text in body
    for text in ("�", "Old title", "Page furniture", "Navigation", "bad()", "styles", "logo", "Advert", "Copyright"):
        assert text not in body


@pytest.mark.parametrize(
    "content_type,prefix,kind,yielded",
    [
        ("application/pdf", b"%PDF-1.7", "PDF", 0),
        ("text/plain", b"\x89PNG\r\n\x1a\n" + b"\x00" * 8, "image", 1),
        ("application/octet-stream", b"\x00" * 16, "binary", 0),
    ],
)
async def test_fetch_skips_binary_responses_early(content_type, prefix, kind, yielded):
    stream = _Chunks([prefix, b"never read"])
    transport = _transport(lambda _: httpx.Response(
        200, headers={"content-type": content_type}, stream=stream,
    ))
    _, _, body = await web.fetch_url_safely("https://example.org/binary", transport=transport)
    assert body == f"[Unsupported {kind} response]"
    assert stream.closed and stream.yielded == yielded


async def test_fetch_redirects_revalidate_each_hop_without_reading_redirect_bodies():
    redirects = []
    requests = []

    def respond(request):
        requests.append(request.headers["host"])
        assert request.url.host == PUBLIC_IP
        assert request.extensions["sni_hostname"] == request.headers["host"]
        stream = _Chunks([b"never read"])
        redirects.append(stream)
        target = (
            "https://next.example.org/hop" if request.url.path == "/start"
            else "http://searx.internal/file"
        )
        return httpx.Response(302, headers={"location": target}, stream=stream)

    with pytest.raises(web.SSRFBlockedError):
        await web.fetch_url_safely("https://example.org/start", transport=_transport(respond))
    assert requests == ["example.org", "next.example.org"]
    assert all(stream.closed and not stream.yielded for stream in redirects)


async def test_web_fetch_returns_dns_os_error_to_the_model(tmp_path):
    async def resolver(*_):
        raise OSError("internal DNS diagnostics")

    async with web.SSRFSafeAsyncHTTPTransport(resolver=resolver) as transport:
        context = ToolContext("session", "project", tmp_path, "call", metadata={"web_transport": transport})
        result = await web.tool_web_fetch({"url": "https://example.org"}, context)
    assert result.is_error and "could not resolve or connect" in result.content
    assert "internal DNS diagnostics" not in result.content


async def test_account_search_preferences_are_encrypted_write_only_and_scoped(monkeypatch):
    monkeypatch.setenv("REVERIE_BOCHA_API_KEY", "deployment-bocha-key")
    monkeypatch.setenv("REVERIE_EXA_API_KEY", "deployment-exa-key")
    quota = QuotaService(Settings(env="test", _env_file=None))
    user = User(id=uuid.uuid4(), preferences_json={})
    db = AsyncMock()
    settings = await quota.update_user_settings(
        db, user, UserSettingsUpdate(
            bocha_api_key="account-bocha-key", searxng_url="https://search.example.org/",
        ),
    )
    assert "bocha_api_key" not in settings.model_dump()
    assert "account-bocha-key" not in str(user.preferences_json)
    assert settings.searxng_url == "https://search.example.org/"
    assert quota.web_search_metadata(user.id, user.preferences_json)["searxng_admin_url"] == ""

    await quota.update_user_settings(db, user, UserSettingsUpdate(theme="dark"))
    assert quota.resolve_web_search_keys(user.id, user.preferences_json)["bocha_api_key"] == "account-bocha-key"
    assert quota.resolve_web_search_keys(user.id, user.preferences_json)["exa_api_key"] == "deployment-exa-key"
    assert quota.resolve_web_search_keys(uuid.uuid4(), user.preferences_json)["bocha_api_key"] == "deployment-bocha-key"

    await quota.update_user_settings(db, user, UserSettingsUpdate(bocha_api_key=None, searxng_url=None))
    assert quota.resolve_web_search_keys(user.id, user.preferences_json)["bocha_api_key"] == "deployment-bocha-key"
    assert quota.get_user_settings(user).searxng_url is None
