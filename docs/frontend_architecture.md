# Reverie — 前端工程架构与光学视觉设计规范

> **配套文档说明（100% 自包含净室规范 / Clean-Room Specification）**
> - 项目总控开发与阶段审计合同：[`../AGENTS.md`](../AGENTS.md)
> - 核心引擎与后端工程架构方案：[`./backend_architecture.md`](./backend_architecture.md)
> - 前端工程架构与光学视觉设计规范：**本文档（`docs/frontend_architecture.md`）**
>
> 本文档定义 **Reverie** 客户端 `frontend/`（React 19 + TypeScript + Vite + Tailwind CSS）的完整视觉令牌、空间几何、组件规格、交互状态机与高性能流式渲染管线。文档内所有色彩参数、阴影切面、缓动曲线、布局尺寸与交互逻辑均为**可直接编码实现的精确工程参数**，无需参考任何外部项目源码即可 1:1 还原预期的工业级光学工作台质感。

---

## 1. 设计定位与核心工程原则

### 1.1 视觉与交互定位：Smoked Optical Workbench（烟熏光学工作台）
**Reverie** 的核心竞争力并非普通对话套壳，而是后端 `reverie_runtime` 所提供的**基于事件溯源（Event Sourcing）与确定性上下文投影（`derive_messages`）的白盒可控 Agent 运行时**。前端设计遵循以下美学与功能主张：
- **克制的光学层级**：摒弃刺眼的大面积高饱和渐变与廉价的纯黑（`#000000`）底色，采用 **5 级微差明度阶梯（Tonal Surface）+ 顶边 `1px` 镜面内高光（Specular Bevel）+ 低透明度冷灰描边**，构建高对比度、耐长时阅读的深浅双主题界面。
- **日常极简，按需白盒**：默认主画布聚焦于对话流、代码产物与审批决策；一旦展开右侧 **Inspector 检查器** 或点击 **水平上下文水位条**，底层的 `SessionEvent` 序列、Prefix Cache 静态前缀冻结区、尾部动态注入与三级压缩状态即刻以结构化积木形式透明呈现。
- **状态即色彩**：不滥用装饰色，所有高饱和色彩严格绑定运行时语义状态（执行模式切换、HITL 审批挂起、缓存命中、尾部注入、错误熔断）。

### 1.2 四大前端工程红线
1. **事件源唯一真相（Event-Log Driven UI）**：前端状态层以 `SessionEvent[]` 为唯一底层事实源，通过纯函数投影生成对话轮次视图；在线 SSE 流式追加、断线 `after_seq` 补齐、会话分支（Fork）、撤回（Rollback）及离线评测（Eval）单题轨迹回放 **100% 复用同一套投影函数与渲染组件**。
2. **零重型图形/动画依赖**：不引入 WebGL 背景画布、3D 装饰模型或重型动画运行时；所有过渡动效基于原生 CSS 变量、预采样 `linear(...)` 物理弹簧曲线与 GPU 合成属性（`transform` / `opacity`），空闲态严格保持 `0fps` 零重绘。
3. **零强制同步回流（Zero Layout Thrashing）**：SSE 网络读取与 DOM 渲染通过 `requestAnimationFrame` 单帧批处理器（`streamBatcher`）完全解耦；流式字符渐显采用原生 `CSS.highlights`（Custom Highlight API）实现零额外 DOM 节点包裹，确保 4,000+ 高频 chunk 压测下主线程最大帧间隔 `< 200ms`。
4. **安全渲染边界**：全局严禁将未清洗的模型/工具输出直接写入 `dangerouslySetInnerHTML`；Markdown 渲染强制经安全 AST 管道过滤脚本与危险协议，沙箱 HTML 产物预览强制隔离于受限 `sandbox` iframe。

---

## 2. 完整视觉设计令牌规范（Design Tokens）

在 `frontend/src/styles/tokens.css` 中声明以下完整 CSS 变量矩阵，通过根节点 `html[data-theme="dark" | "light"]` 与 `html[data-mode="standard" | "plan" | "goal"]` 驱动全局样式。

### 2.1 双主题 5 级明度阶梯与基础表面（Tonal Surface Ladder）

| 令牌名称 | 深空黑曜 (`data-theme="dark"`, 默认) | 白昼冷晶 (`data-theme="light"`) | 几何与材质用途 |
| :--- | :--- | :--- | :--- |
| `--bg-tonal-0` | `#08090C` | `#E6EDF7` | **最深凹槽层**：代码块底板、终端输出槽、事件原始 JSON 检视底板 |
| `--bg-tonal-1` | `#0D0F14` | `#EEF3FA` | **侧栏框架层**：左侧项目/会话树底色、右侧 Inspector 抽屉底色 |
| `--bg-tonal-2` | `#13161E` | `#F6F8FC` | **主画布层**：中央对话流背景、评测看板主背景 |
| `--bg-tonal-3` | `#1A1E29` | `#FFFFFF` | **抬升卡片层**：底部输入舱、工具调用卡、Prompt 积木卡、KPI 卡片 |
| `--bg-tonal-4` | `#222736` | `#EDF3FB` | **悬浮交互层**：下拉菜单、悬停高亮行、分段控制器激活滑块 |
| `--fg-primary` | `#F2F3F7` | `#0F172A` | 主正文、标题、代码主文本 |
| `--fg-secondary` | `#C4C7D4` | `#334155` | 思考过程正文、工具摘要、次级说明 |
| `--fg-muted` | `#858B9E` | `#5B6B82` | 时间戳、`seq` 编号、折叠态元信息、表头标签 |
| `--fg-placeholder` | `#5A6072` | `#8494A9` | 输入框占位符、禁用态文本、空状态提示 |
| `--border-subtle` | `rgba(218, 228, 255, 0.055)` | `rgba(15, 23, 42, 0.075)` | 栏位分割线、列表行分隔线、代码块内部分隔线 |
| `--border-card` | `rgba(218, 228, 255, 0.085)` | `rgba(15, 23, 42, 0.120)` | 卡片标准外边框、输入舱默认边框 |
| `--border-strong` | `rgba(218, 228, 255, 0.160)` | `rgba(15, 23, 42, 0.220)` | 悬停态卡片边框、弹窗外框、表格冻结列分割线 |
| `--hover-wash` | `rgba(255, 255, 255, 0.048)` | `rgba(15, 23, 42, 0.045)` | 按钮、会话行、工具栏图标的通用悬停背景洗色 |
| `--user-bubble-bg` | `rgba(255, 255, 255, 0.058)` | `#E8F0FE` | 用户消息烟熏切面气泡底色 |

