"""Contract-driven ToolRegistry with deterministic schema ordering and dual JSON diagnostics."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..protocols import ToolContext, ToolOutput
from ..sandbox.workspace import PathContainmentError, contained_path, workspace_relative_path
from .bounded_regex import MAX_PATTERN_INPUT, compile_bounded_pattern

ToolHandler = Callable[[dict[str, Any], ToolContext], Awaitable[ToolOutput]]

_TOOLS_DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "tools"


def _unexpected_failure(name: str, exc: Exception) -> ToolOutput:
    return ToolOutput(
        content=f"Tool '{name}' failed unexpectedly ({type(exc).__name__}). "
                "Continue using the available results or choose another tool.",
        is_error=True, error_kind="tool_execution_error",
    )


class ToolArgumentError(ValueError):
    """Raised when model-emitted tool call arguments fail parsing or schema checks."""


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    permission: str = "read"  # read | write | exec
    stops_turn: bool = False
    module: str = "builtin"

    def to_openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


def parse_arguments(raw_arguments: str) -> dict[str, Any]:
    """Parse tool call JSON arguments with control-char tolerance and truncation diagnosis."""
    raw = (raw_arguments or "").strip()
    if not raw:
        return {}

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as first_err:
        # Models writing source code often emit literal newlines/tabs inside JSON strings.
        try:
            parsed = json.loads(raw, strict=False)
        except json.JSONDecodeError as exc:
            trimmed = raw.rstrip()
            is_truncated = (
                "Unterminated string" in exc.msg
                or exc.pos >= max(0, len(trimmed) - 4)
                or not trimmed.endswith("}")
            )
            if is_truncated:
                raise ToolArgumentError(
                    "Tool arguments JSON appears truncated by output max_tokens limit "
                    f"(parse failed near char {exc.pos}/{len(raw)}: {exc.msg}). "
                    "Do NOT retry the same large payload; split into a smaller `write` "
                    "followed by incremental `edit` calls."
                ) from first_err
            raise ToolArgumentError(
                f"Invalid JSON arguments at line {exc.lineno}, col {exc.colno}: {exc.msg}"
            ) from first_err

    if not isinstance(parsed, dict):
        raise ToolArgumentError(
            f"Tool arguments must decode to a JSON object, got {type(parsed).__name__}"
        )
    return parsed


def _validate_schema(schema: dict[str, Any], value: Any, field: str, *, external: bool = False) -> None:
    if not isinstance(schema, dict):
        return
    types = {
        "string": str, "boolean": bool, "integer": int,
        "number": (int, float), "object": dict, "array": list, "null": type(None),
    }
    expected = schema.get("type")
    if isinstance(expected, str) and expected in types and (
        not isinstance(value, types[expected])
        or (expected in {"integer", "number"} and isinstance(value, bool))
    ):
        raise ToolArgumentError(f"{field}: expected {expected}.")
    if isinstance(value, float) and not math.isfinite(value):
        raise ToolArgumentError(f"{field}: expected a finite number.")
    if "enum" in schema and value not in schema["enum"]:
        raise ToolArgumentError(f"{field}: choose one of {schema['enum']}.")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for key in schema.get("required", ()):
            if key not in value or value[key] is None:
                raise ToolArgumentError(f"Missing required argument: {field}.{key}.")
        for key, item in value.items():
            if key in properties:
                _validate_schema(properties[key], item, f"{field}.{key}", external=external)
            elif schema.get("additionalProperties") is False:
                raise ToolArgumentError(f"{field}.{key}: unexpected field.")
        alternatives = schema.get("oneOf", ())
        if alternatives and all(set(choice) == {"required"} for choice in alternatives):
            required = [choice["required"] for choice in alternatives]
            if sum(all(key in value for key in keys) for keys in required) != 1:
                fields = " or ".join(", ".join(keys) for keys in required)
                raise ToolArgumentError(f"{field}: supply exactly one of {fields}.")
    if isinstance(value, (str, list)):
        suffix = "Length" if isinstance(value, str) else "Items"
        minimum, maximum = schema.get("min" + suffix), schema.get("max" + suffix)
        if minimum is not None and len(value) < minimum:
            raise ToolArgumentError(f"{field}: minimum {suffix.lower()} is {minimum}.")
        if maximum is not None and len(value) > maximum:
            raise ToolArgumentError(f"{field}: maximum {suffix.lower()} is {maximum}.")
    if isinstance(value, str) and "pattern" in schema:
        if external and len(value) > MAX_PATTERN_INPUT:
            raise ToolArgumentError(f"{field}: pattern validation accepts at most {MAX_PATTERN_INPUT} characters.")
        matched = (compile_bounded_pattern(schema["pattern"]).search(value) if external
                   else re.search(schema["pattern"], value))
        if not matched:
            raise ToolArgumentError(f"{field}: value does not match the required pattern." if external
                                    else f"{field}: enter a non-blank value.")
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_schema(schema.get("items", {}), item, f"{field}[{index}]", external=external)
    if expected in ("integer", "number"):
        if "minimum" in schema and value < schema["minimum"]:
            raise ToolArgumentError(f"{field}: minimum is {schema['minimum']}.")
        if "maximum" in schema and value > schema["maximum"]:
            raise ToolArgumentError(f"{field}: maximum is {schema['maximum']}.")


def _validate_external_patterns(schema: dict[str, Any]) -> None:
    pending = [(schema, 0)]
    while pending:
        node, depth = pending.pop()
        if not isinstance(node, dict):
            continue
        if depth > 32:
            raise ToolArgumentError("Schema nesting exceeds 32 levels.")
        if "pattern" in node:
            try:
                compile_bounded_pattern(node["pattern"])
            except (TypeError, ValueError) as exc:
                raise ToolArgumentError(f"Unsafe schema pattern: {exc}.") from exc
        for key in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"):
            children = node.get(key)
            if isinstance(children, dict):
                pending.extend((child, depth + 1) for child in children.values())
        for key in ("items", "prefixItems", "oneOf", "anyOf", "allOf", "not", "if", "then", "else",
                    "additionalProperties", "contains", "propertyNames", "unevaluatedProperties"):
            children = node.get(key)
            pending.extend((child, depth + 1) for child in (children if isinstance(children, list) else [children]))


def _validate_builtin(name: str, args: dict[str, Any], ctx: ToolContext) -> None:
    runtime = ctx.metadata.get("runtime_context")
    mode = getattr(runtime, "execution_mode", None)
    required_mode = {"submit_plan": "plan", "complete_goal": "goal"}.get(name)
    if required_mode and mode is not None and mode != required_mode:
        raise ToolArgumentError(f"{name}.mode: {name} requires {required_mode.title()} mode.")
    path_field = {"read": "path", "write": "path", "edit": "path", "glob": "base_dir",
                  "grep": "path", "run_command": "cwd"}.get(name)
    if path_field:
        raw_path = args.get(path_field, ".")
        try:
            if name in {"write", "edit"} and not workspace_relative_path(raw_path).parts:
                raise ValueError("Choose a file path within the workspace.")
            path = contained_path(ctx.workspace_root, raw_path)
            if name == "run_command" and not path.is_dir():
                raise ValueError("Choose an existing workspace directory.")
            if name in {"write", "edit"} and path.is_dir():
                raise ValueError("Choose a file path instead of a directory.")
            if name == "write":
                for parent in path.parents:
                    if parent == ctx.workspace_root.resolve():
                        break
                    if parent.exists() and not parent.is_dir():
                        raise ValueError("A parent component is a file. Choose another path.")
        except PathContainmentError as exc:
            raise ToolArgumentError(f"{name}.{path_field}: Security error: {exc}") from exc
        except (OSError, ValueError) as exc:
            raise ToolArgumentError(f"{name}.{path_field}: {exc}") from exc
    if name == "read" and "end_line" in args and args["end_line"] < args.get("start_line", 1):
        raise ToolArgumentError(
            f"read.end_line: end_line ({args['end_line']}) must be >= start_line ({args.get('start_line', 1)})."
        )
    if name == "run_command":
        from ..sandbox.worker_client import validate_sandbox_argv, validate_sandbox_command

        field = "command" if "command" in args else "argv"
        validator = validate_sandbox_command if field == "command" else validate_sandbox_argv
        try:
            validator(args[field])
        except ValueError as exc:
            raise ToolArgumentError(f"run_command.{field}: {exc}") from exc
    if name == "glob":
        try:
            workspace_relative_path(args["pattern"])
        except PathContainmentError as exc:
            raise ToolArgumentError(f"glob.pattern: {exc}") from exc
    if name == "grep":
        pattern = args["pattern"]
        if any(char in pattern for char in ("\r", "\n")):
            raise ToolArgumentError("grep.pattern: search for a single-line pattern.")
        if not args.get("fixed_strings"):
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ToolArgumentError(f"grep.pattern: {exc}. Use fixed_strings=true for literal text.") from exc
    if name == "ask_user":
        ids = set()
        for index, question in enumerate(args["questions"]):
            field = f"ask_user.questions[{index}]"
            if question["id"] in ids:
                raise ToolArgumentError(f"{field}.id: choose a unique question ID.")
            ids.add(question["id"])
            options = question.get("options", [])
            if len(set(options)) != len(options):
                raise ToolArgumentError(f"{field}.options: provide distinct choices.")
            if not options and (question.get("multi_select") or not question.get("allow_free_text", True)):
                raise ToolArgumentError(f"{field}.options: add choices or allow a single free-text answer.")


class ToolRegistry:
    """Deterministic registry binding JSON contracts to async Python handlers."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._order: list[str] = []
        self._handlers: dict[str, ToolHandler] = {}

    def register(self, spec: ToolSpec, handler: ToolHandler) -> None:
        if spec.name in self._specs:
            raise ValueError(f"Duplicate tool registration: {spec.name}")
        if spec.module.startswith("mcp:"):
            _validate_external_patterns(spec.parameters)
        self._specs[spec.name] = spec
        self._order.append(spec.name)
        self._handlers[spec.name] = handler

    def load_contracts_and_bind(
        self,
        contracts_dir: Path,
        handlers: dict[str, ToolHandler],
        *,
        module: str = "builtin",
        strict_all_contracts: bool = True,
    ) -> None:
        """Load contracts in sorted filename order for byte-identical Prefix Cache stability."""
        json_files = sorted(contracts_dir.glob("*.json"), key=lambda p: p.name)
        loaded_names: set[str] = set()
        for path in json_files:
            raw = json.loads(path.read_text(encoding="utf-8"))
            name = str(raw["name"])
            if name not in handlers:
                if strict_all_contracts:
                    raise RuntimeError(f"Tool contract '{name}' ({path.name}) has no bound handler")
                continue
            spec = ToolSpec(
                name=name,
                description=str(raw["description"]),
                parameters=dict(raw["parameters"]),
                permission=str(raw.get("permission", "read")),
                stops_turn=bool(raw.get("stops_turn", False)),
                module=module,
            )
            self.register(spec, handlers[name])
            loaded_names.add(name)

        unbound = sorted(set(handlers) - loaded_names)
        if unbound:
            raise RuntimeError(f"Handler(s) without JSON contract in {contracts_dir}: {unbound}")

    def get_spec(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def get_permission(self, name: str) -> str:
        spec = self._specs.get(name)
        return spec.permission if spec else "exec"

    def schemas(self) -> list[dict[str, Any]]:
        return [self._specs[name].to_openai_schema() for name in self._order]

    def tools_hash(self) -> str:
        canonical = json.dumps(self.schemas(), ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def is_parallel_read(self, name: str) -> bool:
        spec = self._specs.get(name)
        return bool(spec and spec.module in {"builtin", "builtin.fs"} and spec.permission == "read"
                    and not spec.stops_turn and name in {"read", "glob"})

    def _prepare(
        self, name: str, raw_arguments: str, tool_ctx: ToolContext,
    ) -> tuple[dict[str, Any], ToolOutput | None]:
        spec = self._specs.get(name)
        if spec is None:
            return {}, ToolOutput(content=f"[UNKNOWN_TOOL] Choose a registered tool instead of '{name}'.",
                                  is_error=True, error_kind="unknown_tool")
        external = spec.module.startswith("mcp:")
        try:
            args = parse_arguments(raw_arguments)
            _validate_schema(spec.parameters, args, name, external=external)
            if spec.module in {"builtin", "builtin.fs"}:
                _validate_builtin(name, args, tool_ctx)
        except ToolArgumentError as exc:
            if name == "run_command":
                from .builtin.sandbox_exec import command_failure

                return {}, command_failure(tool_ctx, "invalid_arguments", str(exc))
            return {}, ToolOutput(content=f"[INVALID_ARGUMENTS] {exc}", is_error=True,
                                  error_kind="invalid_arguments")
        except (TypeError, ValueError, RecursionError) as exc:
            if not external:
                raise
            return {}, ToolOutput(content=f"[INVALID_SCHEMA] {name}: {exc}", is_error=True,
                                  error_kind="invalid_tool_schema")
        return args, None

    def preflight(self, name: str, raw_arguments: str, tool_ctx: ToolContext) -> ToolOutput | None:
        try:
            return self._prepare(name, raw_arguments, tool_ctx)[1]
        except Exception as exc:
            return _unexpected_failure(name, exc)

    async def approval_preview(
        self, name: str, raw_arguments: str, tool_ctx: ToolContext,
    ) -> tuple[ToolOutput | None, dict[str, Any]]:
        spec = self._specs.get(name)
        if not spec or spec.module not in {"builtin", "builtin.fs", "builtin.web"} or name not in {"edit", "write", "web_fetch"}:
            return None, {}
        from .builtin.fs import preview_mutation

        try:
            args, error = self._prepare(name, raw_arguments, tool_ctx)
            return (error, {}) if error is not None else await preview_mutation(name, args, tool_ctx)
        except Exception as exc:
            return _unexpected_failure(name, exc), {}

    async def execute(
        self, name: str, raw_arguments: str, tool_ctx: ToolContext
    ) -> ToolOutput:
        try:
            return await self._execute(name, raw_arguments, tool_ctx)
        except Exception as exc:
            # CancelledError derives from BaseException and must reach the runner.
            return _unexpected_failure(name, exc)

    async def _execute(self, name: str, raw_arguments: str, tool_ctx: ToolContext) -> ToolOutput:
        args, error = self._prepare(name, raw_arguments, tool_ctx)
        if error is not None:
            return error
        spec = self._specs[name]

        handler = self._handlers[name]
        try:
            output = await handler(args, tool_ctx)
        except PathContainmentError as exc:
            return ToolOutput(content=f"Security error: {exc}", is_error=True)
        except (FileNotFoundError, NotADirectoryError):
            path = args.get("path", args.get("base_dir", "."))
            return ToolOutput(
                content=f"[PATH_NOT_FOUND] {name}: {path!r}. Read its parent directory or use glob to locate the current path.",
                is_error=True, error_kind="path_not_found",
            )
        except (IsADirectoryError, UnicodeDecodeError, ValueError) as exc:
            return ToolOutput(content=f"Tool '{name}' failed: {exc}", is_error=True)
        except OSError as exc:
            return ToolOutput(content=f"Filesystem error in '{name}': {exc}", is_error=True)

        if spec.stops_turn and not output.stops_turn:
            output.stops_turn = True
        return output


def build_default_registry() -> ToolRegistry:
    """Build the M1 builtin filesystem registry (read, write, edit, glob, grep)."""
    from .builtin.fs import HANDLERS as FS_HANDLERS

    registry = ToolRegistry()
    registry.load_contracts_and_bind(
        _TOOLS_DATA_DIR, FS_HANDLERS, module="builtin.fs", strict_all_contracts=False
    )
    return registry


def build_runtime_registry(
    *,
    include_sandbox: bool = True,
    include_workflow: bool = True,
    include_rag: bool = False,
    include_web: bool = False,
    include_subagent: bool = False,
) -> ToolRegistry:
    """Build deterministic multi-module builtin registry sorted by contract filename."""
    from .builtin.fs import HANDLERS as FS_HANDLERS

    handlers: dict[str, ToolHandler] = dict(FS_HANDLERS)
    if include_sandbox:
        from .builtin.sandbox_exec import HANDLERS as SANDBOX_HANDLERS

        handlers.update(SANDBOX_HANDLERS)
    if include_workflow:
        from .builtin.workflow import HANDLERS as WORKFLOW_HANDLERS

        handlers.update(WORKFLOW_HANDLERS)
    if include_rag:
        from .builtin.rag_search import HANDLERS as RAG_HANDLERS

        handlers.update(RAG_HANDLERS)
    if include_web:
        from .builtin.web import HANDLERS as WEB_HANDLERS

        handlers.update(WEB_HANDLERS)
    if include_subagent:
        from .builtin.subagent import HANDLERS as SUBAGENT_HANDLERS

        handlers.update(SUBAGENT_HANDLERS)

    all_enabled = (
        include_sandbox and include_workflow and include_rag and include_web and include_subagent
    )
    registry = ToolRegistry()
    registry.load_contracts_and_bind(
        _TOOLS_DATA_DIR,
        handlers,
        module="builtin",
        strict_all_contracts=all_enabled,
    )
    return registry
