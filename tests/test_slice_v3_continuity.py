from __future__ import annotations

import json
from types import SimpleNamespace

import pymupdf
import pytest

from backend.reverie_runtime.context import RuntimeContext
from backend.reverie_runtime.events import (
    ASSISTANT_MESSAGE, CONFIG_SNAPSHOT, TOOL_RESULT, TURN_ROLLED_BACK, USER_MESSAGE,
)
from backend.reverie_runtime.llm.types import LLMResult
from backend.reverie_runtime.protocols import RetrievedChunk, ToolContext
from backend.reverie_runtime.session import MemoryEventStore, compact_session, derive_messages
from backend.reverie_runtime.session.compaction import HANDOFF_SECTIONS, _valid_handoff
from backend.reverie_runtime.session.projection import _filter_rolled_back, latest_compaction, latest_todo_snapshot
from backend.reverie_runtime.session.reload_pointers import reload_pointer
from backend.reverie_runtime.tools import ToolRegistry
from backend.reverie_runtime.tools.builtin.rag_search import tool_kb_search
from backend.reverie_runtime.tools.builtin.workflow import tool_todo_write
from backend.services.project_service import parse_document_worker
from backend.services.rag_service import chunk_parsed_markdown


def test_multipage_pdf_companion_and_overlap(tmp_path):
    path = tmp_path / "instructions.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "Opening procedure")
        pdf.new_page()  # The following page must still carry its physical page number.
        pdf.new_page().insert_text((72, 72), "Closing procedure")
        pdf.save(path)
    markdown = parse_document_worker(str(path))
    assert all(f"<!-- page {i} -->" in markdown for i in (1, 2, 3))
    chunks = chunk_parsed_markdown(markdown, doc_name=path.name, parsed_path=".parsed/instructions.md")
    assert [chunk.page_no for chunk in chunks] == [1, 3]
    lines = markdown.splitlines()
    for chunk in chunks:
        assert chunk.content == "\n".join(lines[chunk.start_line - 1:chunk.end_line]).strip()
    assert "Closing procedure" in chunks[-1].content
    assert "Opening procedure" not in chunks[-1].content

    three_pages = "<!-- page 1 -->\nA\nB\nC\n<!-- page 2 -->\nD\n<!-- page 3 -->\nE"
    assert [(c.page_no, c.content) for c in chunk_parsed_markdown(
        three_pages, doc_name=path.name, parsed_path=".parsed/instructions.md",
    )] == [(1, "A\nB\nC"), (2, "D"), (3, "E")]
    assert chunk_parsed_markdown(
        "Unmarked legacy content", doc_name=path.name, parsed_path=".parsed/instructions.md",
    )[0].page_no is None


async def test_citation_reloads_exact_document_span(tmp_path):
    chunk = RetrievedChunk(
        chunk_id="passage-3", doc_name="instructions.pdf", parsed_path=".parsed/instructions.md",
        page_no=3, start_line=17, end_line=21, content="Closing procedure", score=0.9,
    )

    async def search(*_):
        return [chunk]

    ctx = ToolContext("s", "p", tmp_path, "call", retriever=SimpleNamespace(search=search))
    result = await tool_kb_search({"query": "closing"}, ctx)
    assert "[ref:passage-3 | instructions.pdf | p.3 | L17-L21]" in result.content
    assert "parsed_path=.parsed/instructions.md, start_line=17, end_line=21" in result.content
    assert result.citations == [chunk.to_citation_dict()]


