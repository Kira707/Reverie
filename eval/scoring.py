"""Scoring (normalized EM + temperature=0 Judge), Gold Recall, 10k Paired Bootstrap CI, and failure attribution."""

from __future__ import annotations

import json
import re
import string
from collections.abc import Sequence
from typing import Any, Literal

import numpy as np

from backend.reverie_runtime.events import (
    AGENT_ERROR,
    CONFIG_SNAPSHOT,
    TOOL_CALL,
    TOOL_RESULT,
    USER_MESSAGE,
    SessionEvent,
)
from backend.reverie_runtime.llm.types import LLMError
from backend.reverie_runtime.protocols import ModelAdapter
from backend.reverie_runtime.session.projection import derive_messages

FailureCategory = Literal["none", "unretrieved_gold", "reasoning_error", "step_exhausted"]
OutcomeTag = Literal["g2_win", "g2_loss", "both_correct", "both_wrong"]

_ARTICLES_RE = re.compile(r"\b(a|an|the)\b", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")
_DOC_FILE_RE = re.compile(r"doc_([A-Za-z0-9_.-]+)\.md")

JUDGE_SYSTEM_PROMPT = """You are a strict, deterministic benchmark evaluator.
Compare the model's FINAL ANSWER against the GOLD ANSWER for the given question.
Mark `correct` as true ONLY if the model's final answer explicitly states the exact entity, number, date, or fact required by the gold answer (minor formatting/unit differences are acceptable; hedging, guessing multiple conflicting candidates, or missing required parts is incorrect).
Respond ONLY with valid JSON: {"correct": true|false, "reason": "<concise 1-sentence justification>"}."""
JUDGE_USER_PROMPT = (
    "Question: {query}\n"
    "Gold Answer: {gold_answer}\n"
    "Model Final Answer: {prediction}\n"
    "Return JSON only."
)


def normalize_answer(text: str) -> str:
    lowered = text.strip().lower()
    no_punct = lowered.translate(str.maketrans("", "", string.punctuation))
    no_articles = _ARTICLES_RE.sub(" ", no_punct)
    return _WHITESPACE_RE.sub(" ", no_articles).strip()


def exact_match(prediction: str, gold: str) -> bool:
    norm_gold = normalize_answer(gold)
    if not norm_gold:
        return False
    norm_pred = normalize_answer(prediction)
    if norm_pred == norm_gold:
        return True
    # Also accept exact containment when prediction wraps the answer in a short final sentence.
    if len(norm_gold) >= 3 and re.search(rf"\b{re.escape(norm_gold)}\b", norm_pred):
        return True
    return False


async def judge_answer(
    judge_model: ModelAdapter | None,
    *,
    query: str,
    gold_answer: str,
    prediction: str,
) -> tuple[bool, str]:
    """Run temperature=0 LLM judge; falls back cleanly to normalized EM when judge_model is None."""
    em = exact_match(prediction, gold_answer)
    if judge_model is None:
        return em, "EM fallback (no judge model configured)"
    if not prediction.strip():
        return False, "Empty prediction"

    prompt = JUDGE_USER_PROMPT.format(query=query, gold_answer=gold_answer, prediction=prediction)
    messages = derive_messages([
        SessionEvent(0, CONFIG_SNAPSHOT, 0, {"system_prompt": JUDGE_SYSTEM_PROMPT}),
        SessionEvent(1, USER_MESSAGE, 0, {"content": prompt}),
    ])
    # Reasoning models may exhaust 256 tokens in internal thinking before emitting JSON; retry once with larger budget.
    res = None
    last_err: LLMError | None = None
    for budget in (256, 1024):
        try:
            res = await judge_model.complete(
                messages, max_tokens=budget, overrides={"temperature": 0.0}
            )
            break
        except LLMError as exc:
            last_err = exc
    if res is None:
        return em, f"Judge LLMError ({last_err}); fell back to EM ({em})"
    raw = res.content.strip()
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if match:
        try:
            obj = json.loads(match.group(0))
            if isinstance(obj.get("correct"), bool):
                return bool(obj["correct"]), str(obj.get("reason") or "")
        except json.JSONDecodeError:
            pass
    # Deterministic fallback if judge output is malformed.
    lowered = raw.lower()
    if '"correct": true' in lowered or lowered.startswith("true") or lowered.startswith("yes"):
        return True, raw[:200]
    if '"correct": false' in lowered or lowered.startswith("false") or lowered.startswith("no"):
        return False, raw[:200]
    return em, f"Unstructured judge output; fell back to EM ({em})"


def extract_retrieved_doc_ids(events: Sequence[SessionEvent]) -> list[str]:
    """Extract canonical corpus doc IDs accessed via read, grep, or kb_search citations."""
    found: list[str] = []
    seen: set[str] = set()

    def _add(doc_id: str) -> None:
        clean = doc_id.strip()
        if clean and clean not in seen:
            seen.add(clean)
            found.append(clean)

    for ev in events:
        if ev.type == TOOL_CALL:
            name = str(ev.data.get("name") or "")
            raw_args = str(ev.data.get("arguments") or "")
            if name in ("read", "grep"):
                for m in _DOC_FILE_RE.findall(raw_args):
                    _add(m)
        elif ev.type == TOOL_RESULT:
            name = str(ev.data.get("name") or "")
            if name == "kb_search":
                for cit in ev.data.get("citations") or []:
                    for field in ("parsed_path", "doc_name"):
                        for m in _DOC_FILE_RE.findall(str(cit.get(field) or "")):
                            _add(m)
            if name in ("read", "grep", "kb_search"):
                content = str(ev.data.get("content") or "")
                for m in _DOC_FILE_RE.findall(content):
                    _add(m)
    return found


def compute_gold_recall(
    retrieved_doc_ids: Sequence[str], gold_doc_ids: Sequence[str]
) -> tuple[bool, float]:
    gold_set = {str(d) for d in gold_doc_ids if str(d)}
    if not gold_set:
        return True, 1.0
    hit = gold_set & set(retrieved_doc_ids)
    ratio = len(hit) / len(gold_set)
    # Consider Gold Doc recalled when at least one gold evidence doc was retrieved (and expose exact ratio).
    return len(hit) > 0, round(ratio, 4)


def classify_failure(
    *,
    correct: bool,
    gold_recalled: bool,
    stop_reason: str,
    events: Sequence[SessionEvent],
) -> FailureCategory:
    if correct:
        return "none"
    has_error = any(ev.type == AGENT_ERROR for ev in events)
    if stop_reason in ("max_steps", "error", "interrupted") or has_error:
        return "step_exhausted"
    if not gold_recalled:
        return "unretrieved_gold"
    return "reasoning_error"


def classify_outcome(g1_correct: bool, g2_correct: bool) -> OutcomeTag:
    if not g1_correct and g2_correct:
        return "g2_win"
    if g1_correct and not g2_correct:
        return "g2_loss"
    if g1_correct and g2_correct:
        return "both_correct"
    return "both_wrong"


def paired_bootstrap_ci(
    g1_values: Sequence[float],
    g2_values: Sequence[float],
    *,
    n_resamples: int = 10_000,
    confidence: float = 0.95,
    seed: int = 42,
) -> dict[str, float | int]:
    """Vectorized 10,000-resample paired bootstrap confidence interval for G2 - G1."""
    a1 = np.asarray(g1_values, dtype=np.float64)
    a2 = np.asarray(g2_values, dtype=np.float64)
    if a1.shape != a2.shape:
        raise ValueError("Paired bootstrap inputs must have identical lengths")
    n = int(a1.size)
    if n == 0:
        return {
            "g1_mean": 0.0,
            "g1_ci_low": 0.0,
            "g1_ci_high": 0.0,
            "g2_mean": 0.0,
            "g2_ci_low": 0.0,
            "g2_ci_high": 0.0,
            "delta_mean": 0.0,
            "delta_ci_low": 0.0,
            "delta_ci_high": 0.0,
            "p_value": 1.0,
            "n_resamples": n_resamples,
        }

    rng = np.random.default_rng(seed)
    alpha = (1.0 - confidence) / 2.0
    low_q = alpha * 100.0
    high_q = (1.0 - alpha) * 100.0

    idx = rng.integers(0, n, size=(n_resamples, n))
    s1 = a1[idx].mean(axis=1)
    s2 = a2[idx].mean(axis=1)
    diffs = s2 - s1

    obs_diff = float((a2 - a1).mean())
    if obs_diff >= 0:
        p_val = float(min(1.0, 2.0 * np.mean(diffs <= 0.0)))
    else:
        p_val = float(min(1.0, 2.0 * np.mean(diffs >= 0.0)))

    return {
        "g1_mean": round(float(a1.mean()), 6),
        "g1_ci_low": round(float(np.percentile(s1, low_q)), 6),
        "g1_ci_high": round(float(np.percentile(s1, high_q)), 6),
        "g2_mean": round(float(a2.mean()), 6),
        "g2_ci_low": round(float(np.percentile(s2, low_q)), 6),
        "g2_ci_high": round(float(np.percentile(s2, high_q)), 6),
        "delta_mean": round(obs_diff, 6),
        "delta_ci_low": round(float(np.percentile(diffs, low_q)), 6),
        "delta_ci_high": round(float(np.percentile(diffs, high_q)), 6),
        "p_value": round(p_val, 6),
        "n_resamples": int(n_resamples),
    }