### 2.2 光学切面、镜面高光与层级阴影（Optical Bevel & Shadows）

所有卡片与浮层通过**顶边 `1px` 镜面内高光**模拟精密光学切面感，严禁使用模糊发灰的无方向四周阴影：

```css
:root[data-theme="dark"] {
  /* 顶边 1px 镜面高光（用于所有 --bg-tonal-3 / --bg-tonal-4 卡片） */
  --bevel-specular: inset 0 1px 0 rgba(255, 255, 255, 0.092);
  /* 标准卡片复合阴影（镜面高光 + 收敛底影） */
  --shadow-card: inset 0 1px 0 rgba(255, 255, 255, 0.092),
                 0 4px 14px -4px rgba(0, 0, 0, 0.45),
                 0 1px 2px rgba(0, 0, 0, 0.30);
  /* 浮层菜单 / 模态框 / 大纲浮窗复合阴影 */
  --shadow-popover: inset 0 1px 0 rgba(255, 255, 255, 0.12),
                    0 16px 40px -12px rgba(0, 0, 0, 0.62),
                    0 2px 8px -2px rgba(0, 0, 0, 0.40);
  /* 浮层半透明毛玻璃底色（仅限 Popover / Modal Header，禁止用于长滚动列表项） */
  --surface-glass: rgba(20, 23, 32, 0.88);
}

:root[data-theme="light"] {
  --bevel-specular: inset 0 1px 0 rgba(255, 255, 255, 0.95);
  --shadow-card: inset 0 1px 0 rgba(255, 255, 255, 0.95),
                 0 4px 12px -4px rgba(15, 23, 42, 0.08),
                 0 1px 2px rgba(15, 23, 42, 0.04);
  --shadow-popover: inset 0 1px 0 #FFFFFF,
                    0 14px 34px -10px rgba(15, 23, 42, 0.14),
                    0 2px 6px -2px rgba(15, 23, 42, 0.06);
  --surface-glass: rgba(255, 255, 255, 0.90);
}
```

### 2.3 运行时语义色矩阵（Semantic Accent Matrix）

每个语义通道统一提供 **主色（`solid`）**、**背景洗色（`soft`，`12%` 透明度）** 与 **语义描边色（`border`，`32%` 透明度）**：

| 语义角色 | 深色主色 (`solid`) | 浅色主色 (`solid`) | 绑定的系统运行时状态 |
| :--- | :--- | :--- | :--- |
| **Cobalt（钴蓝）** | `#5E9EFF` | `#2563EB` | `Standard` 执行模式、Prefix Cache 静态冻结区、常规引用药丸、默认主按钮 |
| **Iris（鸢尾紫）** | `#A58AF8` | `#7C3AED` | `Plan` 先谋后动模式、CoT 推理折叠块左竖线、`subagent` 子代理标识 |
| **Amber（琥珀金）** | `#F2B84B` | `#D97706` | `Goal` 目标自治模式、**`tool/approval` HITL 人工审批挂起**、上下文水位 `70%~85%` 预警 |
| **Emerald（翠绿）** | `#4CC38A` | `#059669` | 工具执行成功、`context/injected` 尾部动态注入、`complete_goal` 达标、Diff 新增行 |
| **Coral（珊瑚红）** | `#EE6055` | `#DC2626` | 异常/中断、`DENY` 拒绝、Goal 熔断触发、上下文水位 `>85%` 告警、Diff 删除行 |

**执行模式全局联动**：当会话切换执行模式时，`--mode-accent` 自动切换为对应通道色（Standard → Cobalt，Plan → Iris，Goal → Amber），驱动顶部模式滑块、输入舱聚焦外环（`box-shadow: 0 0 0 2px color-mix(in srgb, var(--mode-accent) 32%, transparent)`）及运行态脉冲点同步变色。

### 2.4 字体排印、圆角与数字对齐规范

- **无衬线字体栈（`--font-sans`）**：`'Inter', 'Segoe UI Variable', 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei UI', system-ui, sans-serif`
- **等宽代码字体栈（`--font-mono`）**：`'JetBrains Mono', 'Cascadia Code', 'SF Mono', Consolas, ui-monospace, monospace`
- **字号与行高阶梯**：
  - 正文（对话气泡 / Markdown）：`14px`，行高 `1.70`（针对中文长段落阅读与行内公式/代码药丸留白优化）；
  - 思考链（CoT）与工具摘要：`13px`，行高 `1.60`；
  - 代码块与 Unified Diff：`12.5px`，行高 `1.62`，`tab-size: 2`；
  - 徽章、表头、Token 计量与 `seq` 序号：`11.5px`，行高 `1.35`；
- **防抖动等宽数字铁律**：凡展示 `seq` 序号、Token 数量、百分比、耗时（`ms`/`s`）、美元金额（`$0.0042`）、步数计数的元素，强制应用 `font-variant-numeric: tabular-nums`，杜绝流式刷新时数字宽度变化引起的水平抖动。
- **圆角阶梯**：`--r-xs: 4px`（行内代码、徽章、小图标按钮）、`--r-sm: 6px`（常规按钮、文件药丸、输入框内嵌控件）、`--r-md: 10px`（工具卡片、积木卡片、Diff 卡片）、`--r-lg: 14px`（底部输入舱、审批卡片、弹窗面板）、`--r-pill: 999px`（胶囊标签、分段滑块）。

### 2.5 物理弹簧曲线与三态静态边缘余晖（`0fps` Edge Aura）

不依赖 JS 动画帧循环，直接使用预采样二阶阻尼弹簧 CSS 变量：

