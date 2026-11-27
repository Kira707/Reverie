# Reverie — 核心引擎与后端工程架构方案

> **配套文档说明（单一真相源 / SSOT）**
> - 项目总控开发与阶段审计合同：[`../AGENTS.md`](../AGENTS.md)
> - 后端与独立运行时内核规范：**本文档（`docs/backend_architecture.md`）**
> - 前端工程架构与光学视觉设计规范：[`./frontend_architecture.md`](./frontend_architecture.md)

---

## 1. 系统定位与顶层架构

### 1.1 系统定位
**Reverie** 是一套**基于事件溯源（Event Sourcing）与可插拔协议接缝的生产级通用 Agent 系统**。系统核心是一个与 Web 框架完全解耦的独立运行时内核（`reverie_runtime`），向上通过标准接口支撑多形态交互工作台（Serving）与离线基准评测（Eval），并为后续强化学习采样环境（RL Rollout）预留确定性执行接缝。

### 1.2 顶层分层与单向依赖契约

系统严格划分为四层，依赖方向自上而下，**严禁反向引用**：

```mermaid
flowchart TD
    subgraph L1["第一层：表现与交互层 (frontend/)"]
        WebUI["React + TypeScript 光学工作台客户端\n(详见 docs/frontend_architecture.md)"]
    end

    subgraph L2["第二层：网关与业务编排层 (backend/app/)"]
        Routers["REST API & SSE 流式网关"]
        Services["应用服务 (认证准入 · 额度结算 · 项目与文档管理 · 后台任务调度)"]
    end

    subgraph L3["第三层：Reverie 运行时内核 (backend/reverie_runtime/ — 系统核心，零 Web 依赖)"]
        Context["RuntimeContext 依赖注入装配器"]
        Loop["Turn / Step 异步执行引擎 & 协作式中断"]
        Events["Append-only 事件模型 & EventStore 协议"]
        Projection["确定性上下文投影器 derive_messages() & 结构化视图构建"]
        LLM["ModelAdapter 流式推理 · ToolCall 拼装 · 参数解析与计费"]
        Hooks["Hook 扩展总线 (执行模式 · 权限审批 · 动态上下文注入 · 压缩)"]
        Registry["契约驱动 ToolRegistry"]
    end

    subgraph L4["第四层：能力实现与基础设施层 (Adapters & Infra)"]
        ImplStore["PgEventStore / MemoryEventStore"]
        ImplTools["内置工具集 (FS / 自主检索 / Hybrid RAG / Web / Subagent / MCP)"]
        ImplSandbox["Sandbox 实现 (常驻无网容器 Worker / 本地受限进程)"]
        Infra[("PostgreSQL 16 (pgvector) · Redis 7 · 项目磁盘工作区")]
    end

    L1 -->|"HTTPS JSON / SSE"| L2
    L2 --> L3
    L3 -->|"仅依赖 Protocol 抽象"| L4
    L2 --> Infra
    L4 --> Infra
```

**分层红线**：
- `backend/reverie_runtime/` 下任何文件禁止导入 `fastapi`、`starlette` 或 HTTP 请求上下文；所有异常抛出领域异常，由网关层统一映射为 HTTP 状态码或 SSE 错误帧。
- 离线评测脚本（`eval/`）与自检工具（`tools/`）直接导入 `reverie_runtime` 驱动完整 Agent 回合，无需启动 Web 服务。

---

### 1.3 仓库完整目录蓝图

