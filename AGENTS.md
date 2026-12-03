# AGENTS.md — Reverie 架构总控与体验驱动开发规范

> **定位 / Role**
> 本文件是所有 AI 编码代理（Antigravity / Claude Code / Codex / Cursor）在 **Reverie** 仓库中执行设计、编码、测试与联调时遵守的总控索引与开发准则。人类维护者担任产品主理人与总架构师。

---

## 一、项目定位与当前演进阶段

- **项目名称**：**Reverie**（仓库根目录：`Reverie/`）
- **核心定位**：基于事件溯源（Event Sourcing）与可插拔协议接缝的通用型 Agent 系统（面向个人日常研究/编码主力使用、朋友深度试用与 Agent Engineering 实践展示）。
- **独立运行时内核命名**：统一命名为 **`reverie_runtime`**（位于 `backend/reverie_runtime/`）。严禁在代码、包名或文档中回退为旧称 `agent_runtime` 或 `agent-workbench`。
- **当前阶段开发哲学（Experience-driven Development）**：
  - 早期基础设施底座（Agent Harness Engineering）已稳固收口，项目现已转向 **体验驱动开发（Agent Experience Engineering）**。
  - 架构约束服务于最终使用体验（更聪明、更可靠、更高效、更懂用户），拒绝脱离真实体感的机械教条与商业化冗余堆砌。

---

## 二、架构参考文档与跨层协同

仓库保留两份架构参考文档说明既有模块职责：

1. **后端与运行时参考**：[`docs/backend_architecture.md`](./docs/backend_architecture.md)
2. **前端视觉与状态投影参考**：[`docs/frontend_architecture.md`](./docs/frontend_architecture.md)

- **跨层对齐与体验优先原则**：
  - 执行跨层功能时，允许按需同时查阅并协同修改后端与前端源码；
  - 前端 `types/events.ts`、`types/api.ts` 必须与后端 `backend/reverie_runtime/events.py`、`backend/schemas/` 保持真实字段对齐（严禁凭记忆猜字段）；当发现后端现有字段或接口形态不利于前端交互体验时，**应直接协同调整后端契约以服务最佳体验**，而非让前端将就别扭的数据结构。

---

## 三、四条核心工程底线（保留真护城河，摒弃机械教条）

1. **内核模块单向依赖底线**：
   - `backend/reverie_runtime/` 下模块不导入 `fastapi`、`starlette`、`sqlalchemy` 或 HTTP 请求上下文，外部存储、模型、沙箱与检索通过 `protocols.py` 注入，确保内核可独立运行单测与离线评测（注：此为模块导入方向约束，**不限制**同一开发会话同时修改内核、网关与前端）。
2. **主对话事件溯源与缓存友好底线**：
   - 严禁物理篡改或删除已提交的历史 `SessionEvent`（回滚走 `turn/rolled_back` 墓碑，压缩走 `compaction/summary` 覆盖基线）；
   - **主会话与子代理的多轮对话上下文**统一经 `derive_messages()` 投影，动态上下文注入（`context/injected`）走尾部追加以保护静态前缀 Prefix Cache；
   - **旁路轻量调用豁免**：与主对话历史无关的独立无状态辅助任务（如自动生成会话标题、后台轻量记忆提炼、离线评测裁判打分等）允许直接构造精简消息调用模型，无需为形式主义强行绕道事件投影。
3. **安全隔离底线**：
   - 工作区文件读写一律经路径收敛校验（`contained_path()` / `open_contained_file()`）；外部网络请求走防 SSRF / DNS Rebinding 自定义 Transport；`sandbox_worker` 保持 `network_mode: none` 且严禁挂载宿主机 `/var/run/docker.sock`；前端严禁将未清洗输出直接送入 `dangerouslySetInnerHTML`。
4. **光学视觉基调与流畅交互原则**：
   - 保持 `docs/frontend_architecture.md` 的光学明度阶梯、1px 镜面高光、流式批量合并渲染与 100% 净室自写风格；
   - 鼓励服务于可感知性与愉悦感的细腻微动效、悬停反馈与状态呼吸提示（优先采用 GPU 合成层属性 `transform`/`opacity`，避免持续阻塞主线程或无意义高耗电重绘，不机械死守脱离体验的微观指标）。

---

## 四、体验驱动的垂直切片（Vertical Slice）与全栈联调规范

项目不再按“纯后端窗口 / 纯前端窗口”做僵化的技术层割裂，全面采用 **按功能目标划分的全栈垂直切片（Vertical Slice）**：

1. **单目标端到端闭环**：
   - 每个开发会话围绕**一个高内聚的用户体验或能力目标**（例如：轻量可控记忆闭环、提示词与工具自愈精修、批内并行与过程反馈），在同一上下文内端到端打通「提示词/内核 → 网关/存储 → 前端 UI 交互 → 真机浏览器联调」。
