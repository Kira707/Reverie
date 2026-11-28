# AGENTS.md — Reverie 架构总控与 AI 开发审计合同

> **定位 / Role**
> 本文件是所有 AI 编码代理（Antigravity / Claude Code / Codex / Cursor）在 **Reverie** 仓库中执行设计、编码、测试与联调时必须遵守的**最高总控索引与工程红线**。人类维护者担任系统总架构师与阶段审计官。

---

## 一、项目定位与命名规范

- **项目名称**：**Reverie**（仓库根目录：`Reverie/`）
- **核心定位**：基于事件溯源（Event Sourcing）与可插拔协议接缝的生产级通用 Agent 系统。
- **独立运行时内核命名**：统一命名为 **`reverie_runtime`**（位于 `backend/reverie_runtime/`）。严禁在代码、包名或文档中回退为旧称 `agent_runtime` 或 `agent-workbench`。

---

## 二、文档单一真相源（按需加载，禁止跨界臆造）

为避免上下文污染与前后端契约漂移，架构规范拆分为两份正交的独立文档。执行任务前，**仅按当前职责读取对应规范**：

1. **开发/修改运行时内核、网关、数据库、沙箱或离线评测时**：
   - 必读唯一真相源：[`docs/backend_architecture.md`](./docs/backend_architecture.md)
2. **开发/修改前端界面、状态投影、流式渲染或评测看板时**：
   - 必读唯一真相源：[`docs/frontend_architecture.md`](./docs/frontend_architecture.md)
   - **契约对齐铁律**：前端编写 `types/events.ts` 与 `types/api.ts` 时，必须同步核对后端已落地的 `backend/reverie_runtime/events.py` 与 `backend/schemas/` 源码，严禁凭记忆猜测字段名。

---

## 三、四条不可违工程红线（Hard Invariants）

1. **内核零 Web 依赖红线**：
   - `backend/reverie_runtime/` 下任何模块严禁导入 `fastapi`、`starlette`、`sqlalchemy` 或 HTTP 请求上下文；外部存储、模型、沙箱与检索一律通过 `protocols.py` 抽象接缝注入。
2. **事件溯源与缓存稳定红线**：
   - 严禁物理篡改或删除历史 `SessionEvent`（回滚走 `turn/rolled_back` 墓碑，压缩走 `compaction/summary` 覆盖基线）；
   - `derive_messages()` 是全仓唯一允许构造 LLM `messages` 的纯函数；动态注入（`context/injected`）一律尾部邻近追加，严禁倒插污染静态前缀 `system` 消息破坏 Prefix Cache。
3. **安全隔离红线**：
   - 文件读写一律经 `contained_path()` 收敛校验；`web_fetch` 强制走防 DNS Rebinding 自定义 Transport；`sandbox_worker` 保持 `network_mode: none` 且后端容器严禁挂载宿主机 `/var/run/docker.sock`；前端严禁将未清洗输出直接送入 `dangerouslySetInnerHTML`。
4. **光学视觉与净室前端红线**：
   - 严格遵循 `docs/frontend_architecture.md` 定义的 5 级明度阶梯、1px 顶边镜面高光、双层水平上下文水位长条、`streamBatcher` 单帧合并与 `CSS.highlights`（`rev-stream-f0..f4`）零节点流式淡入；100% 净室自写实现，零外部插件代码拷贝，空闲态严格保持 `0fps`。

---

## 四、纵向切片开发顺序与阶段交卷铁律

本项目严格按 **`M1 → M2 → M3` 三大里程碑纵向切片**推进；在**每一个里程碑内部**，严格遵循以下两棒接力顺序，严禁前后端未定契约同时乱改：

1. **第一棒（Milestone X - Backend）**：
   - 完成本阶段 `reverie_runtime` 与 `backend/` 编码 → 冻结 `events.py` 与 `schemas/` 契约 → 跑通自动化单测与 `tools/runtime_check.py`（全绿） → **提交人类架构师进行后端审计**。
2. **第二棒（Milestone X - Frontend）**：
   - 在后端审计通过、API 与事件契约锁定的前提下，读取 `docs/frontend_architecture.md` 与后端真实 Schema 完成前端组件编码与联调 → 启动真实服务并在浏览器验证交互与性能 → **提交人类架构师进行实机终审**。

### 交卷核验要求（禁止口头虚报“已完成”）
任何阶段向维护者汇报前，必须提供可复核证据：
- **后端交卷**：贴出实际运行的测试命令、通过数量与 `reverie_runtime` 零 Web 导入自检结果；
- **前端交卷**：确认 TypeScript `tsc --noEmit` 与生产构建 `vite build` 零报错，并提供关键视图（深浅双主题、水平上下文水位条、Inspector 积木/事件流）的实机联调核验结论。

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

- **小步原子 Commit 铁律**：严禁攒一大堆跨层改动做一次性“巨型提交”。后续 `M1 - Frontend`、`M2`、`M3` 推进过程中，**每完成一个高内聚、可独立验证的逻辑子步骤（并跑过本步自检）后，必须执行一次真实 `git commit`**，使仓库历史呈现清晰可追溯的架构演进脉络。
- **Conventional Commits 风格**：统一采用 `<type>(<scope>): <concise summary>` 格式（如 `chore(repo): ...`、`feat(core,models): ...`、`feat(runtime): ...`、`feat(api,tests): ...`、`feat(ui): ...`、`fix(sse): ...`）。
- **依赖顺序与安全底线**：按“底向上”的模块依赖顺序组织提交，确保每个 Commit 独立检出时导入链完整；提交前必查 `git status`，严禁将 `.env*`（含 `.env.research`）、`.venv/`、`var/` 或任何明文密钥纳入版本控制。
