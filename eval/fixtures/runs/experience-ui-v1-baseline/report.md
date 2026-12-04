# Reverie Arm A-UI 改造前基线

**得分 35 / 100，已验证 100 / 100。** 通过 7 项，失败 11 项，未测 0 项。

Windows 10 (AMD64)，Playwright 1.65.2，webkit 27.2，DPR 1。 浏览器构建 2388。 使用现有生产构建、临时 SQLite 和脚本化模型，外部字体使用回退。

任一硬判据有实测反例即为该题 0 分。缺项在没有实测反例时记为未测。用量由回放生成，时延为本机浏览器观察值。

同一构建和引擎复测 UI-04、UI-14、UI-15、UI-17、UI-01、UI-07、UI-16、UI-03，这些用例采用复测证据。

| 用例 | 权重 | 得分 | 结果 | 实测摘要 | 证据 |
| --- | ---: | ---: | --- | --- | --- |
| UI-01 首次开启工作台 | 4 | 4 | 通过 | 1 个账号，右栏 1 点击，重新登录后默认项目可见 | [A-L-welcome](screenshots/UI-01-A-L-welcome.png) [A-L-right-open](screenshots/UI-01-A-L-right-open.png) |
| UI-02 三机位双主题布局 | 9 | 0 | 失败 | C 中栏 204 px，发送中心命中 0/2；文档溢出最大 0 px | [A-L-draft](screenshots/UI-02-A-L-draft.png) [A-L-approval-options](screenshots/UI-02-A-L-approval-options.png) [B-L-draft](screenshots/UI-02-B-L-draft.png) [C-L-draft](screenshots/UI-02-C-L-draft.png) [C-L-draft-hit-evidence](screenshots/UI-02-C-L-draft-hit-evidence.png) [A-L-generating](screenshots/UI-02-A-L-generating.png) [B-L-generating](screenshots/UI-02-B-L-generating.png) [C-L-generating](screenshots/UI-02-C-L-generating.png) [A-D-draft](screenshots/UI-02-A-D-draft.png) [A-D-approval-options](screenshots/UI-02-A-D-approval-options.png) [B-D-draft](screenshots/UI-02-B-D-draft.png) [C-D-draft](screenshots/UI-02-C-D-draft.png) [C-D-draft-hit-evidence](screenshots/UI-02-C-D-draft-hit-evidence.png) [A-D-generating](screenshots/UI-02-A-D-generating.png) [B-D-generating](screenshots/UI-02-B-D-generating.png) [C-D-generating](screenshots/UI-02-C-D-generating.png) |
| UI-03 项目与历史续聊 | 5 | 0 | 失败 | 初始 URL 项目段错位；创建 / 定向新会话 / 返回为 2 / 1 / 1 点击；历史补载 10 个事件 | [A-L-project-hover](screenshots/UI-03-A-L-project-hover.png) [A-L-two-projects](screenshots/UI-03-A-L-two-projects.png) [A-L-history-loaded](screenshots/UI-03-A-L-history-loaded.png) |
| UI-04 PDF 附件与索引 | 6 | 6 | 通过 | 附件 1 个，解析命中 PX-472，索引 2 文档 / 3 切片 | [A-L-attached](screenshots/UI-04-A-L-attached.png) [A-L-pdf-original](screenshots/UI-04-A-L-pdf-original.png) [A-L-pdf-parsed](screenshots/UI-04-A-L-pdf-parsed.png) [A-L-indexed](screenshots/UI-04-A-L-indexed.png) |
| UI-05 文件编辑与切换 | 6 | 0 | 失败 | 保存 HTTP 200，新标签在延迟响应返回后显示旧文件正文 | [A-L-saved](screenshots/UI-05-A-L-saved.png) [A-L-upload-first-frame](screenshots/UI-05-A-L-upload-first-frame.png) [A-L-upload-plus-1500ms](screenshots/UI-05-A-L-upload-plus-1500ms.png) |
| UI-06 协作模式与模型 | 4 | 4 | 通过 | 计划和目标各 2 点击进入 / 1 点击退出；档位 2→3；新增服务 1 个 | [A-L-plan-menu](screenshots/UI-06-A-L-plan-menu.png) [A-L-plan-active](screenshots/UI-06-A-L-plan-active.png) [A-L-goal-menu](screenshots/UI-06-A-L-goal-menu.png) [A-L-goal-active](screenshots/UI-06-A-L-goal-active.png) [A-L-high-effort](screenshots/UI-06-A-L-high-effort.png) [A-L-service-list](screenshots/UI-06-A-L-service-list.png) |
| UI-07 流式回读 | 6 | 0 | 失败 | 回读时锚点最大位移 1000.0 px；返回距底最大 754 px；5 次均未通过单击返回判据 | [A-L-follow](screenshots/UI-07-A-L-follow.png) [A-L-detached](screenshots/UI-07-A-L-detached.png) [A-L-streaming-while-detached](screenshots/UI-07-A-L-streaming-while-detached.png) [A-L-back-to-latest](screenshots/UI-07-A-L-back-to-latest.png) |
| UI-08 代码、宽表与长路径 | 6 | 0 | 失败 | A 单元格最多 11 行；C 单元格最多 17 行 | [A-L-code-right](screenshots/UI-08-A-L-code-right.png) [A-L-table](screenshots/UI-08-A-L-table.png) [C-L-code-right](screenshots/UI-08-C-L-code-right.png) [C-L-table](screenshots/UI-08-C-L-table.png) [A-L-long-filename](screenshots/UI-08-A-L-long-filename.png) [C-L-long-filename](screenshots/UI-08-C-L-long-filename.png) |
| UI-09 并列工具与 Diff | 5 | 5 | 通过 | 并列 glob/read；edit 摘要含 +1/−1，Diff 观察 2 行 | [A-L-parallel-collapsed](screenshots/UI-09-A-L-parallel-collapsed.png) [A-L-read-expanded](screenshots/UI-09-A-L-read-expanded.png) [A-L-diff-and-file](screenshots/UI-09-A-L-diff-and-file.png) |
| UI-10 TXT 与 Markdown 引用 | 7 | 0 | 失败 | TXT L157–L175，行视图 True；MD L1–L63，行视图 False | [A-L-txt-body-pill](screenshots/UI-10-A-L-txt-body-pill.png) [A-L-txt-body-start](screenshots/UI-10-A-L-txt-body-start.png) [A-L-txt-body-end](screenshots/UI-10-A-L-txt-body-end.png) [A-L-txt-tool-start](screenshots/UI-10-A-L-txt-tool-start.png) [A-L-txt-tool-end](screenshots/UI-10-A-L-txt-tool-end.png) [A-L-md-body-pill](screenshots/UI-10-A-L-md-body-pill.png) [A-L-md-body-start](screenshots/UI-10-A-L-md-body-start.png) [A-L-md-tool-start](screenshots/UI-10-A-L-md-tool-start.png) |
| UI-11 人工审批 | 6 | 0 | 失败 | 初帧决定按钮命中 2/2；结构化 Diff 0；拒绝框回车请求 0 次 | [A-L-edit-initial](screenshots/UI-11-A-L-edit-initial.png) [A-L-edit-decisions-visible](screenshots/UI-11-A-L-edit-decisions-visible.png) [A-L-approved](screenshots/UI-11-A-L-approved.png) [A-L-denied](screenshots/UI-11-A-L-denied.png) |
| UI-12 计划与追问 | 5 | 5 | 通过 | Plan 批准和退回各 1 分支；ask_user 选择后 2 点击并保留回执 | [A-L-plan-pending](screenshots/UI-12-A-L-plan-pending.png) [A-L-plan-approve](screenshots/UI-12-A-L-plan-approve.png) [A-L-plan-return-feedback](screenshots/UI-12-A-L-plan-return-feedback.png) [A-L-plan-return](screenshots/UI-12-A-L-plan-return.png) [A-L-ask-empty](screenshots/UI-12-A-L-ask-empty.png) [A-L-ask-selected](screenshots/UI-12-A-L-ask-selected.png) [A-L-ask-receipt](screenshots/UI-12-A-L-ask-receipt.png) |
| UI-13 停止与恢复生成 | 5 | 0 | 失败 | 停止到发送中位 103 ms，最大 122 ms；5/5 次显示 user_requested | [A-L-generating](screenshots/UI-13-A-L-generating.png) [A-L-stop-plus-200ms](screenshots/UI-13-A-L-stop-plus-200ms.png) [A-L-stop-plus-900ms](screenshots/UI-13-A-L-stop-plus-900ms.png) [A-L-next-turn](screenshots/UI-13-A-L-next-turn.png) |
| UI-14 子任务往返 | 5 | 0 | 失败 | 进出各 1 点击；子会话返回控件显示「新会话」 | [A-L-parent-turn](screenshots/UI-14-A-L-parent-turn.png) [A-L-child-header](screenshots/UI-14-A-L-child-header.png) [A-L-child-trace](screenshots/UI-14-A-L-child-trace.png) [A-L-parent-restored](screenshots/UI-14-A-L-parent-restored.png) |
| UI-15 用量与请求明细 | 5 | 0 | 失败 | 2.3K / 128K（2%）→ 29K / 128K（23%）；核对 2 轮 | [A-L-low-waterline](screenshots/UI-15-A-L-low-waterline.png) [A-L-high-waterline](screenshots/UI-15-A-L-high-waterline.png) [A-L-tools-snapshot](screenshots/UI-15-A-L-tools-snapshot.png) [A-L-system-prompt](screenshots/UI-15-A-L-system-prompt.png) |
| UI-16 扩展管理 | 5 | 5 | 通过 | 管理入口和分页均 1 点击；技能 True→False→True | [A-L-skills](screenshots/UI-16-A-L-skills.png) [A-L-mcp-empty](screenshots/UI-16-A-L-mcp-empty.png) [A-L-presets-empty](screenshots/UI-16-A-L-presets-empty.png) |
| UI-17 键盘与热区 | 5 | 0 | 失败 | 新建项目 Tab 逃逸 4 次，Esc 关闭 False；系统设置还焦 False；热区失败 14 个次 | [A-L-newline-draft](screenshots/UI-17-A-L-newline-draft.png) [A-L-project-last-button](screenshots/UI-17-A-L-project-last-button.png) [A-L-project-after-escape](screenshots/UI-17-A-L-project-after-escape.png) [A-L-settings-after-escape](screenshots/UI-17-A-L-settings-after-escape.png) [A-L-focus-before](screenshots/UI-17-A-L-focus-before.png) [A-L-focus-after](screenshots/UI-17-A-L-focus-after.png) [A-L-target-sizes](screenshots/UI-17-A-L-target-sizes.png) [A-D-focus-before](screenshots/UI-17-A-D-focus-before.png) [A-D-focus-after](screenshots/UI-17-A-D-focus-after.png) [A-D-target-sizes](screenshots/UI-17-A-D-target-sizes.png) |
| UI-18 错误恢复 | 6 | 6 | 通过 | 创建状态 [503, 201]，重试生成 1 个项目；独立无故障会话未解释异常 0 条 | [A-L-search-empty](screenshots/UI-18-A-L-search-empty.png) [A-L-project-empty-name](screenshots/UI-18-A-L-project-empty-name.png) [A-L-create-503-retained](screenshots/UI-18-A-L-create-503-retained.png) [A-L-retry-created](screenshots/UI-18-A-L-retry-created.png) |

