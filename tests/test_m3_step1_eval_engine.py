"""M3 Step 1 verification: Canary decryption, deepseek-v4.1-flash pricing, bootstrap CI, attribution, and G1/G2 runner."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMToolCall, LLMUsage
from eval.build_subset import (
    DEFAULT_CANARY,
    build_synthetic_academic_fixture,
    decrypt_record,
    encrypt_canary_string,
)
from eval.pricing import compute_eval_cost
from eval.runner import redact_summary_for_git, run_eval_ablation
from eval.scoring import (
    classify_outcome,
    exact_match,
    paired_bootstrap_ci,
)


class _AblationMockModel:
    """Simulates G1 missing a doc on syn_01 while G2 retrieves it via kb_search."""

    def __init__(self) -> None:
        self.model_id = "deepseek-v4.1-flash"
        self.context_window = 128000
        self.call_count = 0

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> AsyncIterator[LLMDelta]:
        self.call_count += 1
        tool_names = {t["function"]["name"] for t in (tools or [])}
        is_g2 = "kb_search" in tool_names
        has_tool_result = any(m.get("role") == "tool" for m in messages)
        user_q = next((m["content"] for m in messages if m.get("role") == "user"), "")

        if not has_tool_result:
            if is_g2:
                res = LLMResult(
                    content="Searching via Hybrid RAG.",
                    tool_calls=[
                        LLMToolCall(
                            id=f"c_kb_{self.call_count}",
                            name="kb_search",
                            arguments=json.dumps({"query": user_q[:80], "top_k": 3}),
                        )
                    ],
                    finish_reason="tool_calls",
                    usage=LLMUsage(prompt_tokens=1000, completion_tokens=40, cached_tokens=700, total_tokens=1040),
                )
            else:
                res = LLMResult(
                    content="Searching via grep.",
                    tool_calls=[
                        LLMToolCall(
                            id=f"c_grep_{self.call_count}",
                            name="grep",
                            arguments=json.dumps({"pattern": "Helios-KV|Aegis-Exec|Prism-RAG|Chronos-Log", "path": ".parsed"}),
                        )
                    ],
                    finish_reason="tool_calls",
                    usage=LLMUsage(prompt_tokens=1000, completion_tokens=40, cached_tokens=700, total_tokens=1040),
                )
        else:
            # Make G1 intentionally miss syn_01 (unretrieved_gold / wrong) so we exercise g2_win & attribution.
            if "Helios-KV study" in user_q and not is_g2:
                ans = "The prefix cache hit ratio is 68.0% and 410ms."
            elif "Helios-KV study" in user_q:
                ans = "91.4% and 195ms (from .parsed/doc_sys01.md)."
            elif "Aegis-Exec" in user_q:
                ans = "38ms (from .parsed/doc_sys04.md)."
            elif "Chronos-Log" in user_q:
                ans = "64.7% and 100% (from .parsed/doc_bg04.md and .parsed/doc_sys02.md)."
            else:
                ans = "92.8% and 4.1 (from .parsed/doc_sys03.md)."
            res = LLMResult(
                content=ans,
                finish_reason="stop",
                usage=LLMUsage(prompt_tokens=1600, completion_tokens=30, cached_tokens=1000, total_tokens=1630),
            )

        yield LLMDelta(content_delta=res.content)
        yield LLMDelta(finish_reason=res.finish_reason, result=res)

    async def complete(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int = 2048,
        overrides: dict[str, Any] | None = None,
    ) -> LLMResult:
        user_blob = messages[-1]["content"]
        # Deterministic mock judge: check gold_answer substring presence.
        gold_line = next(l for l in user_blob.splitlines() if l.startswith("Gold Answer:"))
        pred_line = next(l for l in user_blob.splitlines() if l.startswith("Model Final Answer:"))
        gold = gold_line.split(":", 1)[1].strip()
        pred = pred_line.split(":", 1)[1].strip()
        ok = exact_match(pred, gold)
        return LLMResult(content=json.dumps({"correct": ok, "reason": "Mock judge verdict"}))


def test_canary_xor_roundtrip_and_pricing() -> None:
    sample = {
        "query_id": "q_101",
        "query": encrypt_canary_string("What year was Reverie built?"),
        "answer": encrypt_canary_string("2026"),
        "gold_docs": [{"docid": "d1", "text": encrypt_canary_string("Reverie was built in 2026.")}],
    }
    dec = decrypt_record(sample, password=DEFAULT_CANARY)
    assert dec["query_id"] == "q_101"
    assert dec["query"] == "What year was Reverie built?"
    assert dec["answer"] == "2026"
    assert dec["gold_docs"][0]["docid"] == "d1"
    assert dec["gold_docs"][0]["text"] == "Reverie was built in 2026."

    # Verify exact deepseek-v4.1-flash off-peak pricing (0.02 cached, 1.00 uncached, 4.00 output CNY/1M).
    cny, usd, rate = compute_eval_cost(
        "deepseek-v4.1-flash",
        prompt_tokens=2_000_000,
        cached_tokens=1_000_000,
        completion_tokens=500_000,
    )
    # 1M * 0.02 + 1M * 1.00 + 0.5M * 4.00 = 0.02 + 1.00 + 2.00 = 3.02 CNY
    assert cny == pytest.approx(3.02, rel=1e-6)
    assert usd == pytest.approx(3.02 / 7.2, rel=1e-5)
    assert rate.currency == "CNY"


def test_paired_bootstrap_ci_and_outcomes() -> None:
    ci = paired_bootstrap_ci([0, 0, 1, 1, 0, 1], [1, 1, 1, 1, 1, 1], n_resamples=10_000, seed=42)
    assert ci["n_resamples"] == 10_000
    assert ci["g1_mean"] == pytest.approx(0.5, rel=1e-4)
    assert ci["g2_mean"] == pytest.approx(1.0, rel=1e-4)
    assert ci["delta_mean"] == pytest.approx(0.5, rel=1e-4)
    assert ci["delta_ci_low"] <= ci["delta_mean"] <= ci["delta_ci_high"]
    assert classify_outcome(False, True) == "g2_win"
    assert classify_outcome(True, False) == "g2_loss"


async def test_deterministic_ablation_runner_resume_and_redaction(tmp_path: Path) -> None:
    ds_dir = tmp_path / "fixture"
    manifest = build_synthetic_academic_fixture(ds_dir)
    assert manifest["num_tasks"] == 4
    assert manifest["num_docs"] == 12
    assert len(manifest["corpus_sha256"]) == 64

    run_dir = tmp_path / "run_001"
    redacted_out = tmp_path / "redacted_summary.json"
    model = _AblationMockModel()

    summary = await run_eval_ablation(
        dataset_dir=ds_dir,
        run_dir=run_dir,
        run_id="syn-mock-001",
        model=model,
        judge_model=model,
        max_steps=4,
        concurrency=2,
        resume=True,
        n_bootstrap=2000,
        redacted_summary_out=redacted_out,
    )
    assert summary["runtime_mode"] == "deterministic"
    assert summary["arms"]["g2"]["accuracy"] == 1.0
    assert summary["arms"]["g1"]["accuracy"] == 0.75
    assert summary["outcome_counts"]["g2_win"] == 1
    assert summary["arms"]["g2"]["total_cost_cny"] > 0
    assert (run_dir / "trajectories" / "syn_01.json").exists()

    # Resume must skip all already-completed tasks with 0 new model calls!
    calls_before_resume = model.call_count
    await run_eval_ablation(
        dataset_dir=ds_dir,
        run_dir=run_dir,
        run_id="syn-mock-001",
        model=model,
        judge_model=model,
        resume=True,
        n_bootstrap=1000,
    )
    assert model.call_count == calls_before_resume

    # Redacted summary must strip plaintext queries and gold answers for Canary compliance.
    redacted = json.loads(redacted_out.read_text(encoding="utf-8"))
    assert redacted["redacted"] is True
    assert all("query" not in t and "gold_answer" not in t for t in redacted["tasks"])
    assert "91.4% and 195ms" not in redacted_out.read_text(encoding="utf-8")