@pytest.mark.parametrize(("name", "args", "data", "expected"), [
    ("read", {"path": "src/module.py"}, {"content": "[src/module.py | lines 5-9 of 100]"}, ("src/module.py", "5–9 of 100")),
    ("glob", {"base_dir": "src", "pattern": "*.py"}, {"content": "src/module.py\nsrc/worker.py"}, ("src/module.py", "*.py")),
    ("grep", {"path": "src", "pattern": "worker"}, {"content": "1 matching line(s) in 1 file(s).\n\nsrc/module.py (1 match(es))\n  19: worker"}, ("src/module.py:19", "worker")),
    ("run_command", {"cwd": "src"}, {
        "content": "[exit_code=2]\n\nSTDERR:\nMissing input", "is_error": True,
        "artifacts": [{"kind": "tool_output", "path": ".artifacts/tool-output.txt"}],
    }, ("cwd=src", "exit=2", "Missing input", ".artifacts/tool-output.txt")),
    ("kb_search", {"query": "setup"}, {"citations": [{
        "chunk_id": "passage", "parsed_path": ".parsed/guide.md", "page_no": 2, "start_line": 4, "end_line": 7,
    }]}, ("passage", ".parsed/guide.md", "p.2", "L4–L7")),
    ("load_skill", {"name": "workflow", "resource_path": "references/probe.md", "start_line": 9},
     {}, ("workflow", "references/probe.md", "start_line=9")),
])
def test_reload_pointers(name, args, data, expected):
    pointer = reload_pointer({"name": name, **data}, args)
    assert all(value in pointer for value in expected)
    assert len(pointer) < 440


def test_handoff_accepts_numbered_headings_and_nested_sections():
    headings = [
        f"## {index}. **{name}**:"
        for index, name in enumerate(HANDOFF_SECTIONS, start=1)
    ]
    headings[-1] = f"**(7) {HANDOFF_SECTIONS[-1]}：**"
    summary = "# Handoff Summary\n\n" + "\n\n".join(
        f"{heading}\n### Details\n- Verified observation."
        for heading in headings
    )
    assert _valid_handoff(summary)


@pytest.mark.parametrize("defect", ["missing_anchor", "empty_section", "heading_only", "body_in_appendix", "fenced"])
def test_handoff_rejects_incomplete_sections(defect):
    sections = [f"## {name}\nWorking notes." for name in HANDOFF_SECTIONS]
    if defect == "missing_anchor":
        del sections[1]
    elif defect == "empty_section":
        sections[1] = f"## {HANDOFF_SECTIONS[1]}\n\n---"
    elif defect == "heading_only":
        sections[1] = f"## {HANDOFF_SECTIONS[1]}\n### Authorization details"
    elif defect == "body_in_appendix":
        sections[1] = f"## {HANDOFF_SECTIONS[1]}\n## Appendix\nWorking notes."
    else:
        sections[1] = f"```markdown\n{sections[1]}\n```"
    assert not _valid_handoff("\n\n".join(sections))


@pytest.mark.parametrize("response", [
    LLMResult(content=" "),
    LLMResult(content="## Verified Progress\nA result without handoff sections."),
    LLMResult(content="\n".join(f"## {name}\nWorking notes." for name in HANDOFF_SECTIONS), finish_reason="length"),
])
async def test_bad_handoff_falls_back_without_rewriting_history(tmp_path, response):
    async def complete(messages, max_tokens):
        assert 2048 <= max_tokens <= 4096
        records = [json.loads(line) for line in messages[-1]["content"].splitlines()[1:]]
        assert records[1]["tools"][0]["arguments"]["path"] == "src/module.py"
        return response

    store = MemoryEventStore()
    ctx = RuntimeContext("s", "p", tmp_path, store, SimpleNamespace(
        context_window=1_000_000, model_id="test", complete=complete,
    ), ToolRegistry(), system_prompt="Stable prefix")
    original = await store.append_many("s", [
        (CONFIG_SNAPSHOT, {"system_prompt": "Stable prefix"}),
        (USER_MESSAGE, {"content": "Review module"}),
        (ASSISTANT_MESSAGE, {"tool_calls": [{"id": "read", "name": "read", "arguments": '{"path":"src/module.py"}'}]}),
        (TOOL_RESULT, {"tool_call_id": "read", "name": "read",
                       "content": "[src/module.py | lines 1-50 of 100]\n" + "source row\n" * 1000}),
        (USER_MESSAGE, {"content": "First follow-up"}),
        (USER_MESSAGE, {"content": "Second follow-up"}),
    ])
    result = await compact_session(ctx, force=True, keep_hint="Keep the path")
    assert result.tier == "l1" and result.covers_to_seq == -1
    assert "lines 1–50 of 100" in result.pruned_calls["read"]
    assert (await store.read("s"))[:len(original)] == original
    assert derive_messages(await store.read("s"))[0]["content"] == "Stable prefix"