## 硬判据反例与测量缺项

- **UI-02** 六格发送位于中栏且中心命中；六格审批策略位于中栏且中心命中；双主题 axe 确定违规为零；六格停止按钮位于中栏且中心命中；双主题 axe 待复核节点
- **UI-03** 项目、路径与输入归属一致
- **UI-05** 迟到旧响应不能覆盖新标签且刷新一致
- **UI-07** 脱离后 400 ms 内至少两批且阅读锚点位移 ≤8 px；一点击恢复距底 ≤32 px 且文件树滚动位置不变
- **UI-08** 16 列样本每格最多两行且最后一列可达；省略的长路径能通过悬停或键盘读取全值
- **UI-10** md 引用首行和范围边界标记可见
- **UI-11** 待审修改有直观 Diff 或标明旧值与新值的可读摘要
- **UI-13** 停止原因可读
- **UI-14** 返回按钮可与创建会话区分
- **UI-15** 压缩阈值有 token 单位
- **UI-17** project Tab 留在模态框；project Esc 关窗并还焦入口；settings Tab 留在模态框；settings Esc 关窗并还焦入口；高频目标命名、24 px 或间距豁免且邻近中心无误命中

## 布局、可访问性与网络

| 机位 | 中栏 px | 页根溢出 px | 发送中心命中 | 停止中心命中 |
| --- | ---: | ---: | --- | --- |
| A/L | 620 | 0 | True | True |
| B/L | 460 | 0 | True | True |
| C/L | 204 | 0 | False | False |
| A/D | 620 | 0 | True | True |
| B/D | 460 | 0 | True | True |
| C/D | 204 | 0 | False | False |

