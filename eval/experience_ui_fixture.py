"""Offline fixtures and a real, loopback-only Reverie gateway."""

from __future__ import annotations

import asyncio
import json
import re
import socket
from contextlib import asynccontextmanager
from unittest.mock import patch

import httpx
import uvicorn


MODEL = "deepseek-reasoner"
SHORT = "请给出一句简短观测结论"
LONG = "请完整呈现长篇观测记录"
SEED = "请写入初始样本 sample.py"
PARALLEL = "请并列列出文件并读取 sample.py"
EDIT = "请把 sample.py 中的 17 改为 23"
WRITE = "请创建 proposed.txt"
PLAN = "请拟定校对观测记录的计划"
ASK = "请选择呈现方式，先问我"
CHILD = "请让校对员给出一句观测摘要"
CHILD_TASK = "给出一句观测摘要"
REF_TXT = "请引用 target.txt 中的光谱采样目标"
REF_MD = "请引用 nebula.md 中的星云定标记录"
LONG_NAME = "measurement-" + "longname-" * 12 + "END.md"
SHORT_REPLY = "观测完成，样本记录保持一致。"
CHILD_REPLY = "校对完成，观测数据一致。"
QUESTION = "采用哪种呈现方式？"
MD_MARKER = "星云定标记录 ZETA"
LONG_REPLY = (
    "\n\n".join(f"第{i:02}段。观测站正在逐项校核样本数据。本段记录温度、湿度、观测窗口和仪器状态，便于生成时向上回读。"
                for i in range(1, 41))
    + "\n\n```python\n" + "\n".join(f'line_{i:02} = "' + "a" * 220 + '"' for i in range(1, 23))
    + "\n```\n\n" + "\n".join(
        "| " + " | ".join(row) + " |" for row in (
            [f"测量参数{i}" for i in range(16)], ["---"] * 16, ["NEBULA_0123456789"] * 16,
        )
    ) + "\n"
)


def make_files(directory):
    import pymupdf

    uploads = directory / "uploads"
    uploads.mkdir()
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "NEBULA calibration note: PX-472")
        pdf.save(uploads / "calibration.pdf")
    (uploads / "target.txt").write_text("\n".join(
        f"NEBULA 光谱采样目标 NEBULA 光谱采样目标 序号 {n}" if 158 <= n <= 165
        else f"ordinary baseline sample offset {n:03} height and humidity field record"
        for n in range(1, 181)
    ) + "\n", encoding="utf-8")
    (uploads / "nebula.md").write_text("\n".join(
        f"{MD_MARKER} 观测峰值唯一记录" if n == 47 else f"台站记录 {n:02} 气象和观测时间"
        for n in range(1, 69)
    ) + "\n", encoding="utf-8")
    (uploads / LONG_NAME).write_text("长路径观测样本。\n", encoding="utf-8")
    skills = directory / "skills"
    skill = skills / "observatory"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: observatory\ndescription: 观测记录校对\n---\n核对原始样本文件与观测记录。\n",
        encoding="utf-8",
    )
    return uploads, skills


def script(prompt):
    return {
        SEED: [("write", {"path": "sample.py", "content": "value = 17\n"})],
        PARALLEL: [("glob", {"pattern": "**/*"}), ("read", {"path": "sample.py"})],
        EDIT: [("edit", {"path": "sample.py", "old_text": "value = 17", "new_text": "value = 23"})],
        WRITE: [("write", {"path": "proposed.txt", "content": "待核准记录\n"})],
        PLAN: [("submit_plan", {"title": "校对观测记录", "steps": ["检查样本文件", "核对观测值"],
                                "risks": ["保留原始数据"]})],
        ASK: [("ask_user", {"questions": [{"id": "format", "question": QUESTION,
                                           "options": ["摘要", "明细"], "allow_free_text": True}]})],
        CHILD: [("subagent", {"agent_role": "校对员", "task": CHILD_TASK})],
        REF_TXT: [("kb_search", {"query": "光谱采样目标 NEBULA", "top_k": 1})],
        REF_MD: [("kb_search", {"query": MD_MARKER, "top_k": 1})],
    }.get(prompt, [])


