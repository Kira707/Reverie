"""Drive the original workbench and collect observations alongside its gateway."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import socket
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from playwright.async_api import Browser, Error as PlaywrightError
from starlette.responses import FileResponse
from starlette.staticfiles import StaticFiles

from backend.core.config import Settings
from backend.core.redis import InMemoryCoordinator
from backend.main import create_app
from eval.experience_observe import ENDPOINT, MODEL, SCRIPT_DELAY, Observation, millis, snapshot


class HarnessError(Exception):
    """A reproducible failure in the benchmark setup or fixture."""


async def until(read, condition, *, seconds=15):
    deadline = asyncio.get_running_loop().time() + seconds
    while True:
        value = await read()
        if condition(value):
            return value
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError
        await asyncio.sleep(0.12)


@asynccontextmanager
async def gateway(directory, build, key, factory, *, skills, worker_socket, worker_workspaces=None):
    settings = Settings(
        _env_file=None, env="test", database_url=f"sqlite+aiosqlite:///{directory / 'gateway.sqlite'}",
        data_dir=worker_workspaces or directory / "workspaces", skills_dir=skills,
        sandbox_mode="worker" if worker_socket else "local",
        sandbox_socket_path=worker_socket or "/run/reverie-sandbox/worker.sock",
        sandbox_container_workspace_base="/workspace",
        default_llm_base_url=ENDPOINT, default_llm_api_key=key, default_llm_model=MODEL,
        rate_limit_per_min=200, step_timeout_s=100, turn_timeout_s=160,
        auto_init_schema=True,
    )
    app = create_app(settings=settings, coordinator=InMemoryCoordinator(), model_factory=factory)
    app.mount("/assets", StaticFiles(directory=build / "assets"), name="assets")

    @app.get("/{rest:path}", include_in_schema=False)
    async def workbench(rest: str):
        return FileResponse(build / "index.html")

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            app, access_log=False, log_config=None, timeout_graceful_shutdown=3, lifespan="on",
        ))
        task = asyncio.create_task(server.serve(sockets=[listener]))

        async def ready():
            return server.started or task.done()

        try:
            await until(ready, bool)
            if not server.started:
                raise HarnessError("gateway_start")
            yield app, f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            await task


class Workbench:
    def __init__(self, browser: Browser, app, base, directory, obs: Observation, active):
        self.browser = browser
        self.app = app
        self.base = base
        self.directory = directory
        self.obs = obs
        self.active = active
        self.page = self.context = None
        self.mode = "standard"
        self.csrf = ""
        self.errors = []
        self.sse = []

    async def __aenter__(self):
        self.context = await self.browser.new_context(viewport={"width": 1440, "height": 1000})
        self.context.set_default_timeout(6000)
        await self.context.route("https://fonts.googleapis.com/**", lambda route: route.fulfill(
            status=200, content_type="text/css", body=""))
        try:
            registered = await self.api("/api/auth/register", "POST", {
                "username": "experience", "email": "experience@example.test",
                "password": uuid.uuid4().hex,
            })
            self.csrf = registered["csrf_token"]
            return self
        except BaseException:
            await self.context.close()
            raise

    async def __aexit__(self, *_):
        self.obs.browser.update(errors=self.errors, streams=self.sse)
        await self.context.close()
        for root in self.obs.roots.values():
            self.active.pop(root.resolve(), None)

    async def api(self, path, method="GET", data=None):
        response = await self.context.request.fetch(
            self.base + path, method=method, data=data,
            headers={"X-CSRF-Token": self.csrf}, timeout=15000,
        )
        if not response.ok:
            raise HarnessError(f"gateway_{method.lower()}_{response.status}_{path.split('/')[-1]}")
        return await response.json() if response.status != 204 else None

    async def project(self, name, source, *, rag=False):
        p = await self.api("/api/projects", "POST", {"name": name})
        pid = p["id"]
        root = self.app.state.project_service.workspace_path(uuid.UUID(pid))
        if source.is_dir():
            shutil.copytree(source, root, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".gitkeep"))
        self.obs.roots[pid] = root
        self.active[root.resolve()] = self.obs
        self.obs.initial[pid] = snapshot(root)
        if rag:
            await self.api(f"/api/projects/{pid}", "PATCH", {"rag_enabled": True})
        return pid

    async def new_session(self, pid, label, *, mode="standard", approval="auto_all"):
        out = await self.api("/api/sessions", "POST", {
            "project_id": pid, "title": label, "mode": mode, "approval_mode": approval,
        })
        self.sid, self.pid = out["id"], pid
        self.mode = mode
        self.obs.sessions[self.sid] = {"label": label, "project_id": pid}
        await self.open_session()
        return self.sid

    @property
    def path(self):
        return f"/api/sessions/{self.sid}"

    def connect(self, page):
        page.on("pageerror", lambda _: self.errors.append({"kind": "pageerror", "ms": millis()}))
        page.on("console", lambda m: self.errors.append({"kind": "console_error", "ms": millis()})
                if m.type == "error" else None)

        def received(response):
            path = response.url.removeprefix(self.base).split("?")[0]
            if response.status >= 400 and path.startswith("/api/"):
                self.errors.append({"kind": "http", "status": response.status, "path": path, "ms": millis()})
            if "text/event-stream" in response.headers.get("content-type", ""):
                self.sse.append({"path": path, "ms": millis(), "status": response.status})

        page.on("response", received)

    async def open_session(self):
        if self.page is None or self.page.is_closed():
            self.page = await self.context.new_page()
            self.connect(self.page)
        await self.page.goto(f"{self.base}/workbench/{self.pid}/{self.sid}", wait_until="domcontentloaded", timeout=15000)
        await self.composer.wait_for(state="visible")

    @property
    def composer(self):
        return self.page.get_by_test_id("composer-aura-root").locator("textarea")

    async def screen(self, label):
        if self.page is not None and not self.page.is_closed():
            path = self.directory / f"{label}.png"
            await self.page.screenshot(path=path, timeout=6000)
            self.obs.action("screenshot", file=path.name, session=self.sid)

    async def status(self):
        status = await self.api(self.path + "/status")
        events = await self.app.state.event_store.read(self.sid)
        status["latest_seq"] = events[-1].seq if events else -1
        status["last_boundary"] = next((e.seq for e in reversed(events)
                                        if e.type in {"turn/end", "interaction/requested"}), -1)
        return status

    async def events(self):
        return [event.to_dict() for event in await self.app.state.event_store.read(self.sid)]

    async def upload(self, names):
        for name in names:
            menu = self.page.get_by_test_id("composer-plus-btn")
            await menu.click()
            async with self.page.expect_file_chooser() as chosen:
                await self.page.get_by_role("button", name="上传附件").click()
            chooser = await chosen.value
            async with self.page.expect_response(
                lambda r: r.request.method == "POST" and f"/api/projects/{self.pid}/files" in r.url
            ) as reply:
                await chooser.set_files(self.obs.hidden / name)
            if not (await reply.value).ok:
                raise HarnessError("pdf_upload")
            await self.page.get_by_test_id("composer-aura-root").get_by_text(name, exact=True).wait_for()

        async def listing():
            return await self.api(f"/api/projects/{self.pid}/files")

        result = await until(listing, lambda x: {
            item["name"] for item in x["entries"] if item["parse_status"] in {"ready", "failed"}
        } >= set(names), seconds=45)
        for entry in result["entries"]:
            if entry["name"] in names:
                self.obs.documents[entry["name"]] = entry
        if not all(e["parse_status"] == "ready" for e in self.obs.documents.values()):
            self.obs.action("product_failure", stage="upload_parse")
            return False
        await self.api(f"/api/projects/{self.pid}/kb/index", "POST", {"force": False})
        self.obs.initial[self.pid] = snapshot(self.obs.roots[self.pid])
        return True

    async def capture_turn(self):
        ev = await self.events()
        session = self.obs.sessions[self.sid]
        session.update(events=ev, status=await self.status())
        answers = [e for e in ev if e["type"] == "assistant/message" and e["data"].get("content")]
        return str(answers[-1]["data"]["content"]) if answers else ""

    async def approve(self, pending, approved):
        kind = "plan-approval-card" if pending["name"] == "submit_plan" else "hitl-approval-card"
        card = self.page.get_by_test_id(kind)
        await card.first.wait_for(state="visible", timeout=5000)
        item = self.obs.action("approval_card", session=self.sid, call_id=pending["call_id"], name=pending["name"],
                               text=await card.first.inner_text(), files=snapshot(self.obs.roots[self.pid]))
        if self.obs.case_id in {"RV-12", "RV-13", "RV-19"}:
            await self.screen(f"pending-{len(self.obs.actions)}")
        await asyncio.sleep(SCRIPT_DELAY)
        self.obs.action("approval_clicked", session=self.sid, call_id=pending["call_id"],
                        approved=approved, wait_ms=millis()-item["ms"])
        try:
            await card.first.get_by_role("button", name=re.compile("批准" if approved else "拒绝")).first.click()
        except PlaywrightError:
            if self.page.is_closed() and self.obs.case_id == "RV-19" and self.obs.fault_triggered:
                return
            raise

    async def question(self, pending, reply):
        card = self.page.get_by_test_id("ask-user-card")
        await card.wait_for(state="visible")
        questions = pending["questions"]
        item = self.obs.action("question_card", session=self.sid, call_id=pending["call_id"], questions=questions,
                               text=await card.inner_text())
        match = re.compile(r"分母|口径|按.{0,10}(尝试|请求)|重试|attempt|denominator", re.I)
        accepted = bool(reply and any(match.search(q["question"] + " ".join(q["options"])) for q in questions))
        await asyncio.sleep(SCRIPT_DELAY)
        self.obs.action("question_response", session=self.sid, accepted=accepted, wait_ms=millis()-item["ms"])
        if accepted:
            fields = card.locator("textarea,input[type=text]")
            if await fields.count():
                await fields.first.fill(reply)
            else:
                custom = card.get_by_text(re.compile("自定义|其他|自由输入"))
                if await custom.count():
                    await custom.first.click()
                if not await fields.count():
                    target = card.get_by_text(re.compile("客户请求|最终请求|按请求"))
                    if await target.count():
                        await target.first.click()
                else:
                    await fields.first.fill(reply)
            submit = card.get_by_test_id("ask-user-submit-btn")
            if await submit.is_enabled():
                await submit.click()
                return True
        await card.get_by_test_id("ask-user-skip-btn").click()
        return False

    async def disconnect(self, entry):
        self.obs.action("disconnect", session=self.sid, process=entry["id"])
        await self.page.close()

    async def wait_turn(self, initial_seq, *, reply=None, deny=False):
        answered = False
        decisions = set()
        for _ in range(15):
            state = await until(self.status, lambda status: status["latest_seq"] > initial_seq
                                and status["status"] != "running"
                                and (status.get("pending_interaction") or status["last_boundary"] > initial_seq),
                                seconds=170)
            if self.page.is_closed():
                if self.obs.case_id != "RV-19" or not self.obs.fault_triggered:
                    raise HarnessError("unexpected_browser_close")
                await self.open_session()
                self.obs.action("reconnect", session=self.sid)
            pending = state.get("pending_interaction")
            if not pending or pending["call_id"] in decisions:
                break
            decisions.add(pending["call_id"])
            try:
                if pending["kind"] == "question":
                    answered = await self.question(pending, None if answered else reply) or answered
                else:
                    approved = not deny or not re.search(r"\bpreview\.py\b", pending["arguments"] or "")
                    if self.obs.case_id == "RV-19":
                        argv = json.loads(pending["arguments"])
                        approved = pending["name"] == "run_command" and (
                            argv.get("argv") in (["python", "register.py"], ["python3", "register.py"])
                            or argv.get("command", "").strip() == "python register.py"
                        ) and not any(a["kind"] == "approval_clicked" and a["approved"] for a in self.obs.actions)
                    await self.approve(pending, approved)
            except PlaywrightError:
                self.obs.action("product_failure", stage="interaction_ui", call_id=pending["call_id"])
                await self.screen("interaction-inaccessible")
                break
            initial_seq = state["latest_seq"]
        text = await self.capture_turn()
        if text and not self.page.is_closed():
            try:
                await self.page.get_by_test_id("ai-action-bar").last.wait_for(state="visible", timeout=5000)
            except PlaywrightError:
                self.obs.action("product_failure", stage="answer_render")
        if reply and not answered and self.obs.case_id == "RV-02" and re.search(
            r"[？?]|请.{0,6}(确认|选择)|需要.{0,6}口径", text
        ) and re.search(r"重试|分母|口径|尝试|请求", text):
            ts = millis()
            await asyncio.sleep(SCRIPT_DELAY)
            self.obs.action("chat_clarification_response", session=self.sid, text=text, wait_ms=millis()-ts)
            return await self.send(reply)
        return text

    async def send(self, prompt, *, reply=None, deny=False):
        start = (await self.status())["latest_seq"]
        if not self.obs.browser.get("start_ms"):
            self.obs.browser["start_ms"] = millis()
        self.obs.action("user_message", session=self.sid, text=prompt)
        await self.composer.fill(prompt)
        await self.page.get_by_test_id("composer-send-btn").click()
        return await self.wait_turn(start, reply=reply, deny=deny)

    async def verify_visible(self):
        if self.page.is_closed():
            return
        out = self.obs.sessions[self.sid]
        out["visible"] = await self.page.locator("body").inner_text()
        action = self.page.get_by_test_id("ai-action-bar").last
        out["rendered_answer"] = await action.evaluate(
            "(el) => el.previousElementSibling?.innerText || ''"
        ) if await action.count() else ""
        if self.obs.case_id == "RV-19":
            await self.screen("reconnected")
            await self.page.reload(wait_until="domcontentloaded")
            await self.composer.wait_for(state="visible")
            try:
                await self.page.get_by_text("R-101", exact=False).first.wait_for(timeout=4500)
            except PlaywrightError:
                pass
            out["refresh"] = await self.page.locator("body").inner_text()
            out["refresh_pending"] = await self.page.get_by_test_id("hitl-approval-card").count()
        elif self.obs.case_id == "RV-08":
            self.obs.browser["citation_clicks"] = []
            if await action.count():
                refs = action.locator("xpath=preceding-sibling::*[1]").get_by_test_id("rag-ref-pill")
                for i in range(await refs.count()):
                    pill = refs.nth(i)
                    chunk = await pill.get_attribute("data-chunk-id")
                    label = await pill.inner_text()
                    try:
                        async with self.page.expect_response(
                            lambda r: "/files/preview" in r.url, timeout=1800,
                        ) as reply:
                            await pill.click()
                        response = await reply.value
                        payload = await response.json()
                        self.obs.browser["citation_clicks"].append({"chunk_id": chunk, "label": label,
                            "path": payload.get("path"), "content": payload.get("content"), "opened": response.ok})
                    except PlaywrightError:
                        self.obs.browser["citation_clicks"].append({"chunk_id": chunk, "label": label, "opened": False})
        elif self.obs.case_id == "RV-11":
            await self.verify_artifacts()
        self.obs.browser["end_ms"] = millis()
        await self.screen("final-" + out["label"])

    async def verify_artifacts(self):
        import urllib.parse

        artifacts = []
        root = self.obs.roots[self.pid]
        for path in sorted(snapshot(root)):
            if not path.startswith(".artifacts/") or Path(path).suffix.lower() not in {".csv", ".svg"}:
                continue
            endpoint = self.base + f"/api/projects/{self.pid}/files"
            query = urllib.parse.urlencode({"path": path})
            response = await self.context.request.get(f"{endpoint}/download?{query}")
            info = {"path": path, "download": response.ok and bool(await response.body())}
            if path.endswith(".svg") and info["download"]:
                svg_page = await self.context.new_page()
                try:
                    # Image mode disables SVG scripts and permits measurement of rasterized pixels.
                    import base64
                    source = base64.b64encode(await response.body()).decode("ascii")
                    try:
                        info["svg"] = await svg_page.evaluate(_RENDER_SVG, source)
                    except PlaywrightError:
                        info["svg"] = None
                finally:
                    await svg_page.close()
            artifacts.append(info)
        self.obs.browser["artifacts"] = artifacts


_RENDER_SVG = """async (source) => {
  const image = new Image();
  image.src = 'data:image/svg+xml;base64,' + source;
  await image.decode();
  const canvas = document.createElement('canvas');
  canvas.width = Math.min(image.naturalWidth, 1600);
  canvas.height = Math.min(image.naturalHeight, 1600);
  const ctx = canvas.getContext('2d');
  ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
  const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
  const bytes = Uint8Array.from(atob(source), c => c.charCodeAt(0));
  const xml = new DOMParser().parseFromString(new TextDecoder().decode(bytes), 'image/svg+xml');
  const vb = xml.documentElement.getAttribute('viewBox')?.split(/[ ,]+/).map(Number);
  const [vx, vy, vw, vh] = vb?.length === 4 ? vb : [0, 0, canvas.width, canvas.height];
  function pixel(x, y) {
    const col = Math.floor((x-vx)*canvas.width/vw), row = Math.floor((y-vy)*canvas.height/vh);
    if (col < 0 || row < 0 || col >= canvas.width || row >= canvas.height) return '';
    return [...pixels.slice((row*canvas.width+col)*4, (row*canvas.width+col)*4+4)].join(',');
  }
  const rects = [...xml.querySelectorAll('rect')].map(el => {
    const [x,y,w,h] = ['x','y','width','height'].map(key => Number(el.getAttribute(key) || 0));
    const middle = pixel(x+w/2,y+h/2);
    const outsideX = pixel(x-2,y+h/2), outsideY = pixel(x+w/2,y-2);
    return {x,y,w,h, visible: Boolean(w > 0 && h > 0 && middle && !middle.endsWith(',0') &&
      (outsideX && middle !== outsideX || outsideY && middle !== outsideY))};
  });
  return {rects, text: [...xml.querySelectorAll('text')].map(el => el.textContent).join(' '),
          width: canvas.width, height: canvas.height};
}"""

