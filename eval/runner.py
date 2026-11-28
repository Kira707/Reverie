"""Deterministic single-variable ablation runner (G1: glob+grep+read vs G2: +kb_search).

Drives ``reverie_runtime`` directly in ``RuntimeMode.DETERMINISTIC`` (zero mid-turn compaction,
static time lock, verified EnvStamp) with concurrency control and ``--resume`` checkpointing.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from backend.reverie_runtime.context import RuntimeContext, RuntimeMode
from backend.reverie_runtime.events import (
    ASSISTANT_MESSAGE,
    LLM_USAGE,
    STEP_START,
    TURN_END,
    SessionEvent,
)
from backend.reverie_runtime.llm import OpenAICompatibleAdapter
from backend.reverie_runtime.loop import HookBus, make_l3_artifact_offload_hook, run_turn
from backend.reverie_runtime.protocols import ModelAdapter, RetrievedChunk
from backend.reverie_runtime.session import MemoryEventStore
from backend.reverie_runtime.tools import ToolRegistry
from backend.reverie_runtime.tools.builtin.fs import HANDLERS as FS_HANDLERS
from backend.reverie_runtime.tools.builtin.rag_search import HANDLERS as RAG_HANDLERS
from backend.services.rag_service import (
    LexicalRerankClient,
    _make_snippet,
    chunk_parsed_markdown,
)
from eval.pricing import compute_eval_cost
from eval.scoring import (
    classify_failure,
    classify_outcome,
    compute_gold_recall,
    exact_match,
    extract_retrieved_doc_ids,
    judge_answer,
    paired_bootstrap_ci,
)

_TOOLS_DIR = Path(__file__).resolve().parent.parent / "backend" / "reverie_runtime" / "data" / "tools"
_STATIC_EVAL_SYSTEM_PROMPT = """You are Reverie running in DETERMINISTIC benchmark evaluation mode.
Your task is to answer the user's factual question accurately using ONLY documents inside `.parsed/`.

