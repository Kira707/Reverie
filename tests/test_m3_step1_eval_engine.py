"""M3 Step 1 verification: Canary decryption, deepseek-v4.1-flash pricing, bootstrap CI, attribution, and G1/G2 runner."""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from backend.reverie_runtime.llm import AnthropicCompatibleAdapter, OpenAICompatibleAdapter
from backend.reverie_runtime.events import CONFIG_SNAPSHOT, USER_MESSAGE
from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMToolCall, LLMUsage
from backend.reverie_runtime.tools import ToolRegistry
from eval import runner, scoring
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


async def test_judge_projects_unchanged_prompt_and_returns_verdict(monkeypatch):
    real_projection = scoring.derive_messages
    projected = []

    def derive(events):
        assert [event.type for event in events] == [CONFIG_SNAPSHOT, USER_MESSAGE]
        projected.append(real_projection(events))
        return projected[-1]

    class Judge:
        async def complete(self, messages, max_tokens, overrides):
            assert messages is projected[0]
            assert messages == [
                {"role": "system", "content": scoring.JUDGE_SYSTEM_PROMPT},
                {"role": "user", "content": "Question: Which planet?\nGold Answer: Mars\n"
                                            "Model Final Answer: The fourth planet.\nReturn JSON only."},
            ]
            assert max_tokens == 256 and overrides == {"temperature": 0.0}
            return LLMResult(content='{"correct": true, "reason": "Equivalent answer"}')

    monkeypatch.setattr(scoring, "derive_messages", derive)
    assert await scoring.judge_answer(
        Judge(), query="Which planet?", gold_answer="Mars", prediction="The fourth planet.",
    ) == (True, "Equivalent answer")
    assert len(projected) == 1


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
    workspace = ds_dir / "workspace"
    (workspace / ".parsed" / "large.txt").write_text("Helios-KV " + "x" * 9000, encoding="utf-8")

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
    trajectory = run_dir / "trajectories" / "syn_01.json"
    checkpoint = json.loads(trajectory.read_bytes())
    saved_manifest = (run_dir / "run_manifest.json").read_bytes()
    experiment = json.loads(saved_manifest)
    assert experiment["experiment"]["version"] == 1
    assert experiment["experiment_fingerprint"] == checkpoint["experiment_fingerprint"]
    first_task = (ds_dir / "tasks.jsonl").read_bytes().splitlines()[0]
    assert checkpoint["task_sha256"] == hashlib.sha256(first_task).hexdigest()
    assert any(
        len(event["data"]["content"].encode("utf-8")) > 8192
        for event in checkpoint["g1_events"] if event["type"] == "tool/result"
    )
    assert not (workspace / ".artifacts").exists()

    # Resume must skip all already-completed tasks with 0 new model calls!
    calls_before_resume = model.call_count
    await run_eval_ablation(
        dataset_dir=ds_dir,
        run_dir=run_dir,
        run_id="syn-mock-001",
        model=model,
        judge_model=model,
        max_steps=4,
        resume=True,
        n_bootstrap=1000,
    )
    assert model.call_count == calls_before_resume
    assert (run_dir / "run_manifest.json").read_bytes() == saved_manifest

    # An interrupted run with a valid missing checkpoint reruns just that task.
    trajectory.unlink()
    await run_eval_ablation(
        dataset_dir=ds_dir, run_dir=run_dir, run_id="syn-mock-001",
        model=model, judge_model=model, max_steps=4, n_bootstrap=1000,
    )
    assert model.call_count == calls_before_resume + 4
    assert json.loads(trajectory.read_bytes())["experiment_fingerprint"] == checkpoint["experiment_fingerprint"]

    # Redacted summary must strip plaintext queries and gold answers for Canary compliance.
    redacted = json.loads(redacted_out.read_text(encoding="utf-8"))
    assert redacted["redacted"] is True
    assert all("query" not in t and "gold_answer" not in t for t in redacted["tasks"])
    assert "91.4% and 195ms" not in redacted_out.read_text(encoding="utf-8")


