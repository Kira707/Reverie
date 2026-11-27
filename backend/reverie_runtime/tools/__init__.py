"""Contract-driven tool registry, approval policies, and builtin tools."""

from __future__ import annotations

from .approval import ApprovalPolicy, CommandPolicy, StrictApprovalPolicy, load_command_policy
from .mcp_bridge import MCPBridge, MCPServerConfig
from .registry import (
    ToolArgumentError,
    ToolRegistry,
    ToolSpec,
    build_default_registry,
    build_runtime_registry,
    parse_arguments,
)

__all__ = [
    "ApprovalPolicy",
    "CommandPolicy",
    "MCPBridge",
    "MCPServerConfig",
    "StrictApprovalPolicy",
    "ToolArgumentError",
    "ToolRegistry",
    "ToolSpec",
    "build_default_registry",
    "build_runtime_registry",
    "load_command_policy",
    "parse_arguments",
]
