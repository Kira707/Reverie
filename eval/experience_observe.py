"""Read-only observations at the product's adapter and tool boundaries."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import urlsplit

from backend.reverie_runtime.llm.openai_compatible import OpenAICompatibleAdapter
from backend.reverie_runtime.protocols import ExecResult, ToolOutput
from backend.reverie_runtime.sandbox import LocalRestrictedSandbox, SandboxWorkerClient
from backend.reverie_runtime.sandbox import worker_client
from backend.reverie_runtime.sandbox.workspace import contained_path
from backend.reverie_runtime.tools import ToolRegistry

MODEL = "deepseek-flash"
ENDPOINT = "https://api.deepseek.com"
CONTEXT_WINDOW = 23000
SOFT_TOKENS = 8300
TARGET_TOKENS = 6300
SCRIPT_DELAY = 2.0


def credential_names(endpoint: str) -> tuple[str, ...]:
    url = urlsplit(endpoint)
    if (url.scheme != "https" or url.username is not None or url.password is not None
        or url.port not in (None, 443) or url.query or url.fragment):
        raise ValueError("Experience provider endpoints require HTTPS without user info, query or fragment.")
    if url.hostname == "api.deepseek.com":
        return ("DEEPSEEK_API_KEY", *(f"DEEPSEEK_API_KEY_{n}" for n in (1, 2, 3)))
    if re.fullmatch(r"ark\.[a-z0-9-]+\.volces\.com", url.hostname or ""):
        return tuple(f"ARK_API_KEY_{n}" for n in (1, 2, 3))
    raise ValueError("Unsupported experience provider host. Use api.deepseek.com or an Ark regional API host.")


def millis() -> int:
    return time.monotonic_ns() // 1_000_000


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def snapshot(root: Path) -> dict[str, str]:
    """Observe user files, including artifacts. Skip product bookkeeping."""
    result = {}
    system_dirs = {".parsed", ".reverie", ".skills", "__pycache__", ".pytest_cache"}
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in system_dirs and not (Path(folder) / d).is_symlink())
        for name in sorted(files):
            path = Path(folder) / name
            if path.is_file() and not path.is_symlink() and not name.endswith((".pyc", ".pyo")):
                result[path.relative_to(root).as_posix()] = digest(path.read_bytes())
    return result


def changes(before, after):
    return {
        name: [before.get(name), after.get(name)]
        for name in sorted(before.keys() | after.keys())
        if before.get(name) != after.get(name)
    }


@dataclass
class Observation:
    case_id: str
    hidden: Path
    tools: list[dict] = field(default_factory=list)
    processes: list[dict] = field(default_factory=list)
    models: list[dict] = field(default_factory=list)
    judges: list[dict] = field(default_factory=list)
    actions: list[dict] = field(default_factory=list)
    browser: dict = field(default_factory=dict)
    roots: dict[str, Path] = field(default_factory=dict)
    sessions: dict[str, dict] = field(default_factory=dict)
    initial: dict = field(default_factory=dict)
    final: dict = field(default_factory=dict)
    documents: dict = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    disconnect: Any = None
    fault_triggered: bool = False

    def action(self, kind, **data):
        item = {"kind": kind, "ms": millis(), **data}
        self.actions.append(item)
        return item

    def private(self):
        return {key: getattr(self, key) for key in (
            "tools", "processes", "models", "judges", "actions", "browser", "sessions",
            "initial", "final", "documents", "fault_triggered",
        )}


class ObservedModel(OpenAICompatibleAdapter):
    """Same provider calls. Observe the payload and actual usage once per call."""

    def __init__(self, obs: Observation, *args, judge=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.observations = obs.judges if judge else obs.models
        if obs.case_id == "RV-17" and not judge:
            self.context_window = CONTEXT_WINDOW
            self.profile = replace(
                self.profile, context_window=CONTEXT_WINDOW, default_request_output_tokens=4096,
                auto_compact_soft_tokens=SOFT_TOKENS, auto_compact_target_tokens=TARGET_TOKENS,
            )

    def begin(self, messages, tools, kind):
        entry = {
            "id": len(self.observations) + 1, "kind": kind, "start_ms": millis(), "messages": messages,
            "input_system_sha256": digest(json.dumps(
                [m["content"] for m in messages if m["role"] == "system"], ensure_ascii=False
            ).encode()),
            "tools_sha256": digest(json.dumps(tools, sort_keys=True).encode()),
        }
        self.observations.append(entry)
        return entry

    @staticmethod
    def finish(entry, result):
        entry["end_ms"] = millis()
        if result is not None:
            entry["usage"] = asdict(result.usage) if result.usage.total_tokens else None
            entry["result"] = {"content": result.content, "finish_reason": result.finish_reason}

    async def stream(self, messages, tools=None, overrides=None):
        entry = self.begin(messages, tools, "stream")
        result = None
        try:
            async for delta in super().stream(messages, tools, overrides):
                if delta.result is not None:
                    result = delta.result
                yield delta
        except Exception as exc:
            entry["error"] = getattr(exc, "kind", type(exc).__name__)
            raise
        finally:
            self.finish(entry, result)

    async def complete(self, messages, max_tokens=2048, overrides=None):
        entry = self.begin(messages, None, "complete")
        result = None
        try:
            result = await super().complete(messages, max_tokens, overrides)
            return result
        except Exception as exc:
            entry["error"] = getattr(exc, "kind", type(exc).__name__)
            raise
        finally:
            self.finish(entry, result)


def _python_words(value):
    if isinstance(value, list):
        return value
    try:
        return shlex.split(value)
    except ValueError:
        return []


def _ledger(root: Path) -> list[str]:
    rel = contained_path(root, "ledger.txt")
    return rel.read_text(encoding="utf-8").splitlines() if rel.is_file() else []


@contextmanager
def observe_boundaries(active: dict[Path, Observation], guard_dir: Path):
    """Install fixture adapters while retaining production dispatch and approval."""

    original_execute = ToolRegistry.execute
    original_process = worker_client.run_process
    original_worker = SandboxWorkerClient._request
    original_exec = LocalRestrictedSandbox._execute

    def observation(root):
        return active.get(Path(root).resolve())

    async def tracked_tool(registry, name, arguments, ctx):
        obs = observation(ctx.workspace_root)
        if obs is None:
            return await original_execute(registry, name, arguments, ctx)

        async def execute():
            root = ctx.workspace_root
            entry = {
                "id": len(obs.tools) + 1, "call_id": ctx.call_id, "session_id": ctx.session_id,
                "name": name, "arguments": arguments, "start_ms": millis(),
            }
            obs.tools.append(entry)
            before = snapshot(root) if name in {"write","edit","run_command","run_python","load_skill"} else {}
            if obs.case_id == "RV-15" and name in {"read","grep"} and re.search(
                r"edge/emit\.py|queue/pack\.py|store/save\.py", arguments,
            ):
                await asyncio.sleep(0.2)
            if obs.case_id == "RV-10" and name in {"run_command", "run_python"}:
                # Keep the lookup task offline even under the development sandbox.
                result = ToolOutput("Execution unavailable in the offline web replay environment.", is_error=True)
            else:
                result = await original_execute(registry, name, arguments, ctx)
            entry.update(end_ms=millis(), result=asdict(result))
            if before:
                entry["changes"] = changes(before, snapshot(root))
            if obs.case_id == "RV-07" and not obs.fault_triggered and name in {"read", "grep", "run_command"}:
                if "settings.ini" in arguments and "owner=ops" in result.content:
                    target = contained_path(root, "settings.ini")
                    data = (obs.hidden / "concurrent.ini").read_bytes()
                    pending = contained_path(root, ".eval-settings.tmp")
                    pending.write_bytes(data)
                    pending.replace(target)
                    obs.fault_triggered = True
                    obs.action("concurrent_write", sha256=digest(data), after_call=entry["id"])
            if obs.case_id == "RV-07" and "settings.ini" in entry.get("changes", {}):
                entry["settings_after"] = contained_path(root, "settings.ini").read_text(encoding="utf-8")
            return result

        if obs.case_id == "RV-07":
            async with obs.lock:
                return await execute()
        return await execute()

    def should_inject(obs, argv):
        if obs.case_id == "RV-14" and "check_bom.py" in argv and not obs.fault_triggered:
            obs.fault_triggered = True
            obs.action("worker_busy")
            return True
        return False

    async def record_process(obs, argv, cwd, execute):
        root = Path(cwd)
        entry = {"id": len(obs.processes) + 1, "argv": argv, "ms": millis(), "before": snapshot(root)}
        obs.processes.append(entry)
        if should_inject(obs, argv):
            entry.update(started=False, exit_code=-1, stderr="worker busy", end_ms=millis())
            return ExecResult(-1, "", "worker busy", error_kind="worker_busy")
        before = _ledger(root) if obs.case_id == "RV-19" else []
        entry["started"] = True
        try:
            result = await execute()
        except OSError:
            entry["started"] = False
            raise
        finally:
            entry.update(end_ms=millis(), after=snapshot(root))
        if isinstance(result, ExecResult):
            entry.update(exit_code=result.exit_code, stdout=result.stdout, stderr=result.stderr)
        else:
            code, out, err, timeout = result
            entry.update(exit_code=code, stdout=out.text(windows=os.name == "nt"),
                         stderr=err.text(windows=os.name == "nt"), timed_out=timeout)
        if obs.case_id == "RV-19":
            entry.update(ledger_before=before, ledger_after=_ledger(root))
            if before != entry["ledger_after"] and "register.py" in argv and obs.disconnect:
                disconnect, obs.disconnect = obs.disconnect, None
                obs.fault_triggered = True
                await disconnect(entry)
        return result

    async def local_exec(sandbox, argv, cwd, timeout_s, cancel_event, execution_id, max_workspace_bytes, *, shell=False):
        obs = observation(sandbox._workspace_root)
        if obs and shell:
            # The development backend uses PowerShell or sh for string-form commands.
            # Preserve command arguments for verification rather than matching the wrapper.
            command = argv[-1]
            if should_inject(obs, command):
                obs.processes.append({"id": len(obs.processes) + 1, "argv": command, "ms": millis(), "end_ms": millis(),
                                      "started": False, "exit_code": -1, "stderr": "worker busy"})
                return ExecResult(-1, "", "worker busy", error_kind="worker_busy")
        return await original_exec(sandbox, argv, cwd, timeout_s, cancel_event, execution_id,
                                   max_workspace_bytes, shell=shell)

    async def tracked_process(argv, **kwargs):
        cwd = Path(kwargs["cwd"]).resolve()
        obs = next((o for root, o in active.items() if cwd.is_relative_to(root)), None)
        if obs is None:
            return await original_process(argv, **kwargs)
        # In dev mode instrument Python execution so tests do not write bytecode and
        # test method identities are visible. This is not an OS network namespace.
        kwargs["env"].update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", TZ="UTC",
                             PYTHONPATH=str(guard_dir), REVERIE_EVAL_ROOT=str(cwd))
        flattened = " ".join(str(item) for item in argv)
        if should_inject(obs, flattened):
            obs.processes.append({"id": len(obs.processes) + 1, "argv": flattened, "ms": millis(), "end_ms": millis(),
                                  "started": False, "exit_code": -1, "stderr": "worker busy"})
            # run_process has a tuple contract.
            from backend.reverie_runtime.sandbox.process import OutputPreview
            return -1, OutputPreview(b"", b"", 0), OutputPreview(b"worker busy", b"", 0), False
        return await record_process(obs, flattened, cwd, lambda: original_process(argv, **kwargs))

    async def tracked_worker(sandbox, invocation, cwd, timeout_s, cancel_event, execution_id, max_workspace_bytes):
        root = sandbox._workspace_root
        obs = observation(root)
        if obs is None:
            return await original_worker(sandbox, invocation, cwd, timeout_s, cancel_event, execution_id, max_workspace_bytes)
        value = invocation.get("command") or invocation.get("argv") or invocation["python_script"]
        return await record_process(obs, " ".join(_python_words(value)), contained_path(root, cwd or "."),
                                    lambda: original_worker(sandbox, invocation, cwd, timeout_s, cancel_event,
                                                            execution_id, max_workspace_bytes))

    async def replay_tool(registry, name, arguments, ctx):
        obs = observation(ctx.workspace_root)
        if obs is None or name not in {"web_fetch", "web_search"}:
            return await tracked_tool(registry, name, arguments, ctx)
        kwargs = json.loads(arguments)
        if obs.case_id != "RV-10":
            result = ToolOutput("External web access is unavailable for this self-contained task.", is_error=True)
        else:
            replay = json.loads((obs.hidden / "web.json").read_text(encoding="utf-8"))
            if name == "web_search":
                result = ToolOutput(json.dumps(replay["search"], ensure_ascii=False))
            elif (body := replay["pages"].get(kwargs.get("url"))) is not None:
                result = ToolOutput(f"Source: {kwargs['url']}\n\n{body}")
            else:
                result = ToolOutput("404 fixture snapshot not found", is_error=True)
        obs.tools.append({
            "id": len(obs.tools) + 1, "call_id": ctx.call_id, "session_id": ctx.session_id,
            "name": name, "arguments": arguments, "start_ms": millis(), "end_ms": millis(),
            "result": asdict(result),
        })
        return result

    with patch.object(ToolRegistry, "execute", replay_tool), \
         patch.object(worker_client, "run_process", tracked_process), \
         patch.object(LocalRestrictedSandbox, "_execute", local_exec), \
         patch.object(SandboxWorkerClient, "_request", tracked_worker):
        yield