```text
Reverie/
├── AGENTS.md                           # AI 开发总控导航、分层红线与阶段审计合同
├── docs/
│   ├── backend_architecture.md         # 核心引擎与后端工程架构规范 (本文档)
│   └── frontend_architecture.md        # 前端工程架构与光学视觉设计规范 (独立真相源)
│
├── backend/
│   ├── main.py                         # FastAPI 装配入口、生命周期管理、全局异常处理器
│   ├── requirements.txt                # 生产环境锁定依赖
│   ├── core/                           # 基础公共库（零业务耦合）
│   │   ├── config.py                   # Pydantic Settings 环境变量与生产强校验
│   │   ├── database.py                 # SQLAlchemy 2.0 AsyncEngine & Session 工厂
│   │   ├── redis.py                    # Redis 连接池、滑动窗口限流、跨进程信号辅助
│   │   ├── security.py                 # 密码哈希、HttpOnly JWT、CSRF 校验、AES-256-GCM 加解密
│   │   ├── paths.py                    # 唯一路径收敛校验函数 contained_path()
│   │   └── errors.py                   # 领域异常体系 (ValidationError, AuthError, QuotaError, UpstreamError...)
│   │
│   ├── reverie_runtime/                # ★ 系统核心：纯 Python 独立运行时内核
│   │   ├── context.py                  # RuntimeContext 定义与装配工厂 (LIVE / DETERMINISTIC 双模式)
│   │   ├── events.py                   # SessionEvent 数据结构与 18 种标准事件类型常量
│   │   ├── protocols.py                # 五大核心接缝 Protocol (EventStore, ModelAdapter, Sandbox, ToolExecutor...)
│   │   ├── loop/
│   │   │   ├── runner.py               # run_turn() 与 resume_turn() 核心 ReAct 异步生成器
│   │   │   ├── hooks.py                # HookBus 与五大生命周期钩子点定义
│   │   │   ├── modes.py                # Standard / Plan / Goal 三种执行模式钩子策略
│   │   │   └── interrupt.py            # InterruptController (支持进程内 Event 与 Redis 跨进程中断)
│   │   ├── session/
│   │   │   ├── projection.py           # ★ 唯一上下文投影函数 derive_messages() 与结构化积木视图生成
│   │   │   ├── compaction.py           # 三级上下文压缩引擎 (超长外置 / 撞线观测折叠 / 滚动摘要)
│   │   │   └── memory_store.py         # 内存态 EventStore 实现 (供离线单测、Eval 与后续 RL 使用)
│   │   ├── llm/
│   │   │   ├── types.py                # LLMDelta, LLMResult, LLMToolCall, LLMUsage 数据类
│   │   │   ├── openai_compatible.py    # 手写 httpx 流式调用、_ToolCallAccumulator、截断与格式容错
│   │   │   ├── profiles.py             # ModelProfile 加载与 ParameterResolver 多商参数映射/清洗
│   │   │   └── pricing.py              # 模型精确费率计算与缓存抵扣统计
│   │   ├── context_engine/
│   │   │   ├── injector.py             # ContextInjectionEngine (尾部动态注入规则执行器)
│   │   │   ├── skills.py               # 通用 SKILL.md 扫描、L1~L3 渐进披露与工作区脚本挂载
│   │   │   └── presets.py              # Prompt 预设与角色卡/世界书配置解析
│   │   ├── tools/
│   │   │   ├── registry.py             # 契约扫描绑定、参数校验、统一异常转文本封装
│   │   │   ├── approval.py             # ApprovalPolicy 与子代理 StrictApprovalPolicy
│   │   │   ├── mcp_bridge.py           # 标准 MCP Client 连接池与动态 ToolSpec 转换
│   │   │   └── builtin/                # 内置工具实现模块
│   │   │       ├── fs.py               # read, write, edit, glob, grep (ripgrep 封装)
│   │   │       ├── sandbox_exec.py     # run_python, run_command
│   │   │       ├── rag_search.py       # kb_search (混合召回 + Rerank + 引用格式化)
│   │   │       ├── web.py              # web_search, web_fetch (含防 DNS Rebinding Transport)
│   │   │       ├── workflow.py         # todo_write, submit_plan, complete_goal, load_skill
│   │   │       └── subagent.py         # subagent 嵌套会话委派与四重预算闸门
│   │   ├── sandbox/
│   │   │   ├── workspace.py            # 项目工作区目录操作与磁盘配额检查
│   │   │   └── worker_client.py        # 对接常驻无网 sandbox-worker 容器的 IPC 客户端
│   │   └── data/                       # 纯数据资产 (与代码分离)
│   │       ├── prompts/                # system.md, plan_mode.md, goal_mode.md, compaction.md, title.md
│   │       ├── tools/                  # *.json 工具 JSON Schema 与权限契约
│   │       ├── model_profiles.json     # 主流模型族参数规则、上下文窗口与价格表
│   │       ├── command_policy.json     # 沙箱命令白名单与黑名单
│   │       └── skills/                 # 预置通用 SKILL.md 技能库
│   │
│   ├── models/                         # SQLAlchemy ORM 实体定义 (9 张核心表)
│   ├── schemas/                        # Pydantic API 请求/响应契约
│   ├── services/                       # Web 业务服务层
│   │   ├── pg_event_store.py           # 基于 PostgreSQL 的持久化 EventStore 实现
│   │   ├── session_service.py          # 会话生命周期、Fork、Rollback、状态自愈 reconcile
│   │   ├── turn_manager.py             # 后台独立 asyncio.Task 驱动与 SSE 广播队列
│   │   ├── project_service.py          # 项目管理、附件上传、ProcessPool 文档伴生解析 (.parsed/)
│   │   ├── rag_service.py              # 切片、云端 Embedding、pgvector+tsvector RRF 混合检索、Rerank
│   │   └── quota_service.py            # 邀请码核销、试用额度预检与原子扣费、BYOK 密钥读取
│   └── routers/                        # FastAPI 路由模块 (auth, projects, sessions, kb, configs, metrics)
│
├── sandbox_worker/                     # 常驻无网沙箱容器独立镜像源码 (Unix Socket 守护进程 + setrlimit)
├── frontend/                           # React 19 + TypeScript + Vite + Tailwind CSS 客户端 (结构详见 docs/frontend_architecture.md)
├── eval/                               # 离线基准评测子系统 (BrowseComp-Plus 困难子集构建、运行、归因报告)
├── tools/                              # 工程验收门禁 (runtime_check.py, security_check.py, perf_browser_check.py)
└── deploy/                             # Dockerfile, docker-compose.yml, nginx.conf
```

---

## 2. 核心引擎 `reverie_runtime` 深度设计

### 2.1 五大可替换协议接缝（`protocols.py`）与装配上下文

`reverie_runtime` 内核不直接实例化外部资源，所有外部交互收敛在 `RuntimeContext` 的 5 个标准 `Protocol` 上：

