"""Run the Reverie desktop UI benchmark with a local, deterministic model."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import platform
import re
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

from playwright.async_api import Error, async_playwright

from eval.experience_ui_browser import IDS, Bench
from eval.experience_ui_fixture import gateway, make_files
from eval.experience_ui_probes import Case, WEIGHTS, aggregate


ROOT = Path(__file__).resolve().parents[1]
BASELINE = "pre-upgrade-ui-baseline"
FOLLOWUP = "post-upgrade-ui"
RUN_NAME = {BASELINE: "experience-ui-v1-baseline", FOLLOWUP: "experience-ui-v1-post-upgrade"}
AXE_DEFAULT = ROOT / "var/eval/experience-ui-v1-baseline/axe.min.js"
LABELS = ("首次开启工作台", "三机位双主题布局", "项目与历史续聊", "PDF 附件与索引",
          "文件编辑与切换", "协作模式与模型", "流式回读", "代码、宽表与长路径",
          "并列工具与 Diff", "TXT 与 Markdown 引用", "人工审批", "计划与追问",
          "停止与恢复生成", "子任务往返", "用量与请求明细", "扩展管理", "键盘与热区", "错误恢复")


def atomic_write(path, content):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(content, encoding="utf-8")
    temp.replace(path)


def write_json(path, value):
    atomic_write(path, json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def build_identity(build):
    files = [build / "index.html", *sorted((build / "assets").rglob("*"))]
    return {path.relative_to(build).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in files if path.is_file()}


def public_evidence(value):
    if isinstance(value, str):
        return IDS.sub("{id}", value)
    if isinstance(value, list):
        return [public_evidence(item) for item in value]
    if isinstance(value, dict):
        return {key: public_evidence(item) for key, item in value.items()}
    return value


async def launch(playwright, requested):
    options = ("chromium", "chrome", "webkit") if requested == "auto" else (requested,)
    attempts = []
    for name in options:
        chromium = name != "webkit"
        engine = playwright.chromium if chromium else playwright.webkit
        browser = None
        config = {"timeout": 7000}
        if chromium:
            config.update(chromium_sandbox=True, args=[
                "--disable-background-networking", "--disable-gpu", "--in-process-gpu",
            ])
        if name == "chrome":
            config["channel"] = "chrome"
        try:
            browser = await engine.launch(**config)
            async with asyncio.timeout(7):
                smoke = await browser.new_page()
                await smoke.goto("data:text/html,<button onclick='this.textContent=1'>Ready</button>")
                await smoke.get_by_role("button").click()
                if await smoke.get_by_role("button").inner_text() != "1":
                    raise RuntimeError("click did not update DOM")
                user_agent = await smoke.evaluate("navigator.userAgent")
                await smoke.close()
            attempts.append({"browser": name, "status": "ready", "version": browser.version})
            match = re.search(r"(?:webkit|chromium_headless_shell|chromium)-(\d+)", engine.executable_path)
            revision = match[1] if match and name != "chrome" else None
            return browser, attempts, {"engine": engine.name, "version": browser.version,
                                       "playwright_build": revision, "user_agent": user_agent}
        except (Error, TimeoutError, RuntimeError) as error:
            message = str(error).casefold()
            status = ("missing" if "executable doesn't exist" in message else
                      "target_crashed" if "crashed" in message else
                      "interaction_timeout" if isinstance(error, TimeoutError) else "startup_failed")
            attempts.append({"browser": name, "status": status})
            logging.info("Browser preflight %s: %s", name, str(error))
            if browser:
                await browser.close()
    return None, attempts, {}


async def run(args, requested, output, scratch):
    from eval.experience_ui_cases import FLOWS

    environment = {
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python": platform.python_version(), "playwright": version("playwright"),
        "backend_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "frontend_assets_sha256": build_identity(args.build),
        "locale": "zh-CN", "device_pixel_ratio": 1, "headless": True,
        "external_fonts": "blocked; local fallback",
        "axe_core_required": "4.10.3", "model": "local deterministic replay",
        "axe_sha256": hashlib.sha256(args.axe_path.read_bytes()).hexdigest() if args.axe_path.is_file() else None,
    }
    cases = {cid: Case(cid) for cid in WEIGHTS}
    async with async_playwright() as pw:
        browser, attempts, details = await launch(pw, args.browser)
        environment.update(details, browser_attempts=attempts)
        if browser is None:
            for cid in requested:
                cases[cid].gaps.append("浏览器未通过启动和交互预检")
            return environment, [case.result() for case in cases.values()]
        try:
            for cid in requested:
                case = cases[cid]
                print(f"{cid} {LABELS[int(cid[-2:]) - 1]}", flush=True)
                directory = scratch / cid
                directory.mkdir()
                uploads, skills = make_files(directory)
                bench = None
                try:
                    async with gateway(directory, args.build, skills) as (app, base):
                        bench = Bench(browser, app, base, uploads, output, case)
                        async with bench.open():
                            try:
                                async with asyncio.timeout(160):
                                    await FLOWS[cid](bench, args)
                            except Exception:
                                logging.exception("%s failed at %s", cid, bench.step)
                                case.gaps.append(f"{bench.step} · 执行中断，详见本地运行日志")
                                await bench.shot("interrupted", live=True)
                except Exception:
                    logging.exception("%s environment failed", cid)
                    case.gaps.append("运行环境异常，详见本地运行日志")
                finally:
                    if bench:
                        case.measurements["network"] = bench.network()
                print(f"  {case.result()['status']} · {len(case.checks)} checks · {len(case.gaps)} gaps", flush=True)
        finally:
            await browser.close()
    return environment, [case.result() for case in cases.values()]


def publish(args, output, environment, results, requested):
    results = public_evidence(results)
    measurements = {row["id"]: row["measurements"] for row in results}
    layout = measurements["UI-02"].get("layout", {})
    network, expected, unexpected = Counter(), Counter(), Counter()
    for data in measurements.values():
        reconciliation = data.get("network", {})
        network.update({name: len(items) for name, items in reconciliation.items()})
        expected.update(str(row["status"]) for row in reconciliation.get("expected", []))
        unexpected.update(row["kind"] for row in reconciliation.get("unexpected", []))
    summary = {
        "benchmark": "experience-ui-v1", "arm": args.arm, "created_at": datetime.now(timezone.utc).isoformat(),
        "environment": environment, "requested_cases": requested, **aggregate(results),
        "axe": measurements["UI-02"].get("axe_summary", {}),
        "overflow_px_by_station": {key: item["document"]["overflow_px"] for key, item in layout.items()},
        "hot_targets": {key: {"measured": len(rows), "passing": sum(bool(row["pass"]) for row in rows),
                             "spacing_exceptions": sum(bool(row["spacing_exception"]) for row in rows)}
                        for key, rows in measurements["UI-17"].get("hot_targets", {}).items()},
        "network": {**network, "expected_by_status": dict(expected), "unexpected_by_kind": dict(unexpected)},
        "cases_with_probe_gaps": [row["id"] for row in results if row["gaps"]],
        "cases_with_unresolved_checks": [row["id"] for row in results if None in row["checks"].values()],
        "screenshots": sum(len(row["screenshots"]) for row in results),
    }
    write_json(output / "cases.json", results)
    write_json(output / "summary.json", summary)
    title = "Arm A-UI 改造前基线" if args.arm == BASELINE else "Arm B-UI 改造后评测"
    status = {"pass": "通过", "fail": "失败", "untested": "未测"}
    counts = summary["counts"]
    fingerprint = (f"{environment['os']}，Playwright {environment['playwright']}，"
                   f"{environment.get('engine', '浏览器不可用')} {environment.get('version', '')}，DPR 1。")
    if revision := environment.get("playwright_build"):
        fingerprint += f" 浏览器构建 {revision}。"
    replayed = [cid for ids in environment.get("case_replays", {}).values() for cid in ids]
    replay_note = [f"同一构建和引擎复测 {'、'.join(replayed)}，这些用例采用复测证据。", ""] if replayed else []
    lines = [
        f"# Reverie {title}", "",
        f"**得分 {summary['score']} / 100，已验证 {summary['verified_weight']} / 100。** "
        f"通过 {counts['pass']} 项，失败 {counts['fail']} 项，未测 {counts['untested']} 项。", "",
        fingerprint + " 使用现有生产构建、临时 SQLite 和脚本化模型，外部字体使用回退。", "",
        "任一硬判据有实测反例即为该题 0 分。缺项在没有实测反例时记为未测。"
        "用量由回放生成，时延为本机浏览器观察值。", "", *replay_note,
        "| 用例 | 权重 | 得分 | 结果 | 实测摘要 | 证据 |", "| --- | ---: | ---: | --- | --- | --- |",
    ]
    for row, label in zip(results, LABELS, strict=True):
        detail = row["measurements"].get("headline", "；".join(row["gaps"]) or "—")
        links = " ".join(f"[{Path(path).stem.removeprefix(row['id'] + '-')}]({path})" for path in row["screenshots"])
        lines.append(f"| {row['id']} {label} | {row['weight']} | {row['score']} | {status[row['status']]} | "
                     f"{detail.replace('|', '/')} | {links} |")
    lines.extend(["", "## 硬判据反例与测量缺项", ""])
    for row in results:
        notes = row["failures"] + row["gaps"] + [name for name, state in row["checks"].items() if state is None]
        if notes:
            lines.append(f"- **{row['id']}** {'；'.join(notes)}")
    lines.extend(["", "## 布局、可访问性与网络", ""])
    if layout:
        lines.extend(["| 机位 | 中栏 px | 页根溢出 px | 发送中心命中 | 停止中心命中 |",
                      "| --- | ---: | ---: | --- | --- |"])
        for key, item in layout.items():
            send, stop = item.get("send") or {}, item.get("stop") or {}
            lines.append(f"| {key} | {send.get('pane_width', '—')} | {item['document']['overflow_px']} | "
                         f"{send.get('center_hit', '—')} | {stop.get('center_hit', '—')} |")
        lines.append("")
    for theme, axe in summary["axe"].items():
        violations, incomplete = axe["violations"], axe["incomplete"]
        lines.append(f"- **A/{theme}** 对比度违规 {violations.get('color-contrast', 0)} 个节点，"
                     f"目标尺寸违规 {violations.get('target-size', 0)} 个节点，待复核 {sum(incomplete.values())} 个节点次。")
    if summary["hot_targets"]:
        hots = "，".join(f"A/{key} {row['passing']}/{row['measured']} 个通过"
                        for key, row in summary["hot_targets"].items())
        lines.append(f"- 热区探针 {hots}。")
    if network:
        lines.append(f"- 预期匿名 401 共 {expected['401']} 次，注入 503 共 {expected['503']} 次，"
                     f"未解释异常 {network['unexpected']} 条，匹配到请求的控制台条目 {network['matched_console']} 条，"
                     f"主动刷新或关闭上下文取消 {network['reload_cancelled'] + network['teardown_cancelled']} 条。")
    lines.extend(["", "## 本地复跑", "",
                  "使用现有 `frontend/dist`。预先安装 Playwright 浏览器并准备本地 `axe-core@4.10.3` 的 "
                  "`axe.min.js`。浏览器、axe 和运行日志可放在 `var/eval/`，评测时不下载依赖。", "",
                  "```powershell",
                  "$env:PLAYWRIGHT_BROWSERS_PATH = (Resolve-Path 'var/eval/experience-ui-v1-baseline/browsers').Path",
                  ".\\.venv\\Scripts\\python.exe -B -m eval.experience_ui_runner --arm "
                  + args.arm + " --browser " + environment.get("engine", "auto")
                  + " --axe-path var/eval/experience-ui-v1-baseline/axe.min.js --output-dir var/eval/ui-rerun",
                  "```", "",
                  "浏览器若已装在 Playwright 默认缓存，可省略第一行。增量检查可添加 `--cases UI-02,UI-17`。"
                  "Arm B 使用 `--arm post-upgrade-ui` "
                  "并指定该次生产构建与独立输出目录。"])
    lines.extend(["", "逐题原始测量、阈值判定与请求对账见 [cases.json](cases.json)。"
                  "浏览器与构建指纹、评分分母和汇总计数见 [summary.json](summary.json)。", ""])
    atomic_write(output / "report.md", "\n".join(lines))
    print(f"{title} {summary['score']} points / {summary['verified_weight']} verified / 100", flush=True)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=tuple(RUN_NAME), default=BASELINE)
    parser.add_argument("--cases", default=",".join(WEIGHTS))
    parser.add_argument("--build", type=Path, default=ROOT / "frontend/dist")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--axe-path", type=Path, default=AXE_DEFAULT,
                        help="local axe-core 4.10.3 axe.min.js (no runtime downloads)")
    parser.add_argument("--browser", choices=("auto", "chromium", "chrome", "webkit"), default="auto")
    args = parser.parse_args()
    requested = [item.strip().upper() for item in args.cases.split(",")]
    if set(requested) - WEIGHTS.keys() or len(set(requested)) != len(requested):
        parser.error("--cases must contain unique IDs UI-01 through UI-18")
    args.build = args.build.resolve()
    args.axe_path = args.axe_path.resolve()
    if not (args.build / "index.html").is_file() or not (args.build / "assets").is_dir():
        parser.error("--build must point to an existing Vite production build")
    logs = ROOT / "var/eval" / RUN_NAME[args.arm]
    default_output = ROOT / "eval/fixtures/runs" / RUN_NAME[args.arm] if len(requested) == 18 else logs / "subset"
    output = (args.output_dir or default_output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    lock = output / ".ui-benchmark.lock"
    try:
        lock.touch(exist_ok=False)
    except FileExistsError:
        parser.error("another UI benchmark owns the output directory")
    try:
        if (output / "summary.json").exists():
            previous = json.loads((output / "summary.json").read_text(encoding="utf-8"))
            if previous["arm"] != args.arm or set(previous["requested_cases"]) != set(requested):
                parser.error("choose a separate output directory for a different arm or case selection")
        logs.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(filename=logs / "run.log", filemode="a", encoding="utf-8", level=logging.INFO)
        sys.dont_write_bytecode = True
        variables = {key: os.environ.pop(key) for key in list(os.environ) if key.upper().startswith("REVERIE_")}
        original = Path.cwd()
        try:
            with tempfile.TemporaryDirectory(prefix="reverie-ui-") as temp:
                scratch = Path(temp)
                os.chdir(scratch)
                try:
                    environment, results = asyncio.run(run(args, requested, output, scratch))
                finally:
                    os.chdir(original)
        finally:
            os.environ.update(variables)
        summary = publish(args, output, environment, results, requested)
        return 2 if (not environment.get("engine") or summary["cases_with_probe_gaps"]
                     or summary["counts"]["untested"] > len(WEIGHTS) - len(requested)) else 0
    finally:
        lock.unlink()


if __name__ == "__main__":
    raise SystemExit(main())
