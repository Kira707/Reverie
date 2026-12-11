<div align="center">
  <img src="assets/reverie-logo.svg" alt="Reverie" width="210" />

  <h3>A Workspace-Centered AI Agent Workbench</h3>

  <p>
    Collaborate with an agent inside a persistent file and execution environment for software development, document research, data analysis, and multi-step engineering tasks.<br />
    Transparent execution when you need to inspect it; human control whenever it matters.
  </p>

  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-4b5563?style=flat-square" alt="MIT License" /></a>
    <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square" alt="Python 3.12+" />
    <img src="https://img.shields.io/badge/React-19%20%C2%B7%20TypeScript-0f172a?style=flat-square" alt="React 19 · TypeScript" />
  </p>

  <p>
    <a href="README.md">简体中文</a> · <strong>English</strong>
  </p>

  <p>
    <a href="#overview">✨ Overview</a> ·
    <a href="#features">🧩 Features</a> ·
    <a href="#quickstart">🚀 Quick Start</a> ·
    <a href="#architecture">🏗️ Architecture</a> ·
    <a href="#engineering">💡 Engineering</a> ·
    <a href="#deployment">🐳 Deployment</a>
  </p>
</div>

<br />

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/home-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="assets/home-light.png" />
    <img src="assets/home-light.png" alt="Reverie Three-Pane Workbench" width="100%" />
  </picture>
</p>

<p align="center">
  <sub>Reverie three-pane workbench: projects and sessions on the left, reasoning and execution stream in the center, and a tabbed panel on the right for workspace files, extensions, and per-turn request inspection.</sub>
</p>

---

<a id="overview"></a>
## ✨ Overview

Using language models for real engineering, research, and data work often forces an awkward choice between two extremes. Standard chat interfaces lack a persistent file tree and execution environment, turning long threads into an opaque context blob. On the other end, "fully autonomous" agent tools frequently edit files without guardrails, drift away from the original intent, or wrap up before verifying their own output.

Reverie is a self-hosted web workbench designed around **persistent project workspaces**, **task-appropriate collaboration modes**, and **on-demand runtime transparency**:

- 🗂️ **Workspaces as first-class context, not temporary attachments**: Each project maintains its own directory tree, parsed reference documents, conversation history, and skill configuration. The agent searches files, edits code, and runs scripts directly inside the workspace—and the resulting diffs, tables, charts, or drafts can be previewed, edited, and iterated on in the same interface without copy-pasting back and forth.
- 🧭 **Autonomy matched to task certainty**: Exploratory questions and quick fixes stay in a direct conversational loop. Multi-file changes start with read-only exploration and an explicit plan review before anything is written. Well-specified tasks with clear verification criteria can run autonomously within configured step and cost budgets until verified.
- 🔍 **Focused by default, inspectable on demand**: The main canvas stays centered on reasoning, file diffs, and human decisions rather than flooding you with system logs. Whenever you want to verify what workspace rules the model received, which tools were mounted, how much prefix cache was hit, or which page of a PDF backs a claim, the right-hand panel surfaces the exact source data.

---

<a id="features"></a>
## 🧩 Features

### 🎛️ 1. Three Collaboration Modes

Switch modes from the composer's `+` menu or via slash commands (`/plan`, `/goal`), and transition naturally across modes as a task evolves within the same session:

- 💬 **Standard Mode**: The default interactive loop for codebase lookup, document Q&A, debugging, and direct file edits.
- 📝 **Plan Mode**: Built for tasks whose scope still needs alignment or spans multiple modules. Before any approval is granted, the agent is restricted to read-only exploration and cannot modify files or run external commands; instead, it produces a structured plan card outlining implementation steps and potential risks. Once you approve the plan (or request revisions), write and execution permissions unlock, and progress is tracked inline with a per-turn task checklist.

<p align="center">
  <img src="assets/plan-mode.png" alt="Reverie Plan Mode and Task Checklist" width="100%" />
</p>
<p align="center">
  <sub>Plan Mode execution view: approving the plan unlocks editing and testing tools while tracking step-by-step completion inline.</sub>
</p>