```python
class EventStore(Protocol):
    async def append(self, session_id: str, type: str, data: dict) -> SessionEvent: ...
    async def append_many(self, session_id: str, entries: list[tuple[str, dict]]) -> list[SessionEvent]: ...
    async def read(self, session_id: str, after_seq: int = -1) -> list[SessionEvent]: ...

class ModelAdapter(Protocol):
    model_id: str
    context_window: int
    async def stream(self, messages: list[dict], tools: list[dict] | None = None) -> AsyncIterator[LLMDelta]: ...
    async def complete(self, messages: list[dict], max_tokens: int = 2048) -> LLMResult: ...

class Sandbox(Protocol):
    async def exec(self, argv: list[str], cwd: str, timeout_s: int) -> ExecResult: ...

class KnowledgeRetriever(Protocol):
    async def search(self, project_id: str, query: str, top_k: int) -> list[RetrievedChunk]: ...
```

**双运行态切换（`RuntimeMode`）**：
- `RuntimeMode.LIVE`（线上工作台）：注入 `PgEventStore`、多商 HTTP `ModelAdapter`、`SandboxWorkerClient`，允许记录当前日期上下文与按阈值自动压缩。
- `RuntimeMode.DETERMINISTIC`（离线 Eval 与后续 RL）：注入 `MemoryEventStore`，锁定静态系统提示词（剥离动态时间）、强制禁用中途上下文压缩、计算并校验 `EnvStamp`（系统提示词、工具契约、语料与模板 SHA-256 指纹）。

---

### 2.2 不可变事件模型与完整事件词表（`events.py`）

每一条事件统一采用信封结构：`SessionEvent(seq: int, type: str, time_ms: int, data: dict)`。全系统共定义 **5 大类、18 种标准事件**，明确区分「参与模型上下文投影」与「仅用于审计/UI/回放」：

| 分类 | 事件类型 (`type`) | 核心 `data` 字段 | 参与模型投影？ | 职责说明 |
|---|---|---|---|---|
| **会话级** | `session/start` | `mode`, `project_id`, `parent_id` | 否 | 会话初始化锚点 |
| | `session/forked` | `from_session_id`, `at_seq` | 否 | 记录分支来源边界 |
| | `config/snapshot` | `system_prompt`, `tools_hash`, `mode` | **是（锚定静态前缀）** | 仅当静态前缀发生变化时写入，保障历史重放一致性 |
| **轮次与步级** | `turn/start` | `turn_id`, `mode` | 否 | 标记一次用户交互回合开始 |
| | `turn/end` | `turn_id`, `stop_reason` | 否 | 回合正常结束 |
| | `turn/rolled_back` | `target_user_seq`, `reverted_to_seq` | **是（裁剪被撤回区间）** | 墓碑事件：回滚最后一条用户消息及其后续衍生事件 |
| | `step/start` / `step/end` | `step`, `stopped` | 否 | 单步 ReAct 推理边界 |
| **模型交互级** | `user/message` | `content`, `attachments[]` | **是 (`role: user`)** | 用户输入消息 |
| | `assistant/chunk` | `delta`, `reasoning_delta` | 否（仅流式与回放） | 按 32 字符或 150ms 攒批落盘的流式片段 |
| | `assistant/message` | `content`, `reasoning`, `tool_calls[]`, `finish_reason` | **是 (`role: assistant`)** | 单步完整组装后的助手响应 |
| | `llm/usage` | `model`, `prompt_tokens`, `completion_tokens`, `cached_tokens`, `cost_usd` | 否 | 真实 Token 消耗与计费依据，驱动压缩水位判断 |
| **工具与协同级** | `tool/call` | `tool_call_id`, `name`, `arguments` | 否（由 assistant 携带） | 工具准备调用记录 |
| | `tool/approval` | `tool_call_id`, `name`, `arguments`, `reason`, `permission` | 否 | 触发 HITL 人工审批，挂起当前回合 |
| | `tool/result` | `tool_call_id`, `name`, `content`, `is_error`, `artifacts[]`, `stops_turn` | **是 (`role: tool`)** | 工具执行结果观测 |
| | `subagent/start` / `end` | `child_session_id`, `agent`, `steps`, `usage` | 否（结论走 `tool/result`） | 记录子代理委派轨迹与独立会话跳转链接 |
| **上下文演进级** | `context/injected` | `source` (`skill`/`lorebook`), `key`, `content` | **是（尾部动态注入）** | 记录自动匹配注入的技能或世界书内容 |
| | `compaction/summary` | `covers_to_seq`, `pruned_calls[]`, `summary` | **是（折叠覆盖旧区间）** | 记录批量观测折叠或滚动摘要，原始事件永不删除 |
| **异常与控制级** | `agent/interrupt` / `error` | `where` / `stage`, `message` | 否 | 记录手动中断或上游/步数超限错误 |

---

### 2.3 异步 Agent Loop 核心执行流（`loop/runner.py`）

主循环是一个纯粹生产 `SessionEvent` 的异步生成器，遵循**“先落库、后产出（Write-Ahead Yield）”**不变量：任何客户端中途断网只丢失 SSE 连接，绝不丢失服务端推进状态。

