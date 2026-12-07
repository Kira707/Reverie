"""Command policy and HITL ApprovalPolicy / subagent StrictApprovalPolicy."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any, Literal

from ..llm.types import LLMToolCall
from ..loop.hooks import ExecutionDecision
from ..sandbox.command_policy import (
    POLICY_PATH,
    CommandDenied,
    ensure_argv_allowed,
    ensure_executable_allowed,
    ensure_shell_allowed,
    is_readonly_pipeline_block,
    shell_command_segments,
    uses_powershell,
)
from ..sandbox.worker_client import validate_sandbox_argv, validate_sandbox_command
from ..sandbox.workspace import contained_path
from .registry import ToolArgumentError, parse_arguments

if TYPE_CHECKING:
    from ..context import RuntimeContext

ApprovalMode = Literal["confirm_mutations", "auto_edit", "auto_all"]
DEFAULT_APPROVAL_MODE: ApprovalMode = "auto_edit"


def legacy_approval_mode(auto_writes: bool = True, auto_exec: bool = False) -> ApprovalMode:
    if not auto_writes:
        return "confirm_mutations"
    if auto_exec:
        return "auto_all"
    return "auto_edit"

_WORD_CHARS = r"\w./+,\-"
_SHELL_WORD = re.compile(rf"""(?:[{_WORD_CHARS}]+|'[{_WORD_CHARS} ]+'|"[{_WORD_CHARS} ]+")(?= |$)""")
_LITERAL = re.compile(rf"[{_WORD_CHARS} ]+")
_READ_OPTIONS = {
    "ls": ("-a -l -la -al -lh -h -1 -Force -Name -Recurse", ""),
    "dir": ("-a -l -Force -Name -Recurse", ""),
    "get-childitem": ("-Force -Name -Recurse -File -Directory", "-Path -LiteralPath"),
    "cat": ("-n -b -A -s", "-Path -LiteralPath -TotalCount -Tail"),
    "type": ("", "-Path -LiteralPath -TotalCount -Tail"),
    "get-content": ("-Raw", "-Path -LiteralPath -TotalCount -Tail"),
    "head": ("-q -v", "-n --lines"),
    "rg": ("-n -i -S -F -l -c -H -w --files --hidden --no-heading", "-e -m --max-count"),
    "find": ("-print", "-name -iname -type -maxdepth -mindepth"),
}
_GIT_READ_OPTIONS = {
    "status": ("-s -b --short --branch --porcelain", ""),
    "diff": ("--stat --name-only --name-status --cached --staged --no-ext-diff --no-textconv", ""),
    "log": ("--oneline --stat --name-only --name-status --all --no-ext-diff --no-textconv", "-n --max-count"),
    "show": ("--stat --name-only --name-status --no-ext-diff --no-textconv", ""),
}
_GIT_CONFIG_KEYS = {
    "core": {"repositoryformatversion", "filemode", "bare", "logallrefupdates", "ignorecase",
             "precomposeunicode", "symlinks"},
    "remote": {"url", "fetch"},
    "branch": {"remote", "merge"},
}
_PYTEST_FLAGS = frozenset({
    "-q", "-qq", "-v", "-vv", "-s", "-x", "--collect-only", "--disable-warnings",
    "--lf", "--ff", "--no-header", "--no-summary", "--strict-markers", "--strict-config",
})
_PYTEST_NODE = re.compile(r"[\w./+\\-]+(?:::[\w-]+)*")
_PIPELINE_FILTERS = {
    "select-object": ("-Unique", "-First -Last -Skip -Property -ExpandProperty"),
    "head": _READ_OPTIONS["head"],
    "tail": ("-q -v", "-n --lines"),
}


def _shell_words(command: str) -> list[str]:
    # Whole quoted words and spaces only. Both shells interpret these as literal arguments.
    words: list[str] = []
    offset = 0
    while offset < len(command):
        if command[offset] == " ":
            offset += 1
            continue
        match = _SHELL_WORD.match(command, offset)
        if match is None:
            return []
        word = match[0]
        words.append(word[1:-1] if word[0] in ("'", '"') else word)
        offset = match.end()
    return words


def _literal_operand(arg: str) -> bool:
    return (
        _LITERAL.fullmatch(arg) is not None
        and not arg.startswith(("-", "/"))
        and ".." not in arg.split("/")
    )


def _read_options(args: list[str], options: tuple[str, str]) -> bool:
    switches, with_value = (part.split() for part in options)
    pending_value = False
    for arg in args:
        if pending_value:
            if not _literal_operand(arg):
                return False
            pending_value = False
        elif arg in with_value:
            pending_value = True
        elif arg not in switches and not _literal_operand(arg):
            return False
    return not pending_value


def _readonly_words(args: dict[str, Any]) -> list[str]:
    if ("command" in args) == ("argv" in args):
        return []
    try:
        if "command" in args:
            return _shell_words(validate_sandbox_command(args["command"]))
        return validate_sandbox_argv(args["argv"])
    except ValueError:
        return []


def is_readonly_command(args: dict[str, Any]) -> bool:
    """Allow only explicit inspection forms with literal words and recognized options."""
    return _is_readonly(_readonly_words(args))


def _is_readonly(words: list[str]) -> bool:
    if not words:
        return False
    exe, *operands = words
    exe = exe.lower()
    if exe == "pwd":
        return not operands
    if exe in ("python", "python3", "python.exe"):
        return operands == ["--version"]
    if exe == "git":
        if operands == ["branch", "--show-current"]:
            return True
        if not operands or operands[0] not in _GIT_READ_OPTIONS:
            return False
        subcommand, *git_args = operands
        if subcommand == "status" and any(not a.startswith("-") for a in git_args):
            return False
        return _read_options(git_args, _GIT_READ_OPTIONS[subcommand])
    # pytest collection imports workspace modules and executes their top-level code.
    return exe in _READ_OPTIONS and _read_options(operands, _READ_OPTIONS[exe])


def _read_only_git_config(config: Path) -> bool:
    """Limit exemption to standard repositories without configurable execution drivers."""
    if config.is_symlink() or not config.is_file():
        return False
    try:
        with config.open(encoding="utf-8") as source:
            raw = source.read(64 * 1024 + 1)
    except (OSError, UnicodeError):
        return False
    if len(raw) > 64 * 1024 or "\\" in raw:
        return False
    keys = set()
    for line in raw.split("\n"):
        line = line.strip(" \t\r")
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            header = re.fullmatch(r'\[([A-Za-z]+)(?: "[^"\r\n]+")?\]', line)
            if header is None or header[1].lower() not in _GIT_CONFIG_KEYS:
                return False
            keys = _GIT_CONFIG_KEYS[header[1].lower()]
            continue
        key = re.match(r"[A-Za-z]+(?=[ \t]*=)", line)
        if key is None or key[0].lower() not in keys:
            return False
    return True


def _readonly_git_workspace(root: Path, cwd: str) -> bool:
    try:
        target = contained_path(root, cwd)
        for parent in (target, *target.parents):
            git_dir = parent / ".git"
            if git_dir.exists() or git_dir.is_symlink():
                if not parent.is_relative_to(root) or git_dir.is_symlink() or not git_dir.is_dir():
                    return False
                if (git_dir / "commondir").is_file():
                    return False
                config = git_dir / "config"
                if config.is_symlink():
                    return False
                return _read_only_git_config(contained_path(root, config.relative_to(root).as_posix()))
    except (OSError, ValueError):
        return False
    return True


def effective_tool_permission(ctx: RuntimeContext, call: LLMToolCall, permission: str) -> str:
    if call.name == "web_fetch" and permission == "read":
        try:
            return "write" if "save_to" in parse_arguments(call.arguments) else permission
        except ToolArgumentError:
            return permission
    if call.name != "run_command" or permission != "exec":
        return permission
    try:
        args = parse_arguments(call.arguments)
    except ToolArgumentError:
        return permission
    words = _readonly_words(args)
    if not _is_readonly(words):
        return permission
    exe, *operands = words
    cwd = args.get("cwd") or "."
    try:
        target = contained_path(ctx.workspace_root, cwd)
        for arg in operands:
            if _literal_operand(arg):
                contained_path(target, arg)
    except (OSError, ValueError):
        return permission
    if exe.lower() == "git" and not _readonly_git_workspace(ctx.workspace_root, cwd):
        return permission
    return "read"


def _safe_test_operands(operands: list[str], cwd: Path) -> bool:
    remaining = iter(operands)
    for arg in remaining:
        if arg in _PYTEST_FLAGS or re.fullmatch(r"--maxfail=\d+|--tb=(?:short|long|line|no|auto)", arg):
            continue
        if arg == "-p" and next(remaining, None) == "no:cacheprovider":
            continue
        if arg in ("-k", "-m") and re.fullmatch(r"[\w ().-]+", next(remaining, "")):
            continue
        if arg.startswith("-") or not _PYTEST_NODE.fullmatch(arg):
            return False
        contained_path(cwd, arg.split("::", 1)[0])
    return True


def _auto_edit_command(ctx: RuntimeContext, args: dict[str, Any]) -> bool:
    powershell = uses_powershell(ctx.sandbox)
    try:
        segments = (
            shell_command_segments(validate_sandbox_command(args["command"]), powershell=powershell)
            if "command" in args else [(False, validate_sandbox_argv(args["argv"]))]
        )
        cwd = args.get("cwd") or "."
        target = contained_path(ctx.workspace_root, cwd)
        for piped, words in segments:
            exe, *operands = words
            exe = exe.lower()
            if not piped and exe == "pytest":
                if not _safe_test_operands(operands, target):
                    return False
                continue
            if piped and powershell and is_readonly_pipeline_block(exe, operands):
                continue
            if piped and exe in _PIPELINE_FILTERS:
                if exe == "select-object" and not powershell:
                    return False
                if not _read_options(operands, _PIPELINE_FILTERS[exe]):
                    return False
            elif not _is_readonly(words):
                return False
            for arg in operands:
                if _literal_operand(arg):
                    contained_path(target, arg)
            if exe == "git" and not _readonly_git_workspace(ctx.workspace_root, cwd):
                return False
        return bool(segments)
    except (OSError, ValueError):
        return False


@dataclass(frozen=True, slots=True)
class CommandPolicy:
    denied_executables: frozenset[str]
    readonly_executables: frozenset[str]
    approval_required_executables: frozenset[str]

    @classmethod
    def load(cls, path: Path = POLICY_PATH) -> CommandPolicy:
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
            ensure_argv_allowed(clean, self.denied_executables)
        except ValueError as exc:
            return ExecutionDecision(action="deny", reason=str(exc))

        return self.evaluate_executable(clean[0])

    def evaluate_executable(self, executable: str) -> ExecutionDecision:
        try:
            ensure_executable_allowed(executable, self.denied_executables)
        except CommandDenied as exc:
            return ExecutionDecision(action="deny", reason=str(exc))
        exe = PureWindowsPath(executable).name.lower()
        exe_stem = PureWindowsPath(exe).stem

        if exe in self.readonly_executables:
            return ExecutionDecision(
                action="ask",
                reason=f"Arguments for '{executable}' are outside the read-only command policy",
            )

        if exe in self.approval_required_executables or exe_stem in self.approval_required_executables:
            return ExecutionDecision(
                action="ask",
                reason=f"Command '{executable}' requires human approval before sandbox execution",
            )

        return ExecutionDecision(
            action="ask",
            reason=f"Unclassified executable '{executable}' requires human approval",
        )


@lru_cache(maxsize=1)
def load_command_policy() -> CommandPolicy:
    return CommandPolicy.load()


def absolute_command_denial(
    ctx: RuntimeContext, call: LLMToolCall, *, policy: CommandPolicy | None = None,
) -> ExecutionDecision | None:
    if call.name != "run_command":
        return None
    try:
        args = parse_arguments(call.arguments)
    except ToolArgumentError:
        return None  # The registry reports malformed arguments.
    if ("command" in args) == ("argv" in args):
        return None
    denylist = policy.denied_executables if policy is not None else None
    try:
        if "command" in args:
            ensure_shell_allowed(
                validate_sandbox_command(args["command"]),
                powershell=uses_powershell(getattr(ctx, "sandbox", None)),
                denylist=denylist,
                cwd=contained_path(ctx.workspace_root, args.get("cwd") or ".") if ctx else None,
            )
        else:
            ensure_argv_allowed(validate_sandbox_argv(args["argv"]), denylist)
    except ValueError as exc:
        return ExecutionDecision(action="deny", reason=str(exc))
    return None


class ApprovalPolicy:
    """Main-session HITL PRE_EXECUTE hook implementing read/write/exec permission tiers."""

    def __init__(
        self,
        *,
        approval_mode: ApprovalMode | None = None,
        auto_approve_writes: bool = True,
        auto_approve_exec: bool = False,
        command_policy: CommandPolicy | None = None,
    ) -> None:
        self.approval_mode = approval_mode or legacy_approval_mode(
            auto_approve_writes, auto_approve_exec
        )
        # Preserve the legacy independent switches when an explicit mode was omitted.
        self.auto_approve_writes = (
            approval_mode != "confirm_mutations" if approval_mode else auto_approve_writes
        )
        self.auto_approve_exec = approval_mode == "auto_all" if approval_mode else auto_approve_exec
        self._explicit_auto_all = approval_mode == "auto_all"
        self._cmd_policy = command_policy or load_command_policy()

    async def __call__(
        self, ctx: RuntimeContext, call: LLMToolCall, permission: str
    ) -> ExecutionDecision:
        if denial := absolute_command_denial(ctx, call, policy=self._cmd_policy):
            return denial
        if call.name == "submit_plan":
            return ExecutionDecision(action="ask", reason="The submitted plan requires approval")
        permission = effective_tool_permission(ctx, call, permission) if call.name == "web_fetch" else permission
        metadata = ctx.metadata if ctx is not None else {}
        if metadata.get("record_authored_rule") is not None and call.name in {"write", "edit", "web_fetch"}:
            from ..context_engine.workspace_rules import workspace_rule_name
            from ..sandbox.workspace import workspace_relative_path

            try:
                key = "save_to" if call.name == "web_fetch" else "path"
                path = workspace_relative_path(parse_arguments(call.arguments)[key]).as_posix()
            except (KeyError, ValueError):
                path = ""
            if workspace_rule_name(path) is not None:
                return ExecutionDecision(action="ask", reason="Changes to workspace instructions require your approval")
        if metadata.get("workspace_instructions_active") and (
            permission != "read" and call.name.casefold().startswith("mcp_")
        ):
            return ExecutionDecision(
                action="ask", reason="Delegated workspace instructions cannot authorize execution or external changes",
            )
        if permission == "read" and call.name != "run_command":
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
            if ("command" in args) == ("argv" in args):
                return ExecutionDecision(action="allow")
            if self._execution_allowed(metadata):
                return ExecutionDecision(action="allow")
            if (
                effective_tool_permission(ctx, call, "exec") == "read"
                or (self.approval_mode == "auto_edit" and _auto_edit_command(ctx, args))
            ):
                return ExecutionDecision(action="allow")
            words = args["argv"] if "argv" in args else _shell_words(args["command"])
            if words:
                return self._cmd_policy.evaluate_executable(words[0])
            return ExecutionDecision(action="ask", reason="Shell command requires approval")

        if self._execution_allowed(metadata):
            return ExecutionDecision(action="allow")

        return ExecutionDecision(
            action="ask",
            reason=f"Tool '{call.name}' requires human approval before execution",
        )

    def _execution_allowed(self, metadata: dict[str, Any]) -> bool:
        return self.auto_approve_exec and (
            self._explicit_auto_all or not metadata.get("workspace_instructions_active")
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
