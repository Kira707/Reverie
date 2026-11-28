<div align="center">

# Reverie

[简体中文](./README.md) | **English**

**A White-Box, Event-Sourced General-Purpose Agent Workbench for Research & Engineering**

Event-Sourced Replay · Cache-Aware Projection · Network-Isolated Sandbox · Hybrid RAG Citations · Controllable Autonomy

[Key Features](#key-features) · [Architecture](#workflow--system-architecture) · [Benchmarks](#reliability--benchmarks) · [Quick Start](#quick-start) · [Engineering Details](#engineering-details)

![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?style=flat-square&logo=react&logoColor=111827)
![FastAPI](https://img.shields.io/badge/FastAPI-Async-009688?style=flat-square&logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-336791?style=flat-square&logo=postgresql&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-4CC61E?style=flat-square)
![Runtime Gates](https://img.shields.io/badge/Gates-20%20Checks%20%2B%2037%20Tests-3B82F6?style=flat-square)

<!-- TODO: Place workbench screenshots/GIFs under docs/assets/ and uncomment below -->
<!--
<img src="./docs/assets/reverie-workbench-hero.png" alt="Reverie Workbench" width="100%" />
<sub>Reverie three-pane optical workbench: inline diffs, horizontal context waterline bar, prompt blocks, and event-sourcing inspector</sub>
-->

</div>

---

## Key Features

- **Full White-Box Observability**: Every user prompt, tool invocation, context compaction, and dynamic injection is persisted as an immutable event. Inspect the exact segmented Prompt Blocks sent to the LLM, live Prefix Cache hit ratio, and per-session cost at any time.
- **Branching Exploration & Lossless Rollback**: Fork a parallel session from any stable assistant message to compare alternative paths, or roll back the last user turn to revise and resend. Historical events are never physically mutated or deleted, and refreshes resume seamlessly via `after_seq`.
- **Two-Tier Document Retrieval Out of the Box**: Uploaded PDFs and DOCX files are automatically parsed into structured Markdown under `.parsed/` in an isolated worker process so the agent can immediately investigate via `glob`, `grep`, and paginated `read`. Enable Hybrid RAG (`pgvector` + `tsvector` RRF + Rerank) per project to get clickable `[ref:chunk_id]` pills that jump straight to highlighted source lines.
- **Controllable Autonomy (`Standard` / `Plan` / `Goal`) & HITL Approvals**: Switch smoothly between interactive execution (**Standard**), read-only planning with explicit plan approval before unlocking writes (**Plan**), and autonomous objective loops guarded by step, USD cost, and consecutive-error circuit breakers (**Goal**). High-risk commands and code runs pause cleanly for human approval.
- **Network-Isolated Code Sandbox & Inline Artifact Previews**: Python plotting and CLI commands execute inside a resident `network_mode: none`, read-only rootfs `sandbox-worker` container with hard resource limits. Generated PNG/SVG charts, CSV tables, and file edit Unified Diffs render directly inside the workbench.
- **Hot-Reloadable Skills, Presets & MCP Bridges**: Drop `SKILL.md` packages into `data/skills/` without restarting (supports Pull loading and tail-adjacent Auto-Injection with line-accurate frontmatter diagnostics), alongside Character Card V2, prompt presets, keyword-triggered Lorebooks, and standard MCP Server tool bridges.
- **Verified Long-Session Smoothness & Defense-in-Depth**: Engineered for sustained multi-step sessions with bounded DOM windows, strict `0fps` idle consumption, high Prefix Cache hit rates, and 20 automated runtime & security checks covering path containment, anti-DNS-rebinding SSRF, CSRF, and BYOK encryption.

---

## Workflow & System Architecture

Reverie strictly separates the **Agent Runtime** from the **Web Gateway**. **`reverie_runtime`** is a standalone pure-Python event-sourced kernel with zero Web or ORM imports—powering both the multi-tenant web workbench and offline deterministic benchmarks through pluggable `Protocol` seams.

Typical workflows:
1. **Document & Codebase Research**: Upload papers or source files → automatic companion Markdown conversion under `.parsed/` → autonomous multi-step `grep`/`read` verification or Hybrid RAG `kb_search` with line-anchored citations.
2. **Plan-First Analysis & Charting**: Explore in `Plan` mode → approve the proposed steps to unlock write/exec tools → run Python in the isolated sandbox to emit charts/CSVs to `.artifacts/` → preview inline and export as ZIP.
3. **Long-Horizon Autonomous Goals**: Define acceptance criteria and hard budget caps in `Goal` mode → monitor live circuit-breaker telemetry and the horizontal context waterline → rely on automatic cache-aware compaction or manual `/compact` with a custom `keep_hint`.

```mermaid
flowchart TD
    subgraph L1["Layer 1: Optical Workbench Client (frontend/)"]
        UI["React 19 + TypeScript · Three-Pane Shell · Inline Diff · White-Box Inspector · Eval Dashboard"]
    end

    subgraph L2["Layer 2: Async Gateway & Services (backend/{routers,services})"]
        GW["FastAPI REST / SSE · Detached TurnManager · Auth & Quotas · ProcessPool Parsing · Hybrid RAG"]
    end

    subgraph L3["Layer 3: Standalone Runtime Kernel (backend/reverie_runtime/ · Zero Web/ORM)"]
        RT["RuntimeContext · ReAct Engine · Append-Only EventStore · derive_messages() · HookBus · ToolRegistry · Zero-SDK Streaming LLM"]
    end

    subgraph L4["Layer 4: Isolated Execution & Infrastructure"]
        SBX["Resident sandbox-worker (Unix Socket · network_mode: none · setrlimit)"]
        INFRA[("PostgreSQL 16 (pgvector) · Redis 7 · Contained Project Workspaces")]
    end

    L1 -->|"HTTPS JSON / SSE (after_seq)"| L2
    L2 --> L3
    L3 -->|"Protocol Seams"| SBX
    L2 --> INFRA
    L3 -.->|"Direct Offline Driver"| EVAL["Offline Ablation Eval (eval/) & Gates (tools/)"]
```

- **Frontend (`frontend/`)**: Pure `eventProjector` folding, single-`rAF` `streamBatcher`, and zero-DOM-node `CSS.highlights` text feathering for jank-free long streaming runs.
- **Gateway (`backend/{routers,services,models,schemas}`)**: Runs agent turns inside detached `asyncio.Task` workers so browser disconnects never abort in-flight progress; handles multi-tenant isolation, invite quotas, BYOK AES-256-GCM secrets, PDF parsing, and Hybrid RAG.
- **Runtime Kernel (`backend/reverie_runtime/`)**: AST-verified zero `fastapi`/`sqlalchemy`/`redis` imports; `derive_messages()` is the single pure function allowed to project `SessionEvent` logs into LLM `messages`.
- **Execution & Storage (`sandbox_worker/` + Postgres + Redis)**: Executes untrusted code inside a networkless resident container; the backend container never mounts host `docker.sock`.

---

## Reliability & Benchmarks

### 1. High-Frequency Streaming Browser Stress Test (Playwright + Headless Chromium)

Reverie ships an automated browser performance gate ([`tools/perf_browser_check.py`](./tools/perf_browser_check.py)) that loads **500 historical events** and bursts **4,000 high-frequency `assistant/chunk` SSE frames** in under a second:

| Metric | Measured Result | Gate Threshold | Status |
| :--- | :--- | :--- | :--- |
| Historical Event Window | 500 events bounded to `40` rendered turns | `<= 60` visible turns | PASS |
| 4,000-Chunk Burst Duration | `775.46 ms` end-to-end | Zero dropped frames / errors | PASS |
| Chat Stream DOM Delta | `1,507` before → `1,709` peak (`+202` nodes) | Bounded (no `O(N)` explosion) | PASS |
| Main-Thread `rAF` Gap | **P95 `27.8 ms`** / **Max `61.1 ms`** | `< 200 ms` | PASS |
| `CSS.highlights` Feathering | Peak `18` ranges (`0` after stream end) | `<= 32` active ranges | PASS |
| Post-Stream Idle (600 ms) | **`0` DOM mutations · `0` ranges · `0` errors** | Strict `0fps` idle | PASS |

### 2. Multi-Hop Retrieval Single-Variable Ablation (60-Task `BrowseComp-Plus` Hard Subset)

Executed in `RuntimeMode.DETERMINISTIC` (mid-turn compaction disabled, static time lock, verified `EnvStamp` SHA-256) using `deepseek-v4.1-flash` (off-peak API rates: `¥0.02/1M` cached input, `¥1.00/1M` uncached input, `¥4.00/1M` output) on **60 multi-evidence hard questions over a frozen 1,800-document corpus**, comparing **G1 (`glob + grep + read`)** vs **G2 (`glob + grep + kb_search + read`)** with 10,000-resample Paired Bootstrap 95% CIs:

| Metric | G1 (Autonomous FS) | G2 (+ Offline Hybrid `kb_search`) | Delta (G2 − G1) & 95% CI |
| :--- | :---: | :---: | :--- |
| **Prefix Cache Hit Rate** | **83.8%** | **84.3%** | Sustained >83% cache hits across 10+ steps |
| **Gold Doc Recall** | 86.7% `[78.3%, 95.0%]` | **91.7%** `[83.3%, 98.3%]` | **+5.0%** `[-5.0%, +15.0%]` (`p=0.404`) |
| **Accuracy (Judge, T=0)** | **40.0%** `[28.3%, 53.3%]` | 38.3% `[26.7%, 51.7%]` | -1.7% `[-13.3%, +10.0%]` (`p=0.884`) |
| **Avg Steps / Tokens per Task** | 10.70 steps / 100.8K | 10.78 steps / 103.7K | +0.08 steps (12-step hard budget cap) |
| **Avg Cost / 60-Task Total** | ¥0.061 / ¥3.65 (`$0.51`) | ¥0.070 / ¥4.19 (`$0.58`) | Combined 60-task dual-arm cost: ¥7.84 (`$1.09`) |
| **Failure Attribution (Unretrieved / Reasoning / Step Cap)** | `0` / `1` / `35` | `0` / **`0`** / `37` | `g2_win=6`, `g2_loss=7`, `both_ok=17` |

> **Transparent Scope Note**: This offline ablation uses a zero-external-API local hash-vector + inverted-index BM25 retriever under a strict `max_steps=12` cap. Key takeaways: (1) frozen static prefixes consistently deliver **~84% Prefix Cache hit rates** across 100K+ token trajectories, keeping the full 60-task dual-arm run under `$1.10`; (2) G1 autonomous workspace retrieval reaches 86.7% Gold Doc Recall out of the box, while G2 raises it to 91.7% with zero post-retrieval reasoning errors; (3) >97% of failures stem from hitting the 12-step cap (`step_exhausted`) rather than missed evidence (`unretrieved_gold=0`). For production deployments, configuring cloud dense Embeddings + Cross-Encoder Rerank and a higher step cap on complex research tasks unlocks further G2 gains.

---

<a id="engineering-details"></a>
<details>
<summary><strong>Engineering Details: reverie_runtime Mechanics, Defense-in-Depth & Eval Protocol (Click to expand)</strong></summary>

### 1. `reverie_runtime` Core Mechanics
- **Write-Ahead Yield & Event Schema (`events.py`, `loop/runner.py`)**: 18 canonical immutable `SessionEvent(seq, type, time_ms, data)` types; every event is persisted to `EventStore` prior to yielding to SSE subscribers; `assistant/chunk` batches at 32 chars or 150ms; `user/message` carries `is_synthetic` for Goal continuations; `tool/result` keeps `ui_diff` and `citations[]` isolated from LLM-visible `content`.
- **Single Deterministic Projection (`session/projection.py::derive_messages`)**:
  1. Filters `[target_user_seq, rollback.seq]` intervals marked by `turn/rolled_back` tombstones without deleting history;
  2. Applies the latest `compaction/summary` baseline (`covers_to_seq` & `pruned_calls`);
  3. Pins the latest `config/snapshot` at `messages[0]` and loads `data/tools/*.json` in deterministic sorted order for byte-identical Prefix Cache stability;
  4. Folds active turns sequentially with tail-adjacent `context/injected` placement and orphan `tool_call` placeholder guarding (`"[未完成：调用已中断]"`).
- **3-Tier Cache-Aware Compaction (`session/compaction.py`, `loop/hooks.py`)**: L3 `POST_TOOL` >8KB offload to `.artifacts/tool_{call_id}.txt`; L1 zero-LLM batch folding of verbose historical tool outputs at 80% window waterline (≥800-token net gain); L2 rolling structured summary before the penultimate `user/message` boundary (disabled automatically in `RuntimeMode.DETERMINISTIC`).
- **Zero-SDK Streaming Adapter (`llm/openai_compatible.py`, `tools/registry.py`)**: Direct `httpx.AsyncClient` streaming with `ToolCallAccumulator`, `ParameterResolver` vendor sanitization, `parse_arguments()` control-char tolerance & `max_tokens` truncation guidance, and explicit `LLMError` on reasoning-exhausted empty `finish_reason="length"` responses.

### 2. Defense-in-Depth Security Controls (Verified by `tools/security_check.py`)
| Layer | Module | Enforced Invariants |
| :--- | :--- | :--- |
| **Prod Config Hardening** | `backend/core/config.py` | Rejects weak/default JWT secret, default BYOK key, `cookie_secure=false`, and `sandbox_mode=local` when `REVERIE_ENV=prod` |
| **Auth & CSRF** | `core/security.py`, `main.py` | Argon2 password hashing, `HttpOnly` JWT cookie, constant-time double-submit `X-CSRF-Token` verification on all mutating routes |
| **BYOK Key Isolation** | `core/security.py`, `quota_service.py` | `AES-256-GCM` random 12B nonces with `user_id`-bound AAD; API responses expose masked suffixes only |
| **Path Containment** | `sandbox/workspace.py::contained_path` | Rejects NUL bytes, POSIX/Windows/UNC absolute paths, `..` traversal, and escaping symlinks |
| **Anti-DNS-Rebinding SSRF** | `tools/builtin/web.py` | Custom `SSRFSafeAsyncHTTPTransport` resolves & validates every A/AAAA record (blocking loopback/private/link-local/`169.254.169.254`/IPv4-mapped IPv6), pins direct IP connection while preserving `Host` & TLS SNI, and manually validates redirects ≤ 3 hops |
| **Networkless Sandbox** | `sandbox_worker/daemon.py`, `deploy/docker-compose.yml` | Resident container with `network_mode: none`, `read_only: true`, `cap_drop: [ALL]`, `mem_limit: 512m`, `pids_limit: 64`, `Semaphore(2)`, direct `execve` (no shells/pipes), `setrlimit`, and `killpg(SIGKILL)` timeout cleanup; zero `docker.sock` mount |

### 3. Reproducibility & BrowseComp-Plus Canary Compliance
- **Browser Stress Test**: Build the frontend (`cd frontend && npm run build`) and run `python tools/perf_browser_check.py`.
- **Canary Compliance**: Strictly honoring `BENCHMARK DATA SHOULD NEVER APPEAR AS PLAIN TEXT ONLINE`, decrypted BrowseComp-Plus corpora (`var/eval/browsecomp_plus_subset/`) and plaintext trajectories (`var/eval/runs/browsecomp-plus-60/`) remain exclusively under gitignored `var/eval/`. Only the redacted aggregate report ([`eval/fixtures/runs/browsecomp-plus-60-redacted/summary.json`](./eval/fixtures/runs/browsecomp-plus-60-redacted/summary.json)) and an original 4-task non-BrowseComp synthetic fixture with full trajectories ([`eval/fixtures/runs/synthetic-deepseek-v41-flash/`](./eval/fixtures/runs/synthetic-deepseek-v41-flash/summary.json)) are committed to Git.

</details>

---

## Quick Start

### Option 1: Docker Compose Deployment (Recommended for Self-Hosting on 2C4G Hosts)

1. **Build frontend static assets and create `.env`**
   ```bash
   git clone https://github.com/Kira707/Reverie.git
   cd Reverie

   cd frontend && npm ci && npm run build && cd ..
   cp .env.example .env
   ```

2. **Configure strong secrets and any OpenAI-compatible LLM endpoint in `.env`**
   ```dotenv
   REVERIE_JWT_SECRET=<at-least-32-random-chars>
   REVERIE_BYOK_MASTER_KEY=<64-hex-chars-32-bytes>
   POSTGRES_PASSWORD=<strong-db-password>
   REVERIE_DATABASE_URL=postgresql+asyncpg://reverie:<strong-db-password>@postgres:5432/reverie

   # Works with Volcengine Ark, DeepSeek, OpenAI, or self-hosted vLLM
   REVERIE_DEFAULT_LLM_BASE_URL=https://ark.cn-beijing.volces.com/api/coding/v3
   REVERIE_DEFAULT_LLM_API_KEY=<optional-platform-key-or-leave-empty-for-BYOK-only>
   REVERIE_DEFAULT_LLM_MODEL=deepseek-v4.1-flash
   ```
   > Place your TLS certificate pair (`fullchain.pem`, `privkey.pem`) in `deploy/certs/` before starting HTTPS Nginx.

3. **Launch the 5-container stack** (`nginx`, `backend`, networkless `sandbox-worker`, `postgres/pgvector`, `redis`)
   ```bash
   docker compose -f deploy/docker-compose.yml up -d --build
   ```

### Option 2: Local Source Development

Prerequisites: Python 3.12+, Node.js 20+, optional `ripgrep`, plus PostgreSQL 16 (`pgvector`) & Redis 7.

```bash
# 1. Install backend dependencies
python -m venv .venv
source .venv/bin/activate   # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r backend/requirements-dev.txt

# 2. Start backend API (dev mode uses LocalRestrictedSandbox automatically)
uvicorn backend.main:app --reload --port 8000

# 3. Start frontend dev server in another terminal
cd frontend && npm ci && npm run dev
```

### Post-Deployment Verification & FAQ

- **Health & Automated Gate Checks**:
  ```bash
  curl -fsS http://127.0.0.1:8000/api/health   # Expects {"status":"ok","service":"reverie"}
  python tools/runtime_check.py               # 13 runtime invariants + AST zero-Web audit
  python tools/security_check.py              # 7 security & Canary compliance checks
  ```
- **Bootstrapping the First Admin & Invite Code**: Reverie uses invite-gated registration. Seed an initial `role="admin"` user and an `invite_codes` row using `backend.core.security.hash_password` and `hash_invite_code`, then issue additional quota-backed invites via `POST /api/admin/invite-codes`. Newly registered accounts automatically receive a pre-seeded demo paper workspace.
- **SSE Buffering**: Keep `proxy_buffering off` and extended read timeouts on any reverse proxy or CDN placed in front of `/api/`.
- **Production Sandbox Enforcement**: Setting `REVERIE_SANDBOX_MODE=local` under `REVERIE_ENV=prod` intentionally aborts startup to preserve container isolation.

---

<details>
<summary><strong>Development Commands & Repository Layout (Click to expand)</strong></summary>

### Common Development, Verification & Eval Commands

```bash
# Backend verification gates & test suite
python tools/runtime_check.py
python tools/security_check.py
pytest -v

# Frontend checks & 4,000-chunk Playwright streaming benchmark
cd frontend && npm run typecheck && npm run test && npm run build && cd ..
python tools/perf_browser_check.py

# Offline ablation on the committed synthetic academic fixture
python -m eval.runner \
  --dataset-dir eval/fixtures/synthetic_academic \
  --run-dir var/eval/runs/local-synthetic \
  --run-id local-synthetic \
  --model deepseek-v4.1-flash

# Offline 60-task BrowseComp-Plus hard-subset ablation (decrypted strictly under var/eval/)
python -m eval.build_subset --source browsecomp-plus --output-dir var/eval/browsecomp_plus_subset --num-tasks 60 --corpus-size 1800
python -m eval.runner \
  --dataset-dir var/eval/browsecomp_plus_subset \
  --run-dir var/eval/runs/browsecomp-plus-60 \
  --run-id browsecomp-plus-60 \
  --model deepseek-v4.1-flash \
  --api-key-var ARK_API_KEY_1,ARK_API_KEY_2,ARK_API_KEY_3 \
  --concurrency 9 --max-steps 12 \
  --redacted-summary-out eval/fixtures/runs/browsecomp-plus-60-redacted/summary.json
```

### Core Repository Structure

```text
Reverie/
├── backend/
│   ├── main.py                      # FastAPI entrypoint, Lifespan, CSRF middleware & error mapping
│   ├── core/                        # config, database, redis, security, paths, errors
│   ├── models/                      # 9 SQLAlchemy 2.0 ORM tables (with pgvector & tsvector)
│   ├── schemas/                     # Frozen API contracts (auth, projects, sessions, kb, runtime_configs, eval)
│   ├── services/                    # PgEventStore, TurnManager, SessionService, ProjectService, RAGService, QuotaService
│   ├── routers/                     # REST & SSE routers (auth, configs, projects, kb, sessions, eval)
│   └── reverie_runtime/             # Standalone zero-Web / zero-ORM runtime kernel
│       ├── context.py, events.py, protocols.py
│       ├── loop/                    # runner.py, hooks.py, modes.py (Standard/Plan/Goal), interrupt.py
│       ├── session/                 # projection.py (derive_messages), compaction.py, memory_store.py
│       ├── llm/                     # Zero-SDK openai_compatible.py, profiles.py, pricing.py
│       ├── context_engine/          # skills.py, presets.py, injector.py
│       ├── tools/                   # registry.py, approval.py, mcp_bridge.py, builtin/{fs,sandbox_exec,rag_search,web,workflow,subagent}.py
│       ├── sandbox/                 # workspace.py (contained_path), worker_client.py
│       └── data/                    # prompts/, tools/*.json, skills/, model_profiles.json, command_policy.json
├── sandbox_worker/                  # Network-isolated sandbox container Dockerfile & Unix Socket daemon
├── frontend/                        # React 19 + TypeScript + Vite + Tailwind CSS workbench & eval dashboard
├── eval/                            # BrowseComp-Plus subset builder, deterministic ablation runner, Bootstrap CI & fixtures
├── tools/                           # runtime_check.py, security_check.py, perf_browser_check.py
├── deploy/                          # 2C4G production Dockerfile, docker-compose.yml, nginx.conf
├── tests/                           # 37 backend unit & ASGI end-to-end tests
└── .github/workflows/ci.yml         # Full-stack GitHub Actions CI pipeline
```

</details>

---

## License & Usage Notes

- Released under the [MIT License](./LICENSE).
- **Benchmark Data Notice**: In compliance with the BrowseComp-Plus Canary policy, no plaintext benchmark questions, answers, or source documents are distributed in this repository. Use `eval/build_subset.py` locally to download and decrypt into gitignored `var/eval/`.
- **Production Security Notice**: Always deploy behind HTTPS with strong random `REVERIE_JWT_SECRET` and `REVERIE_BYOK_MASTER_KEY` values, and keep `REVERIE_ENV=prod` paired with the `network_mode: none` `sandbox-worker` container.
