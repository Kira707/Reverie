"""Message issue reports and their privacy-preserving export."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

FeedbackCategory = Literal[
    "fact_or_citation", "clarification", "tool_retry", "memory_preference", "delivery_quality",
]


class FeedbackCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn_id: str = Field(min_length=1, max_length=64)
    head_seq: int = Field(ge=0, strict=True, description="Sequence of the committed final assistant reply")
    category: FeedbackCategory
    expectation: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=280)]


class FeedbackReceipt(FeedbackCreate):
    recorded: Literal[True] = True
    feedback_id: str


class FeedbackToolTrace(BaseModel):
    tool: str
    outcome: Literal["success", "error"]


class FeedbackTrace(BaseModel):
    mode: Literal["standard", "plan", "goal", "unknown"]
    outcome: Literal["completed", "blocked", "failed", "interrupted", "unknown"]
    tool_calls: int
    tool_errors: int
    delegated_tasks: int
    tool_outcomes: list[FeedbackToolTrace] = Field(default_factory=list)


class RedactedFeedback(BaseModel):
    category: FeedbackCategory
    trace: FeedbackTrace


class RedactedFeedbackPage(BaseModel):
    items: list[RedactedFeedback]
    next_cursor: int | None
