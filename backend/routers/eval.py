"""Offline evaluation dashboard endpoints (/api/eval/runs, /runs/{id}, /runs/{id}/tasks/{tid})."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends

from backend.core.config import Settings
from backend.core.errors import NotFoundError
from backend.core.paths import PathContainmentError, contained_path
from backend.models import User
from backend.routers.deps import get_current_user, get_settings_dep
from backend.schemas.eval import (
    EvalRunDetailOut,
    EvalRunListItemOut,
    EvalTaskTrajectoryOut,
)

router = APIRouter(prefix="/api/eval", tags=["eval"])

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


def _safe_id(value: str) -> bool:
    return _SAFE_ID_RE.fullmatch(value) is not None and value != "." and ".." not in value


def _publication_path(root: Path, relative_path: str) -> Path | None:
    try:
        return contained_path(root, relative_path)
    except (PathContainmentError, OSError, RuntimeError):
        return None


def _load_json(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    try:
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
    except (OSError, ValueError):
        pass
    return None


def _read_public_run(root: Path, run_id: str) -> tuple[Path, dict[str, Any]] | None:
    if not _safe_id(run_id):
        return None
    run_dir = _publication_path(root, run_id)
    if run_dir is None:
        return None
    raw = _load_json(_publication_path(run_dir, "summary.json"))
    if raw is None or raw.get("redacted") is not True:
        return None
    canary = raw.get("canary_protected")
    if canary is not True and canary is not False:
        return None
    raw["run_id"] = run_id
    return run_dir, raw


def _find_public_run(roots: list[Path], run_id: str) -> tuple[Path, dict[str, Any]]:
    for root in roots:
        run = _read_public_run(root, run_id)
        if run is not None:
            return run
    raise NotFoundError("Evaluation run not found")


def _has_trajectories(run_dir: Path) -> bool:
    traj_dir = _publication_path(run_dir, "trajectories")
    if traj_dir is None:
        return False
    return any(
        _safe_id(entry.stem)
        and (path := _publication_path(traj_dir, entry.name)) is not None
        and path.is_file()
        for entry in traj_dir.glob("*.json")
    )


@router.get("/runs", response_model=list[EvalRunListItemOut])
async def list_eval_runs(
    _user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings_dep),
) -> list[EvalRunListItemOut]:
    def _scan() -> list[EvalRunListItemOut]:
        runs: dict[str, tuple[Path, dict[str, Any]]] = {}
        for root in settings.eval_runs_dirs:
            if not root.is_dir():
                continue
            for entry in sorted(root.iterdir()):
                if entry.name not in runs and (run := _read_public_run(root, entry.name)) is not None:
                    runs[entry.name] = run
        items: list[EvalRunListItemOut] = []
        for run_id, (run_dir, raw) in runs.items():
            arms = raw.get("arms") or {}
            g1 = arms.get("g1") or {}
            g2 = arms.get("g2") or {}
            g1_acc = float(g1.get("accuracy") or 0.0)
            g2_acc = float(g2.get("accuracy") or 0.0)
            stamp = raw.get("env_stamp") or {}
            items.append(
                EvalRunListItemOut(
                    run_id=run_id,
                    created_at=str(raw.get("created_at") or ""),
                    dataset=str(raw.get("dataset") or ""),
                    model_id=str(raw.get("model_id") or ""),
                    runtime_mode=str(raw.get("runtime_mode") or "deterministic"),
                    num_tasks=int(raw.get("num_tasks") or 0),
                    num_docs=int(raw.get("num_docs") or 0),
                    canary_protected=raw["canary_protected"],
                    redacted=True,
                    has_trajectories=raw["canary_protected"] is False and _has_trajectories(run_dir),
                    env_stamp_hash=str(stamp.get("combined_hash") or ""),
                    g1_accuracy=g1_acc,
                    g2_accuracy=g2_acc,
                    accuracy_delta=round(g2_acc - g1_acc, 6),
                    g1_gold_recall=float(g1.get("gold_doc_recall") or 0.0),
                    g2_gold_recall=float(g2.get("gold_doc_recall") or 0.0),
                    total_cost_cny=round(
                        float(g1.get("total_cost_cny") or 0.0) + float(g2.get("total_cost_cny") or 0.0),
                        6,
                    ),
                    total_cost_usd=round(
                        float(g1.get("total_cost_usd") or 0.0) + float(g2.get("total_cost_usd") or 0.0),
                        6,
                    ),
                )
            )
        items.sort(key=lambda x: x.created_at, reverse=True)
        return items

    return await asyncio.to_thread(_scan)


@router.get("/runs/{run_id}", response_model=EvalRunDetailOut)
async def get_eval_run(
    run_id: str,
    _user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings_dep),
) -> EvalRunDetailOut:
    def _read() -> EvalRunDetailOut:
        run_dir, raw = _find_public_run(settings.eval_runs_dirs, run_id)
        if raw["canary_protected"] is True:
            raw["tasks"] = []
            raw["has_trajectories"] = False
        else:
            raw["has_trajectories"] = _has_trajectories(run_dir)
        return EvalRunDetailOut.model_validate(raw)

    return await asyncio.to_thread(_read)


@router.get("/runs/{run_id}/tasks/{task_id}", response_model=EvalTaskTrajectoryOut)
async def get_eval_task_trajectory(
    run_id: str,
    task_id: str,
    _user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings_dep),
) -> EvalTaskTrajectoryOut:
    def _read() -> EvalTaskTrajectoryOut:
        if not _safe_id(task_id):
            raise NotFoundError("Evaluation trajectory not found")
        run_dir, summary = _find_public_run(settings.eval_runs_dirs, run_id)
        if summary["canary_protected"] is not False:
            raise NotFoundError("Evaluation trajectory not found")
        traj_dir = _publication_path(run_dir, "trajectories")
        raw = None if traj_dir is None else _load_json(_publication_path(traj_dir, f"{task_id}.json"))
        if raw is None:
            raise NotFoundError("Evaluation trajectory not found")
        return EvalTaskTrajectoryOut.model_validate(raw)

    return await asyncio.to_thread(_read)