2. **Gemini 规格验收 + Codex 挂载技能全栈执行**：
   - 在 Reverie 既有光学视觉基座已定型的前提下，由 **Antigravity 内的 Gemini 负责明确产品交互规格与最终多模态看图验收**，允许将「后端逻辑 + 前端组件/样式打磨 + 前后端启动联调」统一委派给本机 Codex（`gpt-6.2-sol` / `gpt-6.2-astra`）端到端完成；
   - 涉及产品体验、前端界面或联调验证时，按任务场景**精准点名 `.agents/skills/` 下匹配的 2～3 个技能**（切忌一次全开或混用不匹配的风格库）：
     - **交互流与 Agent 信任度审查**：`product-design`（操作流、状态可达性与可逆性）、`ax-audit`（审批流、工具对等性与控制权审计）；
     - **既有工作台界面扩展与精修**：`impeccable`（限定使用应用型 `Operate` / `Read` 模式，锁住既有光学色阶不串味）、`emil-design-eng` / `ui-animation`（弹出层原点、按压反馈、克制缓动）、`ui-design` / `typography-audit`（组件缺陷与极端长文本抗压审计）；
     - **真实浏览器前后端联调与取证**：`playwright-cli` + `ui-verification`（启动真实前后端服务，执行点击/上传/深浅主题切换/控制台与网络零报错探针，并保存关键截图供 Gemini 终审，彻底替代纯人工点页面找联调 Bug）；
     - **防跑偏约束**：不要用偏重商业营销落地页的 `design-taste-frontend` 重写三栏工作台内部布局；查阅 `ui-ux-pro-max` 时仅参考 UX 规范，严禁替换 Reverie 既有配色与字体 Token。
3. **实证交卷要求（禁止口头虚报“已完成”）**：
   - 触及后端/内核时：贴出实际运行的 `pytest`、`tools/runtime_check.py` 与 `tools/security_check.py` 结果；
   - 触及前端时：确认 `tsc --noEmit`、前端单测与 `vite build` 零报错；
   - 跨层体验切片：通过 Playwright 在真实运行的前后端环境走通核心用户路径（零控制台/接口异常）并留存渲染截图核验。

---

## 五、本地联调与真实模型测试环境说明

- 仓库根目录下维护了本地私有文件 `.env.research`（**严禁提交至 Git 或在日志/回复中打印明文密钥**），内存放三个火山方舟 API Key：`ARK_API_KEY_1`、`ARK_API_KEY_2`、`ARK_API_KEY_3`。
- 后续联调或集成测试需要调用真实 LLM 接口时，可使用以下兼容端点：
  - OpenAI 协议兼容地址：`https://ark.cn-beijing.volces.com/api/coding/v3`
  - Anthropic 协议兼容地址：`https://ark.cn-beijing.volces.com/api/coding`
- **离线评测默认模型与统一定价基准**：
  - 评测模型统一采用 **`deepseek-v4.1-flash`**（经上述 OpenAI 兼容端点调用）；
  - 官方 API 闲时定价（CNY / 1M tokens）：输入（缓存命中）`0.02 元`、输入（缓存未命中）`1.00 元`、输出 `4.00 元`（USD 折算按固定参考汇率 `1 USD = 7.2 CNY`，评测报表同时输出精确 `cost_cny` 与 `cost_usd`）。
- **BrowseComp-Plus Canary 防泄漏红线**：遵循官方 `BENCHMARK DATA SHOULD NEVER APPEAR AS PLAIN TEXT ONLINE` 要求，解密后的 BrowseComp-Plus 明文语料及含真实题面的评测轨迹一律存放于被 `.gitignore` 忽略的 `var/eval/` 下，严禁提交进 Git；仓库仅保留脱敏统计汇总报告与非 BrowseComp 的自编合成学术评测夹具。

---

## 六、Git 原子提交与演进记录规范

- **小步原子 Commit**：严禁攒一大堆无关改动做一次性“巨型提交”。在每个垂直切片内部，**每完成一个高内聚、可独立验证的子步骤（并跑过本步自检）后，执行一次真实 `git commit`**，保持清晰可追溯的演进脉络。
- **Conventional Commits 风格**：统一采用 `<type>(<scope>): <concise summary>` 格式（如 `docs(design): ...`、`feat(memory): ...`、`feat(prompts,tools): ...`、`feat(ui,memory): ...`、`fix(eval): ...`）。
- **安全底线**：确保每个 Commit 独立检出时导入与构建完整；提交前必查 `git status`，严禁将 `.env*`（含 `.env.research`）、`.venv/`、`var/` 或任何明文密钥纳入版本控制。
