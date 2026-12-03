# Experience Benchmark V1

题集定义见 [盲测规范](../docs/design/exp-benchmark-blind-spec.md)。每个 RV 目录包含用户工作区和外置夹具。工作区副本是代理可访问的数据根。隐藏断言通过独立副本复验。

## 构建与运行

从仓库根目录执行。需要后端开发依赖、Python Playwright、已安装的 Chrome 及已安装依赖的前端工作区。

~~~powershell
npm --prefix frontend run build -- --outDir ../var/eval/experience-ui --emptyOutDir
python -B -m pytest tests eval/tests
~~~

正式运行使用 Python 3.11 和部署配置中的无网 sandbox worker。把运行目录中的 _worker_workspaces 挂为 worker 的工作区根，并传入对应 Unix socket。运行目录在启动前可预建，报告中的 workspaces 指针相对该运行目录。

~~~sh
python -B -m eval.experience_runner --arm pre-upgrade-baseline \
  --worker-socket /run/reverie-sandbox/worker.sock --resume
~~~

Windows 开发环境可显式使用 --local-sandbox 采集兼容性结果。该模式使用 Reverie 的开发沙箱，Python 夹具进程加装离线与路径审计钩子。正式报告还要求隔离 worker；采集配置会写入 run.json。

- --cases RV-01,RV-02 只执行指定题目。整套报告不会被单题结果覆盖。
- --capture-only 保存浏览器截图、事件、模型输入、进程记录和工作区。--score-only 从现有轨迹执行评判。
- --no-judge 只运行硬判定。需要语义评分的尝试可显示待判。
- --resume 跳过已采集的有效轨迹，保留无效尝试并以同一夹具补跑。
- --arm post-upgrade 选择候选版本。--run-name 可指定不同的运行目录用于重复尝试。

模型凭据由 Python 在运行时读取。运行日志和完整轨迹位于被 Git 忽略的 var/eval。脱敏报告位于 eval/fixtures/runs。证据编号 tool、process、model 和 action 指向同一题的 raw.json，session 后跟会话 ID 和事件序号。判定明细、盲评原始票和独立复验输出位于相邻的 scored.json。

可用以下命令重新生成合成数据，PDF 使用现有 PyMuPDF。

~~~sh
python -B -m eval.build_experience_fixtures
~~~

