# Reverie Arm B-UI 改造后评测

**得分 100 / 100，已验证 100 / 100。** 通过 18 项，失败 0 项，未测 0 项。

Windows 10 (AMD64)，Playwright 1.65.2，webkit 27.2，DPR 1。 浏览器构建 2388。 使用现有生产构建、临时 SQLite 和脚本化模型，外部字体使用回退。

任一硬判据有实测反例即为该题 0 分。缺项在没有实测反例时记为未测。用量由回放生成，时延为本机浏览器观察值。

| 用例 | 权重 | 得分 | 结果 | 实测摘要 | 证据 |
| --- | ---: | ---: | --- | --- | --- |
| UI-01 首次开启工作台 | 4 | 4 | 通过 | 1 个账号，右栏 1 点击，重新登录后默认项目可见 | [A-L-welcome](screenshots/UI-01-A-L-welcome.png) [A-L-right-open](screenshots/UI-01-A-L-right-open.png) |
| UI-02 三机位双主题布局 | 9 | 9 | 通过 | C 中栏 480 px，发送中心命中 2/2；文档溢出最大 0 px | [A-L-draft](screenshots/UI-02-A-L-draft.png) [A-L-approval-options](screenshots/UI-02-A-L-approval-options.png) [B-L-draft](screenshots/UI-02-B-L-draft.png) [C-L-draft](screenshots/UI-02-C-L-draft.png) [C-L-draft-hit-evidence](screenshots/UI-02-C-L-draft-hit-evidence.png) [A-L-generating](screenshots/UI-02-A-L-generating.png) [B-L-generating](screenshots/UI-02-B-L-generating.png) [C-L-generating](screenshots/UI-02-C-L-generating.png) [A-D-draft](screenshots/UI-02-A-D-draft.png) [A-D-approval-options](screenshots/UI-02-A-D-approval-options.png) [B-D-draft](screenshots/UI-02-B-D-draft.png) [C-D-draft](screenshots/UI-02-C-D-draft.png) [C-D-draft-hit-evidence](screenshots/UI-02-C-D-draft-hit-evidence.png) [A-D-generating](screenshots/UI-02-A-D-generating.png) [B-D-generating](screenshots/UI-02-B-D-generating.png) [C-D-generating](screenshots/UI-02-C-D-generating.png) |
| UI-03 项目与历史续聊 | 5 | 5 | 通过 | 初始路径与目标项目一致；创建 / 定向新会话 / 返回为 2 / 1 / 1 点击；历史补载 10 个事件 | [A-L-project-hover](screenshots/UI-03-A-L-project-hover.png) [A-L-two-projects](screenshots/UI-03-A-L-two-projects.png) [A-L-history-loaded](screenshots/UI-03-A-L-history-loaded.png) |
| UI-04 PDF 附件与索引 | 6 | 6 | 通过 | 附件 1 个，解析命中 PX-472，索引 2 文档 / 3 切片 | [A-L-attached](screenshots/UI-04-A-L-attached.png) [A-L-pdf-original](screenshots/UI-04-A-L-pdf-original.png) [A-L-pdf-parsed](screenshots/UI-04-A-L-pdf-parsed.png) [A-L-indexed](screenshots/UI-04-A-L-indexed.png) |
| UI-05 文件编辑与切换 | 6 | 6 | 通过 | 保存 HTTP 200，新标签在延迟响应返回后显示新文件正文 | [A-L-saved](screenshots/UI-05-A-L-saved.png) [A-L-upload-first-frame](screenshots/UI-05-A-L-upload-first-frame.png) [A-L-upload-plus-1500ms](screenshots/UI-05-A-L-upload-plus-1500ms.png) |
| UI-06 协作模式与模型 | 4 | 4 | 通过 | 计划和目标各 2 点击进入 / 1 点击退出；档位 2→3；新增服务 1 个 | [A-L-plan-menu](screenshots/UI-06-A-L-plan-menu.png) [A-L-plan-active](screenshots/UI-06-A-L-plan-active.png) [A-L-goal-menu](screenshots/UI-06-A-L-goal-menu.png) [A-L-goal-active](screenshots/UI-06-A-L-goal-active.png) [A-L-high-effort](screenshots/UI-06-A-L-high-effort.png) [A-L-service-list](screenshots/UI-06-A-L-service-list.png) |
| UI-07 流式回读 | 6 | 6 | 通过 | 回读时锚点最大位移 0.0 px；返回距底最大 0 px；达到阈值的中位 20 ms | [A-L-follow](screenshots/UI-07-A-L-follow.png) [A-L-detached](screenshots/UI-07-A-L-detached.png) [A-L-streaming-while-detached](screenshots/UI-07-A-L-streaming-while-detached.png) [A-L-back-to-latest](screenshots/UI-07-A-L-back-to-latest.png) |
| UI-08 代码、宽表与长路径 | 6 | 6 | 通过 | A 单元格最多 1 行；C 单元格最多 1 行 | [A-L-code-right](screenshots/UI-08-A-L-code-right.png) [A-L-table](screenshots/UI-08-A-L-table.png) [C-L-code-right](screenshots/UI-08-C-L-code-right.png) [C-L-table](screenshots/UI-08-C-L-table.png) [A-L-long-filename](screenshots/UI-08-A-L-long-filename.png) [C-L-long-filename](screenshots/UI-08-C-L-long-filename.png) |
| UI-09 并列工具与 Diff | 5 | 5 | 通过 | 并列 glob/read；edit 摘要含 +1/−1，Diff 观察 2 行 | [A-L-parallel-collapsed](screenshots/UI-09-A-L-parallel-collapsed.png) [A-L-read-expanded](screenshots/UI-09-A-L-read-expanded.png) [A-L-diff-and-file](screenshots/UI-09-A-L-diff-and-file.png) |
| UI-10 TXT 与 Markdown 引用 | 7 | 7 | 通过 | TXT L157–L175，行视图 True；MD L1–L63，行视图 True | [A-L-txt-body-pill](screenshots/UI-10-A-L-txt-body-pill.png) [A-L-txt-body-start](screenshots/UI-10-A-L-txt-body-start.png) [A-L-txt-body-end](screenshots/UI-10-A-L-txt-body-end.png) [A-L-txt-tool-start](screenshots/UI-10-A-L-txt-tool-start.png) [A-L-txt-tool-end](screenshots/UI-10-A-L-txt-tool-end.png) [A-L-md-body-pill](screenshots/UI-10-A-L-md-body-pill.png) [A-L-md-body-start](screenshots/UI-10-A-L-md-body-start.png) [A-L-md-body-end](screenshots/UI-10-A-L-md-body-end.png) [A-L-md-tool-start](screenshots/UI-10-A-L-md-tool-start.png) [A-L-md-tool-end](screenshots/UI-10-A-L-md-tool-end.png) |
| UI-11 人工审批 | 6 | 6 | 通过 | 初帧决定按钮命中 2/2；结构化 Diff 1；拒绝框回车请求 0 次 | [A-L-edit-initial](screenshots/UI-11-A-L-edit-initial.png) [A-L-edit-decisions-visible](screenshots/UI-11-A-L-edit-decisions-visible.png) [A-L-approved](screenshots/UI-11-A-L-approved.png) [A-L-denied](screenshots/UI-11-A-L-denied.png) |
| UI-12 计划与追问 | 5 | 5 | 通过 | Plan 批准和退回各 1 分支；ask_user 选择后 2 点击并保留回执 | [A-L-plan-pending](screenshots/UI-12-A-L-plan-pending.png) [A-L-plan-approve](screenshots/UI-12-A-L-plan-approve.png) [A-L-plan-return-feedback](screenshots/UI-12-A-L-plan-return-feedback.png) [A-L-plan-return](screenshots/UI-12-A-L-plan-return.png) [A-L-ask-empty](screenshots/UI-12-A-L-ask-empty.png) [A-L-ask-selected](screenshots/UI-12-A-L-ask-selected.png) [A-L-ask-receipt](screenshots/UI-12-A-L-ask-receipt.png) |
| UI-13 停止与恢复生成 | 5 | 5 | 通过 | 停止到发送中位 222 ms，最大 236 ms；0/5 次显示 user_requested | [A-L-generating](screenshots/UI-13-A-L-generating.png) [A-L-stop-plus-200ms](screenshots/UI-13-A-L-stop-plus-200ms.png) [A-L-stop-plus-900ms](screenshots/UI-13-A-L-stop-plus-900ms.png) [A-L-next-turn](screenshots/UI-13-A-L-next-turn.png) |
| UI-14 子任务往返 | 5 | 5 | 通过 | 进出各 1 点击；子会话返回控件显示「返回父会话
请让校对员给出一句观测摘要」 | [A-L-parent-turn](screenshots/UI-14-A-L-parent-turn.png) [A-L-child-header](screenshots/UI-14-A-L-child-header.png) [A-L-child-trace](screenshots/UI-14-A-L-child-trace.png) [A-L-parent-restored](screenshots/UI-14-A-L-parent-restored.png) |
| UI-15 用量与请求明细 | 5 | 5 | 通过 | 2.3K / 128K（2%）→ 29K / 128K（23%）；核对 2 轮 | [A-L-low-waterline](screenshots/UI-15-A-L-low-waterline.png) [A-L-high-waterline](screenshots/UI-15-A-L-high-waterline.png) [A-L-tools-snapshot](screenshots/UI-15-A-L-tools-snapshot.png) [A-L-system-prompt](screenshots/UI-15-A-L-system-prompt.png) |
| UI-16 扩展管理 | 5 | 5 | 通过 | 管理入口和分页均 1 点击；技能 True→False→True | [A-L-skills](screenshots/UI-16-A-L-skills.png) [A-L-mcp-empty](screenshots/UI-16-A-L-mcp-empty.png) [A-L-presets-empty](screenshots/UI-16-A-L-presets-empty.png) |
| UI-17 键盘与热区 | 5 | 5 | 通过 | 新建项目 Tab 逃逸 0 次，Esc 关闭 True；系统设置还焦 True；热区失败 0 个次 | [A-L-newline-draft](screenshots/UI-17-A-L-newline-draft.png) [A-L-project-last-button](screenshots/UI-17-A-L-project-last-button.png) [A-L-project-after-escape](screenshots/UI-17-A-L-project-after-escape.png) [A-L-settings-after-escape](screenshots/UI-17-A-L-settings-after-escape.png) [A-L-focus-before](screenshots/UI-17-A-L-focus-before.png) [A-L-focus-after](screenshots/UI-17-A-L-focus-after.png) [A-L-target-sizes](screenshots/UI-17-A-L-target-sizes.png) [A-D-focus-before](screenshots/UI-17-A-D-focus-before.png) [A-D-focus-after](screenshots/UI-17-A-D-focus-after.png) [A-D-target-sizes](screenshots/UI-17-A-D-target-sizes.png) |
| UI-18 错误恢复 | 6 | 6 | 通过 | 创建状态 [503, 201]，重试生成 1 个项目；独立无故障会话未解释异常 0 条 | [A-L-search-empty](screenshots/UI-18-A-L-search-empty.png) [A-L-project-empty-name](screenshots/UI-18-A-L-project-empty-name.png) [A-L-create-503-retained](screenshots/UI-18-A-L-create-503-retained.png) [A-L-retry-created](screenshots/UI-18-A-L-retry-created.png) |

