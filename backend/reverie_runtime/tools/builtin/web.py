"""Anti-DNS-rebinding web_fetch (custom httpx Transport) and multi-provider web_search."""

from __future__ import annotations

import asyncio
import base64
import binascii
import codecs
import hashlib
import ipaddress
import json
import re
import socket
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

import httpx

from ...http_errors import SSRFBlockedError
from ...protocols import ToolContext, ToolOutput
from ...sandbox.workspace import (
    PathContainmentError, WorkspaceQuotaManager, WorkspaceVersionConflict,
    contained_path, run_workspace_operation, workspace_relative_path,
)

_MAX_REDIRECT_HOPS = 3
_MAX_FETCH_BYTES = 2 * 1024 * 1024  # 2 MiB response guard
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_SEARCH_BUDGET_S = 8.0
_PROVIDER_TIMEOUT_S = 3.5
_WEB_HEADERS = {
    "User-Agent": "Reverie-Agent/0.2 (+https://github.com/Kira707/Reverie)",
    "Accept-Encoding": "identity",
}
_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)
_PLATFORM_ADDRESSES = {"168.63.129.16", "fd00:ec2::254"}

DNSResolver = Callable[[str, int], Awaitable[list[str]]]


def _validate_ip(ip_str: str, *, allow_private: bool = False) -> str:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError as exc:
        raise SSRFBlockedError(f"Invalid IP address resolved: {ip_str!r}") from exc

    # Unwrap IPv4-mapped IPv6 addresses like ::ffff:127.0.0.1.
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped

    if str(addr) in _PLATFORM_ADDRESSES or getattr(addr, "scope_id", None) is not None:
        raise SSRFBlockedError(f"SSRF protection blocked IP: {addr}")
    if allow_private and any(addr in network for network in _PRIVATE_NETWORKS):
        return str(addr)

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