```mermaid
sequenceDiagram
    participant Caller as 调用方 (TurnManager / Eval)
    participant Loop as runner.run_turn()
    participant Store as EventStore
    participant Hooks as HookBus
    participant Proj as derive_messages()
    participant LLM as ModelAdapter
    participant Tools as ToolRegistry

    Caller->>Loop: run_turn(ctx, user_text)
    Loop->>Store: append(user/message) & append(turn/start)
    Loop->>Hooks: emit(PRE_TURN) [检查动态注入规则 → 写入 context/injected]

    loop step = 0 .. ctx.max_steps - 1
        Loop->>Loop: 检查 InterruptController.is_set()
        Loop->>Store: read(session_id) → 检查真实 prompt_tokens 水位
        opt 水位超过阈值 (被动撞线压缩)
            Loop->>Store: 批量折叠旧观测或生成摘要 → append(compaction/summary)
        end
        opt 静态前缀较上次变化
            Loop->>Store: append(config/snapshot)
        end
        Loop->>Store: append(step/start)
        Loop->>Proj: derive_messages(log) 构造 Cache-Aware 消息列表
        Loop->>LLM: stream(messages, tools=ctx.tools.schemas())
        LLM-->>Loop: 流式返回 LLMDelta (按 32 字符 / 150ms 攒批 append_many(assistant/chunk))
        LLM-->>Loop: 返回最终组装 LLMResult
        Loop->>Store: append(assistant/message) & append(llm/usage)

        alt 存在 tool_calls
            loop 逐个处理未决 tool_call
                Loop->>Hooks: emit(PRE_EXECUTE, spec, parsed_args) [模式只读锁 & 权限审批]
                alt 裁决为 DENY
                    Loop->>Store: append(tool/result, is_error=True)
                else 裁决为 ASK (需人工批准)
                    Loop->>Store: append(tool/approval) & append(step/end, stopped=True)
                    Loop-->>Caller: 挂起并退出协程 (等待 resume_turn 恢复)
                else 裁决为 ALLOW
                    Loop->>Tools: execute(name, raw_args, tool_ctx)
                    Tools-->>Loop: (content, is_error)
                    Loop->>Store: append(tool/result)
                end
            end
            Loop->>Store: append(step/end)
        else 无 tool_calls (模型准备停止)
            Loop->>Hooks: emit(STOP_GUARD) [Goal 模式下核验验收标准是否达成]
            alt Goal 未达标且预算充足
                Loop->>Store: append(user/message, "[系统续跑反馈]...") 继续下一 step
            else 允许停止
                Loop->>Store: append(step/end)
                Note over Loop: break 跳出 step 循环
            end
        end
    end
    Loop->>Store: append(turn/end)
```

**审批恢复（`resume_turn`）**：当人类在前端点击「批准」或「拒绝」时，网关调用 `resume_turn(ctx, call_id, approved)`，从 `EventStore` 读取日志定位该 `tool_call`，执行（或写入拒绝文本）后处理同批次剩余未决 `tool_calls`，随后无缝接回上述 `step` 循环。

---

### 2.4 确定性消息投影算法与 Cache-Aware 布局（`session/projection.py`）

`derive_messages(log: list[SessionEvent]) -> list[dict]` 是全系统唯一允许构造 LLM `messages` 参数的纯函数，按以下 4 步确定性折叠事件流：

1. **回滚区间剔除（Rollback Filtering）**：扫描所有 `turn/rolled_back` 事件，将落入 `[target_user_seq, rollback_event.seq]` 闭区间内的全部事件标记为已撤销并跳过。
2. **定位最新压缩基线（Compaction Baseline）**：提取最后一条有效 `compaction/summary` 事件，获取 `covered_to_seq`、被批量折叠的工具调用集合 `pruned_calls` 以及滚动摘要文本 `summary`。
3. **构造静态前缀冻结区（Static Prefix）**：读取日志中有效的 `config/snapshot` 作为 `system` 消息首部（含基础指令、固定人设与 L1 技能目录，整个会话期保持字节级稳定以确保 100% 命中服务商 Prefix Cache）。
4. **顺序重放与孤儿调用保护（Sequential Fold & Orphan Guard）**：
   - 若存在 `summary`，作为独立固定块紧随静态前缀之后，并跳过 `seq <= covered_to_seq` 的对话事件；
   - 遍历剩余有效事件：
     - `user/message` → `{"role": "user", "content": ...}`；
     - `context/injected` → 追加在发生位置的邻近上下文中（**尾部追加，绝不倒插修改头部 `system` 消息**）；
     - `assistant/message` → 构造 `{"role": "assistant", "content": ..., "tool_calls": ...}`，并**紧随其后**根据 `tool_call.id` 配对填入对应的 `tool/result` 消息（若该 `call_id` 位于 `pruned_calls` 中则填入紧凑折叠摘要；若因中断/崩溃缺失结果则强制补齐占位符 `"[未完成：调用已中断]"`，防止上游 API 因孤立 `tool_call` 返回 400 错误）。

**同步生成结构化检查器视图（`build_structured_prompt_view`）**：复用同一遍扫描，输出带语义分类标签（`system_core`, `tools_schema`, `skills_catalogue`, `compaction_summary`, `conversation_turn`, `tail_injection`）及各区块 Token 估算值的积木数组，供前端直观可视化展示。

---

### 2.5 模型适配、流式拼装与参数解析器（`llm/`）

