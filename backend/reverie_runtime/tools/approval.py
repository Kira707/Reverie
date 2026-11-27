"""Command policy and HITL ApprovalPolicy / subagent StrictApprovalPolicy."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from ..llm.types import LLMToolCall
from ..loop.hooks import ExecutionDecision
from ..sandbox.worker_client import validate_sandbox_argv
from .registry import ToolArgumentError, parse_arguments

if TYPE_CHECKING:
    from ..context import RuntimeContext

_POLICY_PATH = Path(__file__).resolve().parent.parent / "data" / "command_policy.json"


@dataclass(frozen=True, slots=True)
class CommandPolicy:
    denied_executables: frozenset[str]
    readonly_executables: frozenset[str]
    approval_required_executables: frozenset[str]

    @classmethod
    def load(cls, path: Path = _POLICY_PATH) -> CommandPolicy:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            denied_executables=frozenset(s.lower() for s in raw.get("denied_executables", [])),
            readonly_executables=frozenset(s.lower() for s in raw.get("readonly_executables", [])),
            approval_required_executables=frozenset(
                s.lower() for s in raw.get("approval_required_executables", [])
            ),
        )

    def evaluate_argv(self, argv: list[str]) -> ExecutionDecision:
        try:
            clean = validate_sandbox_argv(argv)
        except ValueError as exc:
            return ExecutionDecision(action="deny", reason=str(exc))

        exe = Path(clean[0]).name.lower()
        exe_stem = Path(clean[0]).stem.lower()
        if exe in self.denied_executables or exe_stem in self.denied_executables:
            return ExecutionDecision(
                action="deny",
                reason=f"Executable '{clean[0]}' is forbidden by sandbox command_policy.json",
            )

        # Reject recursive delete targeting root or parent traversal even if rm were passed.
        if exe in ("rm", "rmdir", "del", "erase"):
            return ExecutionDecision(
                action="deny",
                reason=f"Destructive command '{clean[0]}' is denied in sandbox",
            )

        # Safe readonly inspection commands pass without prompting.
        if exe in self.readonly_executables:
            return ExecutionDecision(action="allow")

        if exe in self.approval_required_executables or exe_stem in self.approval_required_executables:
            return ExecutionDecision(
                action="ask",
                reason=f"Command '{clean[0]}' requires human approval before sandbox execution",
            )

        return ExecutionDecision(
            action="ask",
            reason=f"Unclassified executable '{clean[0]}' requires human approval",
        )


@lru_cache(maxsize=1)
def load_command_policy() -> CommandPolicy:
    return CommandPolicy.load()


class ApprovalPolicy:
    """Main-session HITL PRE_EXECUTE hook implementing read/write/exec permission tiers."""

    def __init__(
        self,
        *,
        auto_approve_writes: bool = True,
        auto_approve_exec: bool = False,
        command_policy: CommandPolicy | None = None,
    ) -> None:
        self.auto_approve_writes = auto_approve_writes
        self.auto_approve_exec = auto_approve_exec
        self._cmd_policy = command_policy or load_command_policy()

    async def __call__(
        self, _ctx: RuntimeContext, call: LLMToolCall, permission: str
    ) -> ExecutionDecision:
        if permission == "read":
            return ExecutionDecision(action="allow")

        if permission == "write":
            if self.auto_approve_writes:
                return ExecutionDecision(action="allow")
            return ExecutionDecision(
                action="ask",
                reason=f"Tool '{call.name}' modifies workspace files and requires confirmation",
            )

        # permission == "exec" (or unknown high-risk permission)
        if call.name == "run_command":
            try:
                args = parse_arguments(call.arguments)
            except ToolArgumentError:
                # Let ToolRegistry surface the precise JSON diagnostic instead of blocking here.
                return ExecutionDecision(action="allow")
            argv = args.get("argv")
            if not isinstance(argv, list):
                return ExecutionDecision(action="allow")
            decision = self._cmd_policy.evaluate_argv(argv)
            if decision.action == "ask" and self.auto_approve_exec:
                return ExecutionDecision(action="allow")
            return decision

        if self.auto_approve_exec:
            return ExecutionDecision(action="allow")

        return ExecutionDecision(
            action="ask",
            reason=f"Tool '{call.name}' requires human approval before execution",
        )


class StrictApprovalPolicy:
    """Subagent PRE_EXECUTE hook: converts any ASK decision into DENY to prevent parent deadlock."""

    def __init__(self, base: ApprovalPolicy | None = None) -> None:
        self._base = base or ApprovalPolicy(auto_approve_writes=False, auto_approve_exec=False)

    async def __call__(
        self, ctx: RuntimeContext, call: LLMToolCall, permission: str
    ) -> ExecutionDecision:
        decision = await self._base(ctx, call, permission)
        if decision.action == "ask":
            return ExecutionDecision(
                action="deny",
                reason=(
                    f"Subagent policy denied '{call.name}' ({decision.reason}): "
                    "subagents cannot wait for interactive human approval; "
                    "use read-only tools or report the needed action back to the parent agent."
                ),
            )
        return decision