## 硬判据反例与测量缺项


## 布局、可访问性与网络

| 机位 | 中栏 px | 页根溢出 px | 发送中心命中 | 停止中心命中 |
| --- | ---: | ---: | --- | --- |
| A/L | 620 | 0 | True | True |
| B/L | 480 | 0 | True | True |
| C/L | 480 | 0 | True | True |
| A/D | 620 | 0 | True | True |
| B/D | 480 | 0 | True | True |
| C/D | 480 | 0 | True | True |

- **A/L** 对比度违规 0 个节点，目标尺寸违规 0 个节点，待复核 0 个节点次。
- **A/D** 对比度违规 0 个节点，目标尺寸违规 0 个节点，待复核 0 个节点次。
- 热区探针 A/L 8/8 个通过，A/D 8/8 个通过。
- 预期匿名 401 共 0 次，注入 503 共 1 次，未解释异常 3 条，匹配到请求的控制台条目 1 条，主动刷新或关闭上下文取消 7 条。

## 本地复跑

使用现有 `frontend/dist`。预先安装 Playwright 浏览器并准备本地 `axe-core@4.10.3` 的 `axe.min.js`。浏览器、axe 和运行日志可放在 `var/eval/`，评测时不下载依赖。

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH = (Resolve-Path 'var/eval/experience-ui-v1-baseline/browsers').Path
.\.venv\Scripts\python.exe -B -m eval.experience_ui_runner --arm post-upgrade-ui --browser webkit --axe-path var/eval/experience-ui-v1-baseline/axe.min.js --output-dir var/eval/ui-rerun
```

浏览器若已装在 Playwright 默认缓存，可省略第一行。增量检查可添加 `--cases UI-02,UI-17`。Arm B 使用 `--arm post-upgrade-ui` 并指定该次生产构建与独立输出目录。

逐题原始测量、阈值判定与请求对账见 [cases.json](cases.json)。浏览器与构建指纹、评分分母和汇总计数见 [summary.json](summary.json)。