- 🎯 **Goal Mode**: Designed for longer tasks with clear acceptance criteria, such as implementing a module to pass a test suite or writing a multi-source reconciliation script. You can set optional step and cost caps, backed by a built-in consecutive-error circuit breaker. If the model tries to stop before verifying the objective, the runtime injects a structured verification prompt to keep it checking until it submits a completion summary tied to concrete tool events—or halts cleanly at a budget or breaker limit.

<p align="center">
  <img src="assets/goal-mode.png" alt="Reverie Goal Mode Completion Summary" width="100%" />
</p>
<p align="center">
  <sub>Goal Mode completion view: aggregates modified file stats, run metrics, and verified evidence linked to specific execution events.</sub>
</p>

### 🖥️ 2. Integrated Three-Pane Workspace

The interface keeps the core review loops side by side so you spend less time jumping between tools:

- **Projects, Sessions, and Subagent Navigation**: The left sidebar organizes sessions by project, displaying live indicators for background runs, pending approvals, and unread completions. Sessions can be pinned, renamed, or duplicated, and `Ctrl/Cmd + K` (or the top-left search icon) searches titles and conversation content across projects. When a task delegates work to a subagent, you can jump straight from its tool card into the child session and return to the parent session from the header.
- **Inline Diffs and Clickable Citations**: File writes and edits render inline Unified Diffs inside the conversation stream for line-by-line review. Citations referencing project documents appear as interactive pills that open the source file in the right panel and jump directly to the cited line range or PDF page.
- **Project-Isolated Dynamic Right Tabs**: Open multiple tabs simultaneously, drag to reorder them, or expand the panel full-screen—each project preserves its own tab state. Three built-in views cover daily workflows:
  - 📁 **Workspace Files**: Split file tree with syntax-highlighted code viewing and inline editing, Markdown source/rendered toggle, dual-pane PDF viewer (original page layout alongside extracted Markdown), CSV table preview, and sandboxed HTML preview.
  - 🧩 **Skills & Extensions**: Manage global and project-level skills, external MCP server connections, system prompt presets, character cards, and lorebook entries.
  - 🔎 **Request Trace**: Inspect the exact context blocks sent to the model for any turn, alongside the active tool snapshot, per-block cache hit status, and per-turn token usage and cost.

### 🛡️ 3. Progressive Approvals and Process Control

Giving an agent file and command access requires clear boundaries and low-friction oversight:

- **Three Approval Tiers**: Switch anytime at the bottom of the composer between **Confirm Mutations**, **Auto-Approve** (the default, allowing routine file edits, read-only inspection, and safe test commands), and **Full Access**. Whenever a command falls outside the active tier—or the agent attempts to modify workspace instruction files (`REVERIE.md`, `AGENTS.md`, `CLAUDE.md`)—the turn suspends and surfaces an approval card showing the exact command arguments or target path.
- **Structured Clarifications and Cooperative Interrupts**: When requirements are ambiguous, the agent can pause with a structured question card rather than guessing. During long runs, clicking Stop issues a cooperative interrupt that halts both active tool execution and any running subagents.
- **Context Status and Manual Compaction**: Clicking the context percentage ring at the bottom right of the composer opens a compact overview of token usage, cache hit rate, and account quota, with one-click manual context compaction and a shortcut to the turn's Request Trace.

### 🔌 4. Open Model Access, Document Parsing, and Extensibility

- **Multi-Protocol BYOK Providers**: Connect any OpenAI-compatible or Anthropic-compatible provider in Settings, discover available models automatically, override per-model context windows or output limits, and adjust reasoning effort for thinking models. User API keys are encrypted at rest and displayed only as masked suffixes in the UI.
- **Instant Document Parsing and Optional Hybrid RAG**: Uploaded PDF and DOCX files are automatically parsed in the background into structured Markdown with page anchors, allowing the agent to search and read original passages immediately without waiting for vector indexing. For larger document collections, you can enable a project-level Hybrid RAG index combining vector search, full-text search, and reranking with page-level citations.
- **Skills and MCP Tool Bridges**: Ships with built-in skills for codebase audits, data analysis, and literature reading, and automatically discovers project-local skills under `.agents/skills/` or `.reverie/skills/` (supporting both on-demand loading and trigger-based auto-injection). External tools can be mounted via standard MCP (`stdio`, `SSE`, or `Streamable HTTP`) under the same approval rules.
- **Opt-In, User-Approved Long-Term Memory**: Disabled by default and enabled per account. Every memory proposal requires explicit user confirmation before taking effect, and saved entries can be edited, paused, or deleted at either the user or project scope.

