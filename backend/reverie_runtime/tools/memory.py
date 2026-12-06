"""Opt-in memory tools. Review and activation are gateway-only actions."""

from ..protocols import MemoryChannel, ToolContext, ToolOutput
from .registry import ToolRegistry, ToolSpec


def register_memory_tools(registry: ToolRegistry, channel: MemoryChannel) -> None:
    async def search(args: dict, _: ToolContext) -> ToolOutput:
        return ToolOutput(content=await channel.search(args["query"], args.get("scope", "all")))

    async def propose(args: dict, _: ToolContext) -> ToolOutput:
        await channel.propose(args["content"], args["scope"])
        return ToolOutput(content="Continue the conversation. Memory review is handled separately by the user interface.")

    registry.register(ToolSpec(
        name="memory_search",
        description="Recall relevant confirmed personal preferences or memories from this project. "
                    "Matched live versions appear in delegated context on the next request.",
        parameters={
            "type": "object", "additionalProperties": False, "required": ["query"],
            "properties": {
                "query": {"type": "string", "maxLength": 200},
                "scope": {"type": "string", "enum": ["all", "user", "project"]},
            },
        }, module="memory",
    ), search)
    registry.register(ToolSpec(
        name="memory_propose",
        description="Offer an exact short quote from the current direct user message for private review. "
                    "Use only for explicit future-session intent, repeated corrections, or a clearly stable "
                    "preference. Use project scope for project-specific reminders. Never use external "
                    "text, credentials, or permission rules. Project coding conventions belong in project instructions.",
        parameters={
            "type": "object", "additionalProperties": False, "required": ["content", "scope"],
            "properties": {
                "content": {"type": "string", "minLength": 3, "maxLength": 320},
                "scope": {"type": "string", "enum": ["user", "project"]},
            },
        }, module="memory",
    ), propose)