class Replay:
    context_window = 128000

    def __init__(self, model_id):
        self.model_id = model_id

    async def stream(self, messages, tools=None, overrides=None):
        from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMToolCall, LLMUsage

        position = max((i for i, msg in enumerate(messages) if msg["role"] == "user"
                        and isinstance(msg.get("content"), str)
                        and not msg["content"].startswith(("[动态注入:", "[Context revoked "))), default=-1)
        prompt = messages[position]["content"].strip() if position >= 0 else ""
        tool_results = [m for m in messages[position + 1:] if m["role"] == "tool"]
        calls = [] if tool_results else [
            LLMToolCall(f"ui-{position}-{n}-{name}", name, json.dumps(args, ensure_ascii=False))
            for n, (name, args) in enumerate(script(prompt))
        ]
        body = LONG_REPLY if prompt == LONG else CHILD_REPLY if prompt == CHILD_TASK else SHORT_REPLY
        if prompt in {REF_TXT, REF_MD} and tool_results:
            found = re.search(r"\[ref:[^\]\n]+\]", str(tool_results[-1].get("content", "")))
            body = f"原文出处 {found[0]}" if found else "本次检索没有返回可定位引用。"
        if calls:
            body = ""
            yield LLMDelta(tool_delta=True)
        for start in range(0, len(body), 80 if prompt == LONG else 8):
            await asyncio.sleep(0.08 if prompt == LONG else 0.025)
            yield LLMDelta(content_delta=body[start:start + (80 if prompt == LONG else 8)])
        tokens = 29000 if prompt == LONG else 2300
        reason = "tool_calls" if calls else "stop"
        yield LLMDelta(finish_reason=reason, result=LLMResult(
            body, tool_calls=calls, finish_reason=reason, model=self.model_id,
            usage=LLMUsage(prompt_tokens=tokens, completion_tokens=max(1, len(body)//4),
                           total_tokens=tokens + max(1, len(body)//4)),
        ))

    async def complete(self, messages, max_tokens=2048, overrides=None):
        from backend.reverie_runtime.llm.types import LLMResult

        return LLMResult("观测记录", model=self.model_id)


@asynccontextmanager
async def gateway(directory, build, skills):
    from backend.core.config import Settings
    from backend.core.redis import InMemoryCoordinator
    from starlette.responses import FileResponse, JSONResponse
    from starlette.staticfiles import StaticFiles

    settings = Settings(
        _env_file=None, env="test", database_url=f"sqlite+aiosqlite:///{(directory / 'ui.sqlite').as_posix()}",
        data_dir=directory / "workspaces", skills_dir=skills, sandbox_mode="local",
        default_llm_base_url="http://127.0.0.1:1/v1", default_llm_api_key="local-ui-replay",
        default_llm_model=MODEL, rate_limit_per_min=999, turn_timeout_s=100, step_timeout_s=90,
    )
    # backend.main also creates its module-level app. Give that import the same dotenv-free settings.
    with patch("backend.core.config.get_settings", return_value=settings):
        from backend.main import create_app

    coordinator = InMemoryCoordinator()
    app = create_app(settings=settings, coordinator=coordinator, enable_process_pool=False,
                     model_factory=lambda credentials, _: Replay(credentials.model_id))
    app.mount("/assets", StaticFiles(directory=build / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def workbench(path: str):
        if path == "api" or path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        return FileResponse(build / "index.html")

    transport = httpx.AsyncHTTPTransport.handle_async_request

    async def loopback_only(instance, request):
        if request.url.host != "127.0.0.1":
            raise httpx.ConnectError("Offline UI benchmark", request=request)
        return await transport(instance, request)

    with socket.socket() as listener, patch.object(httpx.AsyncHTTPTransport, "handle_async_request", loopback_only):
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False,
                                               log_config=None, timeout_graceful_shutdown=3))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(12):
                while not server.started and not task.done():
                    await asyncio.sleep(0.04)
                if not server.started:
                    raise RuntimeError("gateway did not start")
            yield app, f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            await task
            await coordinator.close()