---

## 🎯 Use Cases

The examples below illustrate common everyday workflows across development, data work, and technical research:

### 🛠️ Onboarding to an Unfamiliar Codebase and Shipping Cross-File Changes

After cloning an unfamiliar open-source repository or legacy service, drop it into a project workspace and start in Plan Mode. The agent maps out module dependencies and proposes a concrete change scope with potential risks; once you approve the plan, you review every edit inline via Unified Diffs and let the agent run the test suite to verify the fix inside the same workspace.

### 📊 Cleaning Raw Data, Auditing Anomalies, and Generating Charts

When working with inconsistent CSV ledgers, experiment logs, or operational exports, upload the files and have the agent write and run Python scripts in the sandbox to normalize schemas, flag anomalies, and compute summaries. Generated tables and charts preview directly in the right panel, making it easy to refine definitions and regenerate outputs iteratively.

### 📚 Technical Evaluations and Source-Backed Writing

For architecture RFCs, competitive comparisons, or literature reviews that draw on both local PDFs/specifications and current web sources, upload your reference documents and combine workspace search with web retrieval. The agent cross-checks claims and data definitions into a structured draft, while clickable citations let you verify details against the original PDF pages side by side and polish the final document inline.

### 🔁 Turning Recurring Standards into Reusable Project Workflows

Many day-to-day tasks follow fixed checklists—security code reviews, incident log triage, or querying external operational tools. By placing workspace instruction files and custom skills in a project and wiring external services over MCP, the agent follows your established process every time you open that project while pausing for human approval before sensitive changes or external commands.

---

<a id="quickstart"></a>
## 🚀 Quick Start

