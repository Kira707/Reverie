"""Projection and settlement events for the session's single pending interaction."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from backend.core.errors import ValidationError
from backend.reverie_runtime.events import (
    ASSISTANT_MESSAGE,
    INTERACTION_QUESTION,
    INTERACTION_RESOLVED,
    MODE_CHANGED,
    SESSION_FORKED,
    TOOL_APPROVAL,
    TOOL_RESULT,
    TURN_END,
    TURN_START,
    SessionEvent,
    make_tool_result_data,
)
from backend.reverie_runtime.session.projection import _filter_rolled_back
from backend.schemas.sessions import PendingInteractionOut, QuestionResolution

WAITING_STATUSES = frozenset({"awaiting_approval", "waiting_approval", "awaiting_input"})


@dataclass(frozen=True, slots=True)
class PendingInteraction:
    request: SessionEvent
    turn: SessionEvent
    mode_boundary: SessionEvent
    info: PendingInteractionOut
    outstanding: list[tuple[str, str]]

    def settled(self, resolution: str, payload: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
        data = self.info.model_dump(include={"suspension_id", "turn_id", "mode_epoch_id", "call_id", "kind"})
        data["resolution"] = resolution
        data["request_seq"] = self.request.seq
        if payload is not None:
            data["payload"] = payload
        return INTERACTION_RESOLVED, data

    def close_turn(self, resolution: str) -> list[tuple[str, dict[str, Any]]]:
        epoch = {"turn_id": self.info.turn_id, "mode_epoch_id": self.info.mode_epoch_id}
        entries = [self.settled(resolution)]
        entries.extend(
            (TOOL_RESULT, {
                **make_tool_result_data(
                    tool_call_id=call_id, name=name,
                    content=f"Tool execution {resolution} while awaiting user interaction.", is_error=True,
                ),
                **epoch, "error_kind": "not_executed",
            }) for call_id, name in self.outstanding
        )
        entries.append((TURN_END, {
            **epoch, "outcome": "interrupted",
            "stop_reason": "interrupted" if resolution == "cancelled" else resolution,
        }))
        return entries


def find_pending_interaction(
    session_id: str, log: list[SessionEvent], *, active_turn_id: str | None = None,
) -> PendingInteraction | None:
    active = _filter_rolled_back(log)
    turn_index = next(
        (i for i in range(len(active) - 1, -1, -1)
         if active[i].type in (TURN_START, SESSION_FORKED)), None,
    )
    if turn_index is None or active[turn_index].type != TURN_START:
        return None
    turn = active[turn_index]
    turn_id = turn.data.get("turn_id")
    if not turn_id or (active_turn_id is not None and active_turn_id != turn_id):
        return None
    events = [
        event for event in active[turn_index + 1:]
        if event.data.get("turn_id") in (None, turn_id)
    ]
    if any(event.type == TURN_END for event in events):
        return None
    request_index = next(
        (i for i in range(len(events) - 1, -1, -1)
         if events[i].type in (TOOL_APPROVAL, INTERACTION_QUESTION)), None,
    )
    if request_index is None:
        return None
    request = events[request_index]
    data = request.data
    call_id = data.get("call_id") or data.get("tool_call_id")
    boundary = next((e for e in reversed(events) if e.type == MODE_CHANGED), turn)
    mode_epoch_id = boundary.data.get("mode_epoch_id")
    if (
        not call_id or boundary.seq > request.seq or data.get("turn_id", turn_id) != turn_id
        or data.get("mode_epoch_id", mode_epoch_id) != mode_epoch_id
    ):
        return None
    # Pre-B4.2 approvals had no suspension ID. Keep their identity stable across reads.
    suspension_id = data.get("suspension_id") or uuid.uuid5(
        uuid.NAMESPACE_URL, f"reverie:{session_id}:{request.seq}"
    ).hex
    for event in events[request_index + 1:]:
        if event.type == INTERACTION_RESOLVED and event.data.get("suspension_id") == suspension_id:
            return None
        if event.type == TOOL_RESULT and event.data.get("tool_call_id") == call_id:
            return None

    question = request.type == INTERACTION_QUESTION
    info = PendingInteractionOut(
        suspension_id=suspension_id, kind="question" if question else "approval",
        call_id=call_id, turn_id=turn_id, mode_epoch_id=mode_epoch_id,
        questions=data.get("questions"), name="ask_user" if question else data.get("name"),
        arguments=data.get("arguments"), reason=data.get("reason"),
        effective_permission=data.get("effective_permission") or data.get("permission"),
    )
    batch = next((e for e in reversed(events[:request_index]) if e.type == ASSISTANT_MESSAGE), None)
    outstanding = {}
    if batch is not None:
        done = {
            e.data.get("tool_call_id") for e in events if e.seq > batch.seq and e.type == TOOL_RESULT
        }
        for index, raw in enumerate(batch.data.get("tool_calls") or []):
            batch_call_id = str(raw.get("id") or f"call_{index}")
            if batch_call_id not in done:
                outstanding[batch_call_id] = str((raw.get("function") or raw).get("name") or "")
    outstanding.setdefault(call_id, info.name or "")
    return PendingInteraction(request, turn, boundary, info, list(outstanding.items()))


def validate_question_answers(pending: PendingInteraction, decision: QuestionResolution) -> None:
    if decision.resolution == "skipped":
        if decision.payload is not None:
            raise ValidationError("A skipped question cannot include answers")
        return
    answers = decision.payload.answers if decision.payload else {}
    questions = pending.info.questions or []
    if set(answers) != {question.id for question in questions}:
        raise ValidationError("Provide one answer for each question ID")
    for question in questions:
        answer = answers[question.id]
        if question.multi_select != isinstance(answer, list):
            raise ValidationError(f"Invalid selection type for question '{question.id}'")
        values = answer if isinstance(answer, list) else [answer]
        if not values or len(set(values)) != len(values) or any(
            not value.strip() or (value not in question.options and not question.allow_free_text)
            for value in values
        ):
            raise ValidationError(f"Invalid answer for question '{question.id}'")