1. **零 SDK 手写流式适配（`openai_compatible.py`）**：
    - 使用 `httpx.AsyncClient` 直连 `/chat/completions`，注入 `stream_options={"include_usage": True}`。
    - **`_ToolCallAccumulator`**：按流式 chunk 中的 `index` 聚合被切碎的 `id`、`function.name` 与增量 `function.arguments` 字符串；对缺失 `id` 的服务商自动生成确定性 `call_{n}`。
    - **参数 JSON 双重诊断（`registry.py::parse_arguments`）**：
      - 模型在写代码文件时常在 JSON 字符串内直接输出未转义换行/制表符 → 首次 `json.loads` 失败后自动用 `json.loads(raw, strict=False)` 无损重试；
      - 若报 `Unterminated string` 或错误位置处于字符串末尾 → 精准判定为**单次输出触及 `max_tokens` 截断**，向模型返回明确错误提示其拆分为小段 `write` + `edit` 追加，避免模型盲目原样重试死循环。
    - **思考模型空正文防护**：当 `finish_reason == "length"` 且 `content` 为空（预算被 `reasoning_content` 耗尽）时显式抛错告警，绝不静默返回空串。
2. **多厂商参数自适应（`profiles.py::ParameterResolver`）**：
    - 基于 `model_profiles.json` 维护模型能力矩阵（`context_window`, `max_output_tokens`, `supports_tools`, `supports_reasoning`, `token_limit_key`, `unsupported_params`）。
    - 合并用户自定义参数（`temperature`, `top_p`, `max_tokens`, `reasoning_effort`, `extra_body`）时，自动执行字段重命名（如 `max_tokens` → `max_completion_tokens`）并剥离当前模型禁用的冲突参数（同时返回清洗提示）。

---

### 2.6 Hook 总线、三种执行模式与三级上下文压缩

1. **五点 Hook 总线（`loop/hooks.py`）**：
   - `PRE_TURN`（挂载 `ContextInjectionEngine` 尾部动态注入）
   - `PRE_STEP`（步前配额/预算复核）
   - `PRE_EXECUTE`（挂载模式只读锁 + `ApprovalPolicy` 权限裁决）
   - `POST_TOOL`（挂载 L3 单次超长工具输出自动转存文件）
   - `STOP_GUARD`（挂载 `Goal` 模式完成度校验与续跑驱动）
2. **三种执行模式（`loop/modes.py`）**：
   - **Standard**：默认交互式 ReAct。
   - **Plan（先谋后动）**：在 `plan` 阶段由 `PRE_EXECUTE` 拦截一切 `write / exec` 工具（仅放行只读探索工具），引导模型调用 `submit_plan(title, steps, risks)` 产出计划卡片并挂起；用户点击批准后自动切换至执行态并解锁工具。
   - **Goal（目标自治）**：绑定目标描述、验收条件与三重硬熔断阈值（`max_steps`, `max_cost_usd`, `max_consecutive_errors`）；当模型未显式调用 `complete_goal(summary, evidence)` 而提前停止时，`STOP_GUARD` 触发核验并注入续跑提示，直至达标或触发熔断。
3. **Cache-Aware 三级上下文压缩（`session/compaction.py`）**：
   - **触发源**：① 被动触发：读取最新 `llm/usage.prompt_tokens` 超过窗口预算（默认 80%）且可压缩净收益 ≥ 800 tokens；② 主动触发：用户在前端手动点击压缩（可附带自定义保留指令）。
   - **分级执行**：平时绝不逐轮改动历史消息以保护缓存；触发压缩时，先执行 **L1 早期长 `tool/result` 批量折叠**（零 LLM 成本），若仍超限则在倒数第 2 条 `user/message` 之前的安全边界执行 **L2 结构化滚动摘要**，统一追加一条 `compaction/summary` 事件。单次超过 8KB 的工具输出则在产生瞬间由 `POST_TOOL` 执行 **L3 外置落盘**（`.artifacts/tool_{call_id}.txt`），上下文中仅保留前 1KB 预览与文件路径。

---

## 3. 工具体系、动态上下文与安全执行层

### 3.1 契约驱动 ToolRegistry 与分级审批（`tools/`）
- **数据与代码分离**：工具名称、描述、JSON Schema、`permission`（`read` / `write` / `exec`）与 `stops_turn` 声明在 `data/tools/*.json` 中（按文件名固定排序加载，确保请求 `tools` 数组跨重启字节一致，不破坏 Prefix Cache）；Python 模块仅导出 `HANDLERS` 字典并在启动时做双向完整性校验。
- **审批策略**：
  - 主会话 `ApprovalPolicy`：`read` 自动放行；`write` 按会话设置决定自动放行或弹人工确认；`exec` 对照 `command_policy.json`（禁用列表直接拒绝，纯只读命令放行，其余如 `python3` 一律弹 HITL 审批卡）。
  - 子代理 `StrictApprovalPolicy`：子代理运行期间父回合处于阻塞等待态，任何触发 `ASK` 的调用自动转为 `DENY` 并返回原因让子模型自行调整方案，防止死锁。