```css
:root {
  /* 清脆微交互（按钮按压、分段滑块移动、气泡浮现）：刚度 420 / 阻尼 30 */
  --ease-spring-snappy: linear(
    0, 0.364, 0.692, 0.903, 1.012, 1.052, 1.054, 1.039, 1.021, 1.008, 1.001, 0.998, 1
  );
  /* 抽屉与面板展开（右侧 Inspector 滑出、折叠卡展开）：刚度 340 / 阻尼 32 */
  --ease-spring-panel: cubic-bezier(0.16, 1, 0.3, 1);
  /* 标准退出曲线 */
  --ease-out-clean: cubic-bezier(0.2, 0, 0, 1);

  --dur-fast: 130ms;
  --dur-normal: 220ms;
  --dur-panel: 280ms;
}

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: 0.01ms !important;
    transition-duration: 0.01ms !important;
  }
}
```

**三态无弹窗边缘余晖（Edge Aura）**：在中栏主画布外框设置 `pointer-events: none` 的绝对定位伪元素遮罩，仅在以下 3 种需要用户感知的关键状态切换 `opacity: 0 → 1`（纯静态 `box-shadow`，过渡完成后 **0fps 零 GPU 开销**）：
1. **`awaiting_approval`（待人工审批挂起）**：`inset 0 0 28px -8px rgba(242, 184, 75, 0.22)`（琥珀色柔和内边缘光，提醒用户当前回合等待决策）；
2. **`error`（异常中止 / 步数耗尽）**：`inset 0 0 28px -8px rgba(238, 96, 85, 0.20)`（珊瑚红警示余晖，用户下一次点击或输入后自动淡出）；
3. **`goal_completed`（长耗时后台任务完成）**：`inset 0 0 28px -8px rgba(76, 195, 138, 0.18)`（翠绿完成余晖，持续 `4s` 后平滑淡出）。

---

## 3. 响应式空间几何与页面路由

### 3.1 桌面端三栏工作台几何规格（视口 `>= 1024px`）

```mermaid
flowchart LR
    subgraph LeftRail["左栏：项目与血缘会话树\n宽 260px (可折叠至 0px)"]
        PSelector["顶部：Project 切换 + RAG 状态灯 (48px)"]
        STree["中部：血缘会话树 (主会话 / Fork 分支 / Subagent)"]
        FooterQuota["底部：试用额度条 + Eval 入口 + 设置 (84px)"]
    end

    subgraph CenterStage["中栏：对话与自治执行主画布 (flex: 1, min-width: 480px)"]
        TopBar["Slim Header (48px)：面包屑/标题 · [Standard|Plan|Goal] · 模型参数 · Inspector 开关"]
        NavRail["内侧左沿：16px 极细会话导轨 (Turn 刻度 / 悬停提问大纲)"]
        StreamView["中央滚动视口：最大内容宽 780px 居中\n(消息 · CoT · 工具/Diff 卡 · 审批卡 · 计划卡 · 压缩分界线)"]
        ComposerBox["底部输入舱：最大宽 780px 居中\n顶部内嵌水平上下文水位长条 + 多行编辑区 + 底部控制栏"]
    end

    subgraph RightInspector["右栏：白盒 Inspector 检查器\n默认宽 420px (可拖拽 340px~640px / 可收起)"]
        ITabs["页签栏 (48px)：Prompt 积木 | 事件流 | 文件与产物 | 技能与扩展"]
        IBody["页签内容视口 (独立虚拟滚动 / 代码与图表预览)"]
    end

    LeftRail --- CenterStage --- RightInspector
```

- **分栏拖拽交互（Sash Handle）**：左/中、中/右交界处设 `1px` 实线（`--border-subtle`），叠加 `5px` 宽透明指针热区（`cursor: col-resize`）；指针悬停超过 `120ms` 或拖拽中，分割线亮起 `1px` `--mode-accent` 光束，双击分割线自动复位默认宽度（左 `260px` / 右 `420px`）。
- **视口自适应策略**：
  - `>= 1440px`（宽屏桌面）：默认三栏全开；
  - `1024px ~ 1439px`（常规笔记本）：左栏 + 中栏常驻，右栏 Inspector 默认收起（点击顶栏按钮、点击上下文水位条或点击 RAG 引用药丸时滑出）；
  - `< 768px`（移动端）：单栏全屏对话视图；左栏转为左侧覆盖抽屉；顶栏精简为 `48px`（汉堡菜单 + 模式徽章 + 迷你水位百分比 + 中断按钮）；右侧 Inspector、文件预览与审批详情统一收进底部可拖拽 **Bottom Sheet**（支持 `55vh` 半屏与 `90vh` 全屏两档吸附）。

### 3.2 顶层路由表

| 路径 | 页面组件 | 核心职责 |
| :--- | :--- | :--- |
| `/login` | `LoginPage` | 登录 / 邀请码核销注册双态光学卡片页（居中单卡片，展示 Reverie 系统架构副标题） |
| `/workbench` & `/workbench/:projectId/:sessionId?` | `WorkbenchPage` | 三栏核心工作台（新建空会话时中央展示项目概览、快捷预置任务芯片与文档上传区） |
| `/eval` & `/eval/:runId?` | `EvalDashboardPage` | 离线基准评测看板（BrowseComp-Plus G1 vs G2 消融指标、归因分析与单题同构回放） |

---

## 4. 核心组件视觉与交互详细规格

### 4.1 左栏：项目切换器与血缘会话树（Project & Lineage Tree）

1. **顶部项目栏（高 `48px`）**
   - 左侧下拉选择器展示当前 `Project.name`；右侧配一枚 `8px` 状态圆点：
     - 灰色空心：仅基础自主检索（`glob + grep + read`）；
     - 翠绿实心：Hybrid RAG 知识库索引已就绪；
     - 钴蓝呼吸脉冲：文档正在后台解析（`.parsed/`）或向量化构建中。
   - 点击右侧文档小图标打开「项目知识库与文件管理弹窗」（支持拖拽上传 `.pdf/.docx`、一键触发增量 RAG 索引、以及输入 Query 实时查看 RRF + Rerank 召回分数的检索调试台）。
