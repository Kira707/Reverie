"""RuntimeContext dependency injector and LIVE / DETERMINISTIC runtime modes."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .events import LLM_USAGE, SessionEvent, UsagePurpose
from .protocols import (
    DEFAULT_MAX_WORKSPACE_BYTES, EventStore, KnowledgeRetriever, ModelAdapter, Sandbox, ToolExecutor,
)

DEFAULT_MAX_RETRY_AFTER_S = 60.0


class OperationInterrupted(Exception):
    """A cooperative stop won the race against an in-flight operation."""

if TYPE_CHECKING:
    from .context_engine.managed import ManagedContext
    from .loop.hooks import HookBus
    from .loop.interrupt import InterruptController


class RuntimeMode(str, Enum):
    LIVE = "live"
    DETERMINISTIC = "deterministic"


@dataclass(frozen=True, slots=True)
class EnvStamp:
    """Reproducibility fingerprint for offline eval and deterministic replay."""

    mode: str
    model_id: str
    system_prompt_sha256: str
    tools_sha256: str
    corpus_sha256: str

    def combined_hash(self) -> str:
        raw = json.dumps(
            {
                "mode": self.mode,
                "model_id": self.model_id,
                "system_prompt_sha256": self.system_prompt_sha256,
                "tools_sha256": self.tools_sha256,
                "corpus_sha256": self.corpus_sha256,
            },
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()


@dataclass(slots=True)
class RuntimeContext:
    """Single DI container driving run_turn() / resume_turn() without global state."""

    session_id: str
    project_id: str
    workspace_root: Path
    store: EventStore
    model: ModelAdapter
    tools: ToolExecutor
    system_prompt: str
    execution_mode: str = "standard"  # standard | plan | goal
    runtime_mode: RuntimeMode = RuntimeMode.LIVE
    max_steps: int | None = None
    model_overrides: dict[str, Any] = field(default_factory=dict)
    sandbox: Sandbox | None = None
    retriever: KnowledgeRetriever | None = None
    interrupt: InterruptController | None = None
    hooks: HookBus | None = None
    corpus_fingerprint: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    usage_purpose: UsagePurpose = "step"  # Main loop requests. Auxiliary requests label their own usage.
    max_workspace_bytes: int = DEFAULT_MAX_WORKSPACE_BYTES
    step_timeout_s: float | None = None
    turn_timeout_s: float | None = None
    max_retry_after_s: float = DEFAULT_MAX_RETRY_AFTER_S
    llm_call_admission: Callable[[], AbstractAsyncContextManager[None]] | None = None
    llm_request_budget: Callable[[list[dict], list[dict]], AbstractAsyncContextManager[None]] | None = None
    llm_usage_committed: Callable[[dict], None] | None = None
    managed_context: Callable[[], Awaitable[list[ManagedContext]]] | None = None

    def __post_init__(self) -> None:
        if self.max_steps is not None and (type(self.max_steps) is not int or self.max_steps < 1):
            raise ValueError("max_steps must be a positive integer")
        self.workspace_root = Path(self.workspace_root).resolve()

    def effective_system_prompt(self) -> str:
        """Keep static prefix byte-identical across turns; deterministic mode strips dynamic hints."""
        environment = getattr(self.sandbox, "command_environment", None)
        if not environment:
            return self.system_prompt
        return (
            f"{self.system_prompt}\n\n"
            f"Project command environment: {environment}. Use that shell's syntax in "
            "run_command(command=...). Specify cwd as a project-relative path."
        )

    @asynccontextmanager
    async def admit_llm_call(
        self, messages: list[dict] | None = None, tools: list[dict] | None = None,
    ) -> AsyncIterator[None]:
        """Hold admission from before the physical request through usage persistence."""
        async with AsyncExitStack() as stack:
            if self.llm_request_budget is not None:
                await stack.enter_async_context(self.llm_request_budget(messages or [], tools or []))
            if self.llm_call_admission is not None:
                admission = self.llm_call_admission()
                if self.interrupt is None:
                    await stack.enter_async_context(admission)
                else:
                    async with self.interrupt.cancel_on_request():
                        await stack.enter_async_context(admission)
            yield

    async def persist_llm_events(self, entries: list[tuple[str, dict[str, Any]]]) -> list[SessionEvent]:
        """Finish the ledger transaction before releasing admission, even if stopped."""
        async def persist() -> list[SessionEvent]:
            events = await self.store.append_many(self.session_id, entries)
            if self.llm_usage_committed is not None:
                for event in events:
                    if event.type == LLM_USAGE:
                        self.llm_usage_committed(event.data)
            return events

        write = asyncio.create_task(persist())
        try:
            return await asyncio.shield(write)
        except asyncio.CancelledError:
            await write
            raise

    def compute_env_stamp(self) -> EnvStamp:
        prompt_hash = hashlib.sha256(self.effective_system_prompt().encode("utf-8")).hexdigest()
        return EnvStamp(
            mode=self.runtime_mode.value,
            model_id=self.model.model_id,
            system_prompt_sha256=prompt_hash,
            tools_sha256=self.tools.tools_hash(),
            corpus_sha256=self.corpus_fingerprint,
        )