### 3.2 内置工具集与双层文献检索架构
1. **工作区与自主检索主力工具（`fs.py`）**：
   - 所有路径强制经 `contained_path()` 校验，拒绝绝对路径、`..` 穿越与越界软链接。
   - 上传 `.pdf` / `.docx` 至项目时，网关通过 `ProcessPoolExecutor(max_workers=1)` 调用 `pymupdf4llm`（支持双栏学术排版重排与表格提取，并预留可插拔云端高精度公式解析接口）生成伴生 `.parsed/<name>.md` 与 `.parsed/catalog.json`。
   - Agent 默认无需等待向量化即可通过 `glob` + `grep`（封装 `ripgrep` 正则/上下文行搜索）+ `read`（分页/按行精读）完成多轮迭代自主检索与原文核对。
2. **可选基础设施：Hybrid RAG 工具（`rag_search.py`）**：
   - 当项目开启语义知识库索引后，复用 `.parsed/` 文档切分语义块，调用云端 Embedding API 存入 `pgvector` 并同步构建 PG `tsvector` 索引。
   - 动态向该项目的会话暴露 `kb_search(query, top_k)`：内部并行执行向量检索与全文检索 → **RRF 倒数秩融合** → 调用云端 Rerank API 精排 → 校验项目访问权限 → 返回带 `[ref:chunk_id | 文档名 | 页码]` 标识的片段。
3. **防 DNS Rebinding 的联网工具（`web.py`）**：
   - `web_search` 支持 Tavily / SearXNG / DuckDuckGo 适配；
   - `web_fetch` 使用自定义 `httpx.AsyncHTTPTransport`：在底层建立 Socket 连接时解析 DNS 并校验 IP（拒绝 `127.0.0.0/8`、私有网段、链路本地与 `169.254.169.254` 元数据地址），直接向校验通过的 IP 建连，禁用自动重定向并手动逐跳复验（最多 3 跳），提取干净 Markdown 正文。
4. **子代理委派（`subagent.py`）**：
   - 共享父会话所属 `Project` 工作区，但拥有独立子 `session_id` 与完整事件流，仅将最终结论与 Token 消耗摘要作为 `tool/result` 返回主上下文；受最大嵌套深度（`depth=1`）、单会话派发上限、单次步数上限与墙钟超时四重硬闸门约束，父会话中断信号自动向下级联传递。

### 3.3 标准 MCP Client 桥接层（`mcp_bridge.py`）
- 基于官方 `mcp` SDK 支持接入 `SSE / Streamable HTTP`（及本地 `stdio`）外部 MCP Server，拉取工具列表包装为标准 `ToolSpec`（标记 `module="mcp:{server_name}"`），统一纳入 `ToolRegistry` 的权限校验、HITL 审批与事件日志。

### 3.4 常驻无网沙箱容器（`sandbox_worker/`）
- 在 `docker-compose.yml` 中独立部署常驻 `sandbox-worker` 容器：`network_mode: none`（内核级彻底断网）、`read_only: true`、非 root UID、`cap_drop: [ALL]`、`mem_limit: 512m`、`cpus: 0.5`、`pids_limit: 64`，仅挂载工作区卷与内部通信 Socket（**后端不挂载宿主机 `/var/run/docker.sock`**，根绝容器逃逸）。
- 守护进程以 `Semaphore(2)` 限制最大并发，单次执行解析 `argv`（拒绝裸 Shell 管道重定向符，直调 `execve`），在独立进程组内设置 `RLIMIT_CPU / RLIMIT_AS / RLIMIT_FSIZE`，30 秒超时 `killpg(SIGKILL)` 整树回收并清理临时目录，热启动延迟 < 50ms。

### 3.5 同构动态上下文注入引擎（`context_engine/`）
- **`skills.py`**：支持免重启扫描 `data/skills/` 下的单文件 `.md` 与目录技能包（`SKILL.md + scripts/ + references/`）。支持切换 **Pull 模式**（默认系统提示词仅列 L1 目录，调 `load_skill` 按需读入正文并将脚本同步至工作区 `.skills/`）与 **Auto-Inject 模式**（在 `PRE_TURN` 匹配关键词/语义触发器，通过 `context/injected` 事件尾部注入）。
- **`presets.py`（可插拔扩展）**：复用同一套 `ContextInjectionEngine` 与积木组装器，兼容解析角色卡（Character Card V2 JSON）、提示词预设（Preset）与世界书（Lorebook 关键词触发条目）。

---

## 4. 数据存储与键值规范

### 4.1 PostgreSQL 16 (`pgvector`) 完整表结构（9 张表）

