"""Proposal statuses and the status-only feedback safe to replay to the model."""

from typing import Literal

MemoryProposalStatus = Literal["queued", "duplicate", "cooldown", "disabled", "blocked_by_policy", "ungrounded"]

MEMORY_PROPOSAL_FEEDBACK: dict[MemoryProposalStatus, str] = {
    "queued": "[queued] The proposal is awaiting user review. Continue without submitting it again.",
    "duplicate": "[duplicate] This preference already has a proposal or memory entry. Do not resubmit it.",
    "cooldown": "[cooldown] This session recently submitted a proposal. Continue without retrying this turn.",
    "disabled": "[disabled] Memory proposals are disabled. Continue without retrying.",
    "blocked_by_policy": "[blocked_by_policy] This proposal is ineligible for memory review. Do not retry it.",
    "ungrounded": "[ungrounded] Recent direct user messages do not support this lasting preference. Continue without retrying.",
}
