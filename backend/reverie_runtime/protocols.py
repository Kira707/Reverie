"""Pluggable protocol seams isolating reverie_runtime from Web, ORM, and infra."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from .events import SessionEvent
from .llm.types import LLMDelta, LLMResult
from .memory_feedback import MemoryProposalStatus

if TYPE_CHECKING:
    from .loop.interrupt import InterruptController
    from .sandbox.process import CancelSignal

DEFAULT_MAX_WORKSPACE_BYTES = 512 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    duration_ms: int = 0
    error_kind: str | None = None
    cancelled: bool = False
    output_omitted_bytes: int = 0


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    chunk_id: str
    doc_name: str
    page_no: int | None
    content: str
    score: float
    parsed_path: str = ""
    start_line: int = 1
    end_line: int = 1
    snippet: str = ""
    vector_score: float = 0.0
    fts_score: float = 0.0
    rrf_score: float = 0.0
    rerank_score: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_citation_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "doc_name": self.doc_name,
            "page_no": self.page_no,
            "parsed_path": self.parsed_path,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "snippet": self.snippet or self.content[:240],
            "vector_score": round(float(self.vector_score), 6),
            "fts_score": round(float(self.fts_score), 6),
            "rrf_score": round(float(self.rrf_score), 6),
            "rerank_score": round(float(self.rerank_score), 6),
        }


@dataclass(slots=True)
class ToolOutput:
    """Structured tool return separating model-visible content from UI-only metadata."""

    content: str
    is_error: bool = False
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    stops_turn: bool = False
    ui_diff: str | None = None
    citations: list[dict[str, Any]] = field(default_factory=list)
    source: dict[str, Any] = field(default_factory=dict)
    error_kind: str | None = None
    inline_preview: str | None = None
    output_omitted_bytes: int = 0
    archive_slot: tuple[int, int] | None = None
    read_total_lines: int | None = None
    todos: list[dict[str, str]] | None = None


@dataclass(slots=True)
class ToolContext:
    """Execution context handed to individual tool handlers."""

    session_id: str
    project_id: str
    workspace_root: Path
    call_id: str
    sandbox: Sandbox | None = None
    retriever: KnowledgeRetriever | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    interrupt: InterruptController | None = None
    max_workspace_bytes: int = DEFAULT_MAX_WORKSPACE_BYTES


@runtime_checkable
class EventStore(Protocol):
    async def append(self, session_id: str, type: str, data: dict[str, Any]) -> SessionEvent: ...

    async def append_many(
        self, session_id: str, entries: list[tuple[str, dict[str, Any]]]
    ) -> list[SessionEvent]: ...

    async def read(
        self, session_id: str, after_seq: int = -1, *,
        include_types: tuple[str, ...] | None = None, exclude_types: tuple[str, ...] = (),
    ) -> list[SessionEvent]: ...


class ContextEventStore(Protocol):
    async def read_context(
        self, session_id: str, *, truncate: bool = True, retain_types: tuple[str, ...] = (),
    ) -> list[SessionEvent]: ...


@runtime_checkable
class ModelAdapter(Protocol):
    model_id: str
    context_window: int

    def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> AsyncIterator[LLMDelta]: ...

    async def complete(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int = 2048,
        overrides: dict[str, Any] | None = None,
    ) -> LLMResult: ...


@runtime_checkable
class Sandbox(Protocol):
    @property
    def command_environment(self) -> str: ...

    async def exec(self, argv: list[str], cwd: str, timeout_s: int) -> ExecResult: ...

    async def exec_command(
        self, command: str, cwd: str, timeout_s: int, *, cancel_event: CancelSignal | None = None
    ) -> ExecResult: ...

    async def exec_python(self, script: str, cwd: str, timeout_s: int) -> ExecResult: ...


@runtime_checkable
class KnowledgeRetriever(Protocol):
    async def search(
        self, project_id: str, query: str, top_k: int
    ) -> list[RetrievedChunk]: ...


class MemoryChannel(Protocol):
    async def search(self, query: str, scope: str) -> str: ...

    async def propose(self, content: str, scope: str) -> MemoryProposalStatus: ...


@runtime_checkable
class ToolExecutor(Protocol):
    def schemas(self) -> list[dict[str, Any]]: ...

    def tools_hash(self) -> str: ...

    def get_permission(self, name: str) -> str: ...

    async def execute(
        self, name: str, raw_arguments: str, tool_ctx: ToolContext
    ) -> ToolOutput: ...