| 表名 | 主键与索引 | 字段定义摘要 |
|---|---|---|
| `users` | PK `id` (UUID); UK `username`, `email` | `password_hash`, `role` (`admin`/`user`), `status` (`active`/`disabled`), `is_demo`, `expires_at`, `created_at` |
| `invite_codes` | PK `code_hash`; IDX `created_by` | `initial_quota_usd`, `max_uses`, `used_count`, `expires_at`, `note` |
| `user_quotas` | PK `user_id` (FK `users.id`) | `quota_usd_limit` (Numeric), `quota_usd_used` (Numeric), `updated_at` |
| `user_api_keys` | PK `id`; IDX `user_id` | `provider`, `label`, `base_url`, `encrypted_key` (BYTEA, AES-256-GCM), `default_model`, `is_active` |
| `projects` | PK `id` (UUID); IDX `owner_id` | `name`, `description`, `rag_enabled` (Bool), `default_mode`, `settings_json` (JSONB), `created_at`, `updated_at` |
| `sessions` | PK `id` (UUID); IDX `(user_id, updated_at DESC)`, `project_id`, `parent_id` | `project_id` (FK), `user_id` (FK), `parent_id`, `forked_from_id`, `forked_at_seq`, `title`, `mode` (`standard`/`plan`/`goal`), `status` (`idle`/`running`/`awaiting_approval`/`error`), `preset_id`, `model_overrides_json`, `created_at`, `updated_at` |
| `session_events` | PK `id` (BigSerial); **UK `(session_id, seq)`**; IDX `(session_id, type)` | `session_id` (FK CASCADE), `seq` (Int), `type` (Varchar 48), `time_ms` (BigInt), `data` (JSONB) |
| `knowledge_chunks` | PK `id` (UUID); IDX `project_id`, HNSW `embedding`, GIN `tsv` | `project_id` (FK CASCADE), `doc_name`, `page_no`, `chunk_index`, `content` (Text), `embedding` (`vector(1536)`), `tsv` (`tsvector`), `metadata` (JSONB) |
| `runtime_configs` | PK `id` (UUID); IDX `(owner_id, kind)` | `owner_id`, `kind` (`character`/`preset`/`lorebook`/`mcp_server`), `name`, `is_public`, `enabled`, `payload` (JSONB) |

### 4.2 Redis 7 键空间设计
- `rl:user:{user_id}:min`：ZSET 滑动窗口请求限流（默认 20 req/min）。
- `turn:active:{session_id}`：STRING（TTL 360s 心跳续期），记录当前持有该会话执行权的 Worker ID，防并发重复发消息。
- `turn:interrupt:{session_id}`：Pub/Sub 频道 + 短期标记键，实现跨 Worker 秒级路由中断指令。
- `emb:cache:{sha256}`：高频查询 Embedding 短期缓存（LRU 淘汰）。

---

## 5. 后端网关与 REST / SSE 接口规范

### 5.1 后台独立执行与 SSE 协议（`services/turn_manager.py`）
- 发起消息或提交审批后，网关立即启动独立的 `asyncio.create_task` 驱动 `run_turn()`，通过有界 `asyncio.Queue(256)` 向当前 HTTP `StreamingResponse` 推送标准帧 `data: <JSON>\n\n`（每 15s 发送 `: ping\n\n` 保活注释帧，结束发送 `data: [DONE]\n\n`）。
- 客户端刷新或重连时，先调会话详情获取真实 `status`（若服务端已丢失 Worker 则由 `reconcile_status()` 依据事件日志终态自动修复状态），若仍在 `running` 则通过 `after_seq` 补齐缺失事件并重新接入订阅。

### 5.2 核心 API 路由清单

| 域 | 方法与路径 | 说明 |
|---|---|---|
| **认证与额度** | `POST /api/auth/register` | 凭有效邀请码注册并自动初始化 `user_quotas` |
| | `POST /api/auth/login` / `POST /api/auth/logout` | 下发/清除 `HttpOnly` JWT Cookie 与 CSRF Token |
| | `GET /api/account/quota` & `CRUD /api/account/api-keys` | 查询剩余试用额度；管理 BYOK 加密密钥（仅回显脱敏尾号） |
| | `POST /api/admin/invite-codes` | 管理员签发带额度邀请码或生成限时体验账号 |
| **项目与知识库** | `CRUD /api/projects` | 创建/列出/更新/删除项目 |
| | `GET/POST/DELETE /api/projects/{pid}/files` | 上传文件（PDF 自动触发后台伴生解析）、获取文件树、单文件预览/下载、打包 ZIP |
| | `POST /api/projects/{pid}/kb/index` & `POST .../kb/search` | 一键构建/增量更新项目 Hybrid RAG 索引；独立检索调试接口 |
| **Agent 会话与流** | `GET/POST /api/sessions` & `GET/DELETE /api/sessions/{sid}` | 会话列表（支持标题与用户提问搜索）、详情（含汇总父子会话的 `usage`）与删除 |
| | `POST /api/sessions/{sid}/messages` | **SSE 流式**：发送用户消息启动新 Turn（支持随请求切换 `mode` 与模型参数） |
| | `POST /api/sessions/{sid}/approvals/{call_id}` | **SSE 流式**：批准或拒绝挂起的工具调用 / Plan 方案，恢复当前 Turn |
| | `POST /api/sessions/{sid}/interrupt` | 请求协作式中断正在运行的 Turn（级联停止子代理） |
| | `POST /api/sessions/{sid}/fork?seq={n}` | 从指定稳态 `assistant/message` 序号分支出新会话（共享当前 Project 工作区） |
| | `POST /api/sessions/{sid}/rollback` | 写入 `turn/rolled_back` 撤回最后一条用户提问并返回原提问文本 |
| | `POST /api/sessions/{sid}/compact` | 手动触发上下文压缩（支持传入 `keep_hint` 自定义保留要求） |
| **检查器与扩展** | `GET /api/sessions/{sid}/events/page` | 游标分页读取事件流（`before` / `after` / `limit`，支持 `conversation_only` 过滤） |
| | `GET /api/sessions/{sid}/prompt-view` | 实时返回 `derive_messages()` 原文与 `StructuredPromptView` 分段积木结构 |
| | `GET /api/runtime/skills` & `CRUD /api/runtime/configs` | 获取热扫描 Skills 清单及异常诊断；管理 MCP Server、预设、角色卡与世界书 |
| **评测看板** | `GET /api/eval/runs` & `GET /api/eval/runs/{run_id}` | 读取离线评测批次汇总指标、对照组置信区间、失败归因分布与单题回放轨迹 |

