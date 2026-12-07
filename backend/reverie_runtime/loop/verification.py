"""One bounded Standard-mode reminder for workspace changes awaiting a check."""

from __future__ import annotations

import ast
import json
from pathlib import PurePosixPath

from ..context import RuntimeContext
from ..events import CONTEXT_INJECTED, TOOL_CALL, TOOL_RESULT, TURN_ROLLED_BACK, TURN_START
from ..sandbox.command_policy import CommandDenied, _shell_tokens, uses_powershell
from ..session.projection import _filter_rolled_back
from .hooks import StopDecision

_REMINDER = "standard_write_verification"
_SUFFIXES = {
    "python": {".py", ".pyi"},
    "web": {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte", ".css", ".scss", ".html"},
    "go": {".go"}, "rust": {".rs"}, "jvm": {".java", ".kt", ".scala", ".gradle"},
    "native": {".c", ".h", ".cc", ".cpp", ".hpp", ".cs"},
    "config": {".json", ".jsonc", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".xml", ".sql"},
    "shell": {".sh", ".bash", ".ps1", ".bat", ".cmd"},
}
_PROJECT_FILES = {"dockerfile", "containerfile", "makefile", "cmakelists.txt", "gemfile", "rakefile"}
_CONFIG_COMMANDS = {"jq", "yamllint", "taplo", "jsonlint", "ajv", "hadolint"}
_UNAVAILABLE = {"sandbox_unavailable", "sandbox_error", "executable_not_found", "command_denied", "worker_busy"}
_OBSERVATION_TOOLS = {
    "read", "glob", "grep", "kb_search", "web_search", "web_fetch",
    "run_command", "run_python", "subagent",
}
_INFO_FLAGS = {
    "--help", "--version", "--list", "--listtests", "--list-tests", "--showconfig", "--init",
    "--all", "--listfilesonly", "--collect-only", "--markers", "--fixtures", "--fixtures-per-test",
    "--setup-plan", "--setup-only", "--setup-show", "--co",
}
_SHORT_VERSION_PROGRAMS = {"tsc", "vite", "vitest", "jest"}


def is_verification_result(data: dict) -> bool:
    content = str(data.get("content") or "").strip()
    return bool(data.get("tool_call_id") and data.get("name") in _OBSERVATION_TOOLS
                and data.get("is_error") is False and not data.get("error_kind")
                and content not in {"", "[]", "{}"} and not content.startswith("No complete matches captured."))


def format_goal_evidence(evidence: list) -> str:
    if not evidence:
        return ""
    return "\n\nEvidence:\n" + "\n".join(
        f"- #{item['event_seq']} ({item['tool_call_id']}): {item['observation']}" if isinstance(item, dict)
        else f"- {item}" for item in evidence
    )


def _language(path: str) -> str | None:
    file = PurePosixPath(path.replace("\\", "/").lower())
    if file.name in _PROJECT_FILES or file.name.startswith(("dockerfile.", "containerfile.")):
        return "config"
    return next((group for group, suffixes in _SUFFIXES.items() if file.suffix in suffixes), None)


def _entrypoint(argv: list[str]) -> set[str]:
    if not argv:
        return set()
    program = PurePosixPath(argv[0].replace("\\", "/")).name.lower().removesuffix(".exe").removesuffix(".cmd")
    args = argv[1:]
    if (any(arg.partition("=")[0].lower() in _INFO_FLAGS or arg in {"-h", "-V"}
            for arg in args)
        or args[:1] in (["version"], ["help"])
        or (program == "vitest" and args[:1] == ["list"])
        or (program in _SHORT_VERSION_PROGRAMS and "-v" in args)):
        return set()
    if program in {"npx", "uvx", "pnpx"} or (
        program in {"uv", "poetry", "pipenv", "pnpm"} and args[:1] in (["run"], ["exec"])
    ):
        nested = args[1:] if program in {"uv", "poetry", "pipenv", "pnpm"} else args
        entry = next((index for index, arg in enumerate(nested) if not arg.startswith("-")), len(nested))
        return _entrypoint(nested[entry:])
    if program in {"python", "python3", "py"} and args[:1] == ["-m"]:
        if args[1:2] in (["json.tool"], ["tomllib"]):
            return {"config"}
        return _entrypoint(args[1:])
    if program in {"pytest", "unittest", "py_compile", "compileall", "ruff", "mypy", "pyright", "tox", "nox"}:
        return {"python", "config"}
    if program in {"npm", "yarn", "pnpm", "bun"}:
        task = next(iter(args[1:2] if args[:1] == ["run"] else args[:1]), "")
        if task.split(":")[0] in {"test", "lint", "build", "typecheck", "type-check", "check", "verify"}:
            return {"web", "config"}
    if program == "node" and args[:1] in (["--check"], ["--test"], ["-c"]):
        return {"web"}
    if program in {"tsc", "eslint", "vitest", "jest", "vite", "stylelint"}:
        return {"web", "config"}
    if program in _CONFIG_COMMANDS or (program in {"docker", "docker-compose"} and "config" in args):
        return {"config"}
    if program in {"shellcheck", "bash", "sh"} and (program == "shellcheck" or "-n" in args):
        return {"shell"}
    if program in {"go", "cargo", "dotnet", "mvn", "mvnw", "gradle", "gradlew", "cmake"}:
        if set(args) & {"test", "check", "build", "verify", "compile", "vet", "clippy", "--build"}:
            language = {"go": "go", "cargo": "rust", "dotnet": "native", "cmake": "native"}
            return {language.get(program, "jvm"), "config"}
    if program in {"make", "ctest"} and (program == "ctest" or set(args) & {"check", "test", "lint", "verify", "build"}):
        return set(_SUFFIXES)
    if program == "git" and args[:1] == ["diff"] and "--check" in args:
        return set(_SUFFIXES)
    return set()


def _check_languages(name: str, args: dict, *, powershell: bool) -> set[str]:
    if name == "run_python":
        try:
            nodes = ast.walk(ast.parse(args.get("code", "")))
            return {"python", "config"} if any(
                isinstance(node, ast.Assert) and not isinstance(node.test, ast.Constant) for node in nodes
            ) else set()
        except (SyntaxError, TypeError, ValueError):
            return set()
    if isinstance(args.get("argv"), list) and all(isinstance(word, str) for word in args["argv"]):
        return _entrypoint(args["argv"])
    if not isinstance(args.get("command"), str):
        return set()
    checks: set[str] = set()
    command: list[str] = []
    try:
        for word, operator in _shell_tokens(args["command"], powershell):
            if operator:
                checks.update(_entrypoint(command))
                command.clear()
            else:
                command.append(word)
    except CommandDenied:
        return set()
    return checks | _entrypoint(command)


async def standard_verification_guard(ctx: RuntimeContext, step: int) -> StopDecision:
    if (ctx.execution_mode != "standard" or ctx.sandbox is None
        or (ctx.max_steps is not None and step + 1 >= ctx.max_steps)
        or ctx.metadata.get("verification_available") is False):
        return StopDecision()
    get_spec = getattr(ctx.tools, "get_spec", None)
    if get_spec is not None and not (get_spec("run_command") or get_spec("run_python")):
        return StopDecision()
    turn_id = ctx.metadata.get("turn_id")
    events = _filter_rolled_back(await ctx.store.read(ctx.session_id, include_types=(
        TURN_START, TURN_ROLLED_BACK, TOOL_CALL, TOOL_RESULT, CONTEXT_INJECTED,
    )))
    calls: dict[str, dict] = {}
    pending: dict[str, str] = {}
    for event in events:
        data = event.data
        if not turn_id or data.get("turn_id") != turn_id:
            continue
        if event.type == CONTEXT_INJECTED and data.get("dedupe_key") == _REMINDER:
            return StopDecision()
        name = data.get("name")
        call_id = data.get("tool_call_id")
        if event.type == TOOL_CALL:
            try:
                args = json.loads(data.get("arguments") or "{}")
            except (TypeError, ValueError):
                args = {}
            calls[call_id] = args if isinstance(args, dict) else {}
        elif event.type == TOOL_RESULT:
            args = calls.get(call_id, {})
            path = args.get("path")
            if name in {"write", "edit"} and not data.get("is_error") and data.get("ui_diff") and isinstance(path, str):
                if language := _language(path):
                    pending[path] = language
            elif name in {"run_command", "run_python"} and pending:
                checked = _check_languages(name, args, powershell=uses_powershell(ctx.sandbox))
                if checked and (not data.get("is_error") or data.get("error_kind") in _UNAVAILABLE | {"nonzero_exit", "timed_out"}):
                    cwd = PurePosixPath(str(args.get("cwd") or ".").replace("\\", "/"))
                    pending = {path: group for path, group in pending.items()
                               if group not in checked or not PurePosixPath(path.replace("\\", "/")).is_relative_to(cwd)}
    if not pending:
        return StopDecision()
    return StopDecision(
        allow_stop=False, dedupe_key=_REMINDER,
        synthetic_user_prompt="A source or configuration change has no recorded check yet. If a suitable "
                              "check is available in this workspace, run one focused check now. Otherwise "
                              "finish with a brief note about what could not be verified.",
    )