async def test_compaction_snapshots_todos_citations_artifacts_and_skill(tmp_path):
    todo = await tool_todo_write({"items": [
        {"id": "record", "content": "Record evidence", "status": "completed"},
        {"id": "verify", "content": "Validate formula", "status": "in_progress"},
    ]}, ToolContext("s", "p", tmp_path, "todo"))
    assert todo.todos and todo.todos[1]["id"] == "verify"

    async def complete(messages, max_tokens):
        records = [json.loads(line) for line in messages[-1]["content"].splitlines()[1:]]
        assert records[-1]["active_skills"] == ["document-paper-reading"]
        assert records[-1]["todos"] == todo.todos
        evidence = next(record for record in records if record.get("tool") == "kb_search")
        assert evidence["citations"][0]["page_no"] == 3
        assert evidence["artifacts"] == ["evidence.txt"]
        return LLMResult(content="\n".join(f"## {name}\nWorking notes." for name in HANDOFF_SECTIONS))

    store = MemoryEventStore()
    ctx = RuntimeContext("s", "p", tmp_path, store, SimpleNamespace(
        context_window=128_000, model_id="test", complete=complete,
    ), ToolRegistry(), system_prompt="Stable prefix")
    await store.append_many("s", [
        (CONFIG_SNAPSHOT, {"system_prompt": "Stable prefix"}),
        (USER_MESSAGE, {"content": "Review the methodology"}),
        (ASSISTANT_MESSAGE, {"tool_calls": [
            {"id": "todo", "name": "todo_write"},
            {"id": "skill", "name": "load_skill", "arguments": '{"name":"document-paper-reading"}'},
            {"id": "evidence", "name": "kb_search", "arguments": '{"query":"methodology"}'},
        ]}),
        (TOOL_RESULT, {"tool_call_id": "todo", "name": "todo_write", "content": todo.content, "todos": todo.todos}),
        (TOOL_RESULT, {"tool_call_id": "skill", "name": "load_skill", "content": "Reading instructions"}),
        (TOOL_RESULT, {"tool_call_id": "evidence", "name": "kb_search", "content": "Document observation",
                       "citations": [{"chunk_id": "entry", "parsed_path": ".parsed/paper.md", "page_no": 3}],
                       "artifacts": [{"path": "evidence.txt"}]}),
        (USER_MESSAGE, {"content": "First follow-up"}),
        (USER_MESSAGE, {"content": "Second follow-up"}),
    ])
    result = await compact_session(ctx, force=True, keep_hint="Retain evidence")
    assert result.tier == "l2" and result.event.data["todos"] == todo.todos
    compacted = derive_messages(await store.read_context("s"))
    assert "Validate formula" in compacted[1]["content"] and "Record evidence" not in compacted[1]["content"]

    fork = MemoryEventStore()
    await fork.append_many("branch", [(event.type, event.data) for event in await store.read("s")])
    user = await fork.append("branch", USER_MESSAGE, {"content": "Change plan"})
    await fork.append("branch", TOOL_RESULT, {"name": "todo_write", "todos": [], "content": "(empty)"})
    active = _filter_rolled_back(await fork.read_context("branch"))
    assert latest_todo_snapshot(active, latest_compaction(active), active[-1].seq) == []
    await fork.append("branch", TURN_ROLLED_BACK, {"target_user_seq": user.seq})
    active = _filter_rolled_back(await fork.read_context("branch"))
    assert latest_todo_snapshot(active, latest_compaction(active), active[-1].seq) == todo.todos
    assert derive_messages(await store.read_context("s")) == compacted
