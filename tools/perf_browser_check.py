"""Reverie automated browser streaming performance gate (tools/perf_browser_check.py).

Spins up a zero-dependency local HTTP + real SSE mock server serving `frontend/dist`,
launches headless Chromium via Playwright, injects:
  - 500 historical SessionEvents (83 turns) to verify bounded DOM sliding window
  - 4,000 high-frequency `assistant/chunk` SSE frames to stress StreamBatcher +
    eventProjector + CSS.highlights zero-node streamFeather

Asserts:
  1. Bounded DOM window is active (`visible_turns <= 60`) and DOM count stays bounded
     (no linear O(N) DOM node explosion across 4,000 streaming chunks).
  2. Max main-thread requestAnimationFrame gap during the 4,000-chunk burst < 200ms.
  3. Zero active CSS.highlights ranges and zero DOM mutations during post-stream idle
     (strict 0fps idle state).
  4. Zero uncaught page errors.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIST_DIR = REPO_ROOT / "frontend" / "dist"

PROJECT_ID = "proj-perf-gate"
SESSION_ID = "sess-perf-gate"
STREAM_SENTINEL = "PERF_STREAM_COMPLETE_4000"


def _build_historical_events(total_events: int) -> list[dict[str, Any]]:
    """Generate a deterministic, schema-valid SessionEvent list of length `total_events`."""
    if total_events < 12:
        raise ValueError("total_events must be at least 12")

    events: list[dict[str, Any]] = []
    base_ts = 1_730_000_000_000
    seq = 1

    events.append(
        {
            "seq": seq,
            "type": "config/snapshot",
            "time_ms": base_ts + seq * 10,
            "data": {
                "system_prompt": "Reverie Perf Gate System Prompt",
                "tools_hash": "perf-gate-hash",
                "mode": "standard",
            },
        }
    )
    seq += 1

    # Each full turn emits 6 events: user, tool/call, tool/result, assistant, llm/usage, turn/end.
    full_turns = (total_events - 1) // 6
    long_code_block = "\n".join(
        ["```python"]
        + [f"def bench_line_{i:02d}(x: int) -> int: return x + {i}" for i in range(1, 55)]
        + ["```"]
    )

    for t in range(1, full_turns + 1):
        call_id = f"call-hist-{t}"
        user_text = f"历史轮次 #{t}：检查系统模块 {t} 的事件投影状态与缓存前缀命中。"
        events.append(
            {
                "seq": seq,
                "type": "user/message",
                "time_ms": base_ts + seq * 10,
                "data": {"content": user_text, "attachments": []},
            }
        )
        seq += 1

        events.append(
            {
                "seq": seq,
                "type": "tool/call",
                "time_ms": base_ts + seq * 10,
                "data": {
                    "tool_call_id": call_id,
                    "name": "read",
                    "arguments": json.dumps({"path": f"docs/module_{t}.md"}),
                },
            }
        )
        seq += 1

        events.append(
            {
                "seq": seq,
                "type": "tool/result",
                "time_ms": base_ts + seq * 10,
                "data": {
                    "tool_call_id": call_id,
                    "name": "read",
                    "content": f"module_{t}: ok (cached_prefix=true)",
                    "is_error": False,
                },
            }
        )
        seq += 1

        assistant_text = (
            f"已完成第 {t} 轮检查：事件序列连续、Prefix Cache 稳定。\n\n{long_code_block}"
            if t == full_turns
            else f"已完成第 {t} 轮检查：模块 {t} 投影结果一致，延迟 18ms。"
        )
        events.append(
            {
                "seq": seq,
                "type": "assistant/message",
                "time_ms": base_ts + seq * 10,
                "data": {"content": assistant_text, "tool_calls": [], "finish_reason": "stop"},
            }
        )
        seq += 1

        events.append(
            {
                "seq": seq,
                "type": "llm/usage",
                "time_ms": base_ts + seq * 10,
                "data": {
                    "model": "deepseek-v4.1-flash",
                    "prompt_tokens": 1800 + t * 24,
                    "completion_tokens": 96,
                    "cached_tokens": 1400 + t * 20,
                    "total_tokens": 1896 + t * 24,
                    "cost_usd": 0.00018,
                },
            }
        )
        seq += 1

        events.append(
            {
                "seq": seq,
                "type": "turn/end",
                "time_ms": base_ts + seq * 10,
                "data": {"turn_id": f"turn-{t}", "stop_reason": "completed"},
            }
        )
        seq += 1

    # Pad remaining events to hit exact `total_events` count.
    while len(events) < total_events:
        events.append(
            {
                "seq": seq,
                "type": "context/injected",
                "time_ms": base_ts + seq * 10,
                "data": {
                    "source": "perf_gate",
                    "key": f"tail_probe_{seq}",
                    "content": "Bounded tail injection probe.",
                },
            }
        )
        seq += 1

    return events


def _build_stream_chunks(chunk_count: int) -> list[str]:
    """Build `chunk_count` streaming text deltas including a >=50-line code block and end sentinel."""
    # Reserve final 56 chunks for a fenced code block + sentinel so long-code sticky/collapse is also exercised.
    code_lines = ["\n\n```python\n"] + [
        f"val_{i:02d} = compute_stream_metric({i})\n" for i in range(1, 53)
    ] + ["```\n\n", f"压测完成标志：{STREAM_SENTINEL}"]

    prose_budget = max(1, chunk_count - len(code_lines))
    chunks: list[str] = []
    tokens = [
        "Reverie ",
        "Smoked ",
        "Optical ",
        "streaming ",
        "batcher ",
        "frame ",
        "projection ",
        "zero-node ",
        "highlight ",
        "pipeline. ",
    ]
    for i in range(prose_budget):
        if i > 0 and i % 40 == 0:
            chunks.append(f"\n\n**段 {i // 40}**：")
        else:
            chunks.append(tokens[i % len(tokens)])

    chunks.extend(code_lines)
    return chunks[:chunk_count]


def _make_handler(
    dist_dir: Path,
    historical_events: list[dict[str, Any]],
    stream_chunks: list[str],
    flush_batch_size: int,
    flush_sleep_s: float,
) -> type[BaseHTTPRequestHandler]:
    now_iso = "2026-11-28T06:00:00Z"
    full_stream_text = "".join(stream_chunks)
    state = {
        "latest_seq": historical_events[-1]["seq"],
        "stream_dispatched": False,
        "stream_duration_ms": 0.0,
    }

    class PerfMockHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, payload: Any, status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/")
            target = (dist_dir / clean).resolve() if clean else (dist_dir / "index.html").resolve()
            dist_root = dist_dir.resolve()
            if not str(target).startswith(str(dist_root)) or not target.is_file():
                target = dist_root / "index.html"
            data = target.read_bytes()
            mime, _ = mimetypes.guess_type(str(target))
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if not path.startswith("/api/"):
                self._send_static(path)
                return

            if path == "/api/auth/me":
                self._send_json(
                    {
                        "id": "u-perf",
                        "username": "perf_tester",
                        "display_name": "Perf Tester",
                        "avatar_url": None,
                        "email": "perf@reverie.local",
                        "role": "admin",
                        "status": "active",
                        "is_demo": False,
                        "preferences": {
                            "theme": "light",
                            "language": "zh-CN",
                            "default_provider_id": "platform",
                            "default_model_id": "deepseek-v4.1-flash",
                            "default_thinking_effort": "medium",
                            "auto_approve_writes": True,
                            "auto_approve_exec": False,
                            "auto_compact": True,
                            "max_steps": 20,
                        },
                        "expires_at": None,
                        "created_at": now_iso,
                    }
                )
                return

            if path == "/api/account/quota":
                self._send_json(
                    {
                        "quota_usd_limit": 20.0,
                        "quota_usd_used": 0.12,
                        "quota_usd_remaining": 19.88,
                        "updated_at": now_iso,
                    }
                )
                return

            if path == "/api/providers":
                self._send_json(
                    {
                        "providers": [
                            {
                                "id": "platform",
                                "name": "内置体验模型",
                                "protocol": "openai",
                                "base_url": "",
                                "masked_key": None,
                                "enabled_models": ["deepseek-v4.1-flash"],
                                "is_active": True,
                                "is_builtin": True,
                                "created_at": None,
                                "updated_at": None,
                            }
                        ]
                    }
                )
                return

            if path == "/api/projects/tree":
                self._send_json(
                    {
                        "projects": [
                            {
                                "id": PROJECT_ID,
                                "owner_id": "u-perf",
                                "name": "Perf Gate Project",
                                "description": "Automated browser streaming benchmark project",
                                "is_default": True,
                                "rag_enabled": False,
                                "default_mode": "standard",
                                "settings_json": {},
                                "created_at": now_iso,
                                "updated_at": now_iso,
                                "sessions": [
                                    {
                                        "id": SESSION_ID,
                                        "project_id": PROJECT_ID,
                                        "user_id": "u-perf",
                                        "parent_id": None,
                                        "forked_from_id": None,
                                        "forked_at_seq": None,
                                        "title": "Perf 500+4000 Stream Session",
                                        "mode": "standard",
                                        "status": "idle",
                                        "task_state": "idle",
                                        "is_pinned": False,
                                        "has_unread": False,
                                        "preset_id": None,
                                        "agent_role": None,
                                        "provider_id": "platform",
                                        "model_id": "deepseek-v4.1-flash",
                                        "thinking_effort": "medium",
                                        "step_count": 83,
                                        "total_tokens": 12450,
                                        "model_overrides_json": {"model": "deepseek-v4.1-flash"},
                                        "created_at": now_iso,
                                        "updated_at": now_iso,
                                    }
                                ],
                            }
                        ]
                    }
                )
                return

            if path == f"/api/projects/{PROJECT_ID}/files":
                self._send_json({"project_id": PROJECT_ID, "tree": [], "entries": []})
                return

            if path == f"/api/sessions/{SESSION_ID}":
                self._send_json(
                    {
                        "id": SESSION_ID,
                        "project_id": PROJECT_ID,
                        "user_id": "u-perf",
                        "parent_id": None,
                        "forked_from_id": None,
                        "forked_at_seq": None,
                        "title": "Perf 500+4000 Stream Session",
                        "mode": "standard",
                        "status": "idle",
                        "task_state": "idle",
                        "is_pinned": False,
                        "has_unread": False,
                        "preset_id": None,
                        "agent_role": None,
                        "provider_id": "platform",
                        "model_id": "deepseek-v4.1-flash",
                        "thinking_effort": "medium",
                        "step_count": 83,
                        "total_tokens": 12450,
                        "model_overrides_json": {"model": "deepseek-v4.1-flash"},
                        "created_at": now_iso,
                        "updated_at": now_iso,
                        "usage": {
                            "prompt_tokens": 9600,
                            "completion_tokens": 2850,
                            "cached_tokens": 7200,
                            "total_tokens": 12450,
                            "cache_hit_rate": 0.75,
                            "cost_usd": 0.015,
                            "step_count": 83,
                            "child_session_count": 0,
                        },
                        "latest_seq": state["latest_seq"],
                        "goal_progress": None,
                    }
                )
                return

            if path in (
                f"/api/sessions/{SESSION_ID}/messages",
                f"/api/sessions/{SESSION_ID}/events/page",
            ):
                self._send_json(
                    {
                        "session_id": SESSION_ID,
                        "events": historical_events,
                        "has_more": False,
                        "next_before": None,
                        "next_after": None,
                        "total_count": len(historical_events),
                    }
                )
                return

            if path == f"/api/sessions/{SESSION_ID}/status":
                self._send_json(
                    {
                        "session_id": SESSION_ID,
                        "mode": "standard",
                        "task_state": "idle",
                        "provider_id": "platform",
                        "model_id": "deepseek-v4.1-flash",
                        "thinking_effort": "medium",
                        "context": {
                            "used_tokens": 9600,
                            "limit_tokens": 128000,
                            "usage_ratio": 0.075,
                            "cached_tokens": 7200,
                            "cache_hit_rate": 0.75,
                            "prefix_cached_tokens": 7200,
                        },
                        "session_usage": {
                            "prompt_tokens": 9600,
                            "completion_tokens": 2850,
                            "cached_tokens": 7200,
                            "total_tokens": 12450,
                            "cache_hit_rate": 0.75,
                            "cost_usd": 0.015,
                            "step_count": 83,
                            "child_session_count": 0,
                        },
                        "quota": {
                            "quota_usd_limit": 20.0,
                            "quota_usd_used": 0.12,
                            "quota_usd_remaining": 19.88,
                            "updated_at": now_iso,
                        },
                    }
                )
                return

            if path == f"/api/sessions/{SESSION_ID}/turns":
                self._send_json([])
                return

            self._send_json({})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            length = int(self.headers.get("Content-Length", "0") or "0")
            body_raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(body_raw.decode("utf-8"))
            except Exception:
                body = {}

            if path != f"/api/sessions/{SESSION_ID}/messages":
                self._send_json({"ok": True})
                return

            user_content = str(body.get("content", "Run 4000 chunk streaming benchmark"))
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

            t0 = time.perf_counter()
            seq = historical_events[-1]["seq"] + 1
            now_ms = int(time.time() * 1000)

            def _emit_events(batch: list[dict[str, Any]]) -> None:
                payload = "".join(
                    f"data: {json.dumps(ev, ensure_ascii=False)}\n\n" for ev in batch
                ).encode("utf-8")
                self.wfile.write(payload)
                self.wfile.flush()

            # 1. Emit user/message
            _emit_events(
                [
                    {
                        "seq": seq,
                        "type": "user/message",
                        "time_ms": now_ms,
                        "data": {"content": user_content, "attachments": []},
                    }
                ]
            )
            seq += 1

            # 2. Emit 4,000 high-frequency assistant/chunk events in real streamed micro-batches
            pending: list[dict[str, Any]] = []
            for idx, delta in enumerate(stream_chunks, start=1):
                pending.append(
                    {
                        "seq": seq,
                        "type": "assistant/chunk",
                        "time_ms": now_ms + idx,
                        "data": {"delta": delta},
                    }
                )
                seq += 1
                if len(pending) >= flush_batch_size:
                    _emit_events(pending)
                    pending.clear()
                    if flush_sleep_s > 0:
                        time.sleep(flush_sleep_s)

            if pending:
                _emit_events(pending)
                pending.clear()

            # 3. Emit terminal assistant/message, llm/usage, turn/end, and [DONE]
            terminal_events = [
                {
                    "seq": seq,
                    "type": "assistant/message",
                    "time_ms": int(time.time() * 1000),
                    "data": {"content": full_stream_text, "tool_calls": [], "finish_reason": "stop"},
                },
                {
                    "seq": seq + 1,
                    "type": "llm/usage",
                    "time_ms": int(time.time() * 1000) + 1,
                    "data": {
                        "model": "deepseek-v4.1-flash",
                        "prompt_tokens": 11200,
                        "completion_tokens": 4000,
                        "cached_tokens": 8400,
                        "total_tokens": 15200,
                        "cost_usd": 0.0028,
                    },
                },
                {
                    "seq": seq + 2,
                    "type": "turn/end",
                    "time_ms": int(time.time() * 1000) + 2,
                    "data": {"turn_id": "turn-perf-4000", "stop_reason": "completed"},
                },
            ]
            _emit_events(terminal_events)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

            state["latest_seq"] = seq + 2
            state["stream_dispatched"] = True
            state["stream_duration_ms"] = (time.perf_counter() - t0) * 1000.0
            self.close_connection = True

    PerfMockHandler.state = state  # type: ignore[attr-defined]
    return PerfMockHandler


def _launch_browser(playwright: Any, channel: str | None) -> tuple[Any, str]:
    """Launch headless Chromium, falling back to system Chrome/Edge if bundled Chromium is absent."""
    candidates: list[tuple[str, dict[str, Any]]]
    if channel and channel != "auto":
        if channel == "chromium":
            candidates = [("bundled-chromium", {"headless": True})]
        else:
            candidates = [(f"channel:{channel}", {"headless": True, "channel": channel})]
    else:
        candidates = [
            ("bundled-chromium", {"headless": True}),
            ("channel:chrome", {"headless": True, "channel": "chrome"}),
            ("channel:msedge", {"headless": True, "channel": "msedge"}),
        ]

    last_err: Exception | None = None
    for label, kwargs in candidates:
        try:
            browser = playwright.chromium.launch(**kwargs)
            return browser, label
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"Unable to launch headless Chromium/Chrome/Edge: {last_err}")


def run_perf_gate(
    *,
    dist_dir: Path,
    history_events_count: int,
    stream_chunks_count: int,
    max_frame_gap_limit_ms: float,
    max_dom_nodes_limit: int,
    max_dom_delta_limit: int,
    channel: str | None,
) -> dict[str, Any]:
    if not (dist_dir / "index.html").is_file():
        raise FileNotFoundError(
            f"Built frontend not found at {dist_dir / 'index.html'}. Run `npm run build` in frontend/ first."
        )

    from playwright.sync_api import sync_playwright

    historical_events = _build_historical_events(history_events_count)
    stream_chunks = _build_stream_chunks(stream_chunks_count)

    # 25 chunks per flush * 0.004s sleep => ~160 flushes across ~0.7-1.1s (high-frequency real stream).
    handler_cls = _make_handler(
        dist_dir=dist_dir,
        historical_events=historical_events,
        stream_chunks=stream_chunks,
        flush_batch_size=25,
        flush_sleep_s=0.004,
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    page_errors: list[str] = []
    console_errors: list[str] = []
    base_url = f"http://127.0.0.1:{port}"

    try:
        with sync_playwright() as p:
            browser, browser_label = _launch_browser(p, channel)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text)
                if msg.type == "error"
                else None,
            )

            # 1. Open Workbench and wait for 500 historical events to project & render
            page.goto(f"{base_url}/workbench/{PROJECT_ID}/{SESSION_ID}", wait_until="domcontentloaded")
            page.locator('[data-chat-scroll="true"]').wait_for(state="visible", timeout=15_000)
            page.locator(f"text=已完成第 {(history_events_count - 1) // 6} 轮检查").wait_for(
                state="visible", timeout=15_000
            )
            page.wait_for_timeout(200)

            pre_metrics = page.evaluate(
                """() => {
                  const scroller = document.querySelector('[data-chat-scroll="true"]');
                  const turns = scroller ? scroller.querySelectorAll('[data-turn-seq]') : [];
                  const expandBtn = Array.from(document.querySelectorAll('button')).find(
                    (b) => (b.textContent || '').includes('更早')
                  );
                  const domBefore = scroller ? scroller.querySelectorAll('*').length : 0;
                  return {
                    visibleTurns: turns.length,
                    hasBoundedExpandButton: Boolean(expandBtn),
                    domBefore,
                    cssHighlightsSupported: typeof CSS !== 'undefined' && 'highlights' in CSS,
                  };
                }"""
            )

            # 2. Install rAF frame-gap & DOM-growth monitor in the page before sending message
            page.evaluate(
                """() => {
                  const scroller = document.querySelector('[data-chat-scroll="true"]');
                  const state = {
                    running: true,
                    lastTs: performance.now(),
                    gaps: [],
                    peakDomNodes: scroller ? scroller.querySelectorAll('*').length : 0,
                    peakHighlightRanges: 0,
                  };
                  window.__revPerfProbe = state;
                  const step = (ts) => {
                    if (!state.running) return;
                    const gap = ts - state.lastTs;
                    state.lastTs = ts;
                    state.gaps.push(gap);
                    if (scroller) {
                      const cnt = scroller.querySelectorAll('*').length;
                      if (cnt > state.peakDomNodes) state.peakDomNodes = cnt;
                    }
                    if (typeof CSS !== 'undefined' && CSS.highlights) {
                      let totalRanges = 0;
                      for (let i = 0; i < 5; i++) {
                        const hl = CSS.highlights.get(`rev-stream-f${i}`);
                        if (hl) totalRanges += hl.size;
                      }
                      if (totalRanges > state.peakHighlightRanges) {
                        state.peakHighlightRanges = totalRanges;
                      }
                    }
                    requestAnimationFrame(step);
                  };
                  requestAnimationFrame(step);
                }"""
            )

            # 3. Trigger the 4,000-chunk high-frequency SSE stream
            textarea = page.locator("textarea").first
            textarea.fill("启动 4000 帧高刷流式渲染压测")
            page.locator('[data-testid="composer-send-btn"]').first.click()

            # Wait for the stream sentinel to appear and the streaming state to settle
            page.locator(f"text={STREAM_SENTINEL}").wait_for(state="visible", timeout=30_000)
            page.locator('[data-testid="composer-send-btn"]').first.wait_for(
                state="visible", timeout=15_000
            )

            stream_metrics = page.evaluate(
                """() => {
                  const state = window.__revPerfProbe;
                  state.running = false;
                  const gaps = state.gaps.slice(1); // ignore initial rAF startup
                  const sorted = [...gaps].sort((a, b) => a - b);
                  const maxGap = sorted.length ? sorted[sorted.length - 1] : 0;
                  const p95Gap = sorted.length
                    ? sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95))]
                    : 0;
                  const scroller = document.querySelector('[data-chat-scroll="true"]');
                  const domAfter = scroller ? scroller.querySelectorAll('*').length : 0;
                  const visibleTurnsAfter = scroller
                    ? scroller.querySelectorAll('[data-turn-seq]').length
                    : 0;
                  const collapseButtons = scroller
                    ? scroller.querySelectorAll('[data-testid="code-collapse-btn"]').length
                    : 0;
                  return {
                    rafFrames: gaps.length,
                    maxFrameGapMs: Number(maxGap.toFixed(2)),
                    p95FrameGapMs: Number(p95Gap.toFixed(2)),
                    peakDomNodes: state.peakDomNodes,
                    peakHighlightRanges: state.peakHighlightRanges,
                    domAfter,
                    visibleTurnsAfter,
                    collapseButtons,
                  };
                }"""
            )

            # 4. Wait for 5-step feathering (5 * 55ms = 275ms) to drain, then verify 0fps idle
            page.wait_for_timeout(700)
            idle_metrics = page.evaluate(
                """() => new Promise((resolve) => {
                  const scroller = document.querySelector('[data-chat-scroll="true"]');
                  let mutations = 0;
                  const observer = new MutationObserver((records) => {
                    mutations += records.length;
                  });
                  if (scroller) {
                    observer.observe(scroller, {
                      childList: true,
                      subtree: true,
                      characterData: true,
                      attributes: true,
                    });
                  }
                  setTimeout(() => {
                    observer.disconnect();
                    let activeHighlightRanges = 0;
                    if (typeof CSS !== 'undefined' && CSS.highlights) {
                      for (let i = 0; i < 5; i++) {
                        const hl = CSS.highlights.get(`rev-stream-f${i}`);
                        if (hl) activeHighlightRanges += hl.size;
                      }
                    }
                    resolve({
                      idleMutations600ms: mutations,
                      activeHighlightRanges,
                    });
                  }, 600);
                })"""
            )

            browser.close()
    finally:
        server.shutdown()
        server.server_close()

    dom_delta = int(stream_metrics["domAfter"]) - int(pre_metrics["domBefore"])
    summary = {
        "browser": browser_label,
        "history_events": history_events_count,
        "stream_chunks": stream_chunks_count,
        "server_stream_duration_ms": round(float(handler_cls.state["stream_duration_ms"]), 2),  # type: ignore[attr-defined]
        "visible_turns_before": pre_metrics["visibleTurns"],
        "visible_turns_after": stream_metrics["visibleTurnsAfter"],
        "has_bounded_expand_button": pre_metrics["hasBoundedExpandButton"],
        "css_highlights_supported": pre_metrics["cssHighlightsSupported"],
        "dom_before": pre_metrics["domBefore"],
        "dom_after": stream_metrics["domAfter"],
        "peak_dom_nodes": stream_metrics["peakDomNodes"],
        "dom_delta": dom_delta,
        "peak_highlight_ranges": stream_metrics["peakHighlightRanges"],
        "collapse_buttons_detected": stream_metrics["collapseButtons"],
        "raf_frames": stream_metrics["rafFrames"],
        "max_frame_gap_ms": stream_metrics["maxFrameGapMs"],
        "p95_frame_gap_ms": stream_metrics["p95FrameGapMs"],
        "idle_mutations_600ms": idle_metrics["idleMutations600ms"],
        "active_highlight_ranges_idle": idle_metrics["activeHighlightRanges"],
        "page_errors": page_errors,
        "console_errors": console_errors,
    }

    failures: list[str] = []
    if not summary["has_bounded_expand_button"] or summary["visible_turns_before"] > 60:
        failures.append(
            f"Bounded DOM window failed: visible_turns={summary['visible_turns_before']}, "
            f"has_expand_btn={summary['has_bounded_expand_button']}"
        )
    if summary["visible_turns_after"] > 60:
        failures.append(
            f"Post-stream visible turns exceeded 60-turn window: {summary['visible_turns_after']}"
        )
    if summary["dom_after"] > max_dom_nodes_limit:
        failures.append(
            f"DOM node count exceeded budget: {summary['dom_after']} > {max_dom_nodes_limit}"
        )
    if summary["dom_delta"] > max_dom_delta_limit:
        failures.append(
            f"DOM node delta across {stream_chunks_count} chunks exceeded budget: "
            f"{summary['dom_delta']} > {max_dom_delta_limit}"
        )
    if summary["peak_highlight_ranges"] > 32:
        failures.append(
            f"CSS.highlights active range count exceeded 32-range cap: {summary['peak_highlight_ranges']}"
        )
    if summary["max_frame_gap_ms"] >= max_frame_gap_limit_ms:
        failures.append(
            f"Max rAF frame gap exceeded {max_frame_gap_limit_ms}ms: {summary['max_frame_gap_ms']}ms"
        )
    if summary["active_highlight_ranges_idle"] != 0:
        failures.append(
            f"Residual CSS.highlights ranges after stream idle: {summary['active_highlight_ranges_idle']}"
        )
    if summary["idle_mutations_600ms"] != 0:
        failures.append(
            f"Non-zero DOM mutations during 0fps idle window: {summary['idle_mutations_600ms']}"
        )
    if summary["collapse_buttons_detected"] < 1:
        failures.append("Expected >=1 collapsible long code block (>=48 lines) to be rendered")
    if page_errors:
        failures.append(f"Uncaught page errors: {page_errors}")

    summary["passed"] = len(failures) == 0
    summary["failures"] = failures
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Reverie Playwright browser streaming performance gate."
    )
    parser.add_argument("--dist", type=Path, default=DEFAULT_DIST_DIR)
    parser.add_argument("--history-events", type=int, default=500)
    parser.add_argument("--stream-chunks", type=int, default=4000)
    parser.add_argument("--max-frame-gap-ms", type=float, default=200.0)
    parser.add_argument("--max-dom-nodes", type=int, default=4500)
    parser.add_argument("--max-dom-delta", type=int, default=500)
    parser.add_argument(
        "--channel",
        type=str,
        default="auto",
        help="Browser launch channel: auto | chromium | chrome | msedge",
    )
    args = parser.parse_args()

    result = run_perf_gate(
        dist_dir=args.dist,
        history_events_count=args.history_events,
        stream_chunks_count=args.stream_chunks,
        max_frame_gap_limit_ms=args.max_frame_gap_ms,
        max_dom_nodes_limit=args.max_dom_nodes,
        max_dom_delta_limit=args.max_dom_delta,
        channel=args.channel,
    )

    print("=" * 72)
    print("Reverie Browser Streaming Performance Gate (tools/perf_browser_check.py)")
    print("=" * 72)
    print(f"  Browser                 : {result['browser']}")
    print(f"  History Events Injected : {result['history_events']} (visible turns: {result['visible_turns_before']} -> {result['visible_turns_after']})")
    print(f"  Streaming Chunks Burst  : {result['stream_chunks']} in {result['server_stream_duration_ms']} ms")
    print(f"  DOM Nodes (Chat Stream) : before={result['dom_before']}  peak={result['peak_dom_nodes']}  after={result['dom_after']}  delta={result['dom_delta']:+d}")
    print(f"  CSS.highlights Ranges   : supported={result['css_highlights_supported']}  peak={result['peak_highlight_ranges']} (<=32)  idle={result['active_highlight_ranges_idle']}")
    print(f"  Main-Thread rAF Gaps    : frames={result['raf_frames']}  p95={result['p95_frame_gap_ms']} ms  max={result['max_frame_gap_ms']} ms (<{args.max_frame_gap_ms} ms)")
    print(f"  Long Code Collapse UI   : {result['collapse_buttons_detected']} detected")
    print(f"  Idle Stability (600ms)  : mutations={result['idle_mutations_600ms']} (0fps invariant)")
    print(f"  Page / Console Errors   : page={len(result['page_errors'])}  console={len(result['console_errors'])}")
    print("-" * 72)

    if result["passed"]:
        print("[PASS] All browser streaming performance & 0fps idle invariants satisfied.")
        return 0

    for failure in result["failures"]:
        print(f"[FAIL] {failure}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
