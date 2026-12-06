"""Standard MCP Client bridge wrapping external SSE / Streamable HTTP / stdio tools into ToolRegistry."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any, Literal, Protocol

import httpx

from ..protocols import ToolContext, ToolOutput
from .builtin.web import SSRFBlockedError, SSRFSafeAsyncHTTPTransport
from .registry import ToolArgumentError, ToolRegistry, ToolSpec

if TYPE_CHECKING:
    from ..loop.interrupt import InterruptController

_logger = logging.getLogger(__name__)
_MAX_TOOLS = 100
_CONNECT_TIMEOUT = 8.0
_DISCOVERY_TIMEOUT = 5.0


def normalize_mcp_command(payload: dict[str, Any]) -> dict[str, Any]:
    command = payload.get("command")
    if isinstance(command, list):
        payload = {**payload, "command": command[0] if command else ""}
        if command and (len(command) > 1 or "args" not in payload):
            payload["args"] = command[1:]
    return payload


def mcp_origin(url: str | httpx.URL) -> tuple[str, str, int | None]:
    parsed = httpx.URL(url)
    return parsed.scheme, parsed.host, parsed.port


def _remote_http_client(
    url: str, *, headers: dict[str, str] | None = None,
    timeout: httpx.Timeout | None = None, auth: httpx.Auth | None = None,
) -> httpx.AsyncClient:
    origin = mcp_origin(url)

    async def guard_origin(request: httpx.Request) -> None:
        if mcp_origin(request.url) != origin:
            raise SSRFBlockedError("MCP request changed the configured origin")

    return httpx.AsyncClient(
        headers=headers, timeout=timeout or httpx.Timeout(5.0, read=300.0), auth=auth,
        trust_env=False, follow_redirects=False, transport=SSRFSafeAsyncHTTPTransport(),
        event_hooks={"request": [guard_origin]},
    )


def mcp_error_code(exc: BaseException) -> str:
    if isinstance(exc, BaseExceptionGroup):
        codes = {mcp_error_code(error) for error in exc.exceptions}
        for code in ("policy_blocked", "timeout"):
            if code in codes:
                return code
    if isinstance(exc, SSRFBlockedError):
        return "policy_blocked"
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "timeout"
    return "mcp_connection_failed"


@dataclass(frozen=True, slots=True)
class MCPServerConfig:
    name: str
    transport: Literal["sse", "streamable_http", "stdio"] = "sse"
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict, repr=False)
    command: str = ""
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict, repr=False)
    cwd: str | None = None

    @classmethod
    def from_dict(cls, name: str, payload: dict[str, Any]) -> MCPServerConfig:
        payload = normalize_mcp_command(payload)
        transport = str(payload.get("transport") or "sse").strip().lower()
        if transport not in ("sse", "streamable_http", "stdio"):
            raise ValueError(f"Unsupported MCP transport: {transport!r}")
        return cls(
            name=name.strip(),
            transport=transport,  # type: ignore[arg-type]
            url=str(payload.get("url") or "").strip(),
            headers={str(k): str(v) for k, v in (payload.get("headers") or {}).items()},
            command=str(payload.get("command") or "").strip(),
            args=tuple(str(a) for a in (payload.get("args") or [])),
            env={str(k): str(v) for k, v in (payload.get("env") or {}).items()},
            cwd=payload.get("cwd"),
        )


class MCPClientSessionLike(Protocol):
    async def list_tools(self) -> Any: ...

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any: ...


def _sanitize_ident(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_") or "mcp"


def _format_mcp_result(result: Any) -> ToolOutput:
    is_error = bool(getattr(result, "isError", False))
    content_items = getattr(result, "content", None) or []
    parts: list[str] = []
    for item in content_items:
        text_val = getattr(item, "text", None)
        if text_val is not None:
            parts.append(str(text_val))
        elif isinstance(item, dict) and "text" in item:
            parts.append(str(item["text"]))
        else:
            parts.append(str(item))
    body = "\n".join(parts).strip() or "(empty MCP tool result)"
    return ToolOutput(content=body, is_error=is_error)


class MCPBridge:
    """Own one server's SDK contexts, entered and closed by the same asyncio Task."""

    def __init__(self) -> None:
        self._stack = AsyncExitStack()
        self.stage = "transport"
        self.close_error_code: str | None = None

    async def connect(self, cfg: MCPServerConfig) -> MCPClientSessionLike:
        """Connect to an external MCP server using the official ``mcp`` Python SDK."""
        from mcp import ClientSession

        self.stage = "transport"
        if cfg.transport == "sse":
            if not cfg.url:
                raise ValueError("MCP SSE requires a URL")
            from mcp.client.sse import sse_client

            transport = sse_client(
                cfg.url, headers=cfg.headers or None,
                httpx_client_factory=partial(_remote_http_client, cfg.url),
            )
        elif cfg.transport == "streamable_http":
            if not cfg.url:
                raise ValueError("MCP Streamable HTTP requires a URL")
            from mcp.client.streamable_http import streamable_http_client

            client = await self._stack.enter_async_context(
                _remote_http_client(cfg.url, headers=cfg.headers)
            )
            transport = streamable_http_client(cfg.url, http_client=client)
        else:
            if not cfg.command:
                raise ValueError("MCP stdio requires a command")
            from mcp.client.stdio import StdioServerParameters, stdio_client

            params = StdioServerParameters(
                command=cfg.command, args=list(cfg.args), env=cfg.env or None, cwd=cfg.cwd,
            )
            stderr = self._stack.enter_context(open(os.devnull, "w", encoding="utf-8"))
            transport = stdio_client(params, errlog=stderr)

        # asyncio.timeout uses Task cancellation without nesting an AnyIO CancelScope
        # around a transport whose SDK scope outlives the deadline.
        async with asyncio.timeout(_CONNECT_TIMEOUT):
            read_stream, write_stream, *_ = await self._stack.enter_async_context(transport)
        self.stage = "initialize"
        session = await self._stack.enter_async_context(ClientSession(read_stream, write_stream))
        async with asyncio.timeout(_CONNECT_TIMEOUT):
            await session.initialize()
        return session

    async def discover_tools(self, session: MCPClientSessionLike) -> list[Any]:
        self.stage = "tools/list"
        async with asyncio.timeout(_DISCOVERY_TIMEOUT):
            listed = await session.list_tools()
        return (getattr(listed, "tools", listed) or [])[:_MAX_TOOLS]

    async def register_session_tools(
        self,
        *,
        server_name: str,
        session: MCPClientSessionLike,
        registry: ToolRegistry,
        permission: str = "exec",
    ) -> list[str]:
        """Wrap every remote MCP tool as a standard ToolSpec(module='mcp:{server}') in ToolRegistry."""
        tools = await self.discover_tools(session)
        tools.sort(key=lambda t: str(getattr(t, "name", "")))

        pending = []
        names: set[str] = set()
        safe_server = _sanitize_ident(server_name)

        for remote in tools:
            remote_name = str(getattr(remote, "name", ""))
            if not remote_name:
                continue
            local_name = f"mcp_{safe_server}__{_sanitize_ident(remote_name)}"
            if local_name in names or registry.get_spec(local_name) is not None:
                raise ValueError("Duplicate MCP tool name")
            names.add(local_name)
            description = str(
                getattr(remote, "description", "") or f"MCP tool '{remote_name}' from '{server_name}'"
            )
            raw_schema = getattr(remote, "inputSchema", None) or getattr(remote, "input_schema", None)
            parameters: dict[str, Any] = (
                dict(raw_schema)
                if isinstance(raw_schema, dict)
                else {"type": "object", "properties": {}}
            )
            if "type" not in parameters:
                parameters["type"] = "object"

            spec = ToolSpec(
                name=local_name,
                description=f"[MCP:{server_name}] {description}",
                parameters=parameters,
                permission=permission,
                stops_turn=False,
                module=f"mcp:{server_name}",
            )

            async def _invoke(
                args: dict[str, Any],
                _ctx: ToolContext,
                _sess: MCPClientSessionLike = session,
                _rname: str = remote_name,
            ) -> ToolOutput:
                source = {"source_kind": "mcp", "server": server_name, "tool": _rname}
                try:
                    res = await _sess.call_tool(_rname, args)
                except Exception:
                    return ToolOutput(
                        content="MCP tool call failed.",
                        is_error=True,
                        source=source,
                    )
                output = _format_mcp_result(res)
                output.source = source
                return output

            pending.append((spec, _invoke))

        registered = []
        for spec, handler in pending:
            try:
                registry.register(spec, handler)
            except ToolArgumentError as exc:
                _logger.warning("Skipping MCP tool %s: %s", spec.name, exc)
            else:
                registered.append(spec.name)
        return registered

    async def connect_and_register(
        self, cfg: MCPServerConfig, registry: ToolRegistry
    ) -> list[str]:
        session = await self.connect(cfg)
        return await self.register_session_tools(
            server_name=cfg.name,
            session=session,
            registry=registry,
        )

    async def connect_interruptibly(
        self, cfg: MCPServerConfig, registry: ToolRegistry, interrupt: InterruptController,
    ) -> list[str]:
        # SDK CancelScopes are entered here and later unwound by this same task.
        async with interrupt.cancel_on_request():
            return await self.connect_and_register(cfg, registry)

    async def aclose(self) -> None:
        await self._stack.aclose()

    async def close_safely(self) -> bool:
        try:
            async with asyncio.timeout(_CONNECT_TIMEOUT):
                await self.aclose()
        except Exception as exc:
            self.close_error_code = mcp_error_code(exc)
            _logger.warning("MCP connection cleanup failed: code=%s", self.close_error_code)
            return False
        return True
