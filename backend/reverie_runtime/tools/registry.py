"""Contract-driven ToolRegistry with deterministic schema ordering and dual JSON diagnostics."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..protocols import ToolContext, ToolOutput
from ..sandbox.workspace import PathContainmentError

ToolHandler = Callable[[dict[str, Any], ToolContext], Awaitable[ToolOutput]]

_TOOLS_DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "tools"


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


def _validate_basic_schema(spec: ToolSpec, args: dict[str, Any]) -> None:
    schema = spec.parameters or {}
    props = schema.get("properties") or {}
    required = schema.get("required") or []

    missing = [key for key in required if key not in args or args[key] is None]
    if missing:
        raise ToolArgumentError(f"Missing required argument(s) for '{spec.name}': {', '.join(missing)}")

    if schema.get("additionalProperties") is False:
        extra = [key for key in args if key not in props]
        if extra:
            raise ToolArgumentError(
                f"Unexpected argument(s) for '{spec.name}': {', '.join(sorted(extra))}"
            )

    for key, val in args.items():
        if val is None or key not in props:
            continue
        prop_schema = props[key]
        expected = prop_schema.get("type")
        if expected == "string" and not isinstance(val, str):
            raise ToolArgumentError(f"Argument '{key}' must be a string")
        elif expected == "integer" and (isinstance(val, bool) or not isinstance(val, int)):
            raise ToolArgumentError(f"Argument '{key}' must be an integer")
        elif expected == "number" and (isinstance(val, bool) or not isinstance(val, (int, float))):
            raise ToolArgumentError(f"Argument '{key}' must be a number")
        elif expected == "boolean" and not isinstance(val, bool):
            raise ToolArgumentError(f"Argument '{key}' must be a boolean")
        elif expected == "object" and not isinstance(val, dict):
            raise ToolArgumentError(f"Argument '{key}' must be an object")
        elif expected == "array":
            if not isinstance(val, list):
                raise ToolArgumentError(f"Argument '{key}' must be an array")
            item_type = (prop_schema.get("items") or {}).get("type")
            if item_type == "string" and not all(isinstance(x, str) for x in val):
                raise ToolArgumentError(f"Argument '{key}' elements must all be strings")
            elif item_type == "object" and not all(isinstance(x, dict) for x in val):
                raise ToolArgumentError(f"Argument '{key}' elements must all be objects")


class ToolRegistry:
    """Deterministic registry binding JSON contracts to async Python handlers."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._order: list[str] = []
        self._handlers: dict[str, ToolHandler] = {}

    def register(self, spec: ToolSpec, handler: ToolHandler) -> None:
        if spec.name in self._specs:
            raise ValueError(f"Duplicate tool registration: {spec.name}")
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

    async def execute(
        self, name: str, raw_arguments: str, tool_ctx: ToolContext
    ) -> ToolOutput:
        spec = self._specs.get(name)
        if spec is None:
            return ToolOutput(content=f"Error: unknown tool '{name}'", is_error=True)

        try:
            args = parse_arguments(raw_arguments)
            _validate_basic_schema(spec, args)
        except ToolArgumentError as exc:
            if name == "run_command":
                from .builtin.sandbox_exec import command_failure

                return command_failure(tool_ctx, "invalid_arguments", str(exc))
            return ToolOutput(content=f"Argument error: {exc}", is_error=True)

        handler = self._handlers[name]
        try:
            output = await handler(args, tool_ctx)
        except PathContainmentError as exc:
            return ToolOutput(content=f"Security error: {exc}", is_error=True)
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError, UnicodeDecodeError, ValueError) as exc:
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