2. **中部血缘会话树（区别于普通平铺列表的核心亮点）**
   - 顶部配紧凑搜索框（`28px` 高，支持过滤会话标题与用户提问）。
   - **主会话行（高 `34px`，左右内边距 `10px`，圆角 `6px`）**：
     - 左侧状态指示：`idle` 无标、`running` 旋转微光环、`awaiting_approval` 琥珀实心点、`error` 珊瑚红点；
     - 中部单行截断标题，右侧悬停浮现删除与更多菜单。
   - **Fork 分支节点（基于 `sessions.forked_from_id`）**：
     - 挂载在源会话下方，左缩进 `16px`，左侧绘制 `1px` `--border-strong` 的 `└─` 拐角引导线，标题前附等宽微徽章 `Fork #12`（表示从 `seq=12` 分支）。
   - **Subagent 子代理节点（基于 `sessions.parent_id`）**：
     - 挂载在父会话下方可折叠分组内，左缩进 `16px`，前缀鸢尾紫微图标与代理角色名，右侧显示紧凑用量胶囊（如 `4 steps · 3.2K`）；点击后主画布无缝切入该子代理会话，顶栏左侧出现 `← 返回父会话` 胶囊按钮。
3. **底部账户与导航区（高 `84px`）**
   - 顶部一行显示试用额度进度细条（高 `3px`）与等宽文本 `Quota: $1.42 / $5.00`（若用户已配置并激活 BYOK 密钥，右侧显示翠绿 `BYOK` 徽章）；
   - 下方并排两个 `32px` 高入口按钮：`评测看板 (Eval)` 与 `全局设置 (Settings)`。

---

### 4.2 中栏：顶栏、极细会话导轨、输入舱与水平上下文水位条

#### 1. Slim Header（高 `48px`，底边框 `1px solid var(--border-subtle)`）
- **左区**：会话标题（支持双击重命名；子代理视图下显示 `父会话标题 / 子代理名称` 面包屑）。
- **中区：执行模式三态分段器（Segmented Mode Switcher）**
  - 槽底 `--bg-tonal-1`，高 `30px`，内含 `Standard`、`Plan`、`Goal` 三个选项；
  - 激活滑块采用 `--bg-tonal-4` + `--bevel-specular`，左侧带 `6px` 对应模式语义色圆点（钴蓝 / 鸢尾紫 / 琥珀金），切换时滑块以 `--ease-spring-snappy` 平滑位移；
  - 切至 `Goal` 模式时，输入舱上方自动展开一行轻量目标契约配置条（可设定 `max_steps` 默认 25、`max_cost_usd` 默认 `$1.00` 与验收条件简述）。
- **右区**：
  - **模型与参数胶囊**：显示当前 `model_id` 与温度/推理档位摘要；若后端 `ParameterResolver` 自动清洗或重命名了不兼容参数（如剥离推理模型不支持的 `temperature`），胶囊旁浮现一枚琥珀色小信息点，悬停提示具体清洗项；
  - **Inspector 抽屉切换按钮**：右侧分栏图标，开启态高亮为 `--mode-accent`，并在有新 `context/injected` 或 `compaction/summary` 时闪动一次微光点。

#### 2. 内侧极细会话导轨（Conversation Navigator Rail）
- 贴靠中栏左侧内沿（宽 `16px` 热区，不挤占正文空间），垂直居中排列每轮 `user/message` 对应的刻度线：
  - 普通轮次：`3px × 8px` 圆角短线（`--border-strong`）；
  - 当前视口正在阅读的轮次：拉长为 `3px × 18px`，高亮为 `--mode-accent`；
  - 含异常或待审批的轮次：染为珊瑚红或琥珀金。
- **交互**：
  - 鼠标移入热区 `160ms` 后，向右浮出 `260px` 宽的**提问大纲浮窗**（`--surface-glass` + `backdrop-filter: blur(16px)` + `--shadow-popover`），内置关键词过滤输入框、「一键折叠全部中间工具步骤」按钮及带轮次编号的提问列表，点击任意项平滑定位并给目标轮次施加 `600ms` 微弱高亮脉冲；
  - 全局非编辑焦点下，快捷键 `Alt + ↑` / `Alt + ↓` 直接在相邻提问轮次间跳转。

#### 3. 底部 Smoked Obsidian 输入舱与**水平上下文水位长条**
输入舱整体居中（最大宽 `780px`，距底边 `16px`），采用 `--bg-tonal-3` 底色、`1px solid var(--border-card)`、`14px` 圆角与 `--shadow-card`。

**核心设计：简易水平上下文水位长条（Context Window Bar）**
在输入舱**顶部内沿通栏区域**设置一行高度紧凑（总高 `26px`，左右内边距 `14px`，底部分隔线 `1px solid var(--border-subtle)`）的**水平分段水位计**：

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ Context  [████████████▓▓▓▓▓▓░░░░░░░░░░░░░░│░░░░░░░]  61.4K / 128K (48%) [压缩]│
│           ↑ Prefix Cache   ↑ 新增未缓存     ↑ 80% 自动压缩阈值刻度线           │
├──────────────────────────────────────────────────────────────────────────────┤
│ 输入指令、上传文献或输入 / 唤醒技能...                                         │
│                                                                              │
│ [📎 附件]  [推理强度: Low | ●Med | High]              [↶ 撤回上轮]  [ ↑ 发送 ] │
└──────────────────────────────────────────────────────────────────────────────┘
```

- **轨道几何**：进度槽高 `5px`，圆角 `999px`，底色 `--bg-tonal-0`，弹性占满中间剩余宽度（最小宽 `140px`）。
- **双层语义填充段**：
  1. **第一段（Prefix Cache 命中段）**：宽度 = `cached_tokens / context_window`，填充深钴蓝（`#3B82F6`），直观展示静态前缀缓存收益；
  2. **第二段（活跃增量段）**：宽度 = `(prompt_tokens - cached_tokens) / context_window`，常态填充亮钴蓝（`#7CC4FA`）；当总占比落在 `70% ~ 85%` 时平滑过渡为琥珀金（`#F2B84B`），超过 `85%` 转为珊瑚红（`#EE6055`）。
