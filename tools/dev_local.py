"""Zero-dependency local development launcher for Reverie (SQLite + InMemoryCoordinator + Vite).

Usage:
    .\\.venv\\Scripts\\python.exe tools/dev_local.py
    .\\.venv\\Scripts\\python.exe tools/dev_local.py --open
    .\\.venv\\Scripts\\python.exe tools/dev_local.py --reset
    .\\.venv\\Scripts\\python.exe tools/dev_local.py --backend-only
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import dotenv_values

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"
DEFAULT_MODELS = ("deepseek-flash", "deepseek-chat", "deepseek-reasoner")
DEV_DB_PATH = ROOT / "var" / "dev.sqlite"
DEV_WORKSPACES_DIR = ROOT / "var" / "dev-workspaces"
ENV_RESEARCH_PATH = ROOT / ".env.research"


def _credential_names_for_endpoint(endpoint: str) -> tuple[str, ...]:
    """Bind provider credential variable names strictly to their matching HTTPS host."""
    url = urlsplit(endpoint.strip())
    if url.scheme != "https" or url.username is not None or url.password is not None:
        return ()
    host = (url.hostname or "").lower()
    if host == "api.deepseek.com":
        return ("DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY_1", "DEEPSEEK_API_KEY_2", "DEEPSEEK_API_KEY_3")
    if re.fullmatch(r"ark\.[a-z0-9-]+\.volces\.com", host):
        return ("ARK_API_KEY_1", "ARK_API_KEY_2", "ARK_API_KEY_3")
    return ()


def _resolve_provider_key(base_url: str, env_file: Path = ENV_RESEARCH_PATH) -> tuple[str, str]:
    """Return ``(api_key, source_label)`` without ever logging or returning secret snippets."""
    names = _credential_names_for_endpoint(base_url)
    for name in names:
        val = (os.environ.get(name) or "").strip()
        if val:
            return val, f"进程环境变量 {name}"
    if names and env_file.is_file():
        entries = dotenv_values(env_file, interpolate=False)
        for name in names:
            val = (entries.get(name) or "").strip()
            if val:
                return val, f".env.research ({name})"
    return "", "未配置（可在页面「设置 → 模型服务商」中填写 BYOK）"


def _port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


def _wait_for_http(url: str, timeout_s: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if 200 <= resp.status < 400:
                    return True
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        time.sleep(0.25)
    return False


def _terminate_tree(proc: subprocess.Popen[bytes] | subprocess.Popen[str] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def _reset_dev_state() -> None:
    workspace = DEV_WORKSPACES_DIR.absolute()
    if workspace.resolve() != workspace or workspace.is_symlink() or workspace.is_junction():
        raise OSError(f"工作区目录已重定向，已中止重置：{DEV_WORKSPACES_DIR}")
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{DEV_DB_PATH}{suffix}")
        try:
            candidate.unlink(missing_ok=True)
        except OSError as exc:
            raise OSError(f"无法删除 {candidate}，已中止重置并保留工作区。请停止本地后端后重试。") from exc
    if workspace.exists():
        shutil.rmtree(workspace)
    print("已清空本地开发数据（var/dev.sqlite 与 var/dev-workspaces）。", flush=True)


def _mount_frontend_dist(app, dist_dir: Path) -> None:
    from fastapi import HTTPException
    from fastapi.responses import FileResponse

    dist_root = dist_dir.resolve()
    index_file = dist_root / "index.html"
    if not index_file.is_file():
        raise FileNotFoundError(
            f"未找到前端构建产物 {index_file}，请先运行 `npm --prefix frontend run build`。"
        )

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")
        cleaned = full_path.lstrip("/")
        if cleaned:
            candidate = (dist_root / cleaned).resolve()
            if candidate.is_relative_to(dist_root) and candidate.is_file():
                return FileResponse(candidate)
        return FileResponse(index_file)


def _run_backend_server(args: argparse.Namespace) -> int:
    import uvicorn

    from backend.core.config import Settings
    from backend.core.redis import InMemoryCoordinator
    from backend.main import create_app

    DEV_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    DEV_WORKSPACES_DIR.mkdir(parents=True, exist_ok=True)

    api_key, key_source = _resolve_provider_key(args.base_url)
    models = list(dict.fromkeys([args.model, *DEFAULT_MODELS]))
    cors_origins = [
        f"http://{args.host}:{args.frontend_port}",
        f"http://localhost:{args.frontend_port}",
        f"http://127.0.0.1:{args.frontend_port}",
    ]
    cors_origins = list(dict.fromkeys(cors_origins))

    settings = Settings(
        _env_file=None,
        env="dev",
        database_url=f"sqlite+aiosqlite:///{DEV_DB_PATH.as_posix()}",
        data_dir=DEV_WORKSPACES_DIR,
        sandbox_mode="local",
        cors_origins=cors_origins,
        default_llm_base_url=args.base_url.rstrip("/"),
        default_llm_api_key=api_key,
        default_llm_model=args.model,
        default_llm_models=models,
        auto_init_schema=True,
    )
    app = create_app(settings=settings, coordinator=InMemoryCoordinator())
    if getattr(args, "serve_dist", False):
        _mount_frontend_dist(app, ROOT / "frontend" / "dist")
        print(
            f"[Single-Port] 已同源托管 frontend/dist -> http://{args.host}:{args.backend_port}",
            flush=True,
        )
    print(
        f"[Backend] SQLite={DEV_DB_PATH.relative_to(ROOT).as_posix()} | "
        f"Endpoint={settings.default_llm_base_url} | Model={settings.default_llm_model} | "
        f"Key={key_source}",
        flush=True,
    )
    uvicorn.run(app, host=args.host, port=args.backend_port, log_level="info")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="一键启动 Reverie 本地开发前后端（SQLite + InMemoryCoordinator + Vite）。"
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--backend-port", type=int, default=8000, help="后端端口（默认 8000）")
    parser.add_argument("--frontend-port", type=int, default=5173, help="前端端口（默认 5173）")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help=f"平台默认 LLM 端点（默认 {DEFAULT_BASE_URL}）")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"平台默认模型名（默认 {DEFAULT_MODEL}）")
    parser.add_argument("--backend-only", action="store_true", help="仅启动后端，不启动 Vite 前端")
    parser.add_argument("--serve-dist", action="store_true", help="单端口模式：由后端同源托管 frontend/dist（适合内网穿透分享）")
    parser.add_argument("--reset", action="store_true", help="启动前清空 var/dev.sqlite 与 var/dev-workspaces")
    parser.add_argument("--open", dest="open_browser", action="store_true", help="就绪后自动打开默认浏览器")
    parser.add_argument("--serve-backend-internal", action="store_true", help=argparse.SUPPRESS)
    return parser


def main() -> int:
    args = _build_parser().parse_args()

    if args.serve_backend_internal:
        return _run_backend_server(args)

    if args.reset:
        try:
            _reset_dev_state()
        except OSError as exc:
            print(f"重置失败：{exc}", file=sys.stderr)
            return 1

    if _port_in_use(args.host, args.backend_port):
        print(f"错误：后端端口 {args.host}:{args.backend_port} 已被占用，请更换 --backend-port 或停止旧进程。", file=sys.stderr)
        return 1

    if args.backend_only or args.serve_dist:
        return _run_backend_server(args)

    if _port_in_use(args.host, args.frontend_port):
        print(f"错误：前端端口 {args.host}:{args.frontend_port} 已被占用，请更换 --frontend-port 或停止旧进程。", file=sys.stderr)
        return 1

    npm_cmd = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm_cmd:
        print("错误：未找到 npm，请先安装 Node.js 或使用 --backend-only。", file=sys.stderr)
        return 1

    if not (ROOT / "frontend" / "node_modules").is_dir():
        print("错误：缺少 frontend/node_modules，请先运行 `npm --prefix frontend install`。", file=sys.stderr)
        return 1

    backend_cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--serve-backend-internal",
        "--host", args.host,
        "--backend-port", str(args.backend_port),
        "--frontend-port", str(args.frontend_port),
        "--base-url", args.base_url,
        "--model", args.model,
    ]
    frontend_cmd = [
        npm_cmd,
        "--prefix", str(ROOT / "frontend"),
        "run", "dev", "--",
        "--host", args.host,
        "--port", str(args.frontend_port),
        "--strictPort",
    ]
    frontend_env = {
        **os.environ,
        "VITE_API_TARGET": f"http://{args.host}:{args.backend_port}",
    }

    backend_proc: subprocess.Popen[bytes] | None = None
    frontend_proc: subprocess.Popen[bytes] | None = None
    try:
        print("正在启动 Reverie 本地后端与前端（按 Ctrl+C 一键停止）...", flush=True)
        backend_proc = subprocess.Popen(backend_cmd, cwd=ROOT)
        health_url = f"http://{args.host}:{args.backend_port}/api/health/ready"
        if not _wait_for_http(health_url, timeout_s=25.0):
            print("错误：后端未在 25 秒内就绪，请检查上方日志。", file=sys.stderr)
            return 1

        frontend_proc = subprocess.Popen(frontend_cmd, cwd=ROOT, env=frontend_env)
        frontend_url = f"http://{args.host}:{args.frontend_port}"
        if not _wait_for_http(frontend_url, timeout_s=25.0):
            print("错误：前端 Vite 未在 25 秒内就绪，请检查上方日志。", file=sys.stderr)
            return 1

        print("\n============================================================", flush=True)
        print(f"  Reverie 本地工作台已就绪：{frontend_url}", flush=True)
        print(f"  后端 API 健康检查：      {health_url}", flush=True)
        print("  按 Ctrl+C 同时停止前后端进程。", flush=True)
        print("============================================================\n", flush=True)

        if args.open_browser:
            webbrowser.open(frontend_url)

        while True:
            b_rc = backend_proc.poll()
            f_rc = frontend_proc.poll()
            if b_rc is not None or f_rc is not None:
                print(f"服务已退出（backend={b_rc}, frontend={f_rc}），正在清理剩余进程...", flush=True)
                return b_rc if b_rc not in (None, 0) else (f_rc or 0)
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n收到中断信号，正在停止前后端服务...", flush=True)
        return 0
    finally:
        _terminate_tree(frontend_proc)
        _terminate_tree(backend_proc)
        print("已停止全部本地服务。", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