@pytest.mark.parametrize(("change", "error"), [
    ("steps", "manifest experiment_fingerprint mismatch"),
    ("model", "manifest experiment_fingerprint mismatch"),
    ("endpoint", "manifest experiment_fingerprint mismatch"),
    ("system-prompt", "manifest experiment_fingerprint mismatch"),
    ("judge-prompt", "manifest experiment_fingerprint mismatch"),
    ("tools", "manifest experiment_fingerprint mismatch"),
    ("corpus", "manifest experiment_fingerprint mismatch"),
    ("tasks", "manifest experiment_fingerprint mismatch"),
    ("no-manifest", "without a run_manifest.json fingerprint"),
    ("no-fingerprint", "checkpoint experiment_fingerprint mismatch"),
    ("foreign-fingerprint", "checkpoint experiment_fingerprint mismatch"),
    ("task-digest", "checkpoint task digest or identity mismatch"),
    ("foreign-task", "checkpoint task digest or identity mismatch"),
])
async def test_eval_resume_rejects_mismatches_before_model_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str, error: str
) -> None:
    dataset = tmp_path / "dataset"
    run_dir = tmp_path / "run"
    build_synthetic_academic_fixture(dataset)
    model = _AblationMockModel()
    model.base_url = "https://first.example/v1"
    kwargs = dict(dataset_dir=dataset, run_dir=run_dir, run_id="resume-check", model=model,
                  judge_model=model, limit=2, max_steps=4, n_bootstrap=20)
    await run_eval_ablation(**kwargs)
    calls_before = model.call_count
    # Leave earlier work pending to verify global preflight precedes all model calls.
    trajectories = run_dir / "trajectories"
    (trajectories / "syn_01.json").unlink()
    checkpoint_path = trajectories / "syn_02.json"
    manifest_path = run_dir / "run_manifest.json"
    if change == "steps":
        kwargs["max_steps"] = 5
    elif change == "model":
        model.model_id = "other-model"
    elif change == "endpoint":
        model.base_url = "https://second.example/v1"
    elif change == "system-prompt":
        monkeypatch.setattr(runner, "_STATIC_EVAL_SYSTEM_PROMPT", "Changed system prompt")
    elif change == "judge-prompt":
        monkeypatch.setattr(scoring, "JUDGE_USER_PROMPT", "Changed judge prompt")
    elif change == "tools":
        original = runner.build_arm_registry

        def reversed_registry(arm: str) -> ToolRegistry:
            source = original(arm)
            registry = ToolRegistry()
            for schema in reversed(source.schemas()):
                name = schema["function"]["name"]
                registry.register(source.get_spec(name), source._handlers[name])
            return registry

        monkeypatch.setattr(runner, "build_arm_registry", reversed_registry)
    elif change == "corpus":
        path = next((dataset / "workspace" / ".parsed").glob("*.md"))
        path.write_bytes(path.read_bytes() + b"\nChanged corpus bytes.\n")
    elif change == "tasks":
        path = dataset / "tasks.jsonl"
        path.write_bytes(b" " + path.read_bytes())
    elif change == "no-manifest":
        manifest_path.unlink()
    else:
        checkpoint = json.loads(checkpoint_path.read_bytes())
        if change == "no-fingerprint":
            del checkpoint["experiment_fingerprint"]
        elif change == "foreign-fingerprint":
            checkpoint["experiment_fingerprint"] = "f" * 64
        elif change == "task-digest":
            checkpoint["task_sha256"] = "f" * 64
        else:
            checkpoint_path = trajectories / "foreign.json"
        checkpoint_path.write_text(json.dumps(checkpoint), encoding="utf-8")

    with pytest.raises(ValueError, match=error):
        await run_eval_ablation(**kwargs)
    assert model.call_count == calls_before
    assert not (trajectories / "syn_01.json").exists()


def test_eval_model_identity_normalizes_credentials_and_distinguishes_protocols() -> None:
    first = OpenAICompatibleAdapter(
        base_url="https://username:password@EXAMPLE.test:443/v1?key=query-secret#fragment",
        api_key="first-api-key", model_id="test-model",
    )
    second = OpenAICompatibleAdapter(
        base_url="https://example.test/v1/chat/completions", api_key="second-api-key", model_id="test-model",
    )
    anthropic = AnthropicCompatibleAdapter(
        base_url="https://example.test/v1", api_key="first-api-key", model_id="test-model",
    )
    identity = runner._model_identity(first)
    assert identity == runner._model_identity(second)
    assert identity["protocol"] != runner._model_identity(anthropic)["protocol"]
    for secret in ("username", "password", "query-secret", "fragment", "first-api-key"):
        assert secret not in json.dumps(identity)
