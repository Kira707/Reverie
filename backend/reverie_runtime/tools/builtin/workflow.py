"""Workflow coordination tools: todo_write, submit_plan, complete_goal."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from ...context_engine.skills import DEFAULT_SKILLS_DIR, scan_skills, sync_skill_assets
from ...protocols import ToolContext, ToolOutput

_VALID_TODO_STATUS = frozenset({"pending", "in_progress", "completed"})


async def tool_todo_write(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    raw_items = args.get("items")
    if not isinstance(raw_items, list):
        raise ValueError("items must be a list of todo objects")

    normalized: list[dict[str, str]] = []
    lines: list[str] = []
    for idx, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Todo item #{idx} must be an object")
        item_id = str(item.get("id") or f"t{idx}")
        content = str(item.get("content") or "").strip()
        status = str(item.get("status") or "pending").strip().lower()
        if not content:
            raise ValueError(f"Todo item #{idx} missing content")
        if status not in _VALID_TODO_STATUS:
            raise ValueError(
                f"Todo item '{item_id}' has invalid status '{status}' "
                f"(expected one of {sorted(_VALID_TODO_STATUS)})"
            )
        normalized.append({"id": item_id, "content": content, "status": status})
        marker = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]"}[status]
        lines.append(f"{marker} ({item_id}) {content}")

    ctx.metadata["todos"] = normalized
    body = "Updated todo list:\n" + ("\n".join(lines) if lines else "(empty)")
    return ToolOutput(content=body)


async def tool_submit_plan(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    title = str(args["title"]).strip()
    steps = [str(s).strip() for s in args["steps"] if str(s).strip()]
    risks = [str(r).strip() for r in (args.get("risks") or []) if str(r).strip()]
    if not title or not steps:
        raise ValueError("submit_plan requires a non-empty title and at least one step")

    # Executed only after the user approves the plan approval card.
    ctx.metadata["plan_approved"] = True
    ctx.metadata["approved_plan"] = {"title": title, "steps": steps, "risks": risks}

    step_lines = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, start=1))
    risk_block = ("\nRisks:\n" + "\n".join(f"- {r}" for r in risks)) if risks else ""
    return ToolOutput(
        content=(
            f"Plan '{title}' has been APPROVED. Write and execution tools are now unlocked.\n"
            f"Steps:\n{step_lines}{risk_block}\n"
            "Proceed to execute the plan carefully."
        )
    )


async def tool_complete_goal(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    summary = str(args["summary"]).strip()
    evidence = [str(e).strip() for e in (args.get("evidence") or []) if str(e).strip()]
    if not summary:
        raise ValueError("complete_goal requires a non-empty summary")

    ctx.metadata["goal_completed"] = True
    ev_block = ("\nEvidence:\n" + "\n".join(f"- {e}" for e in evidence)) if evidence else ""
    return ToolOutput(
        content=f"Goal completed: {summary}{ev_block}",
        stops_turn=True,
    )


async def tool_load_skill(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    name = str(args["name"]).strip()
    skills_dir = Path(ctx.metadata.get("skills_dir") or DEFAULT_SKILLS_DIR)
    scan = await asyncio.to_thread(scan_skills, skills_dir)
    skill = next((s for s in scan.skills if s.name == name), None)
    if skill is None:
        avail = ", ".join(s.name for s in scan.skills) or "(none)"
        return ToolOutput(
            content=f"Skill '{name}' not found. Available skills: {avail}",
            is_error=True,
        )

    synced = await asyncio.to_thread(sync_skill_assets, skill, ctx.workspace_root)
    header = f"# Skill Loaded: {skill.name}\nSource: {skill.source_path}"
    if synced:
        header += "\nSynced workspace assets:\n" + "\n".join(f"- {p}" for p in synced)
    return ToolOutput(content=f"{header}\n\n{skill.body}")


HANDLERS = {
    "todo_write": tool_todo_write,
    "submit_plan": tool_submit_plan,
    "complete_goal": tool_complete_goal,
    "load_skill": tool_load_skill,
}