- **80% 压缩阈值刻度线**：在轨道 `left: 80%` 处固定绘制一条高 `9px`、宽 `1.5px` 的高对比度竖向刻度针（`var(--fg-muted)`），鼠标悬停提示 `80% 被动压缩触发线`。
- **右侧等宽读数与交互**：
  - 读数格式：`61.4K / 128K (48%)`（强制 `tabular-nums`，`11.5px` `--fg-muted`）；
  - **点击长条或读数**：向上弹出 `280px` 宽的轻量明细浮窗，列出 `Prompt Tokens`、`Cached Tokens (命中率 %)`、`Completion Tokens`、`本会话累计费用 ($cost_usd)`，并附带两个快捷动作：
    1. **「查看 Prompt 结构积木 →」**：直接展开右侧 Inspector 第 1 页签；
    2. **「手动压缩上下文」**：展开单行输入框填写可选 `keep_hint`（例如“保留所有 SQL 表结构与报错堆栈”），调用 `POST /api/sessions/{sid}/compact`。

**输入舱底部工具栏（高 `36px`）**：
- 左侧：附件上传按钮、**推理强度三档微滑块**（仅当所选模型 `supports_reasoning === true` 时渲染 `Low | Med | High` 紧凑胶囊）；
- 右侧：当会话处于 `idle` 且已有历史对话时显示次级按钮 `↶ 撤回上轮`（调用 `/rollback` 写入墓碑并将原提问填回输入框方便改写重发）；最右侧主按钮在 `idle` 时为 `--mode-accent` 发送按钮，在 `running` 时切换为珊瑚红方形停止按钮（调用 `/interrupt` 协作式中断）。

---

### 4.3 中栏对话流：7 类事件驱动一等公民组件

中央流式视口内所有元素居中对齐于 `780px` 轨道：

1. **用户消息气泡（`user/message`）**
   - 右对齐紧凑圆角矩形（最大宽 `82%`，圆角 `12px 12px 4px 12px`，底色 `--user-bubble-bg`，边框 `1px solid var(--border-card)` + `--bevel-specular`）；附带的文件芯片以 `24px` 高石墨药丸陈列于文本上方。
2. **思考推理块（`assistant/chunk.reasoning_delta` & `assistant/message.reasoning`）**
   - 无需厚重卡片外框，采用极简编辑部旁注风格：左侧一条 `2px` 宽鸢尾紫竖线（`rgba(165, 138, 248, 0.42)`），左内边距 `12px`；
   - 顶栏单行可点击折叠头：`▸ 思考过程 · 4.2s`（流式进行中左侧显示 `6px` 鸢尾紫脉冲点并默认展开；正文开始输出后平滑折叠，用户手动点开过则尊重用户展开态）。
3. **工具调用与原位 Unified Diff 卡片（`tool/call` + `tool/result`）**
   - 同一 Step 内的连续只读工具调用可自动聚拢为紧凑卡片组，单个卡片默认折叠态高 `32px`（`--bg-tonal-3`，圆角 `8px`，边框 `1px solid var(--border-subtle)`）：
     - 左端权限微徽章：`READ`（冷灰）、`WRITE`（钴蓝）、`EXEC`（琥珀）、`MCP:{server}`（鸢尾紫）、`SUBAGENT`（鸢尾紫，附「切入子会话 →」跳转按钮）；
     - 中段等宽字体显示工具名与核心参数单行摘要（如 `grep  "derive_messages"  backend/reverie_runtime/`）；
     - 右端显示执行中微光环、耗时（`38ms`）与成功翠绿勾 / 失败珊瑚红叉。
   - **展开态与行内 Diff**：
     - 普通工具展开显示参数 JSON 与输出预览（最大高 `320px` 内部细滚动条；若触发 `POST_TOOL` L3 超长外置落盘至 `.artifacts/tool_{call_id}.txt`，底部显示「输出已外置保存 · 在右侧检视完整文件 →」）；
     - 当工具为 `write` 或 `edit` 时，展开区域直接渲染 **原位 Unified Diff 视图**：底色 `--bg-tonal-0`，左侧 `44px` 宽 `position: sticky` 吸顶行号列，新增行采用 `linear-gradient(90deg, rgba(76,195,138,0.16), rgba(76,195,138,0.04))` + 左侧 `2px` 翠绿竖边，删除行采用 `linear-gradient(90deg, rgba(238,96,85,0.15), rgba(238,96,85,0.04))` + 左侧 `2px` 珊瑚红竖边。
4. **HITL 人工审批挂起卡（`tool/approval`）**
   - 边框升级为 `1px solid rgba(242, 184, 75, 0.45)`，背景叠加琥珀顶边微光 `radial-gradient(80% 48px at 50% 0%, rgba(242,184,75,0.10), transparent)`；
   - 头部显示琥珀警示图标、`等待人工批准执行` 标题与触发策略原因（`reason`）；中部 `--bg-tonal-0` 代码槽完整展示待执行的 `argv` 命令数组或写入路径；
   - 底部右对齐两个明确动作按钮：次级描边按钮 `拒绝并反馈 (Esc)` 与琥珀实心主按钮 `批准继续执行 (Enter)`（调用 `POST /approvals/{call_id}` 并无缝重接 SSE 流）。
5. **Plan 方案确认卡（`submit_plan` 工具挂起态）**
   - 鸢尾紫光学切面卡片，清晰分三段展示：**方案标题**、**带序号的步骤列表（`steps[]`）**、**潜在风险与边界提示框（`risks[]`）**；
   - 底部操作栏提供「要求修改方案（聚焦输入框补充意见）」与「批准方案并解锁执行」主按钮。
6. **Goal 自治监控横幅（Goal 模式运行期吸顶条）**
   - 吸附于中栏滚动视口顶部（高 `36px`，`--surface-glass` + `backdrop-filter: blur(12px)`），实时展示三组等宽熔断指标：`步数 7 / 25`、`费用 $0.18 / $1.00`、`连续错误 0 / 3`；当 `STOP_GUARD` 触发自动续跑反馈时，以紧凑系统提示条而非普通用户气泡呈现 `[系统续跑核验]`，避免污染对话阅读流。