- **A/L** 对比度违规 20 个节点，目标尺寸违规 5 个节点，待复核 11 个节点次。
- **A/D** 对比度违规 1 个节点，目标尺寸违规 5 个节点，待复核 9 个节点次。
- 热区探针 A/L 1/8 个通过，A/D 1/8 个通过。
- 预期匿名 401 共 20 次，注入 503 共 1 次，未解释异常 3 条，匹配到请求的控制台条目 21 条，主动刷新或关闭上下文取消 6 条。

## 本地复跑

使用现有 `frontend/dist`。预先安装 Playwright 浏览器并准备本地 `axe-core@4.10.3` 的 `axe.min.js`。浏览器、axe 和运行日志可放在 `var/eval/`，评测时不下载依赖。

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH = (Resolve-Path 'var/eval/experience-ui-v1-baseline/browsers').Path
.\.venv\Scripts\python.exe -B -m eval.experience_ui_runner --arm pre-upgrade-ui-baseline --browser webkit --axe-path var/eval/experience-ui-v1-baseline/axe.min.js --output-dir var/eval/ui-rerun
```

浏览器若已装在 Playwright 默认缓存，可省略第一行。增量检查可添加 `--cases UI-02,UI-17`。Arm B 使用 `--arm post-upgrade-ui` 并指定该次生产构建与独立输出目录。

逐题原始测量、阈值判定与请求对账见 [cases.json](cases.json)。浏览器与构建指纹、评分分母和汇总计数见 [summary.json](summary.json)。
