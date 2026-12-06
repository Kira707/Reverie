"""Hybrid RAG retrieval tool (kb_search) emitting grounded citations with line spans."""

from __future__ import annotations

from typing import Any

from ...protocols import ToolContext, ToolOutput


async def tool_kb_search(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    if ctx.retriever is None:
        return ToolOutput(
            content=(
                "Knowledge base semantic retrieval is not enabled for this project. "
                "Use `glob`, `grep`, and `read` on `.parsed/` files instead."
            ),
            is_error=True,
        )

    query = str(args["query"]).strip()
    if not query:
        raise ValueError("query must not be empty")
    top_k = max(1, min(20, int(args.get("top_k") or 6)))

    chunks = await ctx.retriever.search(ctx.project_id, query, top_k)
    if not chunks:
        return ToolOutput(
            content=f"No indexed knowledge base passages matched query: {query!r}.",
            citations=[],
        )

    blocks: list[str] = []
    citations: list[dict[str, Any]] = []
    for chunk in chunks:
        page_label = f"p.{chunk.page_no}" if chunk.page_no is not None else "p.?"
        line_label = f"L{chunk.start_line}-L{chunk.end_line}"
        header = f"[ref:{chunk.chunk_id} | {chunk.doc_name} | {page_label} | {line_label}]"
        blocks.append(
            f"{header}\nRead original passage: parsed_path={chunk.parsed_path}, "
            f"start_line={chunk.start_line}, end_line={chunk.end_line}\n{chunk.content}"
        )
        citations.append(chunk.to_citation_dict())

    return ToolOutput(
        content="\n\n---\n\n".join(blocks),
        citations=citations,
        source={
            "source_kind": "document",
            "locations": [
                {key: citation[key] for key in ("doc_name", "parsed_path", "page_no", "start_line", "end_line")}
                for citation in citations
            ],
        },
    )


HANDLERS = {
    "kb_search": tool_kb_search,
}
