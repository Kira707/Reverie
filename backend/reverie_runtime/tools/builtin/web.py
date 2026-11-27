"""Anti-DNS-rebinding web_fetch (custom httpx Transport) and multi-provider web_search."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

import httpx

from ...protocols import ToolContext, ToolOutput

_MAX_REDIRECT_HOPS = 3
_MAX_FETCH_BYTES = 2 * 1024 * 1024  # 2 MiB response guard
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

DNSResolver = Callable[[str, int], Awaitable[list[str]]]


class SSRFBlockedError(ValueError):
    """Raised when a URL targets a forbidden scheme, private/loopback/metadata IP, or bad redirect."""


def validate_public_ip(ip_str: str) -> str:
    """Reject loopback, private, link-local (169.254.169.254), multicast, reserved, or unspecified IPs."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError as exc:
        raise SSRFBlockedError(f"Invalid IP address resolved: {ip_str!r}") from exc

    # Unwrap IPv4-mapped IPv6 addresses like ::ffff:127.0.0.1.
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped

    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    ):
        raise SSRFBlockedError(f"SSRF protection blocked non-public IP: {addr}")
    return str(addr)


async def default_dns_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for _family, _type, _proto, _canon, sockaddr in infos:
        ip = str(sockaddr[0])
        if ip not in ips:
            ips.append(ip)
    return ips