7. **上下文压缩分界带（`compaction/summary`）、RAG 引用药丸与长代码块折叠**
   - **压缩分界带**：左右两条渐隐 `1px` 横线夹持居中胶囊 `✂ 上下文已压缩（覆盖 #1 ~ #38，折叠 9 项工具观测）· 点击查看摘要`，点击可在原地展开本次滚动摘要全文。
   - **RAG 引用药丸**：正文中的 `[ref:chunk_id | 文档名 | 页码]` 解析渲染为高 `20px` 的圆角石墨药丸 `📄 文档名 · P.4`（钴蓝细描边），悬停浮窗预览命中块前 160 字，点击自动滑出右侧 Inspector 文件页签并精准滚动高亮 `.parsed/` 对应段落。
   - **长代码块吸顶与折叠**：Markdown 正文内代码行数 `>= 48` 行且流式已闭合的代码块，其顶栏（语言名 + 复制按钮 + `折叠 (N 行)` 按钮）启用 `position: sticky; top: 0`；手动点击折叠后保留前 12 行 + 底部 `36px` 渐隐遮罩展开条，且折叠瞬间自动补偿外层滚动容器 `scrollTop`，防止阅读视口跳动。

---

### 4.4 右栏：白盒 Inspector 检查器（4 个页签详细设计）

页签头高 `48px`，包含 4 个紧凑图标+文字标签页：

#### 页签 1：`Prompt 积木`（对接 `GET /api/sessions/{sid}/prompt-view`）
将后端的 `derive_messages()` 与 `StructuredPromptView` 转化为一目了然的可视化证据：
- **顶部构成总览卡**：一条高 `10px` 的多色分段条，直观显示 6 类区块各自的 Token 占比，右上角标注 `Static Prefix Stability: 100% Locked`。
- **积木卡片流**：按实际发送给模型的消息顺序自上而下排列，每张卡片头部含类别色标、区块名、估算 Token 数与折叠开关：
  1. `system_core`（钴蓝 + 🔒 锁标）：系统基础指令与固定人设；
  2. `tools_schema`（钴蓝 + 🔒 锁标）：固定排序加载的工具 JSON Schema 契约；
  3. `skills_catalogue`（钴蓝 + 🔒 锁标）：L1 技能摘要目录；
     > 上述三块外围用一条浅钴蓝虚线框包裹，侧边竖排小字标注 **`Prefix Cache 冻结区（跨轮字节级零漂移）`**。
  4. `compaction_summary`（琥珀色 + 📦 图标）：若已发生压缩，紧随静态前缀之后的固定滚动摘要块；
  5. `conversation_turn`（冷灰色）：有效历史对话与配对 `tool/result`（若某工具输出属于 `pruned_calls` 已被 L1 折叠，或属于孤儿调用被自动补齐占位符，卡片右上角显式打上 `L1 Pruned` / `Orphan Guarded` 微标签）；
  6. `tail_injection`（翠绿色 + ⚡ 图标）：由 `context/injected` 在尾部邻近注入的完整技能正文或世界书条目，附注 `尾部追加 · 未污染头部缓存`。

#### 页签 2：`事件溯源流`（对接 `GET /api/sessions/{sid}/events/page`）
- **顶部筛选器**：5 大类多选胶囊（`会话/配置`、`轮次/步级`、`模型交互`、`工具/子代理`、`压缩/注入/异常`）+ `仅看参与模型投影事件` 开关。
- **虚拟滚动时间轴**：每行高 `32px`（展开后自适应），等宽展示 `#seq`（如 `#0042`）、相对时间（`+1.24s`）、事件类型彩色徽章（如 `tool/approval`、`compaction/summary`）：
  - 点击任意行展开格式化 JSON `data` 检视框（`--bg-tonal-0` 底色）；
  - 在每一条稳态 `assistant/message` 行右侧提供 `↳ Fork` 按钮（调用 `POST /fork?seq={n}` 立即派生新分支会话并跳转）；
  - 凡落入 `turn/rolled_back` 墓碑区间的历史事件，整行保留但降为 `45%` 透明度并叠加删除线与 `Rolled Back by #seq` 标记，直观证明事件日志的 **Append-only 不可变性**。

#### 页签 3：`文件与产物`（对接 `/api/projects/{pid}/files`）
- **上半区 / 左侧可折叠树**：按 3 个虚拟根分组展示工作区资产：
  1. `Workspace Files`（用户上传的原始 PDF/代码与 Agent 生成的文件，附一键打包 ZIP 下载按钮）；
  2. `.parsed/`（`pymupdf4llm` 自动生成的学术文档 Markdown 与 `catalog.json`）；
  3. `.artifacts/`（无网沙箱 `sandbox-worker` 产出的 PNG/SVG 图表、CSV 数据表及 L3 超长工具输出文件）。
- **下半区 / 主预览窗（Mini Omni Viewer）**：
  - `.md` / 代码 / `.json`：语法高亮 + 行号支持（支持从对话流 RAG 引用药丸跳转并高亮目标行段）；
  - `.png` / `.svg`：深浅棋盘格透明背景画布，支持滚轮缩放（`25% ~ 400%`）、拖拽平移与一键下载；
  - `.csv` / `.tsv` / `.jsonl`：首行吸顶冻结的虚拟表格视图 + 列快速检索；
  - `.html`：严格装载于 `<iframe sandbox="allow-scripts">`（禁用 `allow-same-origin`、禁外联网络）的安全预览沙盒。

#### 页签 4：`技能与扩展`（对接 `/api/runtime/skills` & `/api/runtime/configs`）
- **Skills 面板**：切换 `Pull 按需加载` / `Auto-Inject 自动注入` 模式；列表展示 `data/skills/` 热扫描到的技能包名称、描述与脚本数（若某 `SKILL.md` Frontmatter 格式异常，顶部置顶珊瑚红诊断条提示具体文件路径与行号）。
- **MCP Bridges 面板**：添加/启停外部 `SSE / Streamable HTTP` MCP Server，展开显示动态挂载进 `ToolRegistry` 的 `mcp:{server}` 工具列表及其默认权限等级。
- **Presets & Lorebook 面板**：切换角色卡（Character Card V2）、系统提示词预设与关键词触发世界书条目。

---

