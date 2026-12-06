"""Workflow coordination tools: todo_write, submit_plan, complete_goal."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from ...context_engine.skills import DEFAULT_SKILLS_DIR, read_skill_resource, scan_skills
from ...loop.modes import model_mode_switch_denial
from ...protocols import ToolContext, ToolOutput

_VALID_TODO_STATUS = frozenset({"pending", "in_progress", "completed"})


async def tool_todo_write(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    raw_items = args.get("items")
    if not isinstance(raw_items, list):
        raise ValueError("items must be a list of todo objects")

    normalized: list[dict[str, str]] = []
    lines: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Todo item #{idx} must be an object")
        item_id = str(item.get("id") or f"t{idx}").strip()
        if not item_id or item_id in seen:
            raise ValueError("Todo IDs must be unique and non-empty")
        seen.add(item_id)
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
    return ToolOutput(content=body, todos=normalized)


async def tool_submit_plan(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    title = str(args["title"]).strip()
    steps = [str(s).strip() for s in args["steps"] if str(s).strip()]
    risks = [str(r).strip() for r in (args.get("risks") or []) if str(r).strip()]
    if not title or not steps:
        raise ValueError("submit_plan requires a non-empty title and at least one step")

    step_lines = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, start=1))
    risk_block = ("\nRisks:\n" + "\n".join(f"- {r}" for r in risks)) if risks else ""
    return ToolOutput(
        content=(
            f"Plan '{title}' approved for this epoch. The normal tool approval policy still applies.\n"
            f"Steps:\n{step_lines}{risk_block}\n"
            "Proceed to execute the plan carefully."
        )
    )


async def tool_complete_goal(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    runtime_ctx = ctx.metadata.get("runtime_context")
    if runtime_ctx is not None and runtime_ctx.execution_mode != "goal":
        raise ValueError("complete_goal requires an active Goal mode")
    summary = str(args["summary"]).strip()
    raw_evidence = args.get("evidence")
    if not summary:
        raise ValueError("complete_goal requires a non-empty summary")

    if not isinstance(raw_evidence, list) or not raw_evidence or any(
        not isinstance(item, str) or not item.strip() for item in raw_evidence
    ):
        return ToolOutput(
            content="complete_goal requires at least one non-empty evidence string.",
            is_error=True,
        )

    evidence = [item.strip() for item in raw_evidence]
    ctx.metadata["goal_completion"] = {"summary": summary, "evidence": evidence}
    ev_block = "\nEvidence:\n" + "\n".join(f"- {e}" for e in evidence)
    return ToolOutput(
        content=f"Goal completion submitted: {summary}{ev_block}",
        stops_turn=False,
    )


async def tool_load_skill(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    name = str(args["name"]).strip()
    resolved_skills = ctx.metadata.get("resolved_skills")
    if resolved_skills is not None:
        skills_list = list(resolved_skills)
    else:
        skills_dir = Path(ctx.metadata.get("skills_dir") or DEFAULT_SKILLS_DIR)
        skills_list = list((await asyncio.to_thread(scan_skills, skills_dir)).skills)

    skill = next((s for s in skills_list if s.name == name), None)
    if skill is None:
        avail = ", ".join(s.name for s in skills_list) or "(none)"
        return ToolOutput(
            content=f"Skill '{name}' not found or disabled. Available skills: {avail}",
            is_error=True,
        )

    check = ctx.metadata.get("project_skill_allowed")
    if skill.revision and check is not None and not await check(skill.name, skill.revision):
        return ToolOutput(content="This project skill's authorization changed. Review its current version.", is_error=True)
    provenance = {"source_kind": "runtime", "name": name}
    if skill.revision:
        provenance["project_skill_revision"] = skill.revision

    resource_path = args.get("resource_path")
    if resource_path is not None:
        start_line = args.get("start_line", 1)
        try:
            content, next_line = await asyncio.to_thread(
                read_skill_resource, skill, resource_path, start_line, args.get("max_lines", 200),
            )
        except (ValueError, OSError):
            return ToolOutput(content="Unable to read the requested skill resource.", is_error=True)
        header = f"# {skill.name}: {resource_path} (starting at line {start_line})"
        if next_line is not None:
            header += f"\nNext page: start_line={next_line}"
        return ToolOutput(content=f"{header}\n\n{content}", source={
            **provenance, "resource_path": resource_path,
            "start_line": start_line, "next_line": next_line,
        })

    header = f"# Skill Loaded: {skill.name}\nSource: {skill.source_path}"
    resources = (*skill.scripts, *skill.references)
    if resources:
        header += "\nPackage resources (pass a path as resource_path):\n"
        header += "\n".join(f"- {path}" for path in resources)
    return ToolOutput(content=f"{header}\n\n{skill.body}", source={
        **provenance, "resources": list(resources[:3]),
    })


async def tool_switch_mode(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    target_mode = str(args["target_mode"]).strip().lower()
    reason = str(args["reason"]).strip()
    if not reason:
        raise ValueError("reason must be non-empty")

    runtime_ctx = ctx.metadata.get("runtime_context")
    if runtime_ctx is None:
        return ToolOutput(content="switch_mode requires an active mode epoch.", is_error=True)
    current_mode = runtime_ctx.execution_mode
    epoch_id = ctx.metadata.get("mode_epoch_id")
    denial = await model_mode_switch_denial(runtime_ctx, current_mode, target_mode, epoch_id)
    if denial:
        ctx.metadata["mode_switch_denied"] = True
        return ToolOutput(content=denial, is_error=True)
    if current_mode == target_mode:
        return ToolOutput(content=f"Session is already in '{target_mode}' mode.")

    switch_payload: dict[str, Any] = {
        "from_mode": current_mode,
        "to_mode": target_mode,
        "trigger": "agent",
        "reason": reason,
        "prev_mode_epoch_id": epoch_id,
    }
    if target_mode == "goal":
        objective = str(args.get("objective") or reason).strip()
        criteria = [
            str(c).strip() for c in (args.get("acceptance_criteria") or []) if str(c).strip()
        ]
        switch_payload["goal_contract"] = {
            "objective": objective,
            "acceptance_criteria": criteria,
        }

    ctx.metadata["pending_mode_switch"] = switch_payload

    return ToolOutput(
        content=f"Transitioned execution mode from '{current_mode}' to '{target_mode}'. Reason: {reason}"
    )


async def tool_ask_user(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    questions = args["questions"]
    if not questions:
        raise ValueError("ask_user requires at least one question")

    ids = set()
    normalized = []
    for item in questions:
        qid, question = item.get("id"), item.get("question")
        options = item.get("options", [])
        multi = item.get("multi_select", False)
        free_text = item.get("allow_free_text", not options)
        if not isinstance(qid, str) or not qid.strip() or qid in ids:
            raise ValueError("Question IDs must be unique non-empty strings")
        if not isinstance(question, str) or not question.strip():
            raise ValueError("Question text must be a non-empty string")
        if not isinstance(options, list) or any(
            not isinstance(option, str) or not option.strip() for option in options
        ) or len(set(options)) != len(options):
            raise ValueError("Options must be unique non-empty strings")
        if not isinstance(multi, bool) or not isinstance(free_text, bool):
            raise ValueError("Question flags must be booleans")
        if not options and (multi or not free_text):
            raise ValueError("A question without options must accept a single free-text answer")
        ids.add(qid)
        normalized.append({
            "id": qid, "question": question, "options": options,
            "multi_select": multi, "allow_free_text": free_text,
        })
    ctx.metadata["interaction_questions"] = normalized
    return ToolOutput(content="Waiting for user input.")


HANDLERS = {
    "todo_write": tool_todo_write,
    "submit_plan": tool_submit_plan,
    "complete_goal": tool_complete_goal,
    "load_skill": tool_load_skill,
    "switch_mode": tool_switch_mode,
    "ask_user": tool_ask_user,
}