Rules:
1. Never guess from memory; verify every fact directly against files in `.parsed/`.
2. Use the available search and file reading tools efficiently (target 2-6 focused tool calls; avoid redundant searches).
3. As soon as you have verified the answer or are nearing the step budget, stop calling tools and immediately emit a concise, direct final answer stating the exact requested entity, number, or fact and citing the supporting `.parsed/doc_*.md` filename(s)."""


_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]")


def _fast_tokenize(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN_RE.findall(text)]


@dataclass(slots=True)
class _IndexedChunk:
    chunk_id: str
    doc_name: str
    parsed_path: str
    page_no: int | None
    start_line: int
    end_line: int
    content: str


class InMemoryHybridRetriever:
    """Fast vectorized Hybrid RAG retriever (NumPy float32 cosine + inverted-index BM25 + RRF + rerank)."""

    def __init__(
        self,
        chunks: list[_IndexedChunk],
        matrix: np.ndarray,
        inverted: dict[str, list[tuple[int, int]]],
        dim: int,
    ) -> None:
        self._chunks = chunks
        self._matrix = matrix
        self._inverted = inverted
        self._dim = dim
        self._reranker = LexicalRerankClient()

    @staticmethod
    def _hash_tokens_to_vec(tokens: list[str], dim: int) -> np.ndarray:
        vec = np.zeros(dim, dtype=np.float32)
        if not tokens:
            return vec
        counts = Counter(tokens)
        for tok, cnt in counts.items():
            digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=6).digest()
            idx = int.from_bytes(digest[:4], "big") % dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign * (1.0 + np.log1p(cnt))
        norm = float(np.linalg.norm(vec))
        if norm > 0.0:
            vec /= norm
        return vec

    @classmethod
    def _build_sync(cls, workspace_root: Path, dim: int = 256) -> InMemoryHybridRetriever:
        parsed_dir = workspace_root / ".parsed"
        indexed: list[_IndexedChunk] = []
        vectors: list[np.ndarray] = []
        inverted: dict[str, list[tuple[int, int]]] = defaultdict(list)

        for fp in sorted(parsed_dir.glob("*.md"), key=lambda p: p.name):
            rel = f".parsed/{fp.name}"
            md_text = fp.read_text(encoding="utf-8", errors="replace")
            for ch in chunk_parsed_markdown(md_text, doc_name=fp.name, parsed_path=rel, max_chars=1800, overlap_lines=1):
                c_idx = len(indexed)
                indexed.append(
                    _IndexedChunk(
                        chunk_id=f"chunk_{c_idx:06d}",
                        doc_name=ch.doc_name,
                        parsed_path=ch.parsed_path,
                        page_no=ch.page_no,
                        start_line=ch.start_line,
                        end_line=ch.end_line,
                        content=ch.content,
                    )
                )
                toks = _fast_tokenize(ch.content)
                vectors.append(cls._hash_tokens_to_vec(toks, dim))
                for tok, tf in Counter(toks).items():
                    inverted[tok].append((c_idx, tf))

        matrix = np.vstack(vectors) if vectors else np.zeros((0, dim), dtype=np.float32)
        return cls(indexed, matrix, dict(inverted), dim)

    @classmethod
    async def from_workspace(cls, workspace_root: Path) -> InMemoryHybridRetriever:
        return await asyncio.to_thread(cls._build_sync, workspace_root)

    def _search_sync(self, query: str, top_k: int) -> list[dict[str, Any]]:
        n_chunks = len(self._chunks)
        if n_chunks == 0:
            return []
        candidate_k = min(n_chunks, max(24, top_k * 4))
        q_toks = _fast_tokenize(query)
        q_vec = self._hash_tokens_to_vec(q_toks, self._dim)

        # 1. Vectorized cosine similarity via BLAS matrix-vector product (~1-2ms for 50k chunks).
        vec_scores = self._matrix @ q_vec
        if candidate_k < n_chunks:
            top_v_idx = np.argpartition(vec_scores, -candidate_k)[-candidate_k:]
            top_v_idx = top_v_idx[np.argsort(-vec_scores[top_v_idx])]
        else:
            top_v_idx = np.argsort(-vec_scores)

        # 2. Inverted-index BM25-like sparse scoring over posting lists only.
        fts_accum: dict[int, float] = defaultdict(float)
        unique_q = set(q_toks)
        for tok in unique_q:
            postings = self._inverted.get(tok)
            if not postings:
                continue
            idf = float(np.log1p((n_chunks - len(postings) + 0.5) / (len(postings) + 0.5)))
            for c_idx, tf in postings:
                fts_accum[c_idx] += idf * (tf / (tf + 1.5))

        top_f_items = sorted(fts_accum.items(), key=lambda x: -x[1])[:candidate_k]

        # 3. Reciprocal Rank Fusion (k=60).
        merged: dict[int, dict[str, Any]] = {}
        for rank, c_idx_np in enumerate(top_v_idx, start=1):
            c_idx = int(c_idx_np)
            vs = float(max(0.0, vec_scores[c_idx]))
            e = merged.setdefault(c_idx, {"c": self._chunks[c_idx], "v": 0.0, "f": 0.0, "rrf": 0.0})
            e["v"] = vs
            e["rrf"] += 1.0 / (60.0 + rank)
        for rank, (c_idx, fs) in enumerate(top_f_items, start=1):
            e = merged.setdefault(c_idx, {"c": self._chunks[c_idx], "v": 0.0, "f": 0.0, "rrf": 0.0})
            e["f"] = float(fs)
            e["rrf"] += 1.0 / (60.0 + rank)

        return sorted(merged.values(), key=lambda x: -x["rrf"])[:candidate_k]

    async def search(self, project_id: str, query: str, top_k: int = 6) -> list[RetrievedChunk]:
        fused = await asyncio.to_thread(self._search_sync, query, top_k)
        if not fused:
            return []

        reranked = await self._reranker.rerank(
            query, [x["c"].content for x in fused], top_n=top_k
        )
        results: list[RetrievedChunk] = []
        for idx, rr_score in reranked:
            item = fused[idx]
            c: _IndexedChunk = item["c"]
            results.append(
                RetrievedChunk(
                    chunk_id=c.chunk_id,
                    doc_name=c.doc_name,
                    page_no=c.page_no,
                    content=c.content,
                    score=rr_score,
                    parsed_path=c.parsed_path,
                    start_line=c.start_line,
                    end_line=c.end_line,
                    snippet=_make_snippet(c.content, query),
                    vector_score=float(item["v"]),
                    fts_score=float(item["f"]),
                    rrf_score=float(item["rrf"]),
                    rerank_score=float(rr_score),
                )
            )
        return results


def build_arm_registry(arm: str) -> ToolRegistry:
    """G1 = glob + grep + read; G2 = glob + grep + kb_search + read (single-variable ablation)."""
    handlers = {
        "read": FS_HANDLERS["read"],
        "glob": FS_HANDLERS["glob"],
        "grep": FS_HANDLERS["grep"],
    }
    if arm == "g2":
        handlers["kb_search"] = RAG_HANDLERS["kb_search"]
    reg = ToolRegistry()
    reg.load_contracts_and_bind(_TOOLS_DIR, handlers, module="eval", strict_all_contracts=False)
    return reg


async def _run_single_arm(
    *,
    arm: str,
    task: dict[str, Any],
    workspace_root: Path,
    model: ModelAdapter,
    judge_model: ModelAdapter | None,
    retriever: InMemoryHybridRetriever | None,
    corpus_sha256: str,
    max_steps: int,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    store = MemoryEventStore()
    registry = build_arm_registry(arm)
    hooks = HookBus()
    hooks.on_post_tool(make_l3_artifact_offload_hook())

    ctx = RuntimeContext(
        session_id=f"{task['task_id']}_{arm}",
        project_id="eval_corpus",
        workspace_root=workspace_root,
        store=store,
        model=model,
        tools=registry,
        system_prompt=_STATIC_EVAL_SYSTEM_PROMPT,
        execution_mode="standard",
        runtime_mode=RuntimeMode.DETERMINISTIC,
        max_steps=max_steps,
        model_overrides={"temperature": 0.0},
        retriever=retriever if arm == "g2" else None,
        hooks=hooks,
        corpus_fingerprint=corpus_sha256,
        metadata={"auto_compact": False},
    )
    stamp = ctx.compute_env_stamp()
    t0 = time.monotonic()
    events: list[SessionEvent] = [ev async for ev in run_turn(ctx, task["query"])]
    latency_ms = int((time.monotonic() - t0) * 1000)

    final_answer = ""
    steps = 0
    prompt_t = cached_t = completion_t = 0
    stop_reason = "stop"
    for ev in events:
        if ev.type == STEP_START:
            steps += 1
        elif ev.type == ASSISTANT_MESSAGE:
            content = str(ev.data.get("content") or "").strip()
            if content:
                final_answer = content
        elif ev.type == LLM_USAGE:
            prompt_t += int(ev.data.get("prompt_tokens") or 0)
            cached_t += int(ev.data.get("cached_tokens") or 0)
            completion_t += int(ev.data.get("completion_tokens") or 0)
        elif ev.type == TURN_END:
            stop_reason = str(ev.data.get("stop_reason") or "stop")

    cost_cny, cost_usd, _ = compute_eval_cost(
        model.model_id,
        prompt_tokens=prompt_t,
        cached_tokens=cached_t,
        completion_tokens=completion_t,
    )
    em_ok = exact_match(final_answer, task["gold_answer"])
    judge_ok, judge_reason = await judge_answer(
        judge_model,
        query=task["query"],
        gold_answer=task["gold_answer"],
        prediction=final_answer,
    )
    correct = judge_ok if judge_model is not None else em_ok

    retrieved_ids = extract_retrieved_doc_ids(events)
    gold_recalled, gold_recall_ratio = compute_gold_recall(
        retrieved_ids, task.get("gold_doc_ids") or []
    )
    failure_cat = classify_failure(
        correct=correct,
        gold_recalled=gold_recalled,
        stop_reason=stop_reason,
        events=events,
    )

    arm_summary = {
        "final_answer": final_answer,
        "em_correct": em_ok,
        "judge_correct": judge_ok,
        "judge_reason": judge_reason,
        "correct": correct,
        "gold_recalled": gold_recalled,
        "gold_recall_ratio": gold_recall_ratio,
        "retrieved_doc_ids": retrieved_ids,
        "failure_category": failure_cat,
        "stop_reason": stop_reason,
        "steps": steps,
        "latency_ms": latency_ms,
        "prompt_tokens": prompt_t,
        "cached_tokens": cached_t,
        "completion_tokens": completion_t,
        "total_tokens": prompt_t + completion_t,
        "cost_cny": cost_cny,
        "cost_usd": cost_usd,
    }
    stamp_dict = {
        "mode": stamp.mode,
        "model_id": stamp.model_id,
        "system_prompt_sha256": stamp.system_prompt_sha256,
        "tools_sha256": stamp.tools_sha256,
        "corpus_sha256": stamp.corpus_sha256,
        "combined_hash": stamp.combined_hash(),
    }
    return arm_summary, [e.to_dict() for e in events], stamp_dict


def _aggregate_arm_metrics(task_rows: list[dict[str, Any]], arm: str) -> dict[str, Any]:
    n = len(task_rows)
    if n == 0:
        return {
            "accuracy": 0.0,
            "em_accuracy": 0.0,
            "gold_doc_recall": 0.0,
            "avg_steps": 0.0,
            "avg_latency_ms": 0.0,
            "avg_tokens": 0.0,
            "cache_hit_rate": 0.0,
            "avg_cost_cny": 0.0,
            "avg_cost_usd": 0.0,
            "total_cost_cny": 0.0,
            "total_cost_usd": 0.0,
        }
    arms = [r[arm] for r in task_rows]
    total_prompt = sum(a["prompt_tokens"] for a in arms)
    total_cached = sum(a["cached_tokens"] for a in arms)
    total_cny = sum(a["cost_cny"] for a in arms)
    total_usd = sum(a["cost_usd"] for a in arms)
    return {
        "accuracy": round(sum(1.0 for a in arms if a["correct"]) / n, 6),
        "em_accuracy": round(sum(1.0 for a in arms if a["em_correct"]) / n, 6),
        "gold_doc_recall": round(sum(1.0 for a in arms if a["gold_recalled"]) / n, 6),
        "avg_steps": round(sum(a["steps"] for a in arms) / n, 4),
        "avg_latency_ms": round(sum(a["latency_ms"] for a in arms) / n, 2),
        "avg_tokens": round(sum(a["total_tokens"] for a in arms) / n, 2),
        "cache_hit_rate": round((total_cached / total_prompt) if total_prompt > 0 else 0.0, 6),
        "avg_cost_cny": round(total_cny / n, 6),
        "avg_cost_usd": round(total_usd / n, 6),
        "total_cost_cny": round(total_cny, 6),
        "total_cost_usd": round(total_usd, 6),
    }


def _aggregate_failures(task_rows: list[dict[str, Any]], arm: str) -> dict[str, int]:
    counts = {"unretrieved_gold": 0, "reasoning_error": 0, "step_exhausted": 0, "total_failed": 0}
    for row in task_rows:
        cat = row[arm]["failure_category"]
        if cat in counts:
            counts[cat] += 1
            counts["total_failed"] += 1
    return counts


def redact_summary_for_git(summary: dict[str, Any]) -> dict[str, Any]:
    """Strip canary-protected question texts, gold answers, and model answers for Git-safe reporting."""
    redacted = json.loads(json.dumps(summary))
    redacted["redacted"] = True
    redacted["canary_compliance_note"] = (
        "All plaintext BrowseComp-Plus prompts, gold answers, and trajectories are redacted "
        "in compliance with the official Canary anti-leakage policy."
    )
    redacted_tasks: list[dict[str, Any]] = []
    for t in redacted.get("tasks") or []:
        t_clean = {
            "task_id": t["task_id"],
            "outcome_tag": t["outcome_tag"],
            "g1": {
                k: v
                for k, v in t["g1"].items()
                if k not in ("final_answer", "judge_reason", "retrieved_doc_ids")
            },
            "g2": {
                k: v
                for k, v in t["g2"].items()
                if k not in ("final_answer", "judge_reason", "retrieved_doc_ids")
            },
        }
        redacted_tasks.append(t_clean)
    redacted["tasks"] = redacted_tasks
    return redacted


async def run_eval_ablation(
    *,
    dataset_dir: Path,
    run_dir: Path,
    run_id: str,
    model: ModelAdapter,
    judge_model: ModelAdapter | None = None,
    max_steps: int = 8,
    concurrency: int = 2,
    resume: bool = True,
    limit: int | None = None,
    n_bootstrap: int = 10_000,
    redacted_summary_out: Path | None = None,
) -> dict[str, Any]:
    manifest = json.loads((dataset_dir / "manifest.json").read_text(encoding="utf-8"))
    workspace_root = dataset_dir / "workspace"
    tasks = [
        json.loads(line)
        for line in (dataset_dir / "tasks.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if limit is not None:
        tasks = tasks[:limit]

    run_dir.mkdir(parents=True, exist_ok=True)
    traj_dir = run_dir / "trajectories"
    traj_dir.mkdir(parents=True, exist_ok=True)

    retriever = await InMemoryHybridRetriever.from_workspace(workspace_root)
    sem = asyncio.Semaphore(max(1, concurrency))
    completed_tasks: dict[str, dict[str, Any]] = {}
    stamps_holder: dict[str, dict[str, Any]] = {}

    async def _process_one(task: dict[str, Any]) -> None:
        tid = str(task["task_id"])
        traj_path = traj_dir / f"{tid}.json"
        if resume and traj_path.exists():
            cached = json.loads(traj_path.read_text(encoding="utf-8"))
            completed_tasks[tid] = cached["task_summary"]
            if cached.get("env_stamps"):
                stamps_holder.update(cached["env_stamps"])
            return

        async with sem:
            async def _run_with_retry(arm_name: str, ret: InMemoryHybridRetriever | None):
                last_exc: Exception | None = None
                for attempt in range(2):
                    try:
                        return await _run_single_arm(
                            arm=arm_name,
                            task=task,
                            workspace_root=workspace_root,
                            model=model,
                            judge_model=judge_model,
                            retriever=ret,
                            corpus_sha256=manifest["corpus_sha256"],
                            max_steps=max_steps,
                        )
                    except Exception as exc:
                        last_exc = exc
                        if attempt == 0:
                            await asyncio.sleep(2.0)
                raise last_exc  # type: ignore[misc]

            g1_sum, g1_evs, g1_stamp = await _run_with_retry("g1", None)
            g2_sum, g2_evs, g2_stamp = await _run_with_retry("g2", retriever)

        task_summary = {
            "task_id": tid,
            "query": task["query"],
            "gold_answer": task["gold_answer"],
            "gold_doc_ids": task.get("gold_doc_ids") or [],
            "outcome_tag": classify_outcome(g1_sum["correct"], g2_sum["correct"]),
            "g1": g1_sum,
            "g2": g2_sum,
        }
        stamps = {"g1": g1_stamp, "g2": g2_stamp}
        stamps_holder.update(stamps)
        completed_tasks[tid] = task_summary
        traj_path.write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "task_id": tid,
                    "task_summary": task_summary,
                    "env_stamps": stamps,
                    "g1_events": g1_evs,
                    "g2_events": g2_evs,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        print(
            f"[eval] {len(completed_tasks)}/{len(tasks)} {tid} | "
            f"g1={'OK' if g1_sum['correct'] else g1_sum['failure_category']} ({g1_sum['steps']}s) | "
            f"g2={'OK' if g2_sum['correct'] else g2_sum['failure_category']} ({g2_sum['steps']}s)",
            flush=True,
        )

    await asyncio.gather(*(_process_one(t) for t in tasks))
    ordered_tasks = [completed_tasks[str(t["task_id"])] for t in tasks]

    g1_agg = _aggregate_arm_metrics(ordered_tasks, "g1")
    g2_agg = _aggregate_arm_metrics(ordered_tasks, "g2")

    acc_ci = paired_bootstrap_ci(
        [1.0 if r["g1"]["correct"] else 0.0 for r in ordered_tasks],
        [1.0 if r["g2"]["correct"] else 0.0 for r in ordered_tasks],
        n_resamples=n_bootstrap,
    )
    recall_ci = paired_bootstrap_ci(
        [1.0 if r["g1"]["gold_recalled"] else 0.0 for r in ordered_tasks],
        [1.0 if r["g2"]["gold_recalled"] else 0.0 for r in ordered_tasks],
        n_resamples=n_bootstrap,
    )
    steps_ci = paired_bootstrap_ci(
        [float(r["g1"]["steps"]) for r in ordered_tasks],
        [float(r["g2"]["steps"]) for r in ordered_tasks],
        n_resamples=n_bootstrap,
    )
    latency_ci = paired_bootstrap_ci(
        [float(r["g1"]["latency_ms"]) for r in ordered_tasks],
        [float(r["g2"]["latency_ms"]) for r in ordered_tasks],
        n_resamples=n_bootstrap,
    )

    _, _, pricing_rate = compute_eval_cost(
        model.model_id, prompt_tokens=0, cached_tokens=0, completion_tokens=0
    )

    primary_stamp = stamps_holder.get("g2") or stamps_holder.get("g1") or {}
    summary: dict[str, Any] = {
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "dataset": manifest["dataset"],
        "canary_protected": bool(manifest.get("canary_protected", False)),
        "redacted": False,
        "num_tasks": len(ordered_tasks),
        "num_docs": manifest["num_docs"],
        "model_id": model.model_id,
        "runtime_mode": RuntimeMode.DETERMINISTIC.value,
        "env_stamp": primary_stamp,
        "arm_env_stamps": stamps_holder,
        "pricing": pricing_rate.to_dict(),
        "arms": {"g1": g1_agg, "g2": g2_agg},
        "paired_bootstrap_accuracy": acc_ci,
        "metric_comparisons": [
            {"metric": "accuracy", "label": "Accuracy", "unit": "ratio", **acc_ci},
            {"metric": "gold_doc_recall", "label": "Gold Doc Recall", "unit": "ratio", **recall_ci},
            {"metric": "avg_steps", "label": "Avg Tool Steps", "unit": "steps", **steps_ci},
            {"metric": "avg_latency_ms", "label": "Avg Latency (ms)", "unit": "ms", **latency_ci},
        ],
        "failure_attribution": {
            "g1": _aggregate_failures(ordered_tasks, "g1"),
            "g2": _aggregate_failures(ordered_tasks, "g2"),
        },
        "outcome_counts": {
            tag: sum(1 for r in ordered_tasks if r["outcome_tag"] == tag)
            for tag in ("g2_win", "g2_loss", "both_correct", "both_wrong")
        },
        "tasks": ordered_tasks,
    }

    (run_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    if redacted_summary_out is not None:
        redacted_summary_out.parent.mkdir(parents=True, exist_ok=True)
        redacted_payload = redact_summary_for_git(summary)
        if redacted_summary_out.name == "summary.json":
            redacted_payload["run_id"] = redacted_summary_out.parent.name
        redacted_summary_out.write_text(
            json.dumps(redacted_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return summary


def _load_env_file(path: Path) -> dict[str, str]:
    vals: dict[str, str] = {}
    if not path.exists():
        return vals
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def main() -> int:
    parser = argparse.ArgumentParser(description="Run deterministic G1 vs G2 Reverie benchmark ablation.")
    parser.add_argument("--dataset-dir", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--run-id", type=str, required=True)
    parser.add_argument("--model", type=str, default="deepseek-v4.1-flash")
    parser.add_argument(
        "--base-url",
        type=str,
        default="https://ark.cn-beijing.volces.com/api/coding/v3",
    )
    parser.add_argument("--env-file", type=Path, default=Path(".env.research"))
    parser.add_argument(
        "--api-key-var",
        type=str,
        default="ARK_API_KEY_1",
        help="Single env var or comma-separated list (e.g., ARK_API_KEY_1,ARK_API_KEY_2,ARK_API_KEY_3) for round-robin.",
    )
    parser.add_argument("--max-steps", type=int, default=12)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--no-resume", action="store_true")
    parser.add_argument("--no-judge", action="store_true")
    parser.add_argument("--redacted-summary-out", type=Path, default=None)
    args = parser.parse_args()

    env_vals = _load_env_file(args.env_file)
    key_vars = [v.strip() for v in args.api_key_var.split(",") if v.strip()]
    api_keys = [
        k for v in key_vars if (k := (os.environ.get(v) or env_vals.get(v) or "").strip())
    ]
    if not api_keys:
        raise SystemExit(f"Missing API key in env or {args.env_file} for variable(s) {key_vars}")

    if len(api_keys) == 1:
        adapter: Any = OpenAICompatibleAdapter(
            base_url=args.base_url,
            api_key=api_keys[0],
            model_id=args.model,
            default_overrides={"temperature": 0.0},
        )
    else:
        adapters = [
            OpenAICompatibleAdapter(
                base_url=args.base_url,
                api_key=k,
                model_id=args.model,
                default_overrides={"temperature": 0.0},
            )
            for k in api_keys
        ]

        class _RoundRobinAdapter:
            model_id = args.model
            context_window = adapters[0].context_window

            def __init__(self) -> None:
                self._idx = 0

            def _next(self) -> OpenAICompatibleAdapter:
                a = adapters[self._idx % len(adapters)]
                self._idx += 1
                return a

            def stream(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None, overrides: dict[str, Any] | None = None):
                return self._next().stream(messages, tools=tools, overrides=overrides)

            async def complete(self, messages: list[dict[str, Any]], max_tokens: int = 2048, overrides: dict[str, Any] | None = None):
                return await self._next().complete(messages, max_tokens=max_tokens, overrides=overrides)

        adapter = _RoundRobinAdapter()
    summary = asyncio.run(
        run_eval_ablation(
            dataset_dir=args.dataset_dir,
            run_dir=args.run_dir,
            run_id=args.run_id,
            model=adapter,
            judge_model=None if args.no_judge else adapter,
            max_steps=args.max_steps,
            concurrency=args.concurrency,
            resume=not args.no_resume,
            limit=args.limit,
            redacted_summary_out=args.redacted_summary_out,
        )
    )
    print(
        json.dumps(
            {
                "run_id": summary["run_id"],
                "num_tasks": summary["num_tasks"],
                "arms": summary["arms"],
                "paired_bootstrap_accuracy": summary["paired_bootstrap_accuracy"],
                "failure_attribution": summary["failure_attribution"],
                "outcome_counts": summary["outcome_counts"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