Reverie ships with a zero-external-dependency local launcher backed by SQLite and an in-memory coordinator, so you can run the full workbench locally without installing Docker, PostgreSQL, or Redis. For containerized production deployment, see [Deployment & Configuration](#deployment).

### Prerequisites

- **Python** `3.12` or later
- **Node.js** `20` or later (with `npm`)
- **Optional**: [`ripgrep`](https://github.com/BurntSushi/ripgrep) (`rg`) for faster full-text search across large workspaces (falls back automatically to a built-in Python implementation when absent)

### 1. Install Dependencies

Clone the repository, create a virtual environment, and install backend and frontend dependencies:

```bash
git clone https://github.com/Kira707/Reverie.git
cd Reverie

# Create and activate a Python virtual environment (macOS / Linux)
python3 -m venv .venv
source .venv/bin/activate

# On Windows PowerShell:
# python -m venv .venv
# .\.venv\Scripts\Activate.ps1

# Install backend and local development dependencies
pip install -r backend/requirements-dev.txt

# Install frontend dependencies
npm --prefix frontend install
```

### 2. Launch the Local Workbench

From the repository root with the virtual environment activated:

```bash
python tools/dev_local.py --open
```

The launcher starts the backend (`http://127.0.0.1:8000`) and the Vite dev server (`http://127.0.0.1:5173`), then opens the workbench in your browser. Press `Ctrl+C` in the terminal to stop both processes cleanly. Local state and project files are stored in `var/dev.sqlite` and `var/dev-workspaces/`.

### 3. Register and Connect a Model Provider

1. **Create the first admin account**: Switch to the **Register** tab on the login page and enter a username, email, and password.
2. **Add a model provider**: Click the settings icon at the bottom left, open **Model Services**, choose `OpenAI Compatible` or `Anthropic Compatible`, enter your Base URL and API key, select the models to enable, and save. If `DEEPSEEK_API_KEY` is already set in your environment before startup, the dev launcher pre-populates the default DeepSeek endpoint automatically.

> [!TIP]
> In local development mode, **the first registered account requires no invite code**—it is automatically initialized as an administrator with a default project workspace. Pass `--reset` (`python tools/dev_local.py --reset`) whenever you want to wipe local dev data and start fresh.

---

<a id="architecture"></a>
## 🏗️ System Architecture

Reverie is organized into four layers with strict top-down dependency boundaries. The central architectural decision is **decoupling the agent runtime kernel from the web framework**:

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/architecture-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="assets/architecture-light.png" />
    <img src="assets/architecture-light.png" alt="Reverie Four-Layer System Architecture" width="100%" />
  </picture>
</p>

<p align="center">
  <sub>Reverie four-layer unidirectional architecture: the live workbench invokes the kernel through FastAPI while offline evaluations and checks drive the same kernel directly; models, storage, and the network-isolated sandbox are injected via protocol seams.</sub>
</p>

1. **Presentation Layer (`frontend/`)**: A React 19 and TypeScript three-pane client. Rather than stitching UI state together from scattered mutable flags, the client treats the append-only `SessionEvent` stream as its single source of truth, deriving turns, tool cards, task timelines, and context usage via pure projection functions with frame-batched streaming updates.
2. **Gateway & Service Layer (`backend/`)**: A FastAPI application layer handling authentication, invite-code quotas, encrypted BYOK provider keys, project file management, background document parsing, Hybrid RAG indexing, and background turn orchestration (`TurnManager`) over dual SSE channels.
3. **Standalone Runtime Kernel (`backend/reverie_runtime/`)**: A pure-Python agent engine with zero imports from FastAPI, HTTP request contexts, or ORM models. It houses the immutable event model, deterministic context projector (`derive_messages`), async ReAct loop and lifecycle hook bus, dual-protocol streaming model adapters, and contract-driven tool registry—supporting both interactive `LIVE` runs and fingerprinted `DETERMINISTIC` offline runs.
4. **Adapters & Infrastructure Layer**: The kernel interacts with external resources solely through abstract interfaces in `protocols.py` (`EventStore`, `ModelAdapter`, `Sandbox`, `KnowledgeRetriever`). Production runs against PostgreSQL 16 (`pgvector` + full-text search), Redis 7, and a dedicated network-isolated sandbox container (`sandbox_worker/`); local development and tests swap cleanly to SQLite or in-memory stores and a local restricted subprocess sandbox.

### Repository Layout

```text
Reverie/
├── backend/
│   ├── core/                 # Settings validation, DB/Redis wiring, crypto, path containment, domain errors
│   ├── models/ & schemas/    # SQLAlchemy ORM models and REST / SSE Pydantic contracts
│   ├── routers/ & services/  # FastAPI routes, TurnManager, document parsing, RAG, memory, and quota services
│   └── reverie_runtime/      # Pure-Python standalone agent runtime kernel (zero web / ORM dependencies)
│       ├── loop/             # Async turn runner, lifecycle HookBus, execution mode policies, interrupts
│       ├── session/          # Deterministic derive_messages() projection, staged compaction, MemoryEventStore
│       ├── llm/              # OpenAI / Anthropic streaming adapters, tool-call recovery, model profiles & pricing
│       ├── context_engine/   # Dynamic context injection, skill discovery, workspace rules, presets
│       ├── tools/            # JSON-contract ToolRegistry, approval policies, built-in tools, MCP bridge
│       ├── sandbox/          # Workspace path isolation, disk quotas, local process & sandbox worker client
│       └── data/             # Prompt templates, tool JSON schemas, command policies, built-in skills
├── frontend/                 # React 19 + TypeScript + Tailwind CSS v4 three-pane workbench
├── sandbox_worker/           # Long-lived network-isolated sandbox daemon (Unix Socket + Bubblewrap)
├── deploy/                   # Production Docker Compose stack, Dockerfile, and Nginx configuration
├── eval/                     # Offline evaluation and trajectory replay harness driving reverie_runtime directly
├── tools/                    # Local dev launcher plus runtime, security, and browser verification scripts
└── tests/                    # Automated tests covering kernel invariants, gateway services, and cross-layer flows
```

---

## ⚙️ Agent Runtime Mechanics

On top of the static layering, Reverie's runtime execution revolves around three mechanisms:

### Connection-Decoupled Turns and Write-Ahead Persistence

Submitting a prompt or approval decision does not block the HTTP request until the turn finishes. `TurnManager` launches an independent server-side async task driving the kernel loop and streams incremental events to the client over a bounded SSE queue, while a second user-level SSE stream synchronizes session statuses and workspace file changes across tabs.

Every event produced by the loop follows a **Write-Ahead Yield** invariant: user messages, streamed deltas, tool results, and usage records are persisted to the `EventStore` with a monotonically increasing sequence number before being broadcast. Refreshing the browser or dropping a connection never interrupts an active turn; reconnecting with the last seen sequence cursor catches up missed events and resumes live streaming.

### Lifecycle-Hook Execution and Fault Recovery

The core loop stays concise by delegating policy behavior to five lifecycle hook points: aligning workspace rules, active memories, and auto-triggered skills before a turn; checking context budgets and compacting when needed before each step; enforcing mode locks and approval policies before tool execution; isolating errors and offloading oversized outputs after tool calls; and verifying Goal Mode acceptance criteria before allowing the model to stop.

Within a step, non-conflicting read-only tool calls run concurrently to reduce multi-file lookup latency. When a model emits unescaped control characters in code arguments or hits its output token cap mid-JSON, the tool registry distinguishes syntax quirks from length truncation and returns actionable split-write guidance instead of letting the model loop on identical retries.

### Clean Suspension and Resumption

When a tool requires human approval, Plan Mode submits a plan for review, or the agent invokes `ask_user`, the kernel does not hold a blocked worker thread waiting for input. It writes a suspension event to the log and exits the coroutine cleanly. Once the user responds, `resume_turn()` reconstructs the exact point of suspension from the event store, finishes any remaining tool calls in the batch, and continues the loop.

---

<a id="engineering"></a>
## 💡 Engineering Highlights

### 🧾 1. Immutable Event Log and Cache-Aware Deterministic Projection

Mutating a `messages` JSON array in place breaks down quickly once an agent system needs reliable reconnect catch-up, mid-session skill or rule activation, long-session compaction, and accurate per-turn request inspection. Worse, rewriting earlier messages invalidates LLM provider Prefix Caches, driving up both latency and token costs.

Reverie stores every session as an append-only `SessionEvent` log and requires all model payloads to be constructed by a single pure function, `derive_messages(log)`:

- **Single source of truth with non-destructive evolution**: UI rendering, sequence-based reconnect catch-up, full session duplication, and compaction baselines all fold over the same append-only stream without mutating historical events (the projection layer and backend API also reserve non-destructive range filtering via tombstone events and sequence-targeted branching).
- **Frozen static prefix with tail-appended dynamic context**: Core system instructions, deterministically ordered tool JSON schemas, and the L1 skill catalogue are anchored at the front of the session so bytes stay stable across turns for high Prefix Cache reuse. Skills activated mid-session, mode transitions, and updated workspace rules are appended near the tail as `context/injected` events rather than mutating the leading `system` prompt.
- **Orphan tool-call protection**: If a tool call is interrupted by a manual stop or process restart before a matching `tool/result` is recorded, the projector injects an explicit interrupted placeholder during replay so upstream APIs never reject subsequent turns due to dangling tool calls.

The right-hand **Request Trace** panel is generated from the exact same projection pass, ensuring every displayed context block and cache-hit indicator matches what was actually sent to the model.

### 🗜️ 2. Staged Context Governance for Long Tasks

Multi-step code search, test logs, and fetched web pages can fill a context window quickly, yet trimming a few old messages on every turn would continuously bust the prefix cache.

Reverie separates context management into stages that keep the prefix untouched during normal turns:

- **Immediate artifact offloading**: When a single tool output exceeds the inline size threshold, the post-tool hook writes the full output to `.artifacts/` in the workspace and keeps only a short head preview plus the relative file path in context; the model can inspect specific lines via `read` if needed.
- **On-demand two-step compaction**: Historical messages remain untouched until estimated request size crosses the window threshold (or the user triggers manual compaction). The runtime first performs zero-LLM **batch pruning of older bulky tool observations**, replacing them with compact pointers. Only if additional budget is still needed does it summarize earlier turns at a safe turn boundary into a structured handoff (`compaction/summary`) capturing objectives, verified progress, key decisions, and open todos—while keeping all raw events intact in storage.

### 🔒 3. Docker-Socket-Free Sandbox Isolation and Tiered Command Policy

Self-hosted agents that run code face a well-known security trade-off: mounting the host's `/var/run/docker.sock` into the web backend to spin up per-command containers adds cold-start overhead and effectively hands host-root privilege to any backend compromise.

In production, Reverie decouples execution into a **long-lived, network-disabled worker container over a Unix domain socket**:

- **Zero-network worker with layered process isolation**: `sandbox-worker` runs as a dedicated container with `network_mode: none`, a read-only root filesystem, all Linux capabilities dropped (`cap_drop: [ALL]`), and strict PID, CPU, and memory caps. The backend sends structured execution requests over a shared Unix socket without ever touching `docker.sock`. Inside the worker, each command is further isolated via Bubblewrap (`bwrap`) and `setrlimit`, with full process-group teardown on timeout.
- **Semantic command classification and subagent deadlock prevention**: On top of container isolation, `ApprovalPolicy` parses command arguments and verifies path containment before auto-approving strictly read-only inspection commands or safe test invocations under the active tier. When a parent session delegates to a subagent, the child automatically uses `StrictApprovalPolicy`, converting any interactive approval prompt into an immediate structured denial so the child can fall back to read-only exploration or report back without deadlocking the parent turn.

### 🌐 4. Two-Tier Document Understanding and Connection-Level SSRF Protection

Forcing every uploaded document through chunking and vector embedding before the user can ask a question adds friction and often breaks table or cross-paragraph structure when verifying exact details.

- **Structured pre-parsing first, Hybrid RAG on demand**: Uploaded PDF and DOCX files are parsed in a dedicated worker process into page-anchored Markdown under `.parsed/`, letting the agent immediately locate and read exact passages with `glob`, `grep`, and `read`. When a project grows large enough to benefit from semantic recall, enabling the project knowledge base reuses those parsed files to build PostgreSQL `pgvector` + `tsvector` indexes queried via Reciprocal Rank Fusion (RRF) and cloud reranking, returning page-level citations.
- **Socket-level SSRF and DNS rebinding mitigation**: Checking a URL before issuing an HTTP request cannot stop a malicious domain from switching DNS resolution to loopback, private networks, or cloud metadata IPs at connection time. Reverie uses a custom `httpx` async transport for `web_fetch` and user-configured provider probes that resolves and validates target IPs immediately before socket connection, connects directly to the validated IP, and manually re-validates every redirect hop.

---

## 🧰 Tech Stack

| Layer | Technologies | Role |
|---|---|---|
| **Frontend** | React 19 · TypeScript · Vite 6 · Tailwind CSS v4 · Zustand · PDF.js | Three-pane workbench, event-projected UI state, frame-batched streaming, dual-pane PDF reader |
| **Runtime Kernel** | Python 3.12+ · `httpx` · `mcp` · `tiktoken` | Standalone `reverie_runtime` engine, OpenAI / Anthropic streaming adapters, projection/compaction, MCP client |
| **Backend Services** | FastAPI · SQLAlchemy 2.0 (Async) · Alembic · Pydantic v2 | REST / SSE gateway, background turn orchestration, Argon2 password hashing, AES-256-GCM key encryption |
| **Docs & Search** | `pymupdf4llm` · `python-docx` · `ripgrep` · `pgvector` | PDF / DOCX Markdown extraction, fast workspace regex search, vector + full-text hybrid retrieval |
| **Storage & Sync** | PostgreSQL 16 (`pgvector`) · Redis 7 · SQLite (`aiosqlite`) | Production event persistence, hybrid KB indexes, cross-process turn locks and interrupts; SQLite + in-memory fallback for local dev |
| **Deployment & Sandbox** | Docker Compose · Nginx · Bubblewrap (`bwrap`) | Multi-container stack, TLS termination and static hosting, `network_mode: none` sandbox worker |

---

<a id="deployment"></a>
## 🐳 Deployment & Configuration

[`deploy/docker-compose.yml`](deploy/docker-compose.yml) defines a complete single-host production stack consisting of six services: `nginx`, `migrate` (automated Alembic migrations), `backend`, `sandbox-worker`, `postgres` (`pgvector:pg16`), and `redis`. Each container carries explicit CPU and memory limits tuned to run comfortably on a **2-vCPU / 4 GB RAM** Linux host.

### Production Container Deployment

1. **Build frontend static assets and prepare TLS certificates**: Nginx mounts `frontend/dist` and expects `deploy/certs/fullchain.pem` and `deploy/certs/privkey.pem` (if running plain HTTP behind an upstream reverse proxy, adjust [`deploy/nginx.conf`](deploy/nginx.conf) accordingly):
   ```bash
   npm --prefix frontend install
   npm --prefix frontend run build
   ```
2. **Configure production environment variables**: Copy [`.env.example`](.env.example) to `.env` and set strong random secrets, database credentials, and allowed CORS origins. In production mode, startup validation rejects placeholder secrets, insecure cookies, or `local` sandbox mode:
   ```bash
   cp .env.example .env
   # Generate REVERIE_JWT_SECRET and REVERIE_BYOK_MASTER_KEY with: openssl rand -hex 32
   ```
3. **Build and start the stack**:
   ```bash
   docker compose -f deploy/docker-compose.yml up -d --build
   ```

### Key Configuration Areas

See [`.env.example`](.env.example) and [`backend/core/config.py`](backend/core/config.py) for the full list of variables:

- **Registration & Initial Admin Bootstrap**: `REVERIE_ENV=prod` requires an invite code for registration. Set `REVERIE_ADMIN_BOOTSTRAP_INVITE` in `.env` for the first administrator account; once registered, the admin can issue standard invite codes with configurable trial quotas.
- **Platform Default Model vs. User BYOK**: Optionally configure `REVERIE_DEFAULT_LLM_*` to provide a shared trial endpoint for invited users, or leave it blank so each user configures their own encrypted BYOK provider under **Settings → Model Services**.
- **Optional Hybrid RAG & Web Search**: Set `REVERIE_EMBEDDING_*` and `REVERIE_RERANK_*` to enable semantic knowledge-base indexing; configure SearXNG, Tavily, Bocha, or Exa either via environment variables or inside the user settings panel.

### 🛡️ Security & Operational Boundaries

> [!IMPORTANT]
> The `local` sandbox mode used by `tools/dev_local.py` runs commands in restricted host subprocesses for convenient single-user local development and **must not be used for public multi-user hosting**. Production deployments require `REVERIE_SANDBOX_MODE=worker`, isolating execution inside the network-disabled, read-only `sandbox-worker` container and Bubblewrap namespaces.

- **External API Data Flow**: Session event logs, workspace files, and encrypted API keys stay on your self-hosted database and disk. Conversation context, document chunks (when semantic indexing is enabled), and web search queries are sent to whichever external model or search endpoints you configure.

---

## 📌 Project Status & Limitations

Reverie's core runtime, three-pane workbench, collaboration modes, network-isolated sandbox worker, and production Compose stack are complete and tested for personal self-hosted daily use or small invite-based teams.

Current boundaries worth noting before deployment or extension:

- **External APIs for Optional Capabilities**: Core chat, autonomous workspace search (`glob` / `grep` / `read`), and PDF / DOCX parsing work out of the box; project-level Hybrid RAG and live `web_search` require external embedding/rerank or search provider credentials.
- **Modality Scope**: Workflows are built around source code, structured tabular files, and text/PDF/DOCX documents; native multimodal image understanding and voice I/O are not yet part of the primary workflow.
- **Collaboration Scope**: Supports multi-user accounts, invite quotas, and per-user isolated projects, but is not designed for real-time collaborative editing of the same workspace or enterprise-grade RBAC.

---

## 🙏 Acknowledgements

Reverie's frontend workbench and `reverie_runtime` kernel are independently designed and implemented. We gratefully acknowledge the following open-source projects referenced during development:

- [openai/codex](https://github.com/openai/codex)
- [badlogic/pi-mono](https://github.com/badlogic/pi-mono)
- [anomalyco/opencode](https://github.com/anomalyco/opencode)
- [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent)
- [deepseek-ai/deepseek-harness](https://github.com/deepseek-ai/deepseek-harness)
- [lauxian5520/Apocalypse](https://github.com/lauxian5520/Apocalypse)

We also thank the maintainers and communities behind FastAPI, SQLAlchemy, Pydantic, React, Tailwind CSS, pgvector, PyMuPDF, and Bubblewrap.

---

## 📄 License

This project is open-sourced under the [MIT License](LICENSE).
