"""M3 Step 2 verification: Eval Dashboard REST API (/api/eval/runs, /runs/{id}, /tasks/{tid})."""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest

from backend.core.config import Settings
from backend.core.database import DatabaseManager
from backend.core.redis import InMemoryCoordinator
from backend.core.security import hash_invite_code
from backend.main import create_app
from backend.models import Base, InviteCode
from backend.routers.deps import get_current_user


def test_eval_publication_root_defaults_to_public_fixtures() -> None:
    assert Settings(env="test").eval_runs_dirs == [Path("eval/fixtures/runs")]


async def test_eval_dashboard_api_endpoints_and_security(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_root = tmp_path / "eval_runs"
    run_dir = runs_root / "demo-run-01"
    traj_dir = run_dir / "trajectories"
    traj_dir.mkdir(parents=True)

    summary_payload = {
        "run_id": "demo-run-01",
        "created_at": "2026-11-28T06:00:00+00:00",
        "dataset": "Reverie Synthetic Fixture",
        "canary_protected": False,
        "redacted": True,
        "num_tasks": 1,
        "num_docs": 12,
        "model_id": "deepseek-v4.1-flash",
        "runtime_mode": "deterministic",
        "env_stamp": {
            "mode": "deterministic",
            "model_id": "deepseek-v4.1-flash",
            "system_prompt_sha256": "a" * 64,
            "tools_sha256": "b" * 64,
            "corpus_sha256": "c" * 64,
            "combined_hash": "d" * 64,
        },
        "pricing": {
            "model_pattern": "deepseek-v4.1-flash",
            "currency": "CNY",
            "input_per_1m_cny": 1.0,
            "cached_input_per_1m_cny": 0.02,
            "output_per_1m_cny": 4.0,
            "cny_per_usd": 7.2,
        },
        "arms": {
            "g1": {"accuracy": 0.0, "gold_doc_recall": 0.0, "avg_steps": 3.0, "total_cost_cny": 0.01, "total_cost_usd": 0.0014},
            "g2": {"accuracy": 1.0, "gold_doc_recall": 1.0, "avg_steps": 2.0, "total_cost_cny": 0.008, "total_cost_usd": 0.0011},
        },
        "paired_bootstrap_accuracy": {
            "g1_mean": 0.0,
            "g1_ci_low": 0.0,
            "g1_ci_high": 0.0,
            "g2_mean": 1.0,
            "g2_ci_low": 1.0,
            "g2_ci_high": 1.0,
            "delta_mean": 1.0,
            "delta_ci_low": 1.0,
            "delta_ci_high": 1.0,
            "p_value": 0.0,
            "n_resamples": 10000,
        },
        "metric_comparisons": [
            {
                "metric": "accuracy",
                "label": "Accuracy",
                "unit": "ratio",
                "g1_mean": 0.0,
                "g2_mean": 1.0,
                "delta_mean": 1.0,
                "n_resamples": 10000,
            }
        ],
        "failure_attribution": {
            "g1": {"unretrieved_gold": 1, "reasoning_error": 0, "step_exhausted": 0, "total_failed": 1},
            "g2": {"unretrieved_gold": 0, "reasoning_error": 0, "step_exhausted": 0, "total_failed": 0},
        },
        "outcome_counts": {"g2_win": 1, "g2_loss": 0, "both_correct": 0, "both_wrong": 0},
        "tasks": [
            {
                "task_id": "syn_01",
                "query": "Sample question",
                "gold_answer": "91.4%",
                "gold_doc_ids": ["sys01"],
                "outcome_tag": "g2_win",
                "g1": {"correct": False, "gold_recalled": False, "failure_category": "unretrieved_gold", "steps": 3},
                "g2": {"correct": True, "gold_recalled": True, "failure_category": "none", "steps": 2},
            }
        ],
    }
    (run_dir / "summary.json").write_text(json.dumps(summary_payload), encoding="utf-8")
    (traj_dir / "syn_01.json").write_text(
        json.dumps(
            {
                "run_id": "demo-run-01",
                "task_id": "syn_01",
                "task_summary": summary_payload["tasks"][0],
                "env_stamps": {"g1": summary_payload["env_stamp"], "g2": summary_payload["env_stamp"]},
                "g1_events": [{"seq": 0, "type": "user/message", "time_ms": 1, "data": {"content": "Sample question"}}],
                "g2_events": [
                    {"seq": 0, "type": "user/message", "time_ms": 1, "data": {"content": "Sample question"}},
                    {"seq": 1, "type": "assistant/message", "time_ms": 2, "data": {"content": "91.4%"}},
                ],
            }
        ),
        encoding="utf-8",
    )

    secret = "PRIVATE_EVAL_PROBE"
    for name, flags in {
        "canary": {"redacted": True, "canary_protected": True},
        "unredacted": {"redacted": False},
        "string-redacted": {"redacted": "true"},
        "numeric-redacted": {"redacted": 1},
        "missing-redacted": {},
        "string-canary": {"redacted": True, "canary_protected": "false"},
        "missing-canary": {"redacted": True},
    }.items():
        blocked_run = runs_root / name
        blocked_trajectories = blocked_run / "trajectories"
        blocked_trajectories.mkdir(parents=True)
        blocked_summary = {
            key: value for key, value in summary_payload.items()
            if key not in {"redacted", "canary_protected"}
        }
        if name != "missing-canary":
            blocked_summary["canary_protected"] = False
        blocked_summary.update(flags)
        blocked_summary["tasks"] = [{
            **summary_payload["tasks"][0], "query": secret, "gold_answer": secret,
            "g2": {"final_answer": secret},
        }]
        (blocked_run / "summary.json").write_text(json.dumps(blocked_summary), encoding="utf-8")
        (blocked_trajectories / "syn_01.json").write_text(secret, encoding="utf-8")

    real_read_text = Path.read_text

    def guard_trajectory_read(path: Path, *args, **kwargs):
        assert "trajectories" not in path.parts or path.parent.parent == run_dir
        return real_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guard_trajectory_read)

    db = DatabaseManager.from_url("sqlite+aiosqlite:///:memory:")
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with db.session_factory() as s:
        s.add(InviteCode(code_hash=hash_invite_code("INV-EVAL"), initial_quota_usd=5, max_uses=2))
        await s.commit()

    # Default user-facing app keeps eval API disabled (404).
    default_app = create_app(
        settings=Settings(
            env="test",
            data_dir=tmp_path / "ws_default",
            eval_runs_dirs=[runs_root],
        ),
        db=db,
        coordinator=InMemoryCoordinator(),
        enable_process_pool=False,
    )
    async with default_app.router.lifespan_context(default_app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=default_app), base_url="http://testserver"
        ) as default_client:
            assert (await default_client.get("/api/eval/runs")).status_code == 404

    app = create_app(
        settings=Settings(
            env="test",
            data_dir=tmp_path / "ws",
            eval_runs_dirs=[runs_root],
            enable_eval_api=True,
        ),
        db=db,
        coordinator=InMemoryCoordinator(),
        enable_process_pool=False,
    )

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            # Unauthenticated access rejected with 401.
            assert (await client.get("/api/eval/runs")).status_code == 401

            r_reg = await client.post(
                "/api/auth/register",
                json={
                    "username": "evalviewer",
                    "email": "eval@reverie.dev",
                    "password": "StrongPassword123!",
                    "invite_code": "INV-EVAL",
                },
            )
            assert r_reg.status_code == 201

            # 1. List runs
            r_list = await client.get("/api/eval/runs")
            assert r_list.status_code == 200
            runs = r_list.json()
            runs = {run["run_id"]: run for run in runs}
            assert set(runs) == {"demo-run-01", "canary"}
            assert runs["demo-run-01"]["has_trajectories"] is True
            assert runs["demo-run-01"]["accuracy_delta"] == 1.0
            assert runs["canary"]["has_trajectories"] is False
            assert secret.encode() not in r_list.content

            # 2. Get run detail (without bulky event streams)
            r_detail = await client.get("/api/eval/runs/demo-run-01")
            assert r_detail.status_code == 200
            det = r_detail.json()
            assert det["paired_bootstrap_accuracy"]["n_resamples"] == 10000
            assert det["failure_attribution"]["g1"]["unretrieved_gold"] == 1
            assert "g1_events" not in det["tasks"][0]

            # 3. On-demand single-task trajectory replay endpoint
            r_traj = await client.get("/api/eval/runs/demo-run-01/tasks/syn_01")
            assert r_traj.status_code == 200
            traj = r_traj.json()
            assert len(traj["g1_events"]) == 1
            assert len(traj["g2_events"]) == 2

            canary_detail = await client.get("/api/eval/runs/canary")
            assert canary_detail.status_code == 200
            assert canary_detail.json()["tasks"] == []
            assert canary_detail.json()["has_trajectories"] is False
            assert secret.encode() not in canary_detail.content
            for name in ("canary", "unredacted", "string-redacted", "numeric-redacted",
                         "missing-redacted", "string-canary", "missing-canary"):
                if name != "canary":
                    response = await client.get(f"/api/eval/runs/{name}")
                    assert response.status_code == 404
                    assert secret.encode() not in response.content
                response = await client.get(f"/api/eval/runs/{name}/tasks/syn_01")
                assert response.status_code == 404
                assert secret.encode() not in response.content

            assert (await client.get("/api/eval/runs/demo-run-01/tasks/..evil")).status_code == 404
            assert (await client.get("/api/eval/runs/nonexistent")).status_code == 404

    await db.dispose()