---

## 6. 验证门禁、基准评测与实施路线

### 6.1 工程验证与自动化评测（`tools/` & `eval/`）
1. **运行时与安全自检（`tools/runtime_check.py`）**：覆盖事件序号唯一性、回滚与压缩后 `derive_messages()` 确定性、静态前缀零漂移、孤儿 `tool_call` 补齐、路径越界拦截、DNS Rebinding SSRF 拦截、沙箱超时进程组回收等 20+ 项断言，挂入 GitHub Actions CI。
2. **浏览器流式压测（`tools/perf_browser_check.py`）**：基于 Playwright + Headless Chromium 注入 4,000 个高频流式 chunk 与 500 条历史事件，断言 DOM 节点有界且主线程最大帧间隔 < 200ms。
3. **离线检索与 Agent 评测子系统（`eval/`）**：
   - 基于 `Tevatron/browsecomp-plus`（ACL 2026）固定随机种子构建 **60~80 题 + 1,500~2,000 篇文档（含 Gold Docs 与原生 Hard Negatives）** 的冻结测试包；
   - 以 `RuntimeMode.DETERMINISTIC` 严格固定同一模型、主循环与提示词，运行 **G1（`glob + grep + read`）** vs **G2（`glob + grep + kb_search + read`）** 单变量增量消融，产出答题准确率（附 95% 配对 Bootstrap CI）、Gold Doc 召回率、平均工具轮数、单题 Token/耗时，以及错题三大归因分类（未召回 / 推理判别错 / 步数耗尽）。

### 6.2 2C4G 生产部署编排（`deploy/docker-compose.yml`）
4 个轻量容器编排：`nginx`（80/443 TLS 终结与静态资源托管）、`backend`（FastAPI 单进程 + `ProcessPool(1)`，挂载 `./var`）、`sandbox-worker`（`network_mode: none`，`mem_limit: 512m`）、`postgres`（`pgvector:pg16`，`shared_buffers=256MB`）与 `redis`（`maxmemory=128mb`），整机常驻内存 ~1.3GB、满载峰值 < 2GB。

### 6.3 三阶段编码实施计划（后端先行，前端按里程碑对接）

> 前端各阶段的详细视觉令牌、组件交互与流式管线交付清单以 [`./frontend_architecture.md`](./frontend_architecture.md) 第 6 节为准。

| 里程碑 | 核心编码交付范围 | 阶段验收标志 |
|---|---|---|
| **M1：Runtime 内核与基础工作台闭环** | 1. 搭建 `core/`、9 张表 ORM、Redis 限流、邀请码注册与 BYOK 加密/试用扣费；<br>2. 完成 `reverie_runtime` 核心（`events`, `protocols`, `runner`, `projection`, `openai_compatible`, `profiles`, `fs` 自主检索工具 + `ProcessPool` PDF 伴生解析）；<br>3. 对接 M1 光学工作台前端（三栏骨架、血缘会话树、水平上下文水位条、Prompt 积木与事件溯源检查器）。 | 预置论文项目开箱可用；完整跑通多轮自主检索、中断、断线重连、Fork 与回滚；检查器实时展示分段积木、缓存命中与精确费用。 |
| **M2：全量扩展能力与安全沙箱** | 1. 实现 `sandbox-worker` 无网容器与 `sandbox_exec` 工具、`ApprovalPolicy` HITL 审批闭环；<br>2. 实现 `rag_service` 与 `kb_search` 工具（`pgvector`+`tsvector` RRF + Rerank）；<br>3. 实现 `modes.py`（Plan / Goal 模式）、`compaction.py` 三级压缩、`ContextInjectionEngine`（预置 Skills + 角色卡/世界书）、防 SSRF `web` 工具与 `mcp_bridge`；<br>4. 对接 M2 前端审批卡、原位 Unified Diff、RAG 引用跳转与产物预览。 | Plan 模式审批流与 Goal 模式自治熔断正常；沙箱断网跑 Python 生成图表并安全预览；外部 MCP 工具成功挂载并受审批约束。 |
| **M3：自检门禁、基准评测与上线** | 1. 编写 `runtime_check.py` 与 Playwright `perf_browser_check.py` 并配置 GitHub Actions CI；<br>2. 完成 `eval/` BrowseComp-Plus 困难子集增量消融脚本；<br>3. 对接 M3 前端评测归因看板、无节点流式淡入与移动端适配；<br>4. 完成 HTTPS 生产配置并部署至 2C4G 香港云主机。 | CI 全绿；产出完整的压测指标与 BrowseComp-Plus 消融报告；线上公网环境稳定可体验。 |
