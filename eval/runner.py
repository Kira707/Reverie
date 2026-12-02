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
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import numpy as np

from backend.reverie_runtime.context import RuntimeContext, RuntimeMode
from backend.reverie_runtime.events import (
    ASSISTANT_MESSAGE,
    LLM_USAGE,
    STEP_START,
    TURN_END,
    SessionEvent,
)
from backend.reverie_runtime.llm import AnthropicCompatibleAdapter, OpenAICompatibleAdapter
from backend.reverie_runtime.loop import HookBus, run_turn
from backend.reverie_runtime.protocols import ModelAdapter, RetrievedChunk
from backend.reverie_runtime.sandbox.workspace import contained_path
from backend.reverie_runtime.session import MemoryEventStore
from backend.reverie_runtime.tools import ToolRegistry
from backend.reverie_runtime.tools.builtin.fs import HANDLERS as FS_HANDLERS
from backend.reverie_runtime.tools.builtin.rag_search import HANDLERS as RAG_HANDLERS
from backend.services.rag_service import (
    LexicalRerankClient,
    _make_snippet,
    chunk_parsed_markdown,
)
from eval import scoring
from eval.canary_guard import require_private_output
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
_TASK_ID_RE = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_EXPERIMENT_FINGERPRINT_VERSION = 1
_EXECUTION_MODE = "standard"
_RUNTIME_MODE = RuntimeMode.DETERMINISTIC
_MODEL_OVERRIDES = {"temperature": 0.0}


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
    registry: ToolRegistry,
    task: dict[str, Any],
    workspace_root: Path,
    model: ModelAdapter,
    judge_model: ModelAdapter | None,
    retriever: InMemoryHybridRetriever | None,
    corpus_sha256: str,
    max_steps: int,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    store = MemoryEventStore()

    ctx = RuntimeContext(
        session_id=f"{task['task_id']}_{arm}",
        project_id="eval_corpus",
        workspace_root=workspace_root,
        store=store,
        model=model,
        tools=registry,
        system_prompt=_STATIC_EVAL_SYSTEM_PROMPT,
        execution_mode=_EXECUTION_MODE,
        runtime_mode=_RUNTIME_MODE,
        max_steps=max_steps,
        model_overrides=dict(_MODEL_OVERRIDES),
        retriever=retriever if arm == "g2" else None,
        # Keep tool outputs in memory so L3 cannot write into the evaluation corpus.
        hooks=HookBus(),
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


_PUBLIC_ARM_STATS = (
    "em_correct", "judge_correct", "correct", "gold_recalled", "gold_recall_ratio",
    "steps", "latency_ms", "prompt_tokens", "cached_tokens", "completion_tokens",
    "total_tokens", "cost_cny", "cost_usd",
)
_PUBLIC_FAILURES = {"none", "unretrieved_gold", "reasoning_error", "step_exhausted"}
_PUBLIC_STOP_REASONS = {
    "stop", "length", "end_turn", "stop_sequence", "max_tokens", "content_filter",
    "error", "interrupted", "max_steps", "consecutive_errors", "tool_stop",
    "step_timeout", "turn_timeout", "quota_exceeded",
}
_PUBLIC_STAMP_HASHES = ("system_prompt_sha256", "tools_sha256", "corpus_sha256", "combined_hash")


def _public_arm_summary(arm: dict[str, Any]) -> dict[str, Any]:
    public = {k: arm[k] for k in _PUBLIC_ARM_STATS if type(arm.get(k)) in (bool, int, float)}
    for key, allowed in (("failure_category", _PUBLIC_FAILURES), ("stop_reason", _PUBLIC_STOP_REASONS)):
        value = arm.get(key)
        if isinstance(value, str) and value in allowed:
            public[key] = value
    return public


def _public_stamp(stamp: dict[str, Any], model_id: str) -> dict[str, Any]:
    hashes = {
        key: value for key in _PUBLIC_STAMP_HASHES
        if isinstance(value := stamp.get(key), str) and re.fullmatch(r"[0-9a-f]{64}", value)
    }
    return {"mode": _RUNTIME_MODE.value, "model_id": model_id, **hashes} if hashes else {}


def redact_summary_for_git(
    summary: dict[str, Any], *, public_run_id: str | None = None,
) -> dict[str, Any]:
    """Project a generated run summary into the public metrics format."""
    redacted = {
        key: summary[key] for key in (
            "created_at", "dataset", "canary_protected", "num_tasks", "num_docs", "model_id",
            "runtime_mode", "pricing", "arms", "paired_bootstrap_accuracy",
            "metric_comparisons", "failure_attribution", "outcome_counts",
        )
    }
    run_id = summary["run_id"] if public_run_id is None else public_run_id
    if not _TASK_ID_RE.fullmatch(run_id) or ".." in run_id or run_id == ".":
        raise ValueError("Invalid public evaluation run ID")
    redacted["run_id"] = run_id
    canary = summary["canary_protected"]
    if canary:
        if type(summary["num_docs"]) is not int:
            raise ValueError("Invalid Canary document count")
        redacted["dataset"] = "Tevatron/browsecomp-plus (hard-subset)"
    redacted["env_stamp"] = _public_stamp(summary["env_stamp"], summary["model_id"])
    redacted["arm_env_stamps"] = {
        arm: _public_stamp(summary["arm_env_stamps"][arm], summary["model_id"])
        for arm in ("g1", "g2") if arm in summary["arm_env_stamps"]
    }
    redacted["redacted"] = True
    redacted["canary_compliance_note"] = (
        "All plaintext BrowseComp-Plus prompts, gold answers, and trajectories are redacted "
        "in compliance with the official Canary anti-leakage policy."
    )
    redacted["tasks"] = [
        {
            "task_id": f"task_{index:03d}" if canary else task["task_id"],
            "outcome_tag": classify_outcome(bool(task["g1"]["correct"]), bool(task["g2"]["correct"])),
            "g1": _public_arm_summary(task["g1"]),
            "g2": _public_arm_summary(task["g2"]),
        }
        for index, task in enumerate(summary["tasks"], start=1)
    ]
    return redacted


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_sha256(value: Any) -> str:
    canonical = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return _sha256(canonical.encode("utf-8"))


def _corpus_sha256(workspace_root: Path) -> str:
    files: dict[str, str] = {}
    directories = [workspace_root]
    while directories:
        for entry in directories.pop().iterdir():
            relative_path = entry.relative_to(workspace_root).as_posix()
            path = contained_path(workspace_root, relative_path)
            if path.is_dir():
                if path != entry:
                    raise ValueError(f"Evaluation corpus contains a directory link: {relative_path}")
                directories.append(path)
            elif path.is_file():
                with path.open("rb") as source:
                    files[relative_path] = hashlib.file_digest(source, "sha256").hexdigest()
            else:
                raise ValueError(f"Unsupported evaluation corpus entry: {relative_path}")
    return _json_sha256(files)


def _model_identity(model: ModelAdapter) -> dict[str, Any]:
    # The CLI's credential rotation uses one protocol and the same parameters for every key.
    adapter = getattr(model, "_eval_identity_adapter", model)
    cls = type(adapter)
    protocol = f"{cls.__module__}.{cls.__qualname__}"
    if isinstance(adapter, OpenAICompatibleAdapter):
        protocol = "openai"
    elif isinstance(adapter, AnthropicCompatibleAdapter):
        protocol = "anthropic"
    base_url = getattr(adapter, "base_url", None)
    endpoint_sha256 = None
    if base_url:
        url = urlsplit(base_url)
        port = url.port
        if (url.scheme, port) in {("http", 80), ("https", 443)}:
            port = None
        path = url.path.rstrip("/")
        if protocol == "openai" and not path.endswith("/chat/completions"):
            path += "/chat/completions"
        if protocol == "anthropic" and not path.endswith("/messages"):
            path += "/messages" if path.endswith("/v1") else "/v1/messages"
        # Userinfo, query credentials, and fragments never enter the endpoint identifier.
        endpoint_sha256 = _json_sha256([url.scheme, url.hostname, port, path])
    return {
        "model_id": model.model_id,
        "protocol": protocol,
        "endpoint_sha256": endpoint_sha256,
        "context_window": model.context_window,
        "default_overrides_sha256": _json_sha256(getattr(adapter, "_default_overrides", {})),
    }


def _write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.",
            suffix=".tmp", delete=False,
        ) as temporary:
            tmp_path = Path(temporary.name)
            json.dump(value, temporary, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


@contextmanager
def _manifest_lock(run_dir: Path) -> Iterator[None]:
    # Hold the OS lock across validation and publication. Process exit releases it.
    with contained_path(run_dir, ".run_manifest.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("Evaluation run manifest is being checked by another process") from exc
        yield


def _read_run_json(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_bytes())
    except (OSError, ValueError):
        raise ValueError(f"Invalid evaluation run data: {path.name}") from None
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid evaluation run data: {path.name}")
    return raw


def _validate_checkpoints(
    run_dir: Path, traj_dir: Path, run_manifest: dict[str, Any], task_digests: dict[str, str]
) -> dict[str, dict[str, Any]]:
    checkpoints = {}
    with _manifest_lock(run_dir):
        manifest_path = contained_path(run_dir, "run_manifest.json")
        existing_paths = sorted(traj_dir.glob("*.json"))
        if manifest_path.exists():
            if _read_run_json(manifest_path) != run_manifest:
                raise ValueError("Evaluation run manifest experiment_fingerprint mismatch")
        elif existing_paths:
            raise ValueError("Evaluation checkpoints exist without a run_manifest.json fingerprint")

        for path in existing_paths:
            task_id = path.stem
            saved = _read_run_json(contained_path(traj_dir, path.name))
            if saved.get("experiment_fingerprint") != run_manifest["experiment_fingerprint"]:
                raise ValueError(f"Evaluation checkpoint experiment_fingerprint mismatch: {path.name}")
            if (
                task_id not in task_digests
                or saved.get("task_sha256") != task_digests[task_id]
                or saved.get("run_id") != run_manifest["run_id"]
                or saved.get("task_id") != task_id
                or not isinstance(saved.get("task_summary"), dict)
                or saved["task_summary"].get("task_id") != task_id
            ):
                raise ValueError(f"Evaluation checkpoint task digest or identity mismatch: {path.name}")
            checkpoints[task_id] = {
                "task_summary": saved["task_summary"],
                "env_stamps": saved.get("env_stamps"),
            }
        if not manifest_path.exists():
            _write_json_atomic(manifest_path, run_manifest)
    return checkpoints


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
    private_root: Path | None = None,
) -> dict[str, Any]:
    manifest_bytes = contained_path(dataset_dir, "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    canary = manifest.get("canary_protected") is not False
    run_dir = require_private_output(run_dir, private_root=private_root) if canary else run_dir.resolve()
    dataset_dir = dataset_dir.resolve()
    workspace_root = contained_path(dataset_dir, "workspace")
    traj_dir = contained_path(run_dir, "trajectories")
    summary_path = contained_path(run_dir, "summary.json")
    raw_paths = (
        run_dir, traj_dir, summary_path, contained_path(run_dir, "run_manifest.json"),
        contained_path(run_dir, ".run_manifest.lock"),
    )
    if any(path.is_relative_to(workspace_root) for path in raw_paths):
        raise ValueError("Evaluation outputs must be outside the corpus workspace")

    public_run_id = None
    if redacted_summary_out is not None:
        redacted_summary_out = redacted_summary_out.resolve()
        if any(
            redacted_summary_out.is_relative_to(root) or root.is_relative_to(redacted_summary_out)
            for root in (run_dir, dataset_dir)
        ):
            raise ValueError("Redacted summary output must be separate from the raw run and dataset")
        public_run_id = redacted_summary_out.parent.name if redacted_summary_out.name == "summary.json" else run_id
        if not _TASK_ID_RE.fullmatch(public_run_id) or ".." in public_run_id or public_run_id == ".":
            raise ValueError("Invalid public evaluation run ID")

    task_bytes = contained_path(dataset_dir, "tasks.jsonl").read_bytes()
    records = [(json.loads(line), _sha256(line)) for line in task_bytes.splitlines() if line.strip()]
    if limit is not None:
        records = records[:limit]

    normalized_ids: set[str] = set()
    task_digests: dict[str, str] = {}
    for task, digest in records:
        task_id = str(task["task_id"])
        if not _TASK_ID_RE.fullmatch(task_id) or ".." in task_id or task_id == ".":
            raise ValueError("Invalid evaluation task ID")
        normalized_id = os.path.normcase(task_id)
        if normalized_id in normalized_ids:
            raise ValueError(f"Duplicate evaluation task ID: {task_id}")
        normalized_ids.add(normalized_id)
        task_digests[task_id] = digest
    tasks = [task for task, _ in records]

    trajectory_paths = {tid: contained_path(traj_dir, f"{tid}.json") for tid in task_digests}
    if any(path.is_relative_to(workspace_root) for path in trajectory_paths.values()):
        raise ValueError("Evaluation outputs must be outside the corpus workspace")
    registries = {arm: build_arm_registry(arm) for arm in ("g1", "g2")}
    corpus_sha256 = _corpus_sha256(workspace_root)
    experiment = {
        "version": _EXPERIMENT_FINGERPRINT_VERSION,
        "model": _model_identity(model),
        "judge_model": _model_identity(judge_model) if judge_model is not None else None,
        "model_overrides": _MODEL_OVERRIDES,
        "max_steps": max_steps,
        "execution_mode": _EXECUTION_MODE,
        "runtime_mode": _RUNTIME_MODE.value,
        "arms": {
            arm: {
                "tools_sha256": registry.tools_hash(),
                "tool_order": [schema["function"]["name"] for schema in registry.schemas()],
            }
            for arm, registry in registries.items()
        },
        "system_prompt_sha256": _sha256(_STATIC_EVAL_SYSTEM_PROMPT.encode("utf-8")),
        "judge_prompt_sha256": (
            _json_sha256([scoring.JUDGE_SYSTEM_PROMPT, scoring.JUDGE_USER_PROMPT])
            if judge_model is not None else None
        ),
        "dataset_manifest_sha256": _sha256(manifest_bytes),
        "tasks_sha256": _sha256(task_bytes),
        "selected_task_count": len(tasks),
        "corpus_sha256": corpus_sha256,
    }
    fingerprint = _json_sha256(experiment)
    run_manifest = {"run_id": run_id, "experiment_fingerprint": fingerprint, "experiment": experiment}
    traj_dir.mkdir(parents=True, exist_ok=True)
    checkpoints = _validate_checkpoints(run_dir, traj_dir, run_manifest, task_digests)

    retriever = await InMemoryHybridRetriever.from_workspace(workspace_root)
    sem = asyncio.Semaphore(max(1, concurrency))
    completed_tasks: dict[str, dict[str, Any]] = {}
    stamps_holder: dict[str, dict[str, Any]] = {}

    async def _process_one(task: dict[str, Any]) -> None:
        tid = str(task["task_id"])
        traj_path = trajectory_paths[tid]
        if resume and tid in checkpoints:
            cached = checkpoints[tid]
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
                            registry=registries[arm_name],
                            task=task,
                            workspace_root=workspace_root,
                            model=model,
                            judge_model=judge_model,
                            retriever=ret,
                            corpus_sha256=corpus_sha256,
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
        _write_json_atomic(
            traj_path,
            {
                "experiment_fingerprint": fingerprint,
                "task_sha256": task_digests[tid],
                "run_id": run_id,
                "task_id": tid,
                "task_summary": task_summary,
                "env_stamps": stamps,
                "g1_events": g1_evs,
                "g2_events": g2_evs,
            },
        )
        progress_label = "" if canary else f" {tid}"
        print(
            f"[eval] {len(completed_tasks)}/{len(tasks)}{progress_label} | "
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
        "canary_protected": canary,
        "redacted": False,
        "num_tasks": len(ordered_tasks),
        "num_docs": manifest["num_docs"],
        "model_id": model.model_id,
        "runtime_mode": _RUNTIME_MODE.value,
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

    _write_json_atomic(summary_path, summary)
    if redacted_summary_out is not None:
        redacted_payload = redact_summary_for_git(summary, public_run_id=public_run_id)
        redacted_summary_out.parent.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(redacted_summary_out, redacted_payload)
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
            _eval_identity_adapter = adapters[0]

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
