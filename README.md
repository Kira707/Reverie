<div align="center">

# Reverie

**简体中文** | [English](./README.en.md)

**面向真实研究与工程任务的白盒事件溯源通用 Agent 工作台**

事件溯源回放 · 缓存稳定投影 · 无网沙箱执行 · 混合检索引用 · 可控自治模式

[核心特性](#核心亮点) · [系统架构](#核心工作流与系统架构) · [实测基准](#可靠性与实测基准) · [快速开始](#快速开始) · [工程细节](#技术实现细节)

![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?style=flat-square&logo=react&logoColor=111827)
![FastAPI](https://img.shields.io/badge/FastAPI-Async-009688?style=flat-square&logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-336791?style=flat-square&logo=postgresql&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-4CC61E?style=flat-square)
![Runtime Gates](https://img.shields.io/badge/Gates-20%20Checks%20%2B%2037%20Tests-3B82F6?style=flat-square)

<!-- TODO: 后续可将实机主界面截图（深浅双主题工作台 / Prompt 积木检查器 / 评测看板）放至 docs/assets/ 后取消下方注释启用 -->
<!--
<img src="./docs/assets/reverie-workbench-hero.png" alt="Reverie Workbench" width="100%" />
<sub>Reverie 三栏光学工作台：对话流原位 Diff、水平上下文水位条、Prompt 积木与事件溯源检查器</sub>
-->

</div>

---

## 核心亮点

- **全链路白盒可检视**：每一次提问、工具调用、上下文压缩与动态注入都以不可变事件落盘，随时在右侧检查器查看发给模型的真实分段 Prompt 积木、缓存前缀命中比例与精确费用。
- **分支探索与无损回溯**：在任意稳态助手回复节点一键 Fork 派生平行分支对比方案，或一键撤回上轮提问重新改写；历史轨迹永不物理篡改，断网刷新通过 `after_seq` 自动无缺口续接。
- **双层文档检索开箱即用**：上传 PDF/DOCX 后在独立进程池自动转为结构化 Markdown，无需等待向量化即可用 `glob` + `grep` + 分页 `read` 精读核验；按需开启 Hybrid RAG（`pgvector` + `tsvector` RRF + Rerank），点击正文 `[ref:chunk_id]` 药丸即可定位高亮原文行段。
- **Plan / Goal 可控自治与人工审批**：支持 **Standard**（即时交互）、**Plan**（先只读探索、提交方案批准后再解锁写/执行）与 **Goal**（绑定验收条件与步数/费用/连错三重硬熔断的自治循环）；高危命令与代码执行经 HITL 审批卡确认后继续。
- **隔离沙箱执行与原位预览**：Python 科研制图与命令行运行在默认断网、只读根文件系统、受资源配额约束的常驻 `sandbox-worker` 容器内，生成的 PNG/SVG 图表、CSV 表格与文件修改 Unified Diff 直接在工作台内原位检视。
- **热插拔技能、预设与 MCP 生态**：免重启热扫描 `SKILL.md` 技能包（支持按需加载与尾部自动注入，带行号级异常诊断），同构支持角色卡 V2、提示词预设、世界书与标准 MCP Server 工具挂载。
- **经实测验证的长会话流畅度与纵深防线**：长对话高频流式吐字保持主线程丝滑流畅、空闲态零 GPU/CPU 消耗，静态前缀锁定大幅降低长程调用成本；内置 20 项自动化运行时与安全门禁，覆盖路径收敛、防 DNS Rebinding SSRF、CSRF 与 BYOK 密文隔离。

---

## 核心工作流与系统架构

Reverie 将「Agent 运行时」与「Web 交互网关」彻底解耦：**`reverie_runtime`** 是零 Web、零 ORM 依赖的纯 Python 事件溯源内核，既驱动线上多租户工作台，也直接驱动离线基准评测与自动化验收门禁。

常见使用路径：
1. **文献与代码深度研究**：上传资料 → 自动伴生解析至 `.parsed/` → Agent 自主多轮检索核对或调用 `kb_search` 输出带原文行号锚点的结论。
2. **计划先行与自动化分析**：切换至 `Plan` 模式审查方案 → 批准解锁后在无网沙箱运行 `run_python` 生成统计表与图表 → 在右侧工作区预览并打包导出。
3. **长任务自治与成本控制**：切换至 `Goal` 模式设定目标预算 → 实时观察吸顶熔断条与底部水平上下文水位条 → 超水位自动分级压缩或手动附带 `keep_hint` 压缩。

```mermaid
flowchart TD
    subgraph L1["第一层：前端光学工作台 (frontend/)"]
        UI["React 19 + TypeScript · 三栏工作台 · 原位 Diff · 白盒 Inspector · 评测看板"]
    end

    subgraph L2["第二层：异步网关与业务编排 (backend/{routers,services})"]
        GW["FastAPI REST / SSE 网关 · 独立后台 TurnManager · 认证与额度结算 · ProcessPool 解析 · Hybrid RAG"]
    end

    subgraph L3["第三层：Reverie 独立运行时内核 (backend/reverie_runtime/ · 零 Web/ORM 依赖)"]
        RT["RuntimeContext · ReAct 异步引擎 · 不可变 EventStore · 唯一投影 derive_messages() · HookBus · ToolRegistry · 零 SDK 流式 LLM"]
    end

    subgraph L4["第四层：隔离执行与基础设施层"]
        SBX["常驻无网 sandbox-worker (Unix Socket · network_mode: none · setrlimit)"]
        INFRA[("PostgreSQL 16 (pgvector) · Redis 7 · 受限项目工作区")]
    end

    L1 -->|"HTTPS JSON / SSE (after_seq)"| L2
    L2 --> L3
    L3 -->|"Protocol 抽象接缝"| SBX
    L2 --> INFRA
    L3 -.->|"离线直驱"| EVAL["离线消融评测 (eval/) & 门禁 (tools/)"]
```

- **前端层（`frontend/`）**：纯函数事件投影器 `eventProjector`、单帧 `rAF` 合并器 `streamBatcher` 与基于原生 `CSS.highlights` 的零 DOM 节点流式淡入，确保长会话高刷不卡顿。
- **网关层（`backend/{routers,services,models,schemas}`）**：将 Agent 回合托管于独立后台 `asyncio.Task`，客户端断线不影响服务端推进；负责多租户隔离、邀请码与 BYOK 密钥加密、文档伴生解析与混合检索。
- **独立内核（`backend/reverie_runtime/`）**：系统核心，经 AST 门禁强制保证零 `fastapi`/`sqlalchemy`/`redis` 导入；`derive_messages()` 是全仓唯一允许构造 LLM `messages` 的纯函数。
- **执行与存储层（`sandbox_worker/` + Postgres + Redis）**：代码执行彻底隔离在无网常驻容器内，后端容器不挂载宿主机 `docker.sock`。

---

## 可靠性与实测基准

### 1. 长会话高频流式渲染压测（Playwright + Headless Chromium）

为验证长自治任务与高频吐字下的前端流畅度，仓库内置 [`tools/perf_browser_check.py`](./tools/perf_browser_check.py) 自动化压测门禁：向工作台一次性注入 **500 条历史事件**，再在 1 秒内突发灌入 **4,000 个高频 `assistant/chunk` SSE 帧**，实机测得结果如下：

| 压测维度 | 实测结果 | 目标阈值 | 结论 |
| :--- | :--- | :--- | :--- |
| 历史事件窗口裁剪 | 500 条历史事件，可见轮次稳定收敛至 `40` 轮 | `<= 60` 轮有界窗口 | 通过 |
| 4,000 帧突发注入耗时 | `775.46 ms` 内完成全部 4,000 帧处理 | 无丢帧、无页面异常 | 通过 |
| 对话区 DOM 节点增量 | 注入前 `1,507` → 峰值 `1,709`（净增 `+202`） | 拒绝 `O(N)` 线性节点膨胀 | 通过 |
| 主线程 `rAF` 最大帧间隔 | **P95 `27.8 ms`** / **峰值 `61.1 ms`** | `< 200 ms` | 通过 |
| `CSS.highlights` 流式淡入 | 活跃 Range 峰值 `18`（流结束立即归 `0`） | `<= 32` | 通过 |
| 空闲态稳定性（600 ms 观测） | **`0` DOM 变更 · `0` 活跃 Range · `0` 报错** | 严格 `0fps` 空闲 | 通过 |

### 2. 多跳检索单变量消融实测（60 题 `BrowseComp-Plus` 困难子集）

为验证长程多步工具调用下的 Prefix Cache 命中稳定性与检索策略表现，我们在 `RuntimeMode.DETERMINISTIC`（零中途压缩、静态时间锁、锁定 `EnvStamp` 指纹）下，使用 `deepseek-v4.1-flash`（官方闲时定价：缓存命中 `¥0.02/1M`、未命中 `¥1.00/1M`、输出 `¥4.00/1M`）在 **60 题多证据困难子集 + 1,800 篇冻结语料** 上执行了 **G1（`glob + grep + read`）vs G2（`glob + grep + kb_search + read`）** 配对消融实验（10,000 次 Paired Bootstrap 95% CI）：

| 评测指标 | G1（自主文件检索） | G2（+ 离线混合检索 `kb_search`） | 差值（G2 − G1）与 95% CI |
| :--- | :---: | :---: | :--- |
| **Prefix Cache 命中率** | **83.8%** | **84.3%** | 10+ 步长轨迹稳定保持 >83% 缓存命中 |
| **Gold Doc 召回率** | 86.7% `[78.3%, 95.0%]` | **91.7%** `[83.3%, 98.3%]` | **+5.0%** `[-5.0%, +15.0%]`（`p=0.404`） |
| **答题准确率（Judge, T=0）** | **40.0%** `[28.3%, 53.3%]` | 38.3% `[26.7%, 51.7%]` | -1.7% `[-13.3%, +10.0%]`（`p=0.884`） |
| **单题平均步数 / Tokens** | 10.70 步 / 100.8K | 10.78 步 / 103.7K | +0.08 步（单题预算上限 12 步） |
| **单题净成本 / 60 题总计** | ¥0.061 / ¥3.65 (`$0.51`) | ¥0.070 / ¥4.19 (`$0.58`) | 缓存抵扣后双臂合计仅 ¥7.84 (`$1.09`) |
| **错题归因（未召回 / 推理错 / 步数耗尽）** | `0` / `1` / `35` | `0` / **`0`** / `37` | `g2_win=6`、`g2_loss=7`、`both_ok=17` |

> **客观边界说明**：本组离线消融使用无外部 API 依赖的本地哈希向量 + 倒排 BM25 混合检索器与 `max_steps=12` 硬上限。结果表明：① Reverie 的静态前缀冻结机制在单题 10 万+ Tokens 长链路中稳定兑现 **84% 级别缓存命中率**，使 60 题重度评测总花费控制在 ¥8 以内；② G1 自主检索默认即可达到 86.7% 黄金证据召回，叠加 G2 进一步提升至 91.7% 且消除已召回推理错；③ 当前准确率主要受限于 12 步预算耗尽（>97% 错题为 `step_exhausted`），实际自部署时配置云端语义 Embedding + Cross-Encoder Rerank 并适当放宽复杂任务步数上限可进一步释放 G2 增益。

---

<a id="技术实现细节"></a>
<details>
<summary><strong>技术实现细节：reverie_runtime 机制、纵深安全防线与评测说明（点击展开）</strong></summary>

### 1. `reverie_runtime` 核心运行机制
- **Write-Ahead Yield 与事件词表（`events.py` / `loop/runner.py`）**：定义 5 大类 18 种不可变 `SessionEvent(seq, type, time_ms, data)`；所有事件严格先持久化至 `EventStore` 再 `yield` 推送 SSE，`assistant/chunk` 按 32 字符或 150ms 攒批落盘；`user/message` 预留 `is_synthetic` 标记合成续跑消息，`tool/result` 将 `ui_diff` 与 `citations[]` 与模型可见 `content` 严格隔离。
- **唯一确定性投影器（`session/projection.py::derive_messages`）**：
  1. 扫描 `turn/rolled_back` 剔除 `[target_user_seq, rollback.seq]` 闭区间（不删原事件）；
  2. 定位最新 `compaction/summary` 的 `covers_to_seq` 与 `pruned_calls`；
  3. 冻结最新 `config/snapshot` 作为 `messages[0]` 静态 `system` 前缀，并按文件名固定排序加载 `data/tools/*.json` 保障 Prefix Cache 字节级稳定；
  4. 顺序重放剩余事件，`context/injected` 严守尾部邻近追加；对缺失 `tool/result` 的中断调用自动补齐占位符 `"[未完成：调用已中断]"` 防止上游 API 400 报错。
- **三级上下文压缩（`session/compaction.py` + `loop/hooks.py`）**：
  - **L3 瞬时外置**：`POST_TOOL` 钩子自动将单次 >8KB 工具输出转存 `.artifacts/tool_{call_id}.txt`，上下文仅留 1KB 预览；
  - **L1 零成本折叠**：被动撞 80% 窗口水位且预估净收益 ≥ 800 tokens 时，优先折叠早期长 `tool/result` 写入 `pruned_calls`；
  - **L2 滚动摘要**：仍超限或手动 `/compact`（支持 `keep_hint`）时，在倒数第 2 条 `user/message` 前的安全边界生成结构化摘要（`RuntimeMode.DETERMINISTIC` 强制禁用中途自动压缩）。
- **零 SDK 流式推理与容错（`llm/openai_compatible.py` + `tools/registry.py`）**：
  - 直连 `httpx.AsyncClient` 流式 `/chat/completions`，`ToolCallAccumulator` 增量聚合分片并兜底确定性 `call_{n}`；
  - `ParameterResolver` 依据 `model_profiles.json` 自动重命名/清洗冲突参数（如 `max_tokens → max_completion_tokens`）；
  - `parse_arguments()` 支持未转义换行 `strict=False` 容错，并精准识别 `max_tokens` 末尾截断引导模型拆分为小段 `write` + `edit`；
  - 思考模型 `finish_reason == "length"` 且正文为空时显式抛出 `LLMError` 告警。

### 2. 纵深安全防线（经 `tools/security_check.py` 机械化校验）
| 防线层级 | 实现模块 | 核心约束与不变量 |
| :--- | :--- | :--- |
| **生产强配置门禁** | `backend/core/config.py` | `REVERIE_ENV=prod` 强制拒绝默认/弱 JWT 密钥、默认 BYOK 主密钥、`cookie_secure=false` 与 `sandbox_mode=local` |
| **鉴权与 CSRF 防御** | `core/security.py` / `main.py` | Argon2 密码哈希、`HttpOnly` JWT Cookie、全写接口双提交 CSRF Header `hmac.compare_digest` 校验 |
| **BYOK 密文隔离** | `core/security.py` / `quota_service.py` | `AES-256-GCM` 随机 12B Nonce + 绑定 `user_id` 的 AAD 认证加密，API 仅回显脱敏尾号 |
| **路径收敛沙箱** | `sandbox/workspace.py::contained_path` | 拦截 NUL 字节、POSIX/Windows/UNC 绝对路径、`..` 穿越及逐级越界软链接 |
| **防 DNS Rebinding SSRF** | `tools/builtin/web.py` | 自定义 `SSRFSafeAsyncHTTPTransport` 解析校验全部 A/AAAA 记录（拒绝回环/私网/链路本地/`169.254.169.254`/IPv4-mapped IPv6），直连校验通过的 IP 并保留 `Host`/SNI，禁用自动跳转并手工逐跳复验 ≤ 3 跳 |
| **无网代码执行沙箱** | `sandbox_worker/daemon.py` / `deploy/docker-compose.yml` | 独立常驻容器 `network_mode: none`、`read_only: true`、`cap_drop: [ALL]`、`mem_limit: 512m`、`pids_limit: 64`、`Semaphore(2)`、直调 `execve` 禁裸壳管道、`setrlimit` 与超时 `killpg(SIGKILL)` 回收；后端容器零 `docker.sock` 挂载 |

### 3. 压测与消融复现口径及 Canary 合规说明
- **浏览器压测复现**：构建前端 `cd frontend && npm run build` 后执行 `python tools/perf_browser_check.py`（环境：Windows 11 + Headless Chrome via Playwright，注入 500 历史事件 + 4,000 chunk）。
- **BrowseComp-Plus 评测复现与 Canary 合规**：遵循官方 `BENCHMARK DATA SHOULD NEVER APPEAR AS PLAIN TEXT ONLINE` 政策，解密后的 BrowseComp-Plus 语料（`var/eval/browsecomp_plus_subset/`）与含明文题面的完整轨迹（`var/eval/runs/browsecomp-plus-60/`）均位于 `.gitignore` 忽略目录下；Git 仓库仅保留零明文的脱敏汇总报告 [`eval/fixtures/runs/browsecomp-plus-60-redacted/summary.json`](./eval/fixtures/runs/browsecomp-plus-60-redacted/summary.json) 与完全原创的 4 题合成学术检索评测及轨迹 [`eval/fixtures/runs/synthetic-deepseek-v41-flash/`](./eval/fixtures/runs/synthetic-deepseek-v41-flash/summary.json) 供克隆即用。

</details>

---

## 快速开始

### 方式一：Docker Compose 一键部署（推荐自托管，适配 2C4G 主机）

1. **构建前端静态产物并准备环境变量**
   ```bash
   git clone https://github.com/Kira707/Reverie.git
   cd Reverie

   # 构建前端静态资源供 Nginx 托管
   cd frontend && npm ci && npm run build && cd ..

   # 生成生产环境配置
   cp .env.example .env
   ```

2. **编辑 `.env` 填入必填强密钥与模型接口**
   ```dotenv
   # 生成 32 字节强随机密钥（示例：openssl rand -hex 32）
   REVERIE_JWT_SECRET=<至少 32 位随机字符>
   REVERIE_BYOK_MASTER_KEY=<64 位十六进制 32 字节主密钥>
   POSTGRES_PASSWORD=<强数据库密码>
   REVERIE_DATABASE_URL=postgresql+asyncpg://reverie:<强数据库密码>@postgres:5432/reverie

   # 兼容任意 OpenAI 协议端点（火山方舟 / DeepSeek / OpenAI / 本地 vLLM 等）
   REVERIE_DEFAULT_LLM_BASE_URL=https://ark.cn-beijing.volces.com/api/coding/v3
   REVERIE_DEFAULT_LLM_API_KEY=<可选平台试用 Key；留空则要求用户配置个人 BYOK>
   REVERIE_DEFAULT_LLM_MODEL=deepseek-v4.1-flash
   ```
   > 将 TLS 证书（`fullchain.pem` / `privkey.pem`）放至 `deploy/certs/` 后启动生产编排；若仅内网 HTTP 测试，可注释 `deploy/nginx.conf` 中的 443 块并在 `.env` 中将 `REVERIE_COOKIE_SECURE` 设为 `false`。

3. **启动整套 5 容器栈**（`nginx` + `backend` + 无网 `sandbox-worker` + `postgres/pgvector` + `redis`）
   ```bash
   docker compose -f deploy/docker-compose.yml up -d --build
   ```

### 方式二：本地源码启动（推荐二次开发）

前置依赖：Python 3.12+、Node.js 20+、`ripgrep`（可选，缺失时自动降级纯 Python 扫描），以及本地 PostgreSQL 16 (`pgvector`) 与 Redis 7（或在测试环境使用 SQLite + 内存协调器）。

```bash
# 1. 安装后端依赖
python -m venv .venv
source .venv/bin/activate   # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r backend/requirements-dev.txt

# 2. 启动后端 API（dev 环境自动回退至受限本地沙箱 LocalRestrictedSandbox）
uvicorn backend.main:app --reload --port 8000

# 3. 另开终端启动前端开发服务
cd frontend
npm ci
npm run dev
```

### 部署后自检与常见问题

- **健康检查与工程门禁自检**：
  ```bash
  curl -fsS http://127.0.0.1:8000/api/health   # 期望返回 {"status":"ok","service":"reverie"}
  python tools/runtime_check.py               # 13 项内核不变量 + 零 Web 导入 AST 审计
  python tools/security_check.py              # 7 项配置/CSRF/BYOK/路径/SSRF/Canary 安全门禁
  ```
- **初始化首个管理员与邀请码**：系统采用邀请码注册准入；首次部署可在后端容器内通过一次性脚本向 `users` 写入 `role="admin"` 管理员账号及一条 `invite_codes` 记录（使用 `backend.core.security.hash_password` 与 `hash_invite_code`），登录后即可在 `/api/admin/invite-codes` 签发更多带额度的体验邀请码，新注册用户会自动获得预置演示论文项目。
- **SSE 流式卡顿排查**：若在反向代理前再套一层 CDN 或负载均衡，请务必保持 `proxy_buffering off` 与长超时设置，否则 SSE 帧会被缓冲合并。
- **沙箱报错提示**：`REVERIE_ENV=prod` 下强制要求连接无网 `sandbox-worker`，若 `REVERIE_SANDBOX_MODE=local` 会主动拒绝启动以防越权。

---

<details>
<summary><strong>开发维护命令与仓库目录结构（点击展开）</strong></summary>

### 常用开发、测试与评测命令

```bash
# 后端全量测试与门禁
python tools/runtime_check.py
python tools/security_check.py
pytest -v

# 前端类型检查、单测、生产构建与 4,000 帧 Playwright 压测
cd frontend && npm run typecheck && npm run test && npm run build && cd ..
python tools/perf_browser_check.py

# 离线消融评测（原创合成夹具，开箱可跑）
python -m eval.runner \
  --dataset-dir eval/fixtures/synthetic_academic \
  --run-dir var/eval/runs/local-synthetic \
  --run-id local-synthetic \
  --model deepseek-v4.1-flash

# 离线消融评测（BrowseComp-Plus 60 题困难子集，自动解密并流式补齐语料至 var/eval/）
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

### 仓库核心目录结构

```text
Reverie/
├── backend/
│   ├── main.py                      # FastAPI 入口、Lifespan、CSRF 中间件与领域异常映射
│   ├── core/                        # config, database, redis, security, paths, errors
│   ├── models/                      # 9 张核心 SQLAlchemy 2.0 ORM 表（含 pgvector & tsvector）
│   ├── schemas/                     # 冻结 API 契约（auth, projects, sessions, kb, runtime_configs, eval）
│   ├── services/                    # PgEventStore, TurnManager, SessionService, ProjectService, RAGService, QuotaService
│   ├── routers/                     # REST & SSE 路由（auth, configs, projects, kb, sessions, eval）
│   └── reverie_runtime/             # 独立零 Web/ORM 运行时内核
│       ├── context.py, events.py, protocols.py
│       ├── loop/                    # runner.py, hooks.py, modes.py (Standard/Plan/Goal), interrupt.py
│       ├── session/                 # projection.py (derive_messages), compaction.py, memory_store.py
│       ├── llm/                     # 零 SDK openai_compatible.py, profiles.py, pricing.py
│       ├── context_engine/          # skills.py, presets.py, injector.py
│       ├── tools/                   # registry.py, approval.py, mcp_bridge.py, builtin/{fs,sandbox_exec,rag_search,web,workflow,subagent}.py
│       ├── sandbox/                 # workspace.py (contained_path), worker_client.py
│       └── data/                    # prompts/, tools/*.json, skills/, model_profiles.json, command_policy.json
├── sandbox_worker/                  # 常驻无网沙箱容器 Dockerfile 与 Unix Socket 守护进程
├── frontend/                        # React 19 + TypeScript + Vite + Tailwind CSS 工作台与评测看板
├── eval/                            # BrowseComp-Plus 解密子集构建器、确定性消融运行器、Bootstrap CI 与脱敏夹具
├── tools/                           # runtime_check.py, security_check.py, perf_browser_check.py
├── deploy/                          # 2C4G 生产 Dockerfile, docker-compose.yml, nginx.conf
├── tests/                           # 37 项后端单元与全链路 ASGI 集成测试
└── .github/workflows/ci.yml         # 前后端全门禁 CI 流水线
```

</details>

---

## 开源协议与使用说明

- 本项目基于 [MIT License](./LICENSE) 开源发布。
- **评测数据合规声明**：仓库严守 BrowseComp-Plus 官方防泄漏要求，不包含任何受 Canary 保护的明文题面、标准答案或原始语料；如需本地复现完整评测，请按上述命令自行从 HuggingFace 拉取并在本地被忽略的 `var/eval/` 目录中解密运行。
- **安全部署提示**：向公网开放实例前，请务必启用 HTTPS、配置独立强随机 `REVERIE_JWT_SECRET` 与 `REVERIE_BYOK_MASTER_KEY`，并始终在 `REVERIE_ENV=prod` 下配合 `network_mode: none` 的 `sandbox-worker` 容器运行。
