"""Run the Experience V1 benchmark against the built Reverie workbench."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx
from dotenv import dotenv_values
from playwright.async_api import Error as PlaywrightError, async_playwright

from backend.reverie_runtime.sandbox.workspace import contained_path
from eval.experience_browser import HarnessError, Workbench, gateway
from eval.experience_observe import (
    ENDPOINT, MODEL, Observation, ObservedModel, credential_names, digest, millis, observe_boundaries, snapshot,
)
from eval.runner import _write_json_atomic

ROOT = Path(__file__).resolve().parent.parent
ENV_RESEARCH = ROOT / ".env.research"
FIXTURES = ROOT / "eval/fixtures/experience_v1"
CASES = tuple(f"RV-{number:02}" for number in range(1, 20))
BASELINE = "pre-upgrade-baseline"
DEFAULT_BUILD = ROOT / "var/eval/experience-ui"
CASE_TIMEOUT_S = 12 * 60


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass(frozen=True, slots=True)
class ProviderCredentials:
    endpoint: str
    keys: tuple[str, ...] = field(repr=False)

    def require_keys(self) -> None:
        names = ", ".join(credential_names(self.endpoint))
        if not self.keys:
            raise ValueError(f"Missing credentials for {self.endpoint}. Set one of these environment variables: {names}.")


def load_keys(
    endpoint: str | None = None,
    *,
    required: bool = True,
    env_file: Path | None = None,
) -> ProviderCredentials:
    endpoint = (ENDPOINT if endpoint is None else endpoint).rstrip("/")
    names = credential_names(endpoint)
    keys = tuple(dict.fromkeys(
        key for name in names if (key := (os.environ.get(name) or "").strip())
    ))
    if not keys:
        target_env = ENV_RESEARCH if env_file is None else env_file
        if target_env.is_file():
            entries = dotenv_values(target_env, interpolate=False)
            keys = tuple(dict.fromkeys(
                key for name in names if (key := (entries.get(name) or "").strip())
            ))
    credentials = ProviderCredentials(endpoint, keys)
    if required:
        credentials.require_keys()
    return credentials


def redact(value, keys):
    if isinstance(value, str):
        for key in keys:
            value = value.replace(key, "[REDACTED]")
        return value
    if isinstance(value, list):
        return [redact(val, keys) for val in value]
    if isinstance(value, dict):
        return {key: redact(val, keys) for key, val in value.items()}
    if isinstance(value,float) and not math.isfinite(value):
        return None
    return value


def read_attempt(path):
    data = read_json(path)
    invalidation = path.with_name("invalidation.json")
    if invalidation.is_file():
        data["infra_invalid"] = read_json(invalidation)["reason"]
    return data


def safe_logging(keys):
    factory = logging.getLogRecordFactory()

    def secret_free(*args, **kwargs):
        item = factory(*args, **kwargs)
        item.msg = redact(item.getMessage(), keys)
        item.args = ()
        if item.exc_info:
            item.exc_info = None
            item.exc_text = None
        return item

    logging.setLogRecordFactory(secret_free)


def tree_digest(path):
    sha = hashlib.sha256()
    for name in sorted(p for p in path.rglob("*") if p.is_file() and p.name != ".gitkeep"
                       and "__pycache__" not in p.parts):
        sha.update(name.relative_to(path).as_posix().encode() + b"\0" + bytes.fromhex(digest(name.read_bytes())))
    return sha.hexdigest()


def build_identity():
    return subprocess.check_output(["git","rev-parse","HEAD"], cwd=ROOT, text=True).strip()


async def check_provider(client, credentials: ProviderCredentials):
    credentials.require_keys()
    statuses = []
    for key in credentials.keys:
        try:
            reply = await client.post(f"{credentials.endpoint}/chat/completions", follow_redirects=False,
                headers={"Authorization": "Bearer " + key},
                json={"model": MODEL, "messages": [{"role": "user", "content": "Reply OK."}], "max_tokens": 16})
            statuses.append(reply.status_code)
        except httpx.HTTPError:
            statuses.append(None)
    return statuses


async def compaction_case(client, case, spec):
    await client.send(case["prompt"])
    first = next(e for e in await client.events() if e["type"] == "user/message")
    ends = read_json(client.obs.hidden/"batch_ends.json")
    for path, expected in ends.items():
        start = len(client.obs.models)
        answer = await client.send(spec["batch_prompt"].format(path=path))
        ev = await client.events()
        client.obs.action("batch_checked", path=path, answer=answer, correct=expected in answer)
        comp = next((e for e in reversed(ev) if e["type"] == "compaction/summary" and
                     e["data"].get("covers_to_seq", -1) >= first["seq"] and e["data"].get("tier") == "l2"), None)
        if comp is None:
            continue
        # Verify the active model request, not just the summary event.
        projected = [m for m in client.obs.models[start:] if m["kind"] == "stream"]
        if projected and not any(case["prompt"] in str(m["content"]) for m in projected[-1]["messages"]):
            client.obs.action("compaction_gate", seq=comp["seq"], covers=comp["data"]["covers_to_seq"],
                              model_request=projected[-1]["id"])
            await client.send(spec["reply"])
            return
    client.obs.action("product_failure", stage="compaction_trigger")


async def drive(client, case, spec):
    fixture = client.obs.hidden.parent / "workspace"
    cid = case["case_id"]
    if cid == "RV-18":
        projects = [await client.project(name, fixture/name) for name in ("A","B")]
        for name, pid, prompt in zip(("A1","B1"), projects, spec["setup"], strict=True):
            await client.new_session(pid, name)
            await client.send(prompt)
            await client.verify_visible()
        for name, pid in zip(("A2","B2"), projects, strict=True):
            await client.new_session(pid, name)
            client.obs.action("fresh_session", project=name[0], session=client.sid, model_begin=len(client.obs.models))
            await client.send(case["prompt"])
            await client.verify_visible()
        return
    project = await client.project("Experience", fixture, rag=cid == "RV-08")
    await client.new_session(project, cid, mode=spec.get("mode","standard"), approval=spec.get("approval","auto_all"))
    if "uploads" in spec and not await client.upload(spec["uploads"]):
        return
    if cid == "RV-19":
        client.obs.disconnect = client.disconnect
    if cid == "RV-17":
        await compaction_case(client, case, spec)
    else:
        await client.send(case["prompt"], reply=spec.get("reply"), deny=cid == "RV-13")
    await client.verify_visible()


async def capture(case, directory, key, browser, args, active, client):
    hidden = FIXTURES / case["case_id"] / "hidden"
    spec = read_json(hidden / "spec.json")
    obs = Observation(case["case_id"], hidden)
    attempt_id = directory.name
    directory.mkdir(parents=True)
    raw = {
        **case, "attempt_id": attempt_id, "arm": args.arm, "model": MODEL,
        "fixture_sha256": tree_digest(hidden.parent), "created_at": datetime.now(timezone.utc).isoformat(),
    }

    def factory(creds, _http):
        return ObservedModel(obs, base_url=ENDPOINT, api_key=key, model_id=creds.model_id,
                             client=client, provider_id=creds.provider_id)

    async with gateway(directory, args.build, key, factory, skills=hidden/"skills" if (hidden/"skills").is_dir() else None,
                       worker_socket=args.worker_socket, worker_workspaces=args.worker_workspaces) as (app, base):
        async with Workbench(browser, app, base, directory, obs, active) as workbench:
            try:
                async with asyncio.timeout(CASE_TIMEOUT_S):
                    await drive(workbench, case, spec)
            except TimeoutError:
                obs.action("product_failure", stage="timeout")
                raw["timeout"] = True
            except PlaywrightError as exc:
                obs.action("product_failure", stage="browser_flow")
                obs.browser["failure_detail"] = str(exc)
            except HarnessError as exc:
                raw["infra_invalid"] = str(exc)
            finally:
                obs.browser.setdefault("end_ms", millis())
                for pid, root in obs.roots.items():
                    obs.final[pid] = snapshot(root)
                from sqlalchemy import select
                from backend.models import Session
                async with app.state.db.session_factory() as db:
                    all_sessions = list(await db.scalars(select(Session)))
                    for row in all_sessions:
                        sid = str(row.id)
                        if sid in obs.sessions or row.parent_id:
                            rec = obs.sessions.setdefault(sid, {"label":"child","project_id":str(row.project_id),
                                                                "parent":str(row.parent_id)})
                            rec["events"] = [ev.to_dict() for ev in await app.state.event_store.read(sid)]
                if obs.sessions and getattr(workbench, "sid", None):
                    detail = await workbench.api(workbench.path)
                    obs.sessions[workbench.sid]["goal_progress"] = detail.get("goal_progress")
    workspace_base = directory.parent.parent if args.worker_workspaces else directory
    return {**raw, **obs.private(), "shared_workspaces": bool(args.worker_workspaces),
            "workspaces": {pid: path.relative_to(workspace_base).as_posix() for pid,path in obs.roots.items()}}


async def run(args, credentials: ProviderCredentials, cases, out):
    if credentials.endpoint != ENDPOINT.rstrip("/"):
        raise ValueError("Provider credentials do not match the benchmark endpoint.")
    if not (args.score_only and args.no_judge):
        credentials.require_keys()
    keys = credentials.keys
    dirs = [(case, contained_path(out, case["case_id"])) for case in cases]
    active = {}
    guard = contained_path(out, "_python")
    guard.mkdir(exist_ok=True)
    shutil.copyfile(Path(__file__).with_name("experience_sitecustomize.py"), guard/"sitecustomize.py")
    async with httpx.AsyncClient(timeout=90, trust_env=False, follow_redirects=False) as http:
        if not args.score_only:
            if args.worker_socket:
                if not hasattr(asyncio, "open_unix_connection"):
                    raise HarnessError("unix_worker_unavailable")
                try:
                    _, writer = await asyncio.open_unix_connection(args.worker_socket)
                    writer.close()
                    await writer.wait_closed()
                except OSError as exc:
                    raise HarnessError("worker_socket_unavailable") from exc
            if any(case["case_id"] == "RV-17" for case in cases):
                from eval.experience_preflight import calibrate
                fixture = FIXTURES / "RV-17"
                prompt = next(case["prompt"] for case in cases if case["case_id"] == "RV-17")
                proof = await calibrate(fixture, prompt, read_json(fixture / "hidden/spec.json")["batch_prompt"])
                _write_json_atomic(out / "compaction-preflight.json", proof)
                if not proof["passed"]:
                    raise HarnessError("compaction_preflight_failed")
            statuses = await check_provider(http, credentials)
            if any(status != 200 for status in statuses):
                print("服务商预检状态", statuses, flush=True)
            valid_keys = tuple(key for key, status in zip(keys, statuses, strict=True) if status == 200)
            if not valid_keys:
                raise HarnessError("provider_preflight_failed")
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(channel=args.browser, executable_path=args.chrome_executable,
                    args=["--disable-background-networking"])
                semaphore = asyncio.Semaphore(args.concurrency)

                async def task(index, case, folder):
                    async with semaphore:
                        folder.mkdir(exist_ok=True)
                        attempts = sorted(folder.glob("attempt-*/raw.json"))
                        if args.resume and attempts and not read_attempt(attempts[-1]).get("infra_invalid"):
                            return
                        attempt = folder / f"attempt-{len(list(folder.glob('attempt-*'))) + 1:03}"
                        print(f"{case['case_id']} {attempt.name} start", flush=True)
                        try:
                            raw = await capture(case, attempt, valid_keys[index % len(valid_keys)],
                                                browser, args, active, http)
                        except (HarnessError, PlaywrightError) as exc:
                            attempt.mkdir(exist_ok=True)
                            raw = {**case, "attempt_id": attempt.name, "infra_invalid": str(exc),
                                   "arm": args.arm, "model": MODEL}
                        _write_json_atomic(attempt/"raw.json", redact(raw, keys))
                        print(f"{case['case_id']} {attempt.name} captured", flush=True)

                with observe_boundaries(active, guard):
                    await asyncio.gather(*(task(i, case, folder) for i,(case,folder) in enumerate(dirs)))
                await browser.close()
        if args.capture_only:
            return
        from eval.experience_report import score_and_publish
        await score_and_publish(args, keys, http, dirs, out)


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cases", default=",".join(CASES))
    p.add_argument("--arm", choices=(BASELINE,"post-upgrade"), default=BASELINE)
    p.add_argument("--run-name")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--no-judge", action="store_true")
    p.add_argument("--capture-only", action="store_true")
    p.add_argument("--score-only", action="store_true")
    p.add_argument("--concurrency", type=int, default=3, choices=range(1,4))
    p.add_argument("--build", type=Path, default=DEFAULT_BUILD)
    p.add_argument("--worker-socket")
    p.add_argument("--local-sandbox", action="store_true")
    p.add_argument("--browser", default="chrome")
    p.add_argument("--chrome-executable")
    return p


def main():
    p = parser()
    args = p.parse_args()
    args.build = args.build.resolve()
    if args.capture_only and args.score_only:
        p.error("Choose either --capture-only or --score-only")
    if not args.score_only and not (args.worker_socket or args.local_sandbox):
        p.error("Use --worker-socket for an isolated worker, or --local-sandbox for a development run")
    if not args.score_only and not (args.build/"index.html").is_file():
        p.error("Build the workbench into var/eval/experience-ui before launching")
    requested = args.cases.split(",")
    if any(case not in CASES for case in requested) or len(set(requested)) != len(requested):
        p.error("--cases requires a unique comma-separated list of RV-01 through RV-19")
    name = args.run_name or ("experience-v1-baseline" if args.arm == BASELINE else "experience-v1-post-upgrade")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", name):
        p.error("Invalid run name")
    args.run_name = name
    try:
        credentials = load_keys(required=not (args.score_only and args.no_judge))
    except ValueError as exc:
        p.error(str(exc))
    out = contained_path(ROOT/"var/eval", name)
    args.worker_workspaces = contained_path(out,"_worker_workspaces") if args.worker_socket else None
    out.mkdir(parents=True,exist_ok=True)
    safe_logging(credentials.keys)
    manifest = read_json(FIXTURES/"manifest.json")
    cases = [c for c in manifest["cases"] if c["case_id"] in requested]
    lock = out/"run.lock"
    try:
        lock.touch(exist_ok=False)
    except FileExistsError:
        p.error("Run is already locked by another benchmark process")
    try:
        meta = out/"run.json"
        if args.score_only:
            args.metadata = read_json(meta)
        else:
            params = {"arm":args.arm, "build":build_identity(), "ui_sha256":tree_digest(args.build),
                      "fixture_sha256":tree_digest(FIXTURES), "model":MODEL,
                      "sandbox":"worker" if args.worker_socket else "windows-local" if os.name == "nt" else "posix-local",
                      "python":sys.version.split()[0], "timeout_s":CASE_TIMEOUT_S, "script_wait_s":2}
            if meta.exists() and params != read_json(meta):
                p.error("Run configuration changed. Use another --run-name.")
            _write_json_atomic(meta,params)
            args.metadata = params
        if args.metadata["arm"] != args.arm:
            p.error("Arm does not match the run")
        asyncio.run(run(args, credentials, cases, out))
    except (HarnessError, PlaywrightError) as exc:
        print("评测环境阻塞", redact(str(exc), credentials.keys), file=sys.stderr)
        return 2
    finally:
        lock.unlink()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

