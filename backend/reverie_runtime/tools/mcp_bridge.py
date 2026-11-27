"""Standard MCP Client bridge wrapping external SSE / Streamable HTTP / stdio tools into ToolRegistry."""

from __future__ import annotations

import json
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from ..protocols import ToolContext, ToolOutput
from .registry import ToolRegistry, ToolSpec


@dataclass(frozen=True, slots=True)
class MCPServerConfig:
    name: str
    transport: Literal["sse", "streamable_http", "stdio"] = "sse"
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    command: str = ""
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    permission: str = "exec"

    @classmethod
    def from_dict(cls, name: str, payload: dict[str, Any]) -> MCPServerConfig:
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
            permission=str(payload.get("permission") or "exec"),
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
    """Manages official MCP SDK client sessions and registers remote tools into ToolRegistry."""

    def __init__(self) -> None:
        self._stack = AsyncExitStack()
        self._sessions: dict[str, MCPClientSessionLike] = {}

    async def connect(self, cfg: MCPServerConfig) -> MCPClientSessionLike:
        """Connect to an external MCP server using the official ``mcp`` Python SDK."""
        from mcp import ClientSession

        if cfg.transport == "sse":
            if not cfg.url:
                raise ValueError(f"MCP server '{cfg.name}' (sse) requires url")
            from mcp.client.sse import sse_client

            read_stream, write_stream = await self._stack.enter_async_context(
                sse_client(cfg.url, headers=cfg.headers or None)
            )
        elif cfg.transport == "streamable_http":
            if not cfg.url:
                raise ValueError(f"MCP server '{cfg.name}' (streamable_http) requires url")
            from mcp.client.streamable_http import streamablehttp_client

            read_stream, write_stream, _ = await self._stack.enter_async_context(
                streamablehttp_client(cfg.url, headers=cfg.headers or None)
            )
        else:
            if not cfg.command:
                raise ValueError(f"MCP server '{cfg.name}' (stdio) requires command")
            from mcp.client.stdio import StdioServerParameters, stdio_client

            params = StdioServerParameters(
                command=cfg.command,
                args=list(cfg.args),
                env=cfg.env or None,
            )
            read_stream, write_stream = await self._stack.enter_async_context(stdio_client(params))

        session = await self._stack.enter_async_context(ClientSession(read_stream, write_stream))
        await session.initialize()
        self._sessions[cfg.name] = session
        return session

    async def register_session_tools(
        self,
        *,
        server_name: str,
        session: MCPClientSessionLike,
        registry: ToolRegistry,
        permission: str = "exec",
    ) -> list[str]:
        """Wrap every remote MCP tool as a standard ToolSpec(module='mcp:{server}') in ToolRegistry."""
        listed = await session.list_tools()
        tools = list(getattr(listed, "tools", listed) or [])
        tools.sort(key=lambda t: str(getattr(t, "name", "")))

        registered_names: list[str] = []
        safe_server = _sanitize_ident(server_name)

        for remote in tools:
            remote_name = str(getattr(remote, "name", ""))
            if not remote_name:
                continue
            local_name = f"mcp_{safe_server}__{_sanitize_ident(remote_name)}"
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
                try:
                    res = await _sess.call_tool(_rname, args)
                except Exception as exc:
                    return ToolOutput(
                        content=f"MCP tool '{_rname}' failed: {exc}",
                        is_error=True,
                    )
                return _format_mcp_result(res)

            registry.register(spec, _invoke)
            registered_names.append(local_name)

        return registered_names

    async def connect_and_register(
        self, cfg: MCPServerConfig, registry: ToolRegistry
    ) -> list[str]:
        session = await self.connect(cfg)
        return await self.register_session_tools(
            server_name=cfg.name,
            session=session,
            registry=registry,
            permission=cfg.permission,
        )

    async def aclose(self) -> None:
        self._sessions.clear()
        await self._stack.aclose()