### 4.5 独立评测看板页（`EvalDashboardPage`）

面向离线基准评测（`BrowseComp-Plus` 困难子集单变量消融实验：G1 纯自主检索 vs G2 自主检索 + Hybrid RAG）打造论文级可视化看板：

1. **顶部实验契约横幅**
   - 批次选择器（`run_id`）+ 模型标识 + **`EnvStamp` SHA-256 指纹药丸** + 翠绿锁标 `RuntimeMode: DETERMINISTIC (零中途压缩 · 静态时间锁)`。
2. **首屏 4 张光学 KPI 对比卡**
   - **答题准确率（Accuracy）**：主数字展示 G2 准确率与相对 G1 的提升幅度（如 `68.8% (+11.3%)`），副标题展示 `95% Paired Bootstrap CI`；
   - **Gold Doc 召回率（Recall）**：G1 vs G2 命中黄金证据文档比例对比；
   - **平均交互效率**：单题平均工具调用轮数（Steps）与耗时对比；
   - **单题平均 Token 与成本**：拆分缓存命中率与净美元开销。
3. **中段双栏分析图表（纯 SVG 自绘轻量图表，零重型图表库依赖）**
   - **左卡：G1 vs G2 分维度对比水平误差棒图**（清晰绘出均值点与 95% 置信区间横杠）；
   - **右卡：错题三大归因堆叠条形图**（对比 G1 与 G2 在 `未召回 Gold Doc`、`已召回但推理判别错`、`触及步数上限耗尽` 三类失败模式上的消长变化）。
4. **底部单题明细与原位同构回放抽屉**
   - 表格支持按「G1 错但 G2 对（正向收益题）」「G1 对但 G2 错（退化题）」「失败归因类别」一键筛选；
   - 点击任意题目行，右侧滑出 `560px` 宽的**同构轨迹回放抽屉**——直接将该题录制的 `SessionEvent[]` 喂入工作台完全相同的对话流组件与 Prompt 积木检查器，可逐步查看模型当时的每一次 `grep`、`kb_search` 与推理判断过程。

---

## 5. 前端客户端工程架构与高性能流式管线

### 5.1 `frontend/src/` 模块目录蓝图

```text
frontend/src/
├── styles/
│   ├── tokens.css                  # 双主题 5 级明度、光学阴影、语义色与弹簧曲线变量
│   └── highlights.css              # ::highlight(rev-stream-f0..f4) 五级流式水墨淡入规则
├── types/
│   ├── events.ts                   # 18 种 SessionEvent 严格判别联合类型 (对齐 reverie_runtime/events.py)
│   ├── api.ts                      # REST 响应、StructuredPromptView、EvalRun 契约类型
│   └── ui.ts                       # 投影后的 RenderTurn、ToolCallItem、ContextWaterline 类型
├── api/
│   ├── client.ts                   # 统一 fetch 封装 (自动携带 CSRF Header、401 跳转、领域错误解析)
│   └── sse.ts                      # 支持 AbortController、15s ping 保活检测与 after_seq 续接的流解析器
├── core/
│   ├── eventProjector.ts           # ★ 纯函数：SessionEvent[] -> RenderTurn[] + 水位/状态派生 (零 React 依赖)
│   ├── streamBatcher.ts            # ★ 单 rAF 帧合并器 + 100ms 后台兜底 + 贴底滚动判定 (< 80px)
│   └── streamFeather.ts            # 基于原生 CSS.highlights 的零 DOM 节点流式字符五级淡入器
├── stores/
│   ├── sessionStore.ts             # Zustand：会话树、有界事件窗口、SSE 生命周期、Fork/Rollback/Approve 动作
│   ├── projectStore.ts             # 项目列表、文件树缓存、知识库索引轮询状态
│   └── uiStore.ts                  # 主题 (dark/light)、左右分栏宽度与开合态、Inspector 当前页签与定位锚点
├── components/
│   ├── layout/                     # ThreePaneShell, ResizableSash, MobileBottomSheet, EdgeAuraOverlay
│   ├── sidebar/                    # ProjectSwitcher, SessionLineageTree, QuotaFooter, KbModal
│   ├── chat/                       # SlimHeader, NavigatorRail, MessageStream, UserBubble, ReasoningBlock,
│   │                               # ToolCallCard, InlineDiffView, HitlApprovalCard, PlanCard,
│   │                               # GoalBanner, CompactionDivider, RagRefPill, Composer, ContextWindowBar
│   ├── inspector/                  # PromptBlocksTab, EventLogTab, WorkspacePreviewTab, SkillsMcpTab
│   └── settings/                   # ApiKeysByokModal, ModelParamsPopover
└── pages/
    ├── LoginPage.tsx
    ├── WorkbenchPage.tsx
    └── EvalDashboardPage.tsx
```

### 5.2 同构前端事件投影器（`core/eventProjector.ts`）

前端不维护易失同步的零散布尔标志位，而是由 `projectSessionUiState(events: SessionEvent[])` 单遍扫描完成确定性折叠：
1. **墓碑识别**：收集所有 `turn/rolled_back` 的 `[target_user_seq, seq]` 区间；在 `EventLogTab` 中标记为 `isRolledBack: true` 保留展示，在主对话流 `RenderTurn[]` 中自动剔除。
2. **轮次与步级聚合**：以 `user/message` 开启新 `RenderTurn`；将后续 `assistant/chunk`（增量拼合正文与 `reasoning_delta`）或已落定的 `assistant/message`（覆盖同 step 的临时 chunk）、`tool/call`、`tool/approval`、`tool/result`、`subagent/start|end` 按 `tool_call_id` 配对归入当前轮次的积木序列。
3. **压缩分界注入**：遇到 `compaction/summary` 时插入一张独立的 `CompactionDivider` 视图节点，记录覆盖到的 `covers_to_seq` 与 `pruned_calls` 数量。
4. **实时上下文水位派生**：取最新一条有效 `llm/usage` 事件的 `prompt_tokens` 与 `cached_tokens` 驱动底部 `ContextWindowBar`；若中途刚刚发生 `compaction/summary` 且尚无新 `llm/usage`，则显示压缩后预估回落水位并标记 `~` 估算符。
5. **会话运行终态判定**：依据末尾事件自动派生 `idle` | `running` | `awaiting_approval`（存在未决 `tool/approval` 或 `submit_plan`）| `error`，同步驱动左栏图标、停止按钮与主画布 `EdgeAuraOverlay`。