def validate_public_ip(ip_str: str) -> str:
    """Reject non-public and cloud platform addresses."""
    return _validate_ip(ip_str)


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
        private_searxng_endpoint: httpx.URL | None = None,
    ) -> None:
        self._resolver = resolver or default_dns_resolver
        self._owns_inner = inner_transport is None
        self._private_searxng_endpoint = private_searxng_endpoint
        # Pool keys use the pinned IP, so never reuse a TLS connection across hostnames.
        self._inner = inner_transport or httpx.AsyncHTTPTransport(
            trust_env=False, limits=httpx.Limits(max_keepalive_connections=0)
        )

    def _for_searxng(self, endpoint: httpx.URL) -> SSRFSafeAsyncHTTPTransport:
        return SSRFSafeAsyncHTTPTransport(
            resolver=self._resolver, inner_transport=self._inner, private_searxng_endpoint=endpoint
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        scheme = request.url.scheme.lower()
        if scheme not in ("http", "https"):
            raise SSRFBlockedError(f"Only http/https schemes are allowed, got: {scheme!r}")

        host = request.url.host
        if not host:
            raise SSRFBlockedError("URL missing host")
        if host.lower().rstrip(".") in ("localhost", "metadata.google.internal"):
            raise SSRFBlockedError(f"SSRF protection blocked host: {host!r}")
        if request.url.userinfo:
            raise SSRFBlockedError("URL credentials are not allowed")

        port = request.url.port or (443 if scheme == "https" else 80)
        allow_private = (
            self._private_searxng_endpoint is not None
            and request.method == "GET"
            and request.url.copy_with(query=None, fragment=None) == self._private_searxng_endpoint
        )

        # If host is already an IP literal, validate directly; otherwise resolve and validate ALL A/AAAA records.
        stripped_host = host.strip("[]")
        try:
            ipaddress.ip_address(stripped_host)
            is_ip_literal = True
        except ValueError:
            is_ip_literal = False

        if is_ip_literal:
            validated = [_validate_ip(stripped_host, allow_private=allow_private)]
        else:
            ips = await self._resolver(host, port)
            if not ips:
                raise SSRFBlockedError(f"DNS resolution returned no addresses for {host!r}")
            validated = [_validate_ip(ip, allow_private=allow_private) for ip in ips]

        # Pin connection directly to validated IP so the underlying socket never performs a second DNS lookup.
        headers = request.headers.copy()
        headers["Host"] = request.url.netloc.decode("ascii")

        extensions = dict(request.extensions)
        if scheme == "https":
            # Preserve original hostname for TLS SNI certificate validation.
            extensions["sni_hostname"] = request.url.raw_host.decode("ascii")

        candidates = validated[:3]
        for attempt, ip in enumerate(candidates, 1):
            pinned_host = f"[{ip}]" if ":" in ip else ip
            pinned_request = httpx.Request(
                method=request.method,
                url=request.url.copy_with(host=pinned_host),
                headers=headers,
                stream=request.stream,
                extensions=extensions,
            )
            try:
                return await self._inner.handle_async_request(pinned_request)
            except (httpx.ConnectTimeout, httpx.ConnectError):
                if attempt == len(candidates):
                    raise

    async def aclose(self) -> None:
        if self._owns_inner:
            await self._inner.aclose()


_SKIP_TAGS = frozenset({"head", "nav", "footer", "aside", "script", "style", "noscript", "svg", "template"})
_CONTENT_TAGS = frozenset({"article", "main"})
_BLOCK_TAGS = frozenset({"p", "div", "section", "article", "main", "blockquote", "ul", "ol", "table"})
_CHARSET = re.compile(r"""(?i)\bcharset\s*=\s*["']?\s*([-\w.]+)""")
_META_TAG = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_BINARY_TEXT_CONTROL = re.compile(r"[\x00-\x08\x0e-\x1f\x7f]")
_HTML_START = re.compile(
    r"^\s*(?:<!--.*?-->\s*)*<(?:!doctype\s+html|html|head|meta|title|body|main|article|section|div|h[1-6]|p)\b",
    re.I | re.S,
)
_CHALLENGE = re.compile(
    rb"""(?ix) \b(?:id|class)\s*=\s*["'][^"']*
    (?:captcha|challenge-form|cf-challenge|anomaly-modal)|/anomaly\.js\b|/cdn-cgi/challenge-platform/
    |<title\b[^>]*>\s*(?:just\s+a\s+moment|attention\s+required|access\s+denied|captcha|verify\s+you\s+are\s+human)
    |(?:please\s+)?(?:verify|confirm)\s+(?:that\s+)?you\s+are\s+(?:a\s+)?human
    |verify\s+(?:that\s+)?you(?:'re|\s+are)\s+not\s+a\s+robot
    """
)
_CHALLENGE_ZH = re.compile("人机验证|请完成验证|访问过于频繁")


class _HTMLToMarkdownParser(HTMLParser):
    """Extract readable blocks, preferring visible article and main content."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skipped: list[str] = []
        self._content: list[str] = []
        self._parts: list[str] = []
        self._preferred: list[str] = []
        self._table_cells = 0

    def _emit(self, value: str) -> None:
        self._parts.append(value)
        if self._content:
            self._preferred.append(value)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skipped.append(tag)
            return
        if self._skipped:
            return
        if tag in _CONTENT_TAGS:
            self._content.append(tag)
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._emit("\n\n" + "#" * int(tag[1]) + " ")
        elif tag in _BLOCK_TAGS:
            self._emit("\n\n")
        elif tag in ("br", "tr"):
            self._emit("\n")
            if tag == "tr":
                self._table_cells = 0
        elif tag == "li":
            self._emit("\n- ")
        elif tag in ("th", "td"):
            if self._table_cells:
                self._emit(" | ")
            self._table_cells += 1

    def handle_endtag(self, tag: str) -> None:
        if self._skipped:
            if tag == self._skipped[-1]:
                self._skipped.pop()
            return
        if tag in _BLOCK_TAGS or tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._emit("\n\n")
        if self._content and tag == self._content[-1]:
            self._content.pop()

    def handle_data(self, data: str) -> None:
        if not self._skipped:
            self._emit(re.sub(r"\s+", " ", data))

    def get_markdown(self) -> str:
        raw = "".join(self._preferred).strip() or "".join(self._parts).strip()
        raw = re.sub(r" *\n *", "\n", raw)
        return re.sub(r"\n{3,}", "\n\n", raw).strip()


def html_to_markdown(html_text: str) -> str:
    parser = _HTMLToMarkdownParser()
    parser.feed(html_text)
    parser.close()
    return parser.get_markdown()


def _decode_text(
    raw: bytes | bytearray, content_type: str, *, truncated: bool = False, lossless: bool = False,
) -> str:
    if lossless and raw.startswith(codecs.BOM_UTF8):
        return raw.decode("utf-8")
    header = _CHARSET.search(content_type)
    prefix = raw[:4096].decode("ascii", errors="ignore")
    meta = next(
        (charset for tag in _META_TAG.finditer(prefix) if (charset := _CHARSET.search(tag[0]))),
        None,
    )
    encodings = [match[1] for match in (header, meta) if match]
    if raw.startswith(codecs.BOM_UTF8):
        encodings.append("utf-8-sig")
    elif raw.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        encodings.append("utf-32")
    elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encodings.append("utf-16")
    encodings.extend(("utf-8", "gb18030"))
    for encoding in encodings:
        if encoding.lower() in {"gb2312", "gbk", "gb_2312", "cp936", "x-gbk"}:
            encoding = "gb18030"
        try:
            decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
            decoded = decoder.decode(raw, final=not truncated)
        except (LookupError, TypeError, ValueError):
            continue
        if isinstance(decoded, str):
            return decoded if lossless else decoded.removeprefix("\ufeff")
    if lossless:
        raise ValueError("Response has no supported lossless text decoding")
    return raw.decode("utf-8", errors="replace")


def _binary_kind(content_type: str, prefix: bytes | bytearray = b"") -> str | None:
    mime = content_type.partition(";")[0].strip().lower()
    if mime == "application/pdf" or prefix.lstrip().startswith(b"%PDF-"):
        return "PDF"
    if mime.startswith("image/") or prefix.startswith(
        (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"\x00\x00\x01\x00")
    ) or (prefix.startswith(b"RIFF") and prefix[8:12] == b"WEBP"):
        return "image"
    if mime.startswith(("audio/", "video/", "font/")) or prefix.startswith(
        (b"PK\x03\x04", b"\x1f\x8b", b"\x7fELF", b"\x00asm", b"Rar!\x1a\x07", b"7z\xbc\xaf\x27\x1c")
    ):
        return "binary"
    if mime and not (
        mime.startswith("text/") or mime.endswith(("+xml", "+json"))
        or mime in {"application/json", "application/xml", "application/xhtml+xml", "application/javascript"}
    ):
        return "binary"
    if b"\x00" in prefix and not (
        prefix.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
        or re.search(r"(?i)charset\s*=\s*[\"']?utf-(?:16|32)", content_type)
    ):
        return "binary"
    return None


class _ProviderFailure(ValueError):
    """A stable, redacted provider diagnostic."""


class _FetchSaveError(ValueError):
    def __init__(self, final_url: str, message: str) -> None:
        super().__init__(message)
        self.final_url = final_url


async def _read_response(
    response: httpx.Response, *, search: bool = False
) -> tuple[bytearray, bool, str | None]:
    """Read up to the response limit and classify binary or challenge prefixes early."""
    raw = bytearray()
    content_type = response.headers.get("content-type", "")
    if not search and (binary := _binary_kind(content_type)):
        return raw, False, binary
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    decoder = None
    if not response.is_stream_consumed:
        if encoding in {"gzip", "deflate"}:
            decoder = zlib.decompressobj(31 if encoding == "gzip" else zlib.MAX_WBITS)
        elif encoding not in {"", "identity"}:
            raise _ProviderFailure("unsupported_content_encoding")
    # HTTPX can pre-decode in-memory responses used by MockTransport.
    chunks = response.aiter_bytes() if response.is_stream_consumed else response.aiter_raw()
    prefix_limit = 16384 if search else 1024
    wire_bytes = 0
    async for chunk in chunks:
        remaining = _MAX_FETCH_BYTES - len(raw)
        inspect_prefix = len(raw) < prefix_limit
        wire_remaining = _MAX_FETCH_BYTES - wire_bytes
        wire_truncated = len(chunk) > wire_remaining
        wire_bytes += min(len(chunk), wire_remaining)
        if decoder is not None:
            try:
                chunk = decoder.decompress(chunk[:wire_remaining], remaining + 1)
            except zlib.error as exc:
                raise _ProviderFailure("invalid_content_encoding") from exc
        raw.extend(chunk[:remaining])
        if inspect_prefix:
            prefix = raw[:prefix_limit]
            if search and prefix.removeprefix(codecs.BOM_UTF8).lstrip().startswith(b"<"):
                if _CHALLENGE.search(prefix) or _CHALLENGE_ZH.search(_decode_text(prefix, content_type)):
                    raise _ProviderFailure("challenge")
            if not search and len(prefix) >= 16 and (binary := _binary_kind(content_type, prefix)):
                return raw, False, binary
        if wire_truncated or len(chunk) > remaining:
            return raw, True, None
        if decoder is not None and decoder.unused_data:
            raise _ProviderFailure("unsupported_content_encoding")
    if decoder is not None and not decoder.eof:
        raise _ProviderFailure("invalid_content_encoding")
    return raw, False, None if search else _binary_kind(content_type, raw[:prefix_limit])


async def fetch_url_safely(
    url: str,
    *,
    max_chars: int = 12000,
    transport: httpx.AsyncBaseTransport | None = None,
    preserve_text: bool = False,
) -> tuple[str, int, str]:
    """Fetch a public URL with manual hop-by-hop redirect re-validation (max 3 hops)."""
    ssrf_transport = (
        transport
        if isinstance(transport, SSRFSafeAsyncHTTPTransport)
        else SSRFSafeAsyncHTTPTransport(inner_transport=transport)
    )
    current_url = url.strip()
    async with httpx.AsyncClient(
        transport=ssrf_transport,
        follow_redirects=False,
        trust_env=False,
        timeout=httpx.Timeout(connect=5.0, read=15.0, write=10.0, pool=5.0),
        headers=_WEB_HEADERS,
    ) as client:
        for hop in range(_MAX_REDIRECT_HOPS + 1):
            async with client.stream("GET", current_url) as resp:
                if resp.status_code in _REDIRECT_STATUSES:
                    location = resp.headers.get("location")
                    if not location:
                        raise SSRFBlockedError("Redirect response missing Location header")
                    if hop >= _MAX_REDIRECT_HOPS:
                        raise SSRFBlockedError(f"Exceeded maximum redirects ({_MAX_REDIRECT_HOPS})")
                    current_url = urljoin(current_url, location)
                    continue

                if preserve_text and not resp.is_success:
                    raise _FetchSaveError(current_url, f"received HTTP {resp.status_code}")
                try:
                    raw, truncated, binary = await _read_response(resp)
                except _ProviderFailure as exc:
                    if preserve_text:
                        raise _FetchSaveError(current_url, "unsupported response content encoding") from exc
                    return current_url, resp.status_code, "[Unsupported response content encoding]"
                if binary:
                    if preserve_text:
                        raise _FetchSaveError(current_url, f"cannot save a {binary} response as text")
                    return current_url, resp.status_code, f"[Unsupported {binary} response]"

                content_type = resp.headers.get("content-type", "")
                if preserve_text:
                    if truncated:
                        raise _FetchSaveError(current_url, "response exceeds the 2 MiB limit")
                    try:
                        text = _decode_text(raw, content_type, lossless=True)
                    except ValueError as exc:
                        raise _FetchSaveError(current_url, "response could not be decoded losslessly as text") from exc
                    if _BINARY_TEXT_CONTROL.search(text):
                        raise _FetchSaveError(current_url, "cannot save a binary response as text")
                    return current_url, resp.status_code, text
                text = _decode_text(raw, content_type, truncated=truncated)
                is_html = "html" in content_type.lower() or _HTML_START.match(text[:4096])
                body = html_to_markdown(text) if is_html else text.strip()
                if len(body) > max_chars:
                    body = body[:max_chars] + "\n... [truncated]"
                if truncated:
                    body += "\n... [truncated at 2 MiB response limit]"
                return current_url, resp.status_code, body

    raise SSRFBlockedError("Unexpected redirect loop termination")


def web_fetch_save_path(ctx: ToolContext, path: str) -> str:
    relative = workspace_relative_path(path)
    parts = tuple(part.rstrip(" .").casefold() for part in relative.parts)
    root = ctx.workspace_root.resolve()
    target = contained_path(root, relative.as_posix())
    if (not parts or target.is_dir() or any(not part for part in parts)
            or target != root / relative):
        raise PathContainmentError("save_to must name a workspace file without redirects")
    if (parts[0] in {".parsed", ".git"}
            or (parts[0] == ".reverie" and (len(parts) < 3 or parts[1] != "skills"))):
        raise PathContainmentError("save_to cannot write into reserved workspace metadata")
    return relative.as_posix()


async def tool_web_fetch(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    url = str(args["url"]).strip()
    save_to = args.get("save_to")
    max_chars = 12000 if save_to is not None else max(500, min(40000, int(args.get("max_chars") or 12000)))
    transport = ctx.metadata.get("web_transport")
    approval = ctx.metadata.get("approved_preimage")

    if save_to is not None:
        if "approved_preimage" in ctx.metadata and approval is None:
            return ToolOutput(
                content="web_fetch save_to requires a current file approval.",
                is_error=True, error_kind="approval_version_conflict",
            )
        try:
            save_to = await run_workspace_operation(web_fetch_save_path, ctx, save_to)
        except (OSError, ValueError, RuntimeError) as exc:
            return ToolOutput(content=f"web_fetch invalid save_to: {exc}", is_error=True)
    try:
        final_url, status_code, body = await fetch_url_safely(
            url, max_chars=max_chars, transport=transport, preserve_text=save_to is not None,
        )
    except _FetchSaveError as exc:
        return ToolOutput(
            content=f"web_fetch save_to failed for {exc.final_url}: {exc}", is_error=True,
            source={"source_kind": "web_fetch", "final_url": exc.final_url},
        )
    except SSRFBlockedError as exc:
        return ToolOutput(content=f"SSRF blocked: {exc}", is_error=True)
    except httpx.HTTPError as exc:
        detail = str(exc).strip() or "request timed out or connection failed"
        return ToolOutput(
            content=f"web_fetch transport error ({type(exc).__name__}): {detail}",
            is_error=True,
        )
    except OSError:
        return ToolOutput(content="web_fetch could not resolve or connect to the host.", is_error=True)

    source = {"source_kind": "web_fetch", "final_url": final_url}
    if save_to is not None:
        data = body.encode("utf-8")
        ws = WorkspaceQuotaManager(ctx.workspace_root, ctx.max_workspace_bytes)
        def write() -> None:
            with ws.transaction():
                web_fetch_save_path(ctx, save_to)
                ws.write_bytes(save_to, data, create_only=approval == (False, None),
                               expected_sha256=approval[1] if approval else None)

        try:
            async with ws.async_transaction():
                await run_workspace_operation(write)
        except (WorkspaceVersionConflict, FileExistsError):
            return ToolOutput(
                content=f"web_fetch save_to conflict: {save_to} changed after approval.",
                is_error=True, error_kind="approval_version_conflict", source=source,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            return ToolOutput(content=f"web_fetch could not save {save_to}: {exc}", is_error=True, source=source)
        lines = body.splitlines()
        preview = "\n".join(lines[:20])
        if len(preview) > 4096:
            preview = preview[:4096] + "\n... [preview truncated]"
        digest = hashlib.sha256(data).hexdigest()
        return ToolOutput(
            content=(f"Saved {save_to} ({len(data)} bytes, {len(lines)} lines)\n"
                     f"SHA-256: {digest}\n\nFirst 20 lines:\n{preview}"),
            source={**source, "saved_path": save_to, "saved_sha256": digest},
        )
    if status_code >= 400:
        return ToolOutput(
            content=f"web_fetch received HTTP {status_code} from {final_url}\n\n{body[:1000]}",
            is_error=True,
            source=source,
        )
    return ToolOutput(content=f"[URL: {final_url} | HTTP {status_code}]\n\n{body}", source=source)


@dataclass
class _SearchResult:
    title: str
    url: str
    snippet: str = ""


def _clean_text(value: str) -> str:
    return " ".join(value.split())


class _BingResultsParser(HTMLParser):
    """A title, destination, and snippet may only come from the same b_algo node."""

    def __init__(self) -> None:
        super().__init__()
        self.results: list[_SearchResult] = []
        self.no_results = False
        self._li_depth = 0
        self._in_heading = False
        self._in_link = False
        self._in_snippet = False
        self._href = ""
        self._title: list[str] = []
        self._snippet: list[str] = []

    def _finish_result(self) -> None:
        if self._href:
            self.results.append(
                _SearchResult("".join(self._title), _bing_destination(self._href), "".join(self._snippet))
            )
        self._href = ""
        self._title.clear()
        self._snippet.clear()
        self._in_heading = self._in_link = self._in_snippet = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        classes = (attr.get("class") or "").split()
        if "b_no" in classes:
            self.no_results = True
        if tag == "li" and "b_algo" in classes:
            self._finish_result()
            self._li_depth = 1
        elif self._li_depth:
            if tag == "li":
                self._li_depth += 1
            elif tag in {"h2", "h3"}:
                self._in_heading = True
            elif tag == "a" and self._in_heading and not self._href:
                self._href = attr.get("href") or ""
                self._in_link = bool(self._href)
            elif tag == "p" and self._href and self._li_depth == 1 and not self._snippet:
                self._in_snippet = True

    def handle_endtag(self, tag: str) -> None:
        if not self._li_depth:
            return
        if tag == "li":
            self._li_depth -= 1
            if not self._li_depth:
                self._finish_result()
        elif tag in {"h2", "h3"}:
            self._in_heading = self._in_link = False
        elif tag == "a":
            self._in_link = False
        elif tag == "p":
            self._in_snippet = False

    def handle_data(self, data: str) -> None:
        if self._in_link:
            self._title.append(data)
        elif self._in_snippet:
            self._snippet.append(data)

    def close(self) -> None:
        super().close()
        self._finish_result()


class _DDGResultsParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.results: list[_SearchResult] = []
        self.no_results = False
        self._field: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        classes = (attr.get("class") or "").split()
        if {"no-results", "no-results__message", "no-results__title"}.intersection(classes):
            self.no_results = True
        if tag == "a" and "result-link" in classes:
            self.results.append(_SearchResult("", _ddg_destination(attr.get("href") or "")))
            self._field = "title"
        elif tag == "td" and "result-snippet" in classes and self.results:
            self._field = "snippet"

    def handle_endtag(self, tag: str) -> None:
        if (tag, self._field) in {("a", "title"), ("td", "snippet")}:
            self._field = None

    def handle_data(self, data: str) -> None:
        if self._field == "title":
            self.results[-1].title += data
        elif self._field == "snippet":
            self.results[-1].snippet += data


def _bing_destination(href: str) -> str:
    try:
        url = httpx.URL(urljoin("https://cn.bing.com/", href))
    except (httpx.InvalidURL, ValueError):
        return ""
    if url.host not in {"bing.com", "cn.bing.com", "www.bing.com"} or url.path != "/ck/a":
        return str(url) if href.startswith("//") else href
    target = url.params.get("u", "")
    if not target.startswith("a1"):
        return ""
    encoded = target[2:]
    try:
        return base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-8")
    except (binascii.Error, UnicodeError):
        return ""


def _ddg_destination(href: str) -> str:
    if not href:
        return ""
    try:
        url = httpx.URL(urljoin("https://lite.duckduckgo.com/", href))
    except (httpx.InvalidURL, ValueError):
        return ""
    if url.host in {"duckduckgo.com", "lite.duckduckgo.com"} and url.path.rstrip("/") == "/l":
        return url.params.get("uddg", "")
    return str(url) if href.startswith("//") else href


def _canonical_url(value: str) -> str | None:
    try:
        url = httpx.URL(value.strip())
    except (httpx.InvalidURL, ValueError):
        return None
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo:
        return None
    raw_path = url.raw_path
    return str(url.copy_with(fragment=None, raw_path=raw_path))


@dataclass
class _SearchProvider:
    request: httpx.Request
    parse: Callable[[bytearray, str], list[_SearchResult]]


def _parse_json_results(provider: str, raw: bytearray, _: str) -> list[_SearchResult]:
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise _ProviderFailure("invalid_response")
    if provider == "bocha":
        if payload.get("code", 200) not in (200, "200"):
            raise _ProviderFailure("provider_error")
        data = payload.get("data")
        web_pages = data.get("webPages") if isinstance(data, dict) else None
        if web_pages is None and isinstance(data, dict) and "webPages" in data:
            return []
        rows = web_pages.get("value") if isinstance(web_pages, dict) else None
    else:
        rows = payload.get("results")
    if not isinstance(rows, list):
        raise _ProviderFailure("invalid_response")
    if provider == "searxng" and not rows and payload.get("unresponsive_engines"):
        raise _ProviderFailure("upstream_unavailable")

    results = []
    for row in rows:
        if not isinstance(row, dict):
            results.append(_SearchResult("", ""))
            continue
        highlights = row.get("highlights")
        snippet = row.get("summary") or row.get("snippet") or row.get("content") or row.get("text")
        if not snippet and isinstance(highlights, list):
            snippet = " ".join(part for part in highlights if isinstance(part, str))
        results.append(_SearchResult(str(row.get("title") or row.get("name") or ""), str(row.get("url") or ""), str(snippet or "")))
    return results


def _parse_html_results(
    parser_type: type[_BingResultsParser] | type[_DDGResultsParser], raw: bytearray, content_type: str
) -> list[_SearchResult]:
    parser = parser_type()
    parser.feed(_decode_text(raw, content_type))
    parser.close()
    if not parser.results and not parser.no_results:
        raise _ProviderFailure("unrecognized_response")
    return parser.results


def _searxng_endpoint(base: str) -> httpx.URL:
    url = httpx.URL(base.strip())
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.query or url.fragment:
        raise _ProviderFailure("invalid_configuration")
    return url.copy_with(raw_path=url.raw_path.rstrip(b"/") + b"/search")


def _search_providers(query: str, limit: int, metadata: dict[str, Any]) -> list[tuple[str, Callable[[], _SearchProvider]]]:
    def json_provider(name: str, method: str, url: str | httpx.URL, **kwargs: Any) -> _SearchProvider:
        return _SearchProvider(
            httpx.Request(method, url, headers={**_WEB_HEADERS, **kwargs.pop("headers", {})}, **kwargs),
            lambda raw, mime: _parse_json_results(name, raw, mime),
        )

    def searxng() -> _SearchProvider:
        return json_provider(
            "searxng", "GET", _searxng_endpoint(searxng_url), params={"q": query, "format": "json"}
        )

    def html_provider(
        parser_type: type[_BingResultsParser] | type[_DDGResultsParser],
        method: str, url: str, **kwargs: Any,
    ) -> _SearchProvider:
        return _SearchProvider(
            httpx.Request(method, url, headers=_WEB_HEADERS, **kwargs),
            lambda raw, mime: _parse_html_results(parser_type, raw, mime),
        )

    bocha = str(metadata.get("bocha_api_key") or "").strip()
    tavily = str(metadata.get("tavily_api_key") or "").strip()
    searxng_url = str(metadata.get("searxng_url") or "").strip()
    exa = str(metadata.get("exa_api_key") or "").strip()
    candidates = [
        ("bocha", bocha, lambda: json_provider(
            "bocha", "POST", "https://api.bochaai.com/v1/web-search",
            headers={"Authorization": f"Bearer {bocha}"},
            json={"query": query, "count": limit, "summary": True},
        )),
        ("tavily", tavily, lambda: json_provider(
            "tavily", "POST", "https://api.tavily.com/search",
            headers={"Authorization": f"Bearer {tavily}"},
            json={"query": query, "max_results": limit},
        )),
        ("searxng", searxng_url, searxng),
        ("exa", exa, lambda: json_provider(
            "exa", "POST", "https://api.exa.ai/search", headers={"x-api-key": exa},
            json={"query": query, "numResults": limit, "contents": {"highlights": True}},
        )),
        ("bing_cn", True, lambda: html_provider(
            _BingResultsParser, "GET", "https://cn.bing.com/search",
            params={"q": query, "ensearch": "0"},
        )),
        ("ddg_lite", True, lambda: html_provider(
            _DDGResultsParser, "POST", "https://lite.duckduckgo.com/lite/",
            data={"q": query},
        )),
    ]
    return [(name, build) for name, configured, build in candidates if configured]


async def _query_provider(
    client: httpx.AsyncClient, provider: _SearchProvider, limit: int
) -> list[_SearchResult]:
    response = await client.send(provider.request, stream=True)
    try:
        status = response.status_code
        if status != 200:
            raise _ProviderFailure(f"http_{status}")
        if response.headers.get("cf-mitigated", "").lower() == "challenge":
            raise _ProviderFailure("challenge")
        raw, truncated, _ = await _read_response(response, search=True)
        if truncated:
            raise _ProviderFailure("response_too_large")
        rows = provider.parse(raw, response.headers.get("content-type", ""))
    finally:
        await response.aclose()

    seen: set[str] = set()
    results = []
    for row in rows:
        url = _canonical_url(row.url)
        title = _clean_text(row.title)
        if url and title and url not in seen:
            seen.add(url)
            results.append(_SearchResult(title, url, _clean_text(row.snippet)))
            if len(results) == limit:
                break
    if rows and not results:
        raise _ProviderFailure("invalid_results")
    return results


async def _dispatch_search(
    query: str, limit: int, metadata: dict[str, Any], *, only: str | None = None,
) -> tuple[str | None, list[_SearchResult], dict[str, str]]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _SEARCH_BUDGET_S
    candidates = _search_providers(query, limit, metadata)
    if only is not None:
        candidates = [(name, build) for name, build in candidates if name == only]
        if not candidates:
            return None, [], {only: "not_configured"}
    injected = metadata.get("web_search_transport")
    transport = injected if isinstance(injected, SSRFSafeAsyncHTTPTransport) else SSRFSafeAsyncHTTPTransport(
        inner_transport=injected
    )
    admin_url = metadata.get("searxng_admin_url")
    diagnostics: dict[str, str] = {}
    budget_exhausted = False
    async with httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False) as client:
        for name, build in candidates:
            now = loop.time()
            remaining = deadline - now
            if budget_exhausted or remaining <= 0:
                diagnostics[name] = "budget_exhausted"
                continue
            budget_limits_attempt = remaining <= _PROVIDER_TIMEOUT_S
            attempt_deadline = deadline if budget_limits_attempt else now + _PROVIDER_TIMEOUT_S
            try:
                async with asyncio.timeout_at(attempt_deadline):
                    provider = build()
                    endpoint = provider.request.url.copy_with(query=None)
                    if (
                        name == "searxng" and isinstance(admin_url, str) and admin_url.strip()
                        and endpoint == _searxng_endpoint(admin_url)
                    ):
                        scoped_transport = transport._for_searxng(endpoint)
                        async with httpx.AsyncClient(
                            transport=scoped_transport, follow_redirects=False, trust_env=False
                        ) as scoped_client:
                            results = await _query_provider(scoped_client, provider, limit)
                    else:
                        results = await _query_provider(client, provider, limit)
                    if loop.time() >= attempt_deadline:
                        raise TimeoutError
            except (TimeoutError, httpx.TimeoutException):
                diagnostics[name] = "timeout"
                budget_exhausted = budget_limits_attempt
            except SSRFBlockedError:
                diagnostics[name] = "ssrf_blocked"
            except _ProviderFailure as exc:
                diagnostics[name] = str(exc)
            except (httpx.RequestError, OSError):
                diagnostics[name] = "network_error"
            except (httpx.InvalidURL, ValueError, RecursionError):
                diagnostics[name] = "invalid_response"
            else:
                if results:
                    return name, results, diagnostics
                diagnostics[name] = "no_results"

    return None, [], diagnostics


async def probe_web_search_provider(provider: str, metadata: dict[str, Any]) -> str:
    """Test the selected configuration without sending the query to another provider."""
    winner, _, diagnostics = await _dispatch_search("Reverie", 1, metadata, only=provider)
    return "ok" if winner else diagnostics[provider]


def _format_search(
    provider: str | None, results: list[_SearchResult], diagnostics: dict[str, str],
) -> ToolOutput:
    if provider:
        lines = [
            f"{i}. [Provider: {provider}] **{row.title}**\n   URL: {row.url}\n   {row.snippet}"
            for i, row in enumerate(results, start=1)
        ]
        return ToolOutput(
            content="\n\n".join(lines),
            source={"source_kind": "web_search", "provider": provider, "urls": [row.url for row in results]},
        )
    no_results = "no_results" in diagnostics.values()
    status = "no_results" if no_results else "all_providers_failed"
    message = "No web results found." if no_results else "All web search providers failed."
    detail = "\n".join(f"- {name}: {reason}" for name, reason in diagnostics.items())
    return ToolOutput(content=f"web_search {status}: {message}\n{detail}", is_error=not no_results)


async def tool_web_search(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    query = str(args["query"]).strip()
    if not query:
        raise ValueError("query must not be empty")
    limit = max(1, min(10, int(args.get("max_results") or 5)))
    if ctx.interrupt is None:
        return _format_search(*(await _dispatch_search(query, limit, ctx.metadata)))

    if ctx.interrupt.is_set():
        raise asyncio.CancelledError
    search = asyncio.create_task(_dispatch_search(query, limit, ctx.metadata))
    stop = asyncio.create_task(ctx.interrupt.wait())
    try:
        done, _ = await asyncio.wait((search, stop), return_when=asyncio.FIRST_COMPLETED)
        if stop in done:
            stop.result()
            raise asyncio.CancelledError
        return _format_search(*search.result())
    finally:
        search.cancel()
        stop.cancel()
        await asyncio.gather(search, stop, return_exceptions=True)


HANDLERS = {
    "web_search": tool_web_search,
    "web_fetch": tool_web_fetch,
}
