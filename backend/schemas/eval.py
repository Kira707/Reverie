"""Eval Dashboard API schemas aligned with docs/frontend_architecture.md Section 4.5."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.schemas.sessions import SessionEventOut


class EvalEnvStampOut(BaseModel):
    mode: str = "deterministic"
    model_id: str = ""
    system_prompt_sha256: str = ""
    tools_sha256: str = ""
    corpus_sha256: str = ""
    combined_hash: str = ""


class EvalPricingOut(BaseModel):
    model_pattern: str = ""
    currency: str = "CNY"
    input_per_1m_cny: float = 0.0
    cached_input_per_1m_cny: float = 0.0
    output_per_1m_cny: float = 0.0
    cny_per_usd: float = 7.2


class EvalArmMetricsOut(BaseModel):
    accuracy: float = 0.0
    em_accuracy: float = 0.0
    gold_doc_recall: float = 0.0
    avg_steps: float = 0.0
    avg_latency_ms: float = 0.0
    avg_tokens: float = 0.0
    cache_hit_rate: float = 0.0
    avg_cost_cny: float = 0.0
    avg_cost_usd: float = 0.0
    total_cost_cny: float = 0.0
    total_cost_usd: float = 0.0


class EvalBootstrapCIOut(BaseModel):
    g1_mean: float = 0.0
    g1_ci_low: float = 0.0
    g1_ci_high: float = 0.0
    g2_mean: float = 0.0
    g2_ci_low: float = 0.0
    g2_ci_high: float = 0.0
    delta_mean: float = 0.0
    delta_ci_low: float = 0.0
    delta_ci_high: float = 0.0
    p_value: float = 1.0
    n_resamples: int = 10_000


class EvalMetricComparisonOut(EvalBootstrapCIOut):
    metric: str
    label: str
    unit: str = "ratio"


class EvalFailureBucketOut(BaseModel):
    unretrieved_gold: int = 0
    reasoning_error: int = 0
    step_exhausted: int = 0
    total_failed: int = 0


class EvalArmTaskSummaryOut(BaseModel):
    final_answer: str = ""
    em_correct: bool = False
    judge_correct: bool = False
    judge_reason: str = ""
    correct: bool = False
    gold_recalled: bool = False
    gold_recall_ratio: float = 0.0
    retrieved_doc_ids: list[str] = Field(default_factory=list)
    failure_category: Literal["none", "unretrieved_gold", "reasoning_error", "step_exhausted"] = "none"
    stop_reason: str = "stop"
    steps: int = 0
    latency_ms: int = 0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_cny: float = 0.0
    cost_usd: float = 0.0


class EvalTaskRowOut(BaseModel):
    task_id: str
    query: str = ""
    gold_answer: str = ""
    gold_doc_ids: list[str] = Field(default_factory=list)
    outcome_tag: Literal["g2_win", "g2_loss", "both_correct", "both_wrong"] = "both_wrong"
    g1: EvalArmTaskSummaryOut
    g2: EvalArmTaskSummaryOut


class EvalRunListItemOut(BaseModel):
    run_id: str
    created_at: str
    dataset: str
    model_id: str
    runtime_mode: str = "deterministic"
    num_tasks: int
    num_docs: int
    canary_protected: bool = False
    redacted: bool = False
    has_trajectories: bool = False
    env_stamp_hash: str = ""
    g1_accuracy: float = 0.0
    g2_accuracy: float = 0.0
    accuracy_delta: float = 0.0
    g1_gold_recall: float = 0.0
    g2_gold_recall: float = 0.0
    total_cost_cny: float = 0.0
    total_cost_usd: float = 0.0


class EvalRunDetailOut(BaseModel):
    run_id: str
    created_at: str
    dataset: str
    canary_protected: bool = False
    redacted: bool = False
    has_trajectories: bool = False
    num_tasks: int
    num_docs: int
    model_id: str
    runtime_mode: str = "deterministic"
    env_stamp: EvalEnvStampOut
    pricing: EvalPricingOut
    arms: dict[str, EvalArmMetricsOut]
    paired_bootstrap_accuracy: EvalBootstrapCIOut
    metric_comparisons: list[EvalMetricComparisonOut]
    failure_attribution: dict[str, EvalFailureBucketOut]
    outcome_counts: dict[str, int]
    tasks: list[EvalTaskRowOut]


class EvalTaskTrajectoryOut(BaseModel):
    run_id: str
    task_id: str
    task_summary: EvalTaskRowOut
    env_stamps: dict[str, Any] = Field(default_factory=dict)
    g1_events: list[SessionEventOut] = Field(default_factory=list)
    g2_events: list[SessionEventOut] = Field(default_factory=list)
