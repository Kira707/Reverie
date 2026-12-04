"""Browser driver for synthetic users of the production workbench."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from playwright.async_api import TimeoutError as BrowserTimeout

from eval.experience_ui_fixture import SEED, SHORT_REPLY
from eval.experience_ui_probes import CONTROL, VIEWPORTS, reconcile_network


IDS = re.compile(r"\b(?:[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}|[0-9a-f]{32})\b", re.I)
PROJECT_INPUT = "例如：产品架构设计"
PREVIEW = '[data-testid=right-sidebar]'


def route_path(url):
    return IDS.sub("{id}", urlsplit(url).path)


class Bench:
    def __init__(self, browser, app, base, uploads, output, case):
        self.browser, self.app, self.base = browser, app, base
        self.uploads, self.output, self.case = uploads, output, case
        self.page = self.context = None
        self.username, self.password = "observatory", uuid.uuid4().hex
        self.entries = []
        self.station, self.scheme = "A", "L"
        self.step = "setup"
        self.injecting = False
        self.authenticated = False
        self.closing = False
        self.reloading = False
        self.started = time.monotonic()

    def entry(self, kind, **kw):
        self.entries.append({"kind": kind, "ms": round((time.monotonic() - self.started) * 1000),
                             "step": self.step, **kw})

    @asynccontextmanager
    async def open(self):
        context = await self.browser.new_context(
            viewport=dict(zip(("width", "height"), VIEWPORTS["A"], strict=True)),
            locale="zh-CN", device_scale_factor=1, color_scheme="light", service_workers="block",
        )
        self.context = context
        context.set_default_timeout(10000)
        self.station, self.scheme, self.authenticated = "A", "L", False

        async def offline(route):
            self.entry("blocked_external", host=urlsplit(route.request.url).hostname,
                       resource=route.request.resource_type)
            if urlsplit(route.request.url).hostname in {"fonts.googleapis.com", "fonts.gstatic.com"}:
                await route.fulfill(status=200, content_type="text/css", body="")
            else:
                await route.abort()

        def response(reply):
            if not reply.url.startswith(self.base + "/"):
                return
            path = route_path(reply.url)
            method = reply.request.method
            if reply.status >= 400:
                self.entry("http", path=path, method=method, status=reply.status,
                           injected=self.injecting and reply.status == 503,
                           anonymous=not self.authenticated)
            if reply.status >= 200 and reply.status < 400 and path in ("/api/auth/login", "/api/auth/register"):
                self.authenticated = True
            if path.startswith("/api/") and (method != "GET" or "/raw" in path):
                self.entry("response", path=path, method=method, status=reply.status)

        def failed(request):
            if request.url.startswith(self.base + "/"):
                failure = request.failure or ""
                self.entry("request_failed", path=route_path(request.url), method=request.method,
                           resource=request.resource_type,
                           teardown=self.closing,
                           reload=self.reloading,
                           reason=next((reason for reason in ("Frame load interrupted", "cancelled", "aborted",
                                       "ERR_ABORTED", "ERR_CONNECTION_REFUSED") if reason in failure), "other"))

        def console(message):
            if message.type not in {"error", "warning"}:
                return
            content = message.text
            is_resource = bool(re.search("Failed to load resource|status code", content, re.I))
            status = re.search(r"\b[45]\d\d\b", content) if is_resource else None
            url = message.location.get("url", "")
            self.entry("console_error" if message.type == "error" else "warning",
                       path=route_path(url) if url.startswith(self.base + "/") else None,
                       status=int(status[0]) if status else None, resource_error=is_resource,
                       signature="resource" if is_resource else "preload" if "preload" in content else "application")

        await context.route(lambda url: url.startswith(("http:", "https:")) and
                            not url.startswith(self.base + "/"), offline)
        context.on("request", lambda request: self.entry("request", method=request.method,
                   path=route_path(request.url)) if request.url.startswith(self.base + "/api/") else None)
        context.on("response", response)
        context.on("requestfailed", failed)
        context.on("console", console)
        page = self.page = await context.new_page()
        page.on("pageerror", lambda error: self.entry("page_error", name=error.name))
        await page.add_init_script("""(() => {
          document.addEventListener('click', e => {
            const button = e.target.closest('button');
            if (button?.dataset.testid === 'composer-stop-btn') {
              window.uiStopClick = performance.now();
              const sample = () => {
                if (document.querySelector('[data-testid=composer-send-btn]')?.getClientRects().length) {
                  window.uiSendRestored = performance.now() - window.uiStopClick;
                } else requestAnimationFrame(sample);
              };
              requestAnimationFrame(sample);
            }
          }, true);
        })()""")
        try:
            await page.goto(self.base + "/", wait_until="domcontentloaded")
            await page.bring_to_front()
            yield self
        finally:
            self.closing = True
            try:
                await context.close()
            finally:
                self.closing = False

    def t(self, name):
        return self.page.get_by_test_id(name)

    def button(self, name, scope=None):
        return (scope if scope is not None else self.page).get_by_role("button", name=name, exact=isinstance(name, str))

    @property
    def composer(self):
        return self.t("composer-aura-root").locator("textarea").first

    @property
    def session_id(self):
        return self.page.url.split("/")[-1]

    @property
    def project_id(self):
        return self.page.url.split("/")[-2]

    async def register(self):
        await self.button("注册").click()
        await self.page.get_by_placeholder("alice", exact=True).fill(self.username)
        await self.page.get_by_placeholder("alice@example.com").fill("observatory@example.test")
        await self.page.locator('input[type=password]').fill(self.password)
        await self.authenticate("register")
        await self.composer.wait_for()

    async def login(self):
        await self.page.get_by_placeholder("请输入用户名或邮箱").fill(self.username)
        await self.page.locator('input[type=password]').fill(self.password)
        await self.authenticate("login")
        await self.composer.wait_for()

    async def authenticate(self, verb):
        endpoint = "/api/auth/" + verb
        try:
            async with self.page.expect_request(lambda req: req.url.endswith(endpoint) and
                                                req.method == "POST", timeout=2500):
                await self.page.locator('input[type=password]').press("Enter")
        except BrowserTimeout:
            # WebKit can lose a native key action during activation. Never repeat a real request.
            if not self.requests(endpoint + "$", method="POST", kind="request"):
                await self.page.locator("form button[type=submit]").press("Enter")
        await self.every(self.t("welcome-view").is_visible, seconds=18)

    async def api(self, path):
        response = await self.context.request.get(self.base + path)
        if not response.ok:
            raise RuntimeError(f"verification GET returned {response.status} at {route_path(path)}")
        return await response.json()

    async def events(self, session=None):
        return await self.app.state.event_store.read(session or self.session_id)

    def project(self, name):
        return self.page.locator('[data-testid^="project-group-"]').filter(
            has=self.page.get_by_text(name, exact=True),
        )

    async def project_dialog(self):
        await self.t("sidebar-new-project-btn").click()
        return self.page.get_by_placeholder(PROJECT_INPUT)

    async def new_project(self, name):
        field = await self.project_dialog()
        await field.fill(name)
        await self.button("创建").click()
        row = self.project(name)
        await row.wait_for()
        return row

    async def new_session(self, row):
        previous = self.page.url
        await row.hover()
        await self.button("在项目中新建会话", row).click()
        await self.page.wait_for_url(lambda url: url != previous and bool(re.search(
            r"/workbench/[\w-]+/[\w-]+$", url)))
        await self.composer.wait_for()

    async def setup(self, *, sample=False, name="观测站"):
        await self.register()
        await self.new_session(await self.new_project(name))
        await self.right()
        if sample:
            await self.send(SEED)
            await self.file("sample.py").wait_for()

    async def right(self):
        expand = self.t("header-expand-right-btn")
        await self.settle()
        if await expand.is_visible():
            await expand.click()
        launcher = self.t("launcher-card-workspace")
        if await launcher.is_visible():
            await launcher.click()
        await self.t("workspace-file-tree").wait_for()
        await self.settle()

    def file(self, name):
        return self.t("file-tree-node-" + name)

    async def upload(self, name, *, attachment=False):
        if attachment:
            await self.t("composer-plus-btn").click()
        start = self.button("上传附件") if attachment else self.t("workspace-upload-btn")
        async with self.page.expect_file_chooser() as event:
            await start.click()
        chooser = await event.value
        async with self.page.expect_response(lambda r: r.request.method == "POST"
                                             and urlsplit(r.url).path.endswith("/files")) as done:
            await chooser.set_files(self.uploads / name)
        return (await done.value).status

    async def settle(self):
        await self.page.evaluate("""async () => {
          await document.fonts.ready;
          await Promise.all(document.getAnimations().filter(a => a.effect?.getTiming().iterations !== Infinity)
            .map(a => a.finished.catch(() => {})));
          await new Promise(requestAnimationFrame);
        }""")

    async def resize(self, station):
        self.station = station
        await self.page.set_viewport_size(dict(zip(("width", "height"), VIEWPORTS[station], strict=True)))
        await self.settle()

    async def reload(self):
        self.reloading = True
        try:
            await self.page.reload(wait_until="domcontentloaded")
        finally:
            self.reloading = False

    async def theme(self, scheme):
        name = {"D": "dark", "L": "light"}[scheme]
        await self.t("sidebar-settings-btn").click()
        modal = self.t("system-settings-modal")
        await self.t("settings-nav-general").click()
        await self.t(f"theme-option-{name}").click()
        await self.button("关闭设置", modal).click()
        await self.page.wait_for_function("(theme) => document.documentElement.dataset.theme === theme", arg=name)
        self.scheme = scheme
        await self.settle()

    async def shot(self, label, *, live=False, clip=None):
        if not live:
            await self.settle()
        path = f"screenshots/{self.case.case_id}-{self.station}-{self.scheme}-{label}.png"
        output = self.output / path
        output.parent.mkdir(parents=True, exist_ok=True)
        image = await self.page.screenshot(path=output, clip=clip, timeout=6000,
                                           animations="allow", caret="hide")
        self.case.screenshots.append(path)
        return image

    async def control(self, locator, pane="main"):
        return await locator.evaluate(CONTROL, pane) if await locator.count() else None

    async def send(self, prompt=None, *, finish=True, keyboard=False):
        answer = self.page.get_by_text(SHORT_REPLY, exact=True)
        previous = await answer.count() if finish else 0
        if prompt is not None:
            await self.composer.fill(prompt)
        if keyboard:
            await self.composer.press("Enter")
        else:
            await self.t("composer-send-btn").click()
        if finish:
            await answer.nth(previous).wait_for(timeout=16000)
            await self.t("composer-send-btn").wait_for()

    async def preview(self, needle, *, timeout=9000):
        await self.page.locator(PREVIEW).get_by_text(needle, exact=False).last.wait_for(timeout=timeout)

    async def file_text(self, name):
        from backend.reverie_runtime.sandbox.workspace import contained_path

        root = self.app.state.project_service.workspace_path(uuid.UUID(self.project_id))
        target = contained_path(root, name)
        return target.read_text(encoding="utf-8") if target.is_file() else None

    async def every(self, predicate, *, seconds=7, interval=0.05):
        async with asyncio.timeout(seconds):
            while not (result := await predicate()):
                await asyncio.sleep(interval)
            return result

    def requests(self, expr, *, method=None, kind="response", after=0):
        return [row for row in self.entries[after:] if row["kind"] == kind
                and re.search(expr, row.get("path", "")) and (method is None or row.get("method") == method)]

    def network(self):
        return reconcile_network(self.entries)