class SSRFSafeAsyncHTTPTransport(httpx.AsyncBaseTransport):
    """Custom httpx transport preventing DNS Rebinding by resolving, validating, and pinning IP at connect time."""

    def __init__(
        self,
        *,
        resolver: DNSResolver | None = None,
        inner_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._resolver = resolver or default_dns_resolver
        self._owns_inner = inner_transport is None
        self._inner = inner_transport or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        scheme = request.url.scheme.lower()
        if scheme not in ("http", "https"):
            raise SSRFBlockedError(f"Only http/https schemes are allowed, got: {scheme!r}")

        host = request.url.host
        if not host:
            raise SSRFBlockedError("URL missing host")
        if host.lower() in ("localhost", "metadata.google.internal"):
            raise SSRFBlockedError(f"SSRF protection blocked host: {host!r}")

        port = request.url.port or (443 if scheme == "https" else 80)

        # If host is already an IP literal, validate directly; otherwise resolve and validate ALL A/AAAA records.
        stripped_host = host.strip("[]")
        try:
            ipaddress.ip_address(stripped_host)
            is_ip_literal = True
        except ValueError:
            is_ip_literal = False

        if is_ip_literal:
            pinned_ip = validate_public_ip(stripped_host)
        else:
            ips = await self._resolver(host, port)
            if not ips:
                raise SSRFBlockedError(f"DNS resolution returned no addresses for {host!r}")
            validated = [validate_public_ip(ip) for ip in ips]
            pinned_ip = validated[0]

        # Pin connection directly to validated IP so the underlying socket never performs a second DNS lookup.
        pinned_host = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
        pinned_url = request.url.copy_with(host=pinned_host)
        headers = request.headers.copy()
        host_header = host if request.url.port is None else f"{host}:{request.url.port}"
        headers["Host"] = host_header

        extensions = dict(request.extensions)
        if scheme == "https":
            # Preserve original hostname for TLS SNI certificate validation.
            extensions["sni_hostname"] = host.encode("ascii")

        pinned_request = httpx.Request(
            method=request.method,
            url=pinned_url,
            headers=headers,
            content=request.content,
            extensions=extensions,
        )
        return await self._inner.handle_async_request(pinned_request)

    async def aclose(self) -> None:
        if self._owns_inner:
            await self._inner.aclose()


class _HTMLToMarkdownParser(HTMLParser):
    """Minimal dependency-free HTML-to-Markdown extractor stripping scripts and styles."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg"):
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in ("h1", "h2", "h3", "h4"):
            self._parts.append("\n" + "#" * int(t[1]) + " ")
        elif t in ("p", "div", "section", "article", "br", "tr"):
            self._parts.append("\n")
        elif t == "li":
            self._parts.append("\n- ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg") and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t in ("h1", "h2", "h3", "h4", "p"):
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        text = re.sub(r"\s+", " ", data)
        if text.strip():
            self._parts.append(text)

    def get_markdown(self) -> str:
        raw = "".join(self._parts)
        return re.sub(r"\n{3,}", "\n\n", raw).strip()


def html_to_markdown(html_text: str) -> str:
    parser = _HTMLToMarkdownParser()
    parser.feed(html_text)
    return parser.get_markdown()


async def fetch_url_safely(
    url: str,
    *,
    max_chars: int = 12000,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout_s: float = 20.0,
) -> tuple[str, int, str]:
    """Fetch a public URL with manual hop-by-hop redirect re-validation (max 3 hops)."""
    ssrf_transport = (
        transport
        if isinstance(transport, SSRFSafeAsyncHTTPTransport)
        else SSRFSafeAsyncHTTPTransport(inner_transport=transport)
    )
    owns_transport = not isinstance(transport, SSRFSafeAsyncHTTPTransport)

    current_url = url.strip()
    headers = {"User-Agent": "Reverie-Agent/0.2 (+https://github.com/Kira707/Reverie)"}
    async with httpx.AsyncClient(
        transport=ssrf_transport,
        follow_redirects=False,
        timeout=timeout_s,
    ) as client:
        try:
            for hop in range(_MAX_REDIRECT_HOPS + 1):
                resp = await client.get(current_url, headers=headers)
                if resp.status_code in _REDIRECT_STATUSES:
                    location = resp.headers.get("location")
                    if not location:
                        raise SSRFBlockedError("Redirect response missing Location header")
                    if hop >= _MAX_REDIRECT_HOPS:
                        raise SSRFBlockedError(f"Exceeded maximum redirects ({_MAX_REDIRECT_HOPS})")
                    current_url = urljoin(current_url, location)
                    continue

                raw_bytes = resp.content[:_MAX_FETCH_BYTES]
                text = raw_bytes.decode(resp.encoding or "utf-8", errors="replace")
                content_type = resp.headers.get("content-type", "").lower()
                if "html" in content_type or "<html" in text[:400].lower():
                    body = html_to_markdown(text)
                else:
                    body = text.strip()
                if len(body) > max_chars:
                    body = body[:max_chars] + "\n... [truncated]"
                return current_url, resp.status_code, body
        finally:
            if owns_transport:
                await ssrf_transport.aclose()

    raise SSRFBlockedError("Unexpected redirect loop termination")


async def tool_web_fetch(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    url = str(args["url"]).strip()
    max_chars = max(500, min(40000, int(args.get("max_chars") or 12000)))
    transport = ctx.metadata.get("web_transport")

    try:
        final_url, status_code, body = await fetch_url_safely(
            url, max_chars=max_chars, transport=transport
        )
    except SSRFBlockedError as exc:
        return ToolOutput(content=f"SSRF blocked: {exc}", is_error=True)
    except httpx.HTTPError as exc:
        return ToolOutput(content=f"web_fetch transport error: {exc}", is_error=True)

    if status_code >= 400:
        return ToolOutput(
            content=f"web_fetch received HTTP {status_code} from {final_url}\n\n{body[:1000]}",
            is_error=True,
        )
    return ToolOutput(content=f"[URL: {final_url} | HTTP {status_code}]\n\n{body}")


def _parse_ddg_lite_html(html_text: str, max_results: int) -> list[dict[str, str]]:
    """Extract clean result tuples from DuckDuckGo Lite HTML without external HTML deps."""
    link_re = re.compile(
        r'<a[^>]+class="result-link"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    snip_re = re.compile(
        r'<td[^>]+class="result-snippet"[^>]*>(.*?)</td>',
        re.IGNORECASE | re.DOTALL,
    )
    tag_strip = re.compile(r"<[^>]+>")

    links = link_re.findall(html_text)
    snippets = snip_re.findall(html_text)
    results: list[dict[str, str]] = []
    for idx, (href, raw_title) in enumerate(links[:max_results]):
        title = re.sub(r"\s+", " ", tag_strip.sub("", raw_title)).strip()
        snip = (
            re.sub(r"\s+", " ", tag_strip.sub("", snippets[idx])).strip()
            if idx < len(snippets)
            else ""
        )
        results.append({"title": title, "url": href, "snippet": snip})
    return results


async def tool_web_search(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    query = str(args["query"]).strip()
    if not query:
        raise ValueError("query must not be empty")
    max_results = max(1, min(10, int(args.get("max_results") or 5)))

    tavily_key = str(ctx.metadata.get("tavily_api_key") or "").strip()
    searxng_url = str(ctx.metadata.get("searxng_url") or "").strip().rstrip("/")
    search_transport = ctx.metadata.get("web_search_transport")

    items: list[dict[str, str]] = []
    async with httpx.AsyncClient(transport=search_transport, timeout=20.0) as client:
        try:
            if tavily_key:
                resp = await client.post(
                    "https://api.tavily.com/search",
                    json={"api_key": tavily_key, "query": query, "max_results": max_results},
                )
                resp.raise_for_status()
                for r in (resp.json().get("results") or [])[:max_results]:
                    items.append(
                        {
                            "title": str(r.get("title") or ""),
                            "url": str(r.get("url") or ""),
                            "snippet": str(r.get("content") or ""),
                        }
                    )
            elif searxng_url:
                resp = await client.get(
                    f"{searxng_url}/search",
                    params={"q": query, "format": "json"},
                )
                resp.raise_for_status()
                for r in (resp.json().get("results") or [])[:max_results]:
                    items.append(
                        {
                            "title": str(r.get("title") or ""),
                            "url": str(r.get("url") or ""),
                            "snippet": str(r.get("content") or ""),
                        }
                    )
            else:
                resp = await client.post(
                    "https://lite.duckduckgo.com/lite/",
                    data={"q": query},
                    headers={"User-Agent": "Reverie-Agent/0.2"},
                )
                resp.raise_for_status()
                items = _parse_ddg_lite_html(resp.text, max_results)
        except httpx.HTTPError as exc:
            return ToolOutput(content=f"web_search error: {exc}", is_error=True)

    if not items:
        return ToolOutput(content=f"No web results found for query: {query!r}")

    lines = [
        f"{i}. **{item['title']}**\n   URL: {item['url']}\n   {item['snippet']}"
        for i, item in enumerate(items, start=1)
    ]
    return ToolOutput(content="\n\n".join(lines))


HANDLERS = {
    "web_search": tool_web_search,
    "web_fetch": tool_web_fetch,
}