### 5.3 零回流流式渲染与五级水墨淡入（`streamBatcher.ts` + `streamFeather.ts`）

为确保长自治任务与高频吐字如丝般顺滑并通过 Playwright 压测：

1. **单帧合并与滚动锁（`streamBatcher.ts`）**
   - SSE 循环收到 `SessionEvent` 后仅推入内存数组 `pendingEvents[]`，不直接触发 React `setState`；
   - 调度单个 `requestAnimationFrame`（若 `document.hidden === true` 则自动退化为 `100ms` `setTimeout`）在每帧批量消费 `pendingEvents[]` 执行一次状态归并；
   - **贴底自动跟随（Stick-to-Bottom）**：在 DOM 更新前读取一次 `const stick = scrollHeight - scrollTop - clientHeight < 80`；仅当 `stick === true` 时在帧末对齐滚动条，一旦用户向上滚屏阅读历史步骤，立即解除自动滚底并在右下角浮现一枚 `↓ 回到底部（运行中）` 胶囊按钮。
2. **基于 `CSS.highlights` 的零节点流式淡入（`streamFeather.ts`）**
   - 传统方案为每个流式 chunk 包裹 `<span class="fade-in">`，在 4,000 个 chunk 下会产生数千个碎裂 DOM 节点并引发频繁重排。
   - 本方案在 `highlights.css` 中预定义 5 档透明度高亮伪类：
     ```css
     ::highlight(rev-stream-f0) { color: color-mix(in srgb, var(--fg-primary) 22%, transparent); }
     ::highlight(rev-stream-f1) { color: color-mix(in srgb, var(--fg-primary) 45%, transparent); }
     ::highlight(rev-stream-f2) { color: color-mix(in srgb, var(--fg-primary) 68%, transparent); }
     ::highlight(rev-stream-f3) { color: color-mix(in srgb, var(--fg-primary) 86%, transparent); }
     ::highlight(rev-stream-f4) { color: color-mix(in srgb, var(--fg-primary) 95%, transparent); }
     ```
   - 当最新流式段落末尾追加文本时，仅针对末尾文本节点创建原生 `Range(prevOffset, newOffset)` 放入 `f0` 桶，每 `55ms` 向下一档桶推进，满 `275ms` 后移除 `Range` 恢复正常字色（同屏最多维护 32 个活跃 `Range`；若运行环境不支持 `CSS.highlights`，自动静默跳过，直接渲染纯文本）。
3. **有界滑动窗口（Bounded DOM Window）**
   - 对话主视口默认仅渲染最近 **60 个交互轮次（或最近 120 条顶层卡片）**，右侧 `EventLogTab` 采用定高虚拟列表 + `before_seq` 游标分页加载，保证上万步事件下 DOM 节点总数恒定有界。

---

## 6. 与后端 M1 / M2 / M3 对齐的前端分阶段实施清单

| 阶段 | 前端核心交付范围 | 视觉与性能验收指标 |
| :--- | :--- | :--- |
| **M1：光学底座与白盒核心闭环** | 1. 落地 `tokens.css`（深空黑曜/白昼冷晶双主题、5 级明度与 1px 镜面切面）与桌面三栏可拖拽骨架；<br>2. 实现 `LoginPage`、`ProjectSwitcher`、支持 Fork 缩进的 `SessionLineageTree`；<br>3. 实现 `eventProjector.ts`、`streamBatcher.ts`、基础对话流（用户气泡、CoT 折叠块、基础工具折叠卡、Rollback/Fork）；<br>4. 落地输入舱顶部**水平上下文水位长条（`ContextWindowBar`）**及右侧 Inspector 前两页签（**Prompt 积木视图** + **事件溯源流**）。 | 切换深浅主题零闪白；断网刷新通过 `after_seq` 无缝续接；Prompt 积木视图准确标示 Prefix Cache 冻结区与精确美元计费；数字跳动零水平抖动。 |
| **M2：可控自治、安全审批与产物检视** | 1. 落地顶栏 `Standard | Plan | Goal` 模式分段器及主题语义色联动、`EdgeAuraOverlay` 三态边缘余晖；<br>2. 实现 `HitlApprovalCard`（含键盘快捷键审批）、`PlanCard`、`GoalBanner`、`CompactionDivider` 与手动 `keep_hint` 压缩浮窗；<br>3. 实现 `write/edit` 原位 **Unified Diff 视图**、`RagRefPill` 引用药丸跳转、子代理会话切入/返回面包屑；<br>4. 落地 Inspector 后两页签（**工作区与沙箱产物 Mini Omni 预览** + **Skills/MCP/预设管理与 RAG 检索调试弹窗**）。 | Plan 审批解锁、HITL 命令拦截恢复、Goal 熔断进度实时刷新全部闭环；点击引用药丸 `< 150ms` 在右侧定位 `.parsed/` 原文；沙箱生成的图表与 CSV 可原位缩放/冻结预览。 |
| **M3：高刷打磨、评测看板与压测上线** | 1. 接入 `streamFeather.ts`（`CSS.highlights` 五级无节点流式淡入）、左侧 `NavigatorRail` 提问大纲与 `Alt+↑/↓` 跳轮、长代码块（`>=48` 行）吸顶与补偿折叠；<br>2. 完成 `EvalDashboardPage`（4 张 KPI 卡、G1 vs G2 95% CI 误差棒 SVG 图、失败归因分布图、单题同构轨迹回放抽屉）；<br>3. 完成 `< 768px` 移动端 `MobileBottomSheet` 自适应降级；<br>4. 跑通 `tools/perf_browser_check.py` 自动化浏览器压测与生产静态构建压缩。 | Playwright 注入 4,000 个高频流式 chunk + 500 条历史事件：DOM 节点数有界不随总时长线性膨胀，主线程最大帧间隔 `< 200ms`，空闲态 CPU/GPU 占用为 `0fps`。 |