async def test_eval_publication_rejects_out_of_bounds_symlinks(tmp_path: Path) -> None:
    root = tmp_path / "public"
    root.mkdir()
    outside = tmp_path / "private"
    outside.mkdir()
    summary = {
        "redacted": True, "canary_protected": False, "created_at": "", "dataset": "",
        "model_id": "", "num_tasks": 0, "num_docs": 0, "env_stamp": {}, "pricing": {},
        "arms": {}, "paired_bootstrap_accuracy": {}, "metric_comparisons": [],
        "failure_attribution": {}, "outcome_counts": {}, "tasks": [],
    }
    secret = "OUTSIDE_PUBLICATION_PROBE"
    (outside / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (outside / "probe.json").write_text(secret, encoding="utf-8")
    for name in ("summary-link", "trajectory-dir-link", "trajectory-link"):
        (root / name).mkdir()
    for name in ("trajectory-dir-link", "trajectory-link"):
        (root / name / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (root / "trajectory-link" / "trajectories").mkdir()
    def link_directory(path: Path) -> None:
        try:
            path.symlink_to(outside, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            import _winapi

            _winapi.CreateJunction(str(outside), str(path))

    link_directory(root / "run-link")
    link_directory(root / "trajectory-dir-link" / "trajectories")
    for path, target in (
        (root / "summary-link" / "summary.json", outside / "summary.json"),
        (root / "trajectory-link" / "trajectories" / "probe.json", outside / "probe.json"),
    ):
        try:
            path.symlink_to(target)
        except OSError:
            if os.name != "nt":
                raise
            # Exercise the same containment check at this path without symlink privileges.
            link_directory(path)

    settings = Settings(env="test", enable_eval_api=True, eval_runs_dirs=[root])
    app = create_app(settings=settings, enable_process_pool=False)
    app.state.settings = settings
    app.dependency_overrides[get_current_user] = lambda: object()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://testserver") as client:
        base = "/api/eval/runs"
        listing = await client.get(base)
        assert listing.status_code == 200
        assert {item["run_id"]: item["has_trajectories"] for item in listing.json()} == {
            "trajectory-dir-link": False, "trajectory-link": False,
        }
        for name in ("run-link", "summary-link"):
            assert (await client.get(f"{base}/{name}")).status_code == 404
        for name in ("run-link", "summary-link", "trajectory-dir-link", "trajectory-link"):
            response = await client.get(f"{base}/{name}/tasks/probe")
            assert response.status_code == 404
            assert secret.encode() not in response.content
