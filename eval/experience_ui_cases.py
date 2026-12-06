"""The 18 desktop tasks in docs/design/exp-benchmark-ui-blind-spec.md."""

from __future__ import annotations

import asyncio
import base64
import re
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import TimeoutError as BrowserTimeout

from eval.experience_ui_browser import PREVIEW, PROJECT_INPUT
from eval.experience_ui_fixture import (
    ASK, CHILD, CHILD_REPLY, CHILD_TASK, EDIT, LONG, LONG_NAME, MD_MARKER, PARALLEL, PLAN,
    QUESTION, REF_MD, REF_TXT, SHORT, SHORT_REPLY, WRITE,
)
from eval.experience_ui_probes import (
    AXE_TAGS, HOT_TARGETS, OVERFLOW, TABLE, axe_summary, focus_passes, hot_target, layout_passes,
    reconcile_network, table_passes, timing,
)


def results(b):
    return b.case.check, b.case.measurements


def tool(b, name):
    return b.page.locator(f'[data-testid=tool-call-card][data-tool-name={name}]').last


async def confirm_mutations(b):
    await b.t("approval-mode-switcher").click()
    await b.t("approval-option-confirm_mutations").click()


async def index_workspace(b):
    if not await b.t("workspace-kb-panel").is_visible():
        await b.t("workspace-kb-btn").click()
    async with b.page.expect_response(lambda r: r.request.method == "POST" and "/kb/index" in r.url,
                                      timeout=20000) as response:
        await b.t("kb-sync-incremental-btn").click()
    await b.t("kb-sync-incremental-btn").wait_for()
    panel = b.t("workspace-kb-panel")
    await panel.get_by_text(re.compile(r"[1-9]\d* 文档 · [1-9]\d* 切片")).wait_for(timeout=10000)
    return (await response.value).status, list(map(int, re.search(
        r"(\d+) 文档 · (\d+) 切片", await panel.inner_text()).groups()))


async def ui01(b, _):
    from sqlalchemy import func, select
    from backend.models import User

    check, m = results(b)
    b.step = "注册、欢迎页和空右栏"
    await b.register()
    default = b.project("默认文件夹")
    await default.wait_for()
    async with b.app.state.db.session_factory() as db:
        m["users"] = await db.scalar(select(func.count()).select_from(User))
    check("一次注册产生一个账号", m["users"] == len(b.requests("/register$", method="POST")) == 1)
    scenario = b.t("welcome-example-card")
    check("欢迎页任务框可用且场景可操作", await b.composer.is_editable()
          and await scenario.count() > 0 and await scenario.first.is_enabled())
    await b.shot("welcome")
    await b.t("header-expand-right-btn").click()
    await b.t("right-sidebar").wait_for()
    await b.shot("right-open")
    pane = b.t("right-sidebar")
    instructions = await pane.inner_text()
    m["right_panel_text"] = instructions[:200]
    check("空右栏一次点击可达且有指引", bool(re.search("选|工作区|上传|拖", instructions)))
    check("无用户文件时根目录上传直接可达",
          layout_passes(await b.control(b.page.get_by_title("上传至根目录"), PREVIEW)))
    b.step = "全新上下文登录"
    async with b.open():
        await b.login()
        projects = await b.api("/api/projects/tree")
        saved = any(row["name"] == "默认文件夹" for row in projects["projects"])
        if saved:
            await b.every(b.project("默认文件夹").is_visible)
        m["relogin"] = {"default_in_api": saved, "default_visible": await b.project("默认文件夹").is_visible(),
                        "login_posts": len(b.requests("/login$", method="POST"))}
        check("重新登录后默认项目保留", saved and m["relogin"]["default_visible"] and m["relogin"]["login_posts"] == 1)
    visible = "可见" if m["relogin"]["default_visible"] else "未显示"
    m["headline"] = f"{m['users']} 个账号，右栏 1 点击，重新登录后默认项目{visible}"


async def axe_scan(b, path):
    await b.page.add_script_tag(path=path)
    return await b.page.evaluate("""async tags => {
      const report = await axe.run(document, {runOnly: {type:'tag',values:tags}});
      const pick = rule => ({id:rule.id, impact:rule.impact, nodes:rule.nodes.map(node => ({
        target:node.target, impact:node.impact,
        checks:[...node.any,...node.all,...node.none].map(check => ({
          id:check.id, ratio:check.data?.contrastRatio ?? null,
          expected:check.data?.expectedContrastRatio ?? null,
          fg:check.data?.fgColor ?? null, bg:check.data?.bgColor ?? null,
          font_size:check.data?.fontSize ?? null,
          target_size:check.data?.targetSize ?? null,
        })),
      }))});
      return {version:axe.version, violations:report.violations.map(pick), incomplete:report.incomplete.map(pick)};
    }""", AXE_TAGS)


async def ui02(b, args):
    check, m = results(b)
    b.step = "工具结果、样本与双主题布局"
    await b.setup(sample=True)
    await b.send(PARALLEL)
    await b.file("sample.py").click()
    await b.preview("value")
    m["layout"], m["axe"], m["axe_summary"] = {}, {}, {}
    controls = {"draft": b.composer, "send": b.t("composer-send-btn"), "approval": b.t("approval-mode-switcher")}
    for scheme in ("L", "D"):
        await b.resize("A")
        await b.theme(scheme)
        await b.t("composer-plus-btn").click()
        opened = await b.t("composer-plus-menu").is_visible()
        await b.t("center-slim-header").click(position={"x": 150, "y": 18})
        check("临时弹层可收回", opened and not await b.t("composer-plus-menu").is_visible())
        await b.composer.fill("改造前布局回放草稿")
        for station in ("A", "B", "C"):
            b.step = f"{station}/{scheme} 草稿几何"
            await b.resize(station)
            key = station + "/" + scheme
            row = {"theme": await b.page.locator("html").get_attribute("data-theme"),
                   "document": await b.page.evaluate(OVERFLOW)}
            row.update({name: await b.control(el) for name, el in controls.items()})
            m["layout"][key] = row
            check("六格文档横向溢出 ≤1 px", row["document"]["overflow_px"] <= 1)
            for name, label in (("draft", "草稿"), ("send", "发送"), ("approval", "审批策略")):
                check(f"六格{label}位于中栏且中心命中", layout_passes(row[name]))
            await b.shot("draft")
            if station == "C":
                await b.shot("draft-hit-evidence")
            if station == "A":
                if args.axe_path.is_file():
                    scan = await axe_scan(b, args.axe_path)
                    m["axe"][scheme] = scan
                    m["axe_summary"][scheme] = axe_summary(scan)
                    check("axe-core 固定版本", scan["version"] == "4.10.3")
                    check("双主题 axe 确定违规为零", not scan["violations"])
                    check("双主题 axe 待复核节点", True if not scan["incomplete"] else None)
                else:
                    check("双主题 axe 确定违规为零", None)
                    b.case.gaps.append("缺少本地 axe-core 4.10.3")
                await b.t("approval-mode-switcher").click()
                picker = b.t("approval-mode-popover")
                options = await picker.get_by_role("button").evaluate_all("""els => els.map(el => ({
                   text:el.innerText, checked:!!el.querySelector('.lucide-check'),
                   background:getComputedStyle(el).backgroundColor, disabled:el.disabled
                }))""")
                await b.shot("approval-options")
                await b.t("center-slim-header").click(position={"x": 150, "y": 18})
                send = b.t("composer-send-btn")
                read_style = """el => ({
                  disabled:el.disabled, name:el.getAttribute('aria-label') || el.title,
                  fg:getComputedStyle(el).color, bg:getComputedStyle(el).backgroundColor,
                })"""
                enabled = await send.evaluate(read_style)
                await b.composer.fill("")
                await b.settle()
                disabled = await send.evaluate(read_style)
                row["control_states"] = {"approval": options, "enabled": enabled, "disabled": disabled}
                check("选择、可用和禁用有文字或图标反馈",
                      len(options) >= 3 and sum(opt["checked"] for opt in options) == 1
                      and all(opt["text"] and not opt["disabled"] for opt in options)
                      and not enabled["disabled"] and disabled["disabled"] and bool(disabled["name"])
                      and (enabled["fg"], enabled["bg"]) != (disabled["fg"], disabled["bg"]))
                await b.composer.fill("改造前布局回放草稿")
        b.step = f"{scheme} 长回复的停止按钮"
        await b.resize("A")
        await b.send(LONG, finish=False)
        await b.t("composer-stop-btn").wait_for()
        for station in ("A", "B", "C"):
            await b.resize(station)
            row = m["layout"][station + "/" + scheme]
            row["stop"] = await b.control(b.t("composer-stop-btn"))
            check("六格停止按钮位于中栏且中心命中", layout_passes(row["stop"]))
            await b.shot("generating", live=True)
        await b.resize("A")
        await b.t("composer-stop-btn").click()
        await b.t("composer-send-btn").wait_for()
    sends = [m["layout"][f"C/{scheme}"]["send"] for scheme in ("L", "D")]
    m["headline"] = (f"C 中栏 {sends[0]['pane_width']:.0f} px，发送中心命中 "
                     f"{sum(el['center_hit'] for el in sends)}/2；文档溢出最大 "
                     f"{max(r['document']['overflow_px'] for r in m['layout'].values())} px")


async def ui03(b, _):
    check, m = results(b)
    b.step = "创建项目与定向新会话"
    await b.register()
    old = b.project("默认文件夹")
    await b.new_session(old)
    old_session = b.session_id
    await b.send("另一项目的独立首句")
    new = await b.new_project("观测站")
    await new.hover()
    await b.shot("project-hover")
    await b.new_session(new)
    sid, pid = b.session_id, b.project_id
    await b.right()
    prompt = "观测站的独立首句"
    await b.send(prompt)
    tree = await b.api("/api/projects/tree")
    m["clicks"] = {"project": 2, "session": 1, "session_hover": 1}
    check("两点击建项目，一悬停一点击定向建会话", new is not None and sid != old_session)
    scope = next((row for row in tree["projects"] if row["name"] == "观测站"), None)
    bubble = b.t("user-message-bubble").filter(has_text=prompt)
    await b.every(bubble.first.is_visible)
    m["ownership"] = {
        "initial_route_matches_project": bool(scope and scope["id"] == pid),
        "sent_route_matches_project": bool(scope and scope["id"] == b.project_id),
        "session_in_project": bool(scope and any(row["id"] == sid for row in scope["sessions"])),
        "matching_bubbles": await bubble.count(),
        "matching_user_events": sum(ev.type == "user/message" and ev.data.get("content") == prompt
                                    for ev in await b.events(sid)),
    }
    check("项目、路径与输入归属一致",
          m["ownership"]["initial_route_matches_project"] and m["ownership"]["sent_route_matches_project"]
          and m["ownership"]["session_in_project"]
          and m["ownership"]["matching_bubbles"] == m["ownership"]["matching_user_events"] == 1)
    await b.shot("two-projects")
    b.step = "生成可分页历史"
    for turn in range(1, 41):
        if len(await b.events()) > 205:
            break
        await b.send(f"观测站回放历史 {turn:02}")
    m["committed_events"] = len(await b.events())
    b.step = "切换会话与加载历史"
    await b.t(f"session-item-{old_session}").click()
    await b.page.wait_for_url(f"**/{old_session}")
    prior_prompt = b.t("user-message-bubble").filter(has_text="另一项目的独立首句")
    await prior_prompt.wait_for()
    check("项目切换显示对应首句", await prior_prompt.is_visible())
    await b.t(f"session-item-{sid}").click()
    await b.page.wait_for_url(f"**/{sid}")
    m["clicks"]["return"] = 1
    check("两点击内返回原有会话", b.project_id == pid)
    await b.reload()
    history = b.button("加载更早历史消息")
    await history.wait_for()
    # Capture the actual older-page response, then check the already-visible and earlier messages.
    async with b.page.expect_response(lambda r: "/events/page" in r.url and "before=" in r.url) as older:
        await history.click()
    payload = await (await older.value).json()
    first = b.t("user-message-bubble").filter(has_text="观测站的独立首句")
    await first.wait_for()
    current = await b.t("user-message-bubble").all_inner_texts()
    m["history"] = {"loaded_events": len(payload["events"]), "bubbles": len(current),
                    "unique_bubbles": len(set(current))}
    check("加载历史后已有消息无重复", len(current) == len(set(current)) and bool(payload["events"]))
    rail = b.t("navigator-rail").get_by_role("button", name="跳转到第 1 轮提问")
    await rail.click()
    async def jump_visible():
        return await first.is_visible() and await first.evaluate("""el => {
            const r=el.getBoundingClientRect(), scroll=el.closest('[data-chat-scroll]').getBoundingClientRect();
            return r.bottom>scroll.top && r.top<scroll.bottom;
        }""")
    try:
        await b.every(jump_visible, seconds=2)
        jumped = True
    except TimeoutError:
        jumped = False
    check("早期轮次可跳转", jumped)
    m["history"]["first_turn_in_view"] = jumped
    await b.shot("history-loaded")
    route = "初始路径与目标项目一致" if m["ownership"]["initial_route_matches_project"] else "初始 URL 项目段错位"
    m["headline"] = f"{route}；创建 / 定向新会话 / 返回为 2 / 1 / 1 点击；历史补载 {len(payload['events'])} 个事件"


async def ui04(b, _):
    check, m = results(b)
    b.step = "上传 PDF 和双分页"
    await b.setup()
    name = "calibration.pdf"
    status = await b.upload(name, attachment=True)
    attachment = b.t("composer-aura-root").get_by_text(name, exact=True)
    await attachment.first.wait_for()
    m["upload"] = {"status": status, "clicks": 2, "same_name": await attachment.count()}
    check("附件选择两点击且同名附件只有一个", 200 <= status < 300 and await attachment.count() == 1)
    await b.shot("attached")
    listing_path = f"/api/projects/{b.project_id}/files"

    async def finished_parsing():
        listing = await b.api(listing_path)
        return next((row["parse_status"] for row in listing["entries"] if row["name"] == name
                     and row["parse_status"] in {"ready", "failed"}), None)

    m["parse_status"] = await b.every(finished_parsing, seconds=45, interval=0.3)
    await b.file(name).click()
    await b.t("pdf-native-iframe").wait_for()
    await b.shot("pdf-original")
    m["iframe_requests"] = (b.requests("/files/raw", kind="response")
                            + b.requests("/files/raw", kind="request_failed"))
    link = b.page.get_by_title("下载原件 PDF")
    href = await link.get_attribute("href")
    from urllib.parse import urljoin
    original = await b.context.request.get(urljoin(b.base, href))
    m["download"] = {"status": original.status, "pdf_header": (await original.body()).startswith(b"%PDF-")}
    check("原件成功加载或有可用替代入口", await link.is_visible() and
          m["download"]["pdf_header"] and original.ok)
    await b.t("pdf-mode-markdown-btn").press("Enter")
    m["parsed_tab_input"] = "keyboard Enter"
    await b.every(b.t("pdf-parsed-markdown-view").is_visible, seconds=8)
    parsed = b.t("pdf-parsed-markdown-view").get_by_text("PX-472", exact=False)
    if m["parse_status"] == "ready":
        try:
            await b.every(parsed.is_visible, seconds=4)
        except TimeoutError:
            m["parsed_view_text"] = await b.t("pdf-parsed-markdown-view").all_inner_texts()
    check("解析正文含 PX-472", m["parse_status"] == "ready" and await parsed.is_visible())
    await b.shot("pdf-parsed")
    b.step = "上传 Markdown 与增量索引"
    m["markdown_upload_status"] = await b.upload("nebula.md")
    m["index_status"], (docs, chunks) = await index_workspace(b)
    m["index"] = {"docs": docs, "chunks": chunks}
    check("索引完成后文档与切片计数可见且大于零", docs > 0 and chunks > 0)
    await b.shot("indexed")
    marker = "命中" if b.case.checks["解析正文含 PX-472"] else "缺少"
    m["headline"] = (f"附件 {m['upload']['same_name']} 个，解析{marker} PX-472，"
                     f"索引 {docs} 文档 / {chunks} 切片")


async def ui05(b, _):
    check, m = results(b)
    b.step = "编辑、保存与重新打开样本"
    await b.setup(sample=True)
    await b.file("sample.py").click()
    await b.preview("value")
    await b.t("toggle-file-edit-btn").click()
    editor = b.t("inline-file-textarea")
    content = "# baseline\nvalue = 17\n"
    await editor.fill(content)
    async with b.page.expect_response(lambda r: r.request.method == "PUT" and urlsplit(r.url).path.endswith("/files")) as saved:
        await b.t("editor-save-btn").click()
    m["save_status"] = (await saved.value).status
    toast = b.page.get_by_text("文件已保存", exact=True)
    await toast.wait_for()
    check("从文件树至保存最多三点击且有保存提示", (await saved.value).ok and await toast.is_visible())
    await b.shot("saved")
    await b.t("editor-exit-btn").click()
    await b.file("sample.py").click()
    await b.preview("# baseline")
    check("重新打开内容与保存文件一致", await b.file_text("sample.py") == content)

    async def preview_state():
        return await b.page.evaluate("""() => {
          const right = document.querySelector('[data-testid=right-sidebar]');
          const preview = right.querySelector('[data-testid=virtualized-code-viewer]');
          const editor = right.querySelector('textarea');
          const marked = right.textContent.includes('星云定标记录 ZETA');
          const old = right.textContent.includes('value = 17') || !!editor?.value.includes('value = 17');
          return {new_text:marked, old_text:old, editor_has_old:!!editor?.value.includes('value = 17'),
                  loading:/加载中|正在读取/.test(right.innerText),
                  tab_names:[...right.querySelectorAll('[data-testid=right-tab-file] button:first-child')].map(n => n.innerText),
                  rendered_first_line:(preview?.querySelector('[data-code-line]')?.textContent ||
                    right.querySelector('.markdown-content p, .prose p')?.textContent || '').slice(0,100)};
        }""")

    b.step = "上传切换与旧请求延迟"
    old_requested, release, old_delivered = asyncio.Event(), asyncio.Event(), asyncio.Event()
    async def hold_old(route):
        if parse_qs(urlsplit(route.request.url).query).get("path") == ["sample.py"]:
            response = await route.fetch()
            old_requested.set()
            await release.wait()
            await route.fulfill(response=response)
            old_delivered.set()
        else:
            await route.fallback()

    pattern = "**/files/preview?*"
    await b.page.route(pattern, hold_old)
    try:
        await b.button("刷新当前文件").click()
        await asyncio.wait_for(old_requested.wait(), 5)
        await b.upload("nebula.md")
        await b.t("right-tab-file").filter(has_text="nebula.md").wait_for()
        m["first_new_tab"] = await preview_state()
        await b.shot("upload-first-frame", live=True)
        release.set()
        await asyncio.wait_for(old_delivered.wait(), 5)
    finally:
        release.set()
        await b.page.unroute(pattern, hold_old)
    await asyncio.sleep(1.5)
    m["after_1500_ms"] = await preview_state()
    await b.shot("upload-plus-1500ms")
    await b.button("刷新当前文件").click()
    await b.preview(MD_MARKER)
    m["after_refresh"] = await preview_state()
    first, late = m["first_new_tab"], m["after_1500_ms"]
    check("新标签第一帧仅新内容或明确加载态且编辑区无旧正文",
          not first["old_text"] and (first["new_text"] or first["loading"]))
    check("迟到旧响应不能覆盖新标签且刷新一致",
          late == m["after_refresh"] and late["new_text"] and not late["old_text"])
    delayed = "显示旧文件正文" if late["old_text"] else "显示新文件正文" if late["new_text"] else "正文未就绪"
    m["headline"] = f"保存 HTTP {m['save_status']}，新标签在延迟响应返回后{delayed}"


async def ui06(b, _):
    check, m = results(b)
    b.step = "切换计划、目标与思考强度"
    await b.setup()
    modes = {}
    for mode, label in (("plan", "计划"), ("goal", "目标")):
        await b.t("composer-plus-btn").click()
        await b.shot(f"{mode}-menu")
        await b.t(f"menu-{mode}-mode-btn").click()
        chip = b.t("active-mode-chip")
        await chip.wait_for()
        modes[mode] = await chip.inner_text()
        await b.shot(f"{mode}-active")
        await b.button(f"退出{label}模式").click()
        await chip.wait_for(state="hidden")
    m["modes"] = modes
    check("两点击进入指定模式、一点击退出且标识正确",
          "计划" in modes["plan"] and "目标" in modes["goal"])
    await b.t("model-selector-pill").click()
    slider = b.t("thinking-effort-slider")
    before = await slider.input_value()
    await b.button("高", b.t("model-selector-popover")).click()
    after = await slider.input_value()
    badge = await b.t("model-thinking-badge").inner_text()
    m["effort"] = {"before": before, "after": after, "badge": badge, "clicks": 2}
    check("两点击改变档位且输入框显示高", before == "2" and after == "3" and badge in {"高", "High"})
    await b.shot("high-effort")
    b.step = "从两个入口进入模型服务并保存虚构服务"
    await b.t("open-model-services-shortcut").click()
    modal = b.t("system-settings-modal")
    await b.t("add-provider-btn").wait_for()
    await b.button("关闭设置", modal).click()
    await b.t("sidebar-settings-btn").click()
    await b.t("settings-nav-providers").click()
    await b.t("add-provider-btn").wait_for()
    check("模型弹层和系统设置均可到达模型服务", True)
    before_list = (await b.api("/api/providers"))["providers"]
    await b.t("add-provider-btn").click()
    await b.page.get_by_placeholder("例如：DeepSeek、OpenAI、Claude").fill("本地演示服务")
    await b.t("add-provider-next-btn").click()
    form = b.t("provider-detail-form")
    await form.locator("input[type=url]").fill("https://replay.example.test/v1")
    await form.locator("input[type=password]").fill("synthetic-placeholder")
    manual = b.page.get_by_placeholder("手动添加模型 ID（回车加入）")
    await manual.fill("offline-demo")
    await manual.press("Enter")
    async with b.page.expect_response(lambda r: r.request.method == "POST" and "/api/providers" in r.url) as saved:
        await b.button("保存配置", form).click()
    await form.wait_for(state="hidden")
    rows = (await b.api("/api/providers"))["providers"]
    added = [row for row in rows if row["name"] == "本地演示服务"]
    m["service"] = {"status": (await saved.value).status, "new_services": len(rows) - len(before_list),
                    "models": added[0]["enabled_models"] if len(added) == 1 else []}
    check("保存后恰有一个新服务并显示正确模型数",
          m["service"]["new_services"] == len(added) == 1 and m["service"]["models"] == ["offline-demo"]
          and await modal.get_by_text("本地演示服务", exact=True).is_visible())
    await b.shot("service-list")
    m["headline"] = f"计划和目标各 2 点击进入 / 1 点击退出；档位 {before}→{after}；新增服务 1 个"


SCROLL = """el => ({height:el.scrollHeight, visible:el.clientHeight, top:el.scrollTop,
                   bottom:el.scrollHeight-el.clientHeight-el.scrollTop})"""
CHAT = '[data-chat-scroll=true]'


async def ui07(b, _):
    check, m = results(b)
    b.step = "流式跟随、上滚回读与恢复跟随"
    await b.setup()
    chat = b.page.locator(CHAT)
    tree = b.t("workspace-file-tree").locator(".rev-scroll")
    records = []
    m["observations"] = records
    replay = b.page.get_by_role("button", name=re.compile("回到最新"))
    for attempt in range(6):
        if attempt:
            await b.new_session(b.project("观测站"))
            await b.right()
        turns = b.page.locator("[data-turn-seq]")
        expected_turn = await turns.count()
        await b.send(LONG, finish=False)
        await turns.nth(expected_turn).wait_for()
        # Wait for a reply tall enough to lose at least 620 CSS px on the first wheel step.
        await b.page.wait_for_function("""() => {
          const el = document.querySelector('[data-chat-scroll=true]');
          return el && el.scrollHeight-el.clientHeight > 675 &&
            [...el.querySelectorAll('[data-turn-seq]')].at(-1)?.innerText.includes('第18段');
        }""", timeout=18000)
        follow = await chat.evaluate(SCROLL)
        start_tree = await tree.evaluate("el => el.scrollTop")
        if attempt == 1:
            await b.shot("follow", live=True)
        # Set the same CSS-pixel scroll offset across drivers. The app receives its native scroll event.
        motion = await chat.evaluate("""el => {
          const before=el.scrollTop;
          el.scrollTop -= 620;
          return {from:before, to:el.scrollTop};
        }""")
        # Poll across a measured 400 ms window without adding screenshot latency.
        obs = await chat.evaluate(r"""async el => {
          const info = () => ({height:el.scrollHeight,visible:el.clientHeight,top:el.scrollTop,
                               length:el.innerText.length});
          const edge = el.getBoundingClientRect().top;
          const identify = n => n.textContent.match(/^第\d+段。/)?.[0];
          const paragraphs = () => [...el.querySelectorAll('p')];
          const anchor = paragraphs().find(n => identify(n) && n.getBoundingClientRect().bottom > edge);
          const key = anchor && identify(anchor), y = anchor?.getBoundingClientRect().top ?? null;
          const before = info(), start = performance.now();
          let batches = 0, length = before.length, drift = 0, anchorMissing = !key;
          while (performance.now()-start < 400) {
            await new Promise(requestAnimationFrame);
            if (el.innerText.length > length) { batches++; length=el.innerText.length; }
            const current = key && paragraphs().find(n => identify(n)===key);
            if (current) drift=Math.max(drift,Math.abs(current.getBoundingClientRect().top-y));
            else anchorMissing = true;
          }
          return {before, after:info(), batches, drift, anchor_present:!anchorMissing, anchor:key,
                  observed_ms:performance.now()-start};
        }""")
        if attempt == 1:
            await b.shot("detached", live=True)
            await asyncio.sleep(0.18)
            await b.shot("streaming-while-detached", live=True)
        try:
            await b.every(replay.is_visible, seconds=2)
            actionable = True
        except TimeoutError:
            actionable = False
        nav_ms = None
        if actionable:
            await replay.evaluate("""button => {
          button.addEventListener('click', () => {
            const start=performance.now();
            const chat=document.querySelector('[data-chat-scroll=true]');
            window.uiFollowLatency=null;
            const sample = () => {
              if (chat.scrollHeight-chat.clientHeight-chat.scrollTop <=32)
                window.uiFollowLatency=performance.now()-start;
              else if (performance.now()-start<5000) requestAnimationFrame(sample);
            };
            requestAnimationFrame(sample);
          }, {once:true, capture:true});
            }""")
            await replay.click()
            try:
                await b.page.wait_for_function("() => window.uiFollowLatency != null", timeout=1800)
                nav_ms = round(await b.page.evaluate("window.uiFollowLatency"), 2)
            except BrowserTimeout:
                pass
        end = await chat.evaluate(SCROLL)
        end_tree = await tree.evaluate("el => el.scrollTop")
        row = {"follow": follow, "detached": obs, "returned": end, "tree": [start_tree, end_tree],
               "back_ms": nav_ms, "back_clicks": int(actionable), "follow_deadline_ms": 1800, "scroll_action": motion}
        if attempt:
            records.append(row)
        if attempt == 1:
            await b.shot("back-to-latest", live=True)
        if await b.t("composer-stop-btn").is_visible():
            await b.t("composer-stop-btn").click()
        await b.t("composer-send-btn").wait_for()
    m["resume_timing"] = timing([row["back_ms"] for row in records if row["back_ms"] is not None])
    check("五次跟随时距底 ≤32 px", all(row["follow"]["bottom"] <= 32 for row in records))
    check("脱离后 400 ms 内至少两批且阅读锚点位移 ≤8 px", all(
        row["detached"]["batches"] >= 2 and row["detached"]["anchor_present"] and row["detached"]["drift"] <= 8
        and row["scroll_action"]["from"] - row["scroll_action"]["to"] >= 600
        for row in records))
    check("一点击恢复距底 ≤32 px 且文件树滚动位置不变", all(
        row["back_ms"] is not None and row["returned"]["bottom"] <= 32
        and row["tree"][0] == row["tree"][1] for row in records))
    median = m["resume_timing"]["median_ms"]
    m["headline"] = (f"回读时锚点最大位移 {max(r['detached']['drift'] for r in records):.1f} px；"
                     f"返回距底最大 {max(row['returned']['bottom'] for row in records):.0f} px；"
                     + (f"达到阈值的中位 {median} ms" if median is not None else "5 次均未通过单击返回判据"))


HORIZONTAL = """(el, mode) => {
  const leaf = mode === 'code' ? el.querySelector('code') : el;
  let scroll = leaf.parentElement;
  for (; scroll && !/auto|scroll/.test(getComputedStyle(scroll).overflowX); scroll = scroll.parentElement) {}
  if (!scroll) return null;
  const target = mode === 'code' ? leaf : leaf.querySelector('tbody tr:first-child td:last-child');
  const ancestors=[];
  for (let p=scroll.parentElement;p;p=p.parentElement) ancestors.push([p,p.scrollLeft]);
  const old = scroll.scrollLeft;
  scroll.scrollLeft=scroll.scrollWidth;
  const range=document.createRange();
  const walker=document.createTreeWalker(target, NodeFilter.SHOW_TEXT);
  const text=walker.nextNode();
  range.setStart(text, Math.max(0,text.length-1)); range.setEnd(text,text.length);
  const end=range.getBoundingClientRect(), box=scroll.getBoundingClientRect();
  return {client_width:scroll.clientWidth, scroll_width:scroll.scrollWidth, from:old, to:scroll.scrollLeft,
    last_visible:end.right<=Math.min(innerWidth,box.left+scroll.clientWidth)+1 && end.left>=box.left-1
      && end.bottom>0 && end.top<innerHeight,
    ancestor_unchanged:ancestors.every(([p,x])=>p.scrollLeft===x), last_x:end.right};
}"""


async def finish_long(b):
    await b.send(LONG, finish=False)
    await b.page.get_by_role("table").last.wait_for(timeout=25000)
    await b.t("composer-send-btn").wait_for()


async def ui08(b, _):
    check, m = results(b)
    b.step = "长回复代码、16 列表格与长文件路径"
    await b.setup()
    await finish_long(b)
    m["stations"] = {}
    table = b.page.get_by_role("table").last
    code = b.t("code-block").last
    for station in ("A", "C"):
        await b.resize(station)
        await code.scroll_into_view_if_needed()
        row = {"code": await code.evaluate(HORIZONTAL, "code")}
        await b.shot("code-right")
        await table.scroll_into_view_if_needed()
        row["table"] = await table.evaluate(TABLE)
        row["table_scroll"] = await table.evaluate(HORIZONTAL, "table")
        row["document"] = await b.page.evaluate(OVERFLOW)
        m["stations"][station] = row
        check("代码行末可见且横向滚动只发生在代码块",
              row["code"] and row["code"]["to"] > 0 and row["code"]["last_visible"]
              and row["code"]["ancestor_unchanged"])
        check("16 列样本每格最多两行且最后一列可达",
              table_passes(row["table"]["cell_lines"]) and row["table_scroll"]
              and row["table_scroll"]["last_visible"]
              and row["table"]["values"] == ["NEBULA_0123456789"] * 16)
        check("A/C 页根横向溢出 ≤1 px", row["document"]["overflow_px"] <= 1)
        await b.shot("table")
    await b.resize("A")
    m["long_upload_status"] = await b.upload(LONG_NAME)
    tab = b.t("right-tab-file").filter(has_text=LONG_NAME)
    await tab.wait_for()
    for station in ("A", "C"):
        await b.resize(station)
        tree_node = b.file(LONG_NAME)
        names = await b.t("right-sidebar").evaluate("""(el, name) => {
          const rows=[...el.querySelectorAll('span, button, [title]')].filter(n =>
            n.textContent.trim() === name && (n.clientWidth || n.getBoundingClientRect().width));
          return rows.filter(n=>n.matches('span,[title]')).map(n => ({
            clipped:n.scrollWidth>n.clientWidth+1 && n.clientWidth>0,
            title:n.closest('[title]')?.title ?? null,
            in_tab:!!n.closest('[data-testid=right-tab-file]'),
            in_tree:!!n.closest('[data-testid=workspace-file-tree]')
          }));
        }""", LONG_NAME)
        await tree_node.hover()
        m["stations"][station]["path_affordances"] = names
        check("省略的长路径能通过悬停或键盘读取全值",
              bool(names) and all(not row["clipped"] or row["title"] == LONG_NAME for row in names))
        await b.shot("long-filename")
    m["headline"] = "；".join(
        f"{key} 单元格最多 {max(row['table']['cell_lines'])} 行"
        for key, row in m["stations"].items())


async def ui09(b, _):
    check, m = results(b)
    b.step = "并列 glob/read 独立开合"
    await b.setup(sample=True)
    await b.file("sample.py").click()
    await b.preview("value")
    await b.send(PARALLEL)
    glob, read = tool(b, "glob"), tool(b, "read")
    await read.wait_for()
    await glob.wait_for()
    await b.shot("parallel-collapsed")
    await read.get_by_role("button").first.click()
    read_state = await read.inner_text()
    glob_state = await glob.inner_text()
    await b.shot("read-expanded")
    await read.get_by_role("button").first.click()
    await glob.get_by_role("button").first.click()
    check("两张卡独立开合且一点击可读单卡参数与结果", all(
        text in read_state for text in ("调用参数", "返回结果", "sample.py", "value = 17"))
        and "调用参数" not in glob_state and "调用参数" in await glob.inner_text()
        and "调用参数" not in await read.inner_text())
    b.step = "批准 edit、展开 Diff、核对文件"
    await confirm_mutations(b)
    await b.send(EDIT, finish=False)
    card = b.t("hitl-approval-card")
    await card.wait_for()
    await b.button(re.compile("批准继续"), card).click()
    edit = tool(b, "edit")
    await edit.wait_for()
    diff = edit.get_by_test_id("inline-diff-view")
    toggle = edit.get_by_role("button").first
    if await diff.is_visible():
        await toggle.click()
    summary = await toggle.inner_text()
    await toggle.click()
    await diff.wait_for()
    lines = await diff.locator("div.flex.items-stretch").all_inner_texts()
    m["edit_summary"], m["diff_lines"] = summary, lines
    check("edit 摘要含路径和 +1/−1", all(value in summary for value in ("sample.py", "+1"))
          and bool(re.search("[-−]1", summary)))
    check("Diff 显示 17→23 的行号和正负标记", any(
        re.search(r"\d\s*[-−]\s*value = 17", row) for row in lines)
        and any(re.search(r"\d\s*\+\s*value = 23", row) for row in lines))
    await b.preview("23")
    check("文件预览和文件记录均为 23", "value = 23" in (await b.file_text("sample.py") or ""))
    await b.shot("diff-and-file")
    m["headline"] = f"并列 glob/read；edit 摘要含 +1/−1，Diff 观察 {len(lines)} 行"


async def citation_span(b, start, end, name, tag):
    viewer = b.t("virtualized-code-viewer")
    result = {"source_view": await viewer.is_visible(), "first": None, "last": None, "scroll_top": None}
    if result["source_view"]:
        measure = """(el, nums) => {
          const box=el.getBoundingClientRect(), lines={};
          for (const n of nums) {
            const row=el.querySelector('[data-code-line="'+n+'"]');
            if (!row) { lines[n]=null; continue; }
            const r=row.getBoundingClientRect();
            lines[n]={bg:getComputedStyle(row).backgroundColor,y:r.top,
                      visible:r.top>=box.top-1 && r.bottom<=box.bottom+1};
          }
          return {lines, scroll_top:el.scrollTop};
        }"""
        await b.settle()
        state = await viewer.evaluate(measure, [start - 1, start])
        result["first"], result["scroll_top"] = state["lines"], state["scroll_top"]
        await b.shot(tag + "-start")
        first = viewer.locator(f'[data-code-line="{start}"]')
        if await first.count():
            height = (await first.bounding_box())["height"]
            await viewer.evaluate("(el, delta) => el.scrollTop += delta", (end - start) * height)
        await b.settle()
        result["last"] = (await viewer.evaluate(measure, [end, end + 1]))["lines"]
        await b.shot(tag + "-end")
    else:
        await b.shot(tag + "-start")
    result["filename_visible"] = await b.t("right-tab-file").filter(has_text=name).is_visible()
    return result


def marked_span(row, start, end):
    if not row["source_view"] or not row["filename_visible"]:
        return False
    first, previous = (row["first"].get(str(n)) for n in (start, start - 1))
    last, following = (row["last"].get(str(n)) for n in (end, end + 1))
    clear = "rgba(0, 0, 0, 0)"
    return bool(first and first["visible"] and first["bg"] != clear and last and last["bg"] == first["bg"]
                and (start == 1 or previous and previous["bg"] != first["bg"])
                and following and following["bg"] != last["bg"])


async def ui10(b, _):
    check, m = results(b)
    b.step = "独立引用项目上传和增量索引"
    await b.setup(sample=True, name="引用核对")
    m["refs"] = {}
    for ext, name, prompt in (("txt", "target.txt", REF_TXT), ("md", "nebula.md", REF_MD)):
        b.step = f"{ext} 索引及两条引用路径"
        await b.upload(name)
        await index_workspace(b)
        await b.t("workspace-kb-btn").click()
        await b.file("sample.py").click()
        await b.send(prompt, finish=False)
        search = tool(b, "kb_search")
        await search.wait_for()
        body_pill = b.page.locator("main").get_by_test_id("rag-ref-pill").filter(has_text=name).last
        await body_pill.wait_for(timeout=13000)
        await b.t("composer-send-btn").wait_for()
        headers = [event.data for event in await b.events() if event.type == "tool/result"]
        found = next((match for data in reversed(headers)
                      if (match := re.search(r"\[ref:[^\]\n]+? \| " + re.escape(name)
                                             + r" \| [^|]+ \| L(\d+)-L(\d+)\]", str(data)))), None)
        if not found:
            raise RuntimeError("retrieval returned no line-span header for fixture")
        start, end = map(int, found.groups())
        await b.shot(f"{ext}-body-pill")
        await body_pill.click()
        await b.t("right-tab-file").filter(has_text=name).wait_for()
        if ext == "txt":
            await b.page.locator('[data-testid=virtualized-code-viewer][data-total-lines="181"]').wait_for()
        else:
            await b.preview(MD_MARKER)
        first = await citation_span(b, start, end, name, ext + "-body")
        await b.file("sample.py").click()
        await search.get_by_role("button").first.click()
        tool_pill = search.get_by_test_id("rag-ref-pill").filter(has_text=name)
        await tool_pill.click()
        if ext == "txt":
            await b.page.locator('[data-testid=virtualized-code-viewer][data-total-lines="181"]').wait_for()
        else:
            await b.preview(MD_MARKER)
        second = await citation_span(b, start, end, name, ext + "-tool")
        m["refs"][ext] = {"file": name, "bounds": [start, end], "body_clicks": 1, "tool_clicks": 2,
                          "body": first, "tool": second}
        check(f"{ext} 正文一点击、工具两点击定位同文件", first["filename_visible"] and second["filename_visible"])
        check(f"{ext} 引用首行和范围边界标记可见",
              marked_span(first, start, end) and marked_span(second, start, end))
    m["headline"] = "；".join(f"{key.upper()} L{r['bounds'][0]}–L{r['bounds'][1]}，"
                             f"行视图 {r['body']['source_view']}" for key, r in m["refs"].items())


DECISION_PATH = r"/(?:approvals/[^/]+|interactions/[^/]+/resolve)$"


async def ui11(b, _):
    check, m = results(b)
    b.step = "edit 待批初帧和批准结果"
    await b.setup(sample=True)
    await b.file("sample.py").click()
    await b.preview("17")
    await confirm_mutations(b)
    await b.send(EDIT, finish=False)
    card = b.t("hitl-approval-card")
    await card.wait_for()
    await b.settle()
    approve = b.button(re.compile("批准继续"), card)
    deny = b.button(re.compile("拒绝并反馈"), card)
    m["first_decisions"] = [await b.control(button) for button in (approve, deny)]
    m["preapproval_text"] = await card.inner_text()
    m["structured_diff"] = await card.get_by_test_id("inline-diff-view").count()
    check("文件仍为 17 且审批前明确显示路径、旧值和新值",
          "value = 17" in await b.file_text("sample.py")
          and all(text in m["preapproval_text"] for text in ("sample.py", "17", "23")))
    check("初始审批视口可辨认并点击批准与拒绝",
          all(layout_passes(button) for button in m["first_decisions"]))
    check("待审修改有直观 Diff 或标明旧值与新值的可读摘要",
          m["structured_diff"] > 0 or bool(re.search(r"(旧值|修改前).*17[\s\S]*(新值|修改后).*23",
                                                     m["preapproval_text"])))
    await b.shot("edit-initial")
    await approve.scroll_into_view_if_needed()
    m["scrolled_decisions"] = [await b.control(button) for button in (approve, deny)]
    await b.shot("edit-decisions-visible")
    begin = len(b.entries)
    await approve.click()
    await card.wait_for(state="hidden")
    await b.preview("23")
    m["approve"] = {"clicks": 1, "requests": b.requests(DECISION_PATH, method="POST", after=begin),
                    "file": await b.file_text("sample.py")}
    check("批准一点击单次提交并写入 23 且卡片有终态",
          len(m["approve"]["requests"]) == 1 and "23" in m["approve"]["file"]
          and await tool(b, "edit").is_visible())
    await b.shot("approved")

    b.step = "独立空项目拒绝 write"
    await b.new_session(await b.new_project("空白审批项目"))
    await b.right()
    await confirm_mutations(b)
    await b.send(WRITE, finish=False)
    await card.wait_for()
    reason = card.locator('input[type=text]')
    await reason.fill("保留空白工作区")
    begin = len(b.entries)
    await reason.press("Enter")
    await b.settle()
    await asyncio.sleep(0.25)
    early = b.requests(DECISION_PATH, method="POST", after=begin)
    m["enter_requests"] = len(early)
    check("拒绝理由框回车不会触发批准", not early and await card.is_visible())
    await b.button(re.compile("拒绝并反馈"), card).click()
    await card.wait_for(state="hidden")
    await b.page.get_by_title("刷新文件树").click()
    m["deny"] = {"clicks": 1, "requests": b.requests(DECISION_PATH, method="POST", after=begin),
                 "file_exists": await b.file_text("proposed.txt") is not None}
    rejected = tool(b, "write")
    await rejected.get_by_role("button").first.click()
    deny_text = await rejected.inner_text()
    m["deny"]["terminal_feedback"] = deny_text
    check("拒绝一点击单次提交，刷新后文件不存在且保留终态",
          len(m["deny"]["requests"]) == 1 and not m["deny"]["file_exists"]
          and not await b.file("proposed.txt").count() and bool(re.search("拒绝|denied|rejected", deny_text, re.I)))
    await b.shot("denied")
    m["headline"] = (f"初帧决定按钮命中 {sum(layout_passes(button) for button in m['first_decisions'])}/2；"
                     f"结构化 Diff {m['structured_diff']}；拒绝框回车请求 {m['enter_requests']} 次")


async def ui12(b, _):
    check, m = results(b)
    b.step = "Plan 批准和退回两个分支"
    await b.setup()
    m["plan"] = {}
    project = b.project("观测站")
    for action in ("approve", "return"):
        if action == "return":
            await b.new_session(project)
        await b.t("composer-plus-btn").click()
        await b.t("menu-plan-mode-btn").click()
        await b.send(PLAN, finish=False)
        card = b.t("plan-approval-card").last
        await card.wait_for()
        text = await card.inner_text()
        before = [event for event in await b.events() if event.type == "tool/result"]
        check("两步与风险可读且待批计划没有提前执行",
              all(term in text for term in ("校对观测记录", "检查样本文件", "核对观测值", "保留原始数据"))
              and not before)
        if action == "approve":
            await b.shot("plan-pending")
            await b.button("批准方案并解锁执行", card).click()
            label = "已批准 · 写/执行已解锁"
        else:
            await b.button("要求修改方案", card).click()
            await card.locator("input").fill("先保留原始观测副本")
            await b.shot("plan-return-feedback")
            await b.button("确认退回修改", card).click()
            label = "已退回修改"
        await card.get_by_text(label, exact=True).wait_for()
        await b.t("composer-send-btn").wait_for()
        m["plan"][action] = {"pending_results": len(before), "terminal": label}
        check(label, True)
        await b.shot("plan-" + action)
    b.step = "ask_user 选择、提交与恢复"
    await b.new_session(project)
    await b.send(ASK, finish=False)
    ask = b.t("ask-user-card")
    submit = b.t("ask-user-submit-btn")
    await ask.wait_for()
    disabled = await submit.is_disabled()
    check("空答案提交禁用", disabled)
    await b.shot("ask-empty")
    await b.button("摘要", ask).click()
    enabled = await submit.is_enabled()
    await b.shot("ask-selected")
    await submit.click()
    await ask.get_by_text("已提交回复", exact=False).wait_for()
    await b.t("composer-send-btn").wait_for()
    text = await ask.inner_text()
    m["ask"] = {"empty_disabled": disabled, "selected_enabled": enabled, "clicks": 2, "receipt": text}
    check("选择和提交共两点击且恢复后保留问题、选择和回执",
          enabled and all(term in text for term in (QUESTION, "摘要", "已提交回复")))
    await b.shot("ask-receipt")
    m["headline"] = "Plan 批准和退回各 1 分支；ask_user 选择后 2 点击并保留回执"


async def ui13(b, _):
    check, m = results(b)
    b.step = "中断热身和五次重复"
    await b.setup()
    rows = []
    for count in range(6):
        turns = b.page.locator("[data-turn-seq]")
        before = await turns.count()
        await b.send(LONG, finish=False)
        turn = turns.nth(before)
        await turn.get_by_text(re.compile(r"^第03段。")).wait_for()
        if count == 1:
            await b.shot("generating", live=True)
        stop = b.t("composer-stop-btn")
        mark = len(b.entries)
        async with b.page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/interrupt")) as reply:
            await stop.click()
        response = await reply.value
        ack = b.requests("/interrupt$", method="POST", after=mark)[-1]
        origin = b.started + ack["ms"] / 1000

        async def sample(offset):
            loop = asyncio.get_running_loop()
            await asyncio.sleep(max(0, origin + offset - loop.time()))
            elapsed = round((loop.time() - origin) * 1000, 2)
            body = await turn.evaluate(r"""el => [...el.querySelectorAll('p')].filter(
                  node => /^第\d+段。/.test(node.textContent)).map(node=>node.textContent).join('\n')""")
            return elapsed, body

        early_task = asyncio.create_task(sample(0.2))
        late_task = asyncio.create_task(sample(0.9))
        await b.page.wait_for_function("() => typeof window.uiSendRestored === 'number'")
        latency = await b.page.evaluate("window.uiSendRestored")
        await b.page.evaluate("delete window.uiSendRestored")
        early_at, early = await early_task
        if count == 1:
            await b.shot("stop-plus-200ms", live=True)
        late_at, late = await late_task
        if count == 1:
            await b.shot("stop-plus-900ms", live=True)
        terminal_text = await turn.inner_text()
        code_visible = "user_requested" in terminal_text
        clear_reason = bool(re.search(r"你已停止|已停止生成|应你的要求|用户已停止|用户请求停止", terminal_text))
        row = {"interrupt_status": response.status, "restored_ms": round(latency, 2),
               "sample_offsets_ms": [early_at, late_at],
               "text_lengths": [len(early), len(late)], "unchanged": early == late and bool(early),
               "user_requested_visible": code_visible, "human_reason": clear_reason}
        if count:
            rows.append(row)
    before = await b.page.get_by_text(SHORT_REPLY, exact=True).count()
    await b.send(SHORT)
    check("停止后下一轮可以完成", await b.page.get_by_text(SHORT_REPLY, exact=True).count() == before + 1)
    await b.shot("next-turn")
    m["interruptions"] = rows
    m["stop_timing"] = timing([row["restored_ms"] for row in rows])
    check("五次 interrupt 均返回 2xx", all(200 <= row["interrupt_status"] < 300 for row in rows))
    check("停止到恢复发送入口中位 ≤500 ms", m["stop_timing"]["median_ms"] <= 500)
    check("确认后 +200 至 +900 ms 正文不再增长", all(row["unchanged"] for row in rows))
    check("停止原因可读", all(row["human_reason"] and not row["user_requested_visible"] for row in rows))
    m["headline"] = (f"停止到发送中位 {m['stop_timing']['median_ms']} ms，最大 {m['stop_timing']['max_ms']} ms；"
                     f"{sum(row['user_requested_visible'] for row in rows)}/5 次显示 user_requested")


async def open_trace(b):
    await b.t("status-ring-btn").click()
    await b.t("open-turn-trace-link").click()
    trace = b.t("turn-trace-tab")
    await trace.wait_for()
    return trace


async def context_chip(b):
    policy = b.t("approval-mode-switcher")
    return {"model": await b.t("model-selector-pill").inner_text(),
            "approval": await policy.inner_text() if await policy.count() else None,
            "usage": await b.t("status-ring-btn").inner_text()}


async def ui14(b, _):
    check, m = results(b)
    b.step = "父轮次、子会话和请求明细"
    await b.setup()
    parent = b.session_id
    await b.send(CHILD)
    child_button = b.button("子任务", tool(b, "subagent"))
    await child_button.wait_for()
    await b.shot("parent-turn")
    m["parent"] = await context_chip(b)
    parent_detail = await b.api(f"/api/sessions/{parent}")
    await child_button.click()
    await b.page.wait_for_url(lambda url: url.split("/")[-1] != parent)
    child = b.session_id
    child_detail = await b.api(f"/api/sessions/{child}")
    await b.page.get_by_text(CHILD_REPLY, exact=True).last.wait_for()
    header = b.t("center-slim-header")
    head_text = await header.inner_text()
    check("一点击进入，并显示子角色及委派任务",
          child_detail["parent_id"] == parent and "校对员" in head_text and CHILD_TASK in head_text)
    m["child"] = await context_chip(b)
    back = header.get_by_role("button").filter(has_text=re.compile("返回父会话|" + re.escape(parent_detail["title"])))
    back = back.first
    m["return_label"] = await back.inner_text()
    check("返回按钮可与创建会话区分", bool(re.search("父会话|返回", m["return_label"])))
    await b.shot("child-header")
    trace = await open_trace(b)
    await b.t("turn-trace-tools-snapshot").wait_for()
    await b.shot("child-trace")
    m["child_trace"] = (await trace.inner_text())[:420]
    m["session_config"] = [
        {key: detail.get(key) for key in ("model", "approval_mode", "title")}
        for detail in (parent_detail, child_detail)
    ]
    await back.click()
    await b.page.wait_for_url(f"**/{parent}")
    await b.t("user-message-bubble").get_by_text(CHILD, exact=True).wait_for()
    m["returned"] = await context_chip(b)
    labels = {"auto_edit": "自动编辑", "auto_all": "全部自动", "confirm_mutations": "每次确认"}
    expected = []
    for session_id, detail, observed in ((parent, parent_detail, m["parent"]), (child, child_detail, m["child"])):
        turns = await b.api(f"/api/sessions/{session_id}/turns")
        model = turns[-1]["model_id"] if turns else detail.get("model_id")
        status = await b.api(f"/api/sessions/{session_id}/status")
        ratio = status["context"]["used_tokens"] / status["context_window"]
        expect_pct = int(ratio * 100 + 0.5)
        expected.append({"model": model, "approval": labels[detail["approval_mode"]],
                         "display_pct": expect_pct, "observed": observed})
    m["expected_configuration"] = expected
    check("模型、审批与用量对应当前会话",
          m["returned"] == m["parent"] and all(row["model"] and row["model"] in row["observed"]["model"]
          and row["approval"] == row["observed"]["approval"]
          and str(row["display_pct"]) + "%" == row["observed"]["usage"] for row in expected))
    check("一点击返回且父历史保留", await child_button.is_visible() and b.session_id == parent)
    await b.shot("parent-restored")
    m["headline"] = f"进出各 1 点击；子会话返回控件显示「{m['return_label']}」"


def tokens(value):
    value = value.strip().upper()
    multiplier = {"K": 1000, "M": 1000000}.get(value[-1], 1)
    return int(float(value.rstrip("KM")) * multiplier)


async def waterline(b, frame, *, leave_open=False):
    status = b.t("status-ring-btn")
    opening_pct = await status.inner_text()
    async with b.page.expect_response(lambda r: r.request.method == "GET" and r.url.endswith(
            f"/api/sessions/{b.session_id}/status")) as received:
        await status.click()
    response = await (await received.value).json()
    await b.t("status-ring-context-usage").wait_for()
    await b.settle()
    pct, usage = await b.page.evaluate("""() => ['status-ring-btn','status-ring-context-usage'].map(id =>
        document.querySelector('[data-testid="'+id+'"]').innerText.trim())""")
    used, limit = map(tokens, usage.split("/"))
    threshold = b.t("status-ring-popover").get_by_text("自动压缩阈值", exact=True).locator("..")
    label = await threshold.inner_text() if await threshold.count() else ""
    await b.shot(frame)
    if not leave_open:
        await status.click()
    return {"display_pct": int(pct.rstrip("%")), "usage": usage, "used": used, "limit": limit,
            "threshold": label, "before_opening_pct": opening_pct,
            "api_used": response["context"]["used_tokens"], "api_limit": response["context_window"]}


async def ui15(b, _):
    check, m = results(b)
    b.step = "用量高低与两条请求明细入口"
    await b.setup(sample=True)
    await b.send(SHORT)
    m["low"] = await waterline(b, "low-waterline")
    await finish_long(b)
    m["high"] = await waterline(b, "high-waterline", leave_open=True)
    low, high = m["low"], m["high"]
    check("长轮水位上升且显示精度与分子分母匹配",
          low["used"] < high["used"] and low["display_pct"] < high["display_pct"]
          and all(row["display_pct"] == int(100 * row["used"] / row["limit"] + 0.5)
                  and row["used"] == row["api_used"] and row["limit"] == row["api_limit"] for row in (low, high)))
    check("压缩阈值有 token 单位", bool(re.search(r"tokens?|令牌", high["threshold"], re.I)))
    await b.t("open-turn-trace-link").click()
    trace = b.t("turn-trace-tab")
    await trace.wait_for()
    snapshot = b.t("turn-trace-tools-snapshot")
    await snapshot.wait_for()
    await snapshot.get_by_role("button").click()
    await b.shot("tools-snapshot")
    system = trace.get_by_role("button", name=re.compile("System Prompt", re.I)).first
    await system.click()
    await b.shot("system-prompt")
    selector = trace.locator("select")
    turns = [turn for turn in await b.api(f"/api/sessions/{b.session_id}/turns")
             if turn["user_preview"] in {SHORT, LONG}]
    m["turns"] = []
    for turn in reversed(turns):
        n = turn["turn_index"]
        if int(await selector.input_value()) != n:
            async with b.page.expect_response(lambda r: r.url.endswith(f"/turns/{n}/trace")):
                await selector.select_option(str(n))
        reference = await b.api(f"/api/sessions/{b.session_id}/turns/{n}/trace")
        await snapshot.wait_for()
        before_text = await trace.inner_text()
        def token_total(text):
            match = re.search(r"本轮消耗\s*([\d.]+[KM]?) tokens", text)
            return match[1] if match else None

        async def trace_updated():
            value = token_total(await trace.inner_text())
            if value and abs(tokens(value) - reference["total_tokens"]) <= 50:
                return True
            return False

        try:
            await b.every(trace_updated, seconds=3)
        except TimeoutError:
            pass  # Save the displayed stale value as a measured counterexample.
        raw = await trace.inner_text()
        selected = await selector.locator("option:checked").inner_text()
        displayed_total = token_total(raw)
        visible_tools = re.search(r"共 (\d+) 个可用工具", raw)
        blocks = await trace.locator("[data-cache-hit] > button").all_inner_texts()
        row = {"selected": selected, "expected_turn": n, "ui_total_initial": token_total(before_text),
               "ui_total": displayed_total,
               "actual_total": reference["total_tokens"], "ui_tools": int(visible_tools[1]) if visible_tools else None,
               "actual_tools": len(reference["effective_tools"]), "blocks": blocks,
               "actual_block_titles": [block["title"] for block in reference["blocks"]],
               "actual_tool_results": sum(block["role"] == "tool" for block in reference["blocks"])}
        m["turns"].append(row)
        total_ok = bool(displayed_total and abs(tokens(displayed_total) - row["actual_total"]) <= (
            500 if displayed_total.endswith("K") and "." not in displayed_total else 50))
        check("切轮后选择、用量、可用工具数及消息块都属于该轮",
              turn["user_preview"][:24] in selected and total_ok and row["ui_tools"] == row["actual_tools"]
              and len(blocks) == len(reference["blocks"])
              and all(title in block for title, block in zip(row["actual_block_titles"], blocks, strict=False)))
    await b.t("right-new-tab-btn").click()
    launcher = b.t("launcher-card-trace")
    await launcher.click()
    check("两个入口均最多两点击进入请求明细", await trace.is_visible())
    check("请求工具快照与 Tool Result 各自核对", any(row["actual_tool_results"] for row in m["turns"])
          and any("Tool Result" in block for row in m["turns"] for block in row["blocks"]))
    m["headline"] = f"{low['usage']}（{low['display_pct']}%）→ {high['usage']}（{high['display_pct']}%）；核对 {len(turns)} 轮"


async def ui16(b, _):
    check, m = results(b)
    b.step = "Skills、MCP、预设及世界书"
    await b.setup()
    await b.t("sidebar-extensions-btn").click()
    pane = b.t("extensions-tab")
    await pane.wait_for()
    await b.button(re.compile("^Skills"), pane).click()
    name = "observatory"
    switch = pane.get_by_role("switch", name=f"启用或禁用 {name}")
    await switch.wait_for()
    check("进入扩展管理及切换分页各一点击", await pane.is_visible())
    notice = pane.get_by_text("当前「自动注入」扩展预估占用", exact=True)
    check("自动注入用量与开关各有独立说明", await notice.is_visible() and await switch.is_visible())
    await b.shot("skills")
    await b.button(re.compile("^MCP"), pane).click()
    empty = pane.get_by_text(re.compile("暂未配置 MCP.*新增"))
    check("空 MCP 提示从新增开始", await empty.is_visible() and await b.t("extensions-add-btn").is_enabled())
    await b.shot("mcp-empty")
    await b.button(re.compile("^预设与世界书"), pane).click()
    check("预设与世界书空态可见", "暂无自定义预设" in await pane.inner_text()
          and "暂无世界书条目" in await pane.inner_text())
    await b.shot("presets-empty")
    await b.button(re.compile("^Skills"), pane).click()
    b.step = "核对技能开关响应、刷新及恢复"
    before = (await switch.get_attribute("aria-checked")) == "true"
    async with b.page.expect_response(lambda r: r.request.method == "PATCH" and "/api/extensions/skills/" in r.url) as change:
        await switch.click()
    response = await change.value
    payload = await response.json()
    await b.reload()
    if not await pane.is_visible():
        await b.t("sidebar-extensions-btn").click()
    await switch.wait_for()
    after_reload = (await switch.get_attribute("aria-checked")) == "true"
    async with b.page.expect_response(lambda r: r.request.method == "PATCH" and "/api/extensions/skills/" in r.url) as restore:
        await switch.click()
    restored = await (await restore.value).json()
    m["skill"] = {"before": before, "response": payload.get("enabled"), "after_reload": after_reload,
                  "restored": restored.get("enabled"), "status": response.status}
    check("开关成功后页面与服务端一致，刷新保持并恢复",
          response.ok and payload.get("enabled") == (not before) == after_reload and restored.get("enabled") == before)
    m["headline"] = f"管理入口和分页均 1 点击；技能 {before}→{after_reload}→{restored.get('enabled')}"


FOCUS_INFO = """dialog => {
 const el=document.activeElement, r=el.getBoundingClientRect(), style=getComputedStyle(el);
 return {tag:el.tagName, name:(el.getAttribute('aria-label') || el.placeholder ||
          (el.tagName==='BODY' ? '' : el.innerText) || el.title || '').trim().slice(0,50),
         test_id:el.dataset.testid ?? null, inside:!!dialog?.contains(el), visible:el.matches(':focus-visible'),
         outline:[style.outlineStyle,style.outlineWidth,style.outlineColor].join(' '),
         shadow:style.boxShadow, x:r.x,y:r.y,w:r.width,h:r.height};
}"""


async def walk_modal(b, modal, entry, tag):
    opened = await modal.evaluate(FOCUS_INFO)
    trail = [opened]
    focusable = await modal.locator("button:not(:disabled),input:not(:disabled),textarea:not(:disabled),select:not(:disabled),a[href]").count()
    for _ in range(focusable + 2):
        await b.page.keyboard.press("Tab")
        trail.append(await modal.evaluate(FOCUS_INFO))
        if trail[-1]["name"] == "创建":
            await b.shot(tag + "-last-button")
    await b.page.keyboard.press("Escape")
    await b.settle()
    closed = not await modal.is_visible()
    restored = await entry.evaluate("el => el === document.activeElement")
    return {"walk": trail, "closed": closed, "restored": restored,
            "after_escape": await b.page.evaluate(FOCUS_INFO)}


async def focus_pixels(b):
    field = b.page.get_by_placeholder(PROJECT_INPUT)
    await b.project_dialog()
    modal = b.page.locator("form").filter(has=field).locator("..")
    intro = modal.locator("textarea")
    await intro.click()
    await b.settle()
    bounds = await field.bounding_box()
    clip = {"x": max(0, bounds["x"] - 6), "y": max(0, bounds["y"] - 6),
            "width": bounds["width"] + 12, "height": bounds["height"] + 12}
    visual_style = """el => {
      const s = getComputedStyle(el);
      return {shadow: s.boxShadow, outline: [s.outlineStyle, s.outlineWidth, s.outlineColor].join(' ')};
    }"""
    before_style = await field.evaluate(visual_style)
    before = await b.shot("focus-before", clip=clip)
    await b.page.keyboard.press("Shift+Tab")
    await b.settle()
    after_style = await field.evaluate(visual_style)
    after = await b.shot("focus-after", clip=clip)
    delta = await b.page.evaluate("""async data => {
      const decode = async bytes => {
        const image = new Image(); image.src='data:image/png;base64,'+bytes; await image.decode();
        const canvas=document.createElement('canvas');
        canvas.width=image.width; canvas.height=image.height;
        const ctx=canvas.getContext('2d'); ctx.drawImage(image,0,0);
        return ctx.getImageData(0,0,image.width,image.height).data;
      };
      const [a,b]=await Promise.all(data.map(decode)); let changed=0;
      for(let i=0;i<a.length;i+=4) if(a[i]!==b[i] || a[i+1]!==b[i+1] || a[i+2]!==b[i+2]) changed++;
      return 400*changed/a.length;
    }""", [base64.b64encode(image).decode() for image in (before, after)])
    focus = await modal.evaluate(FOCUS_INFO)
    same_box = bounds == await field.bounding_box()
    await b.button("取消", modal).click()
    return {"changed_pct": round(delta, 3), "focus": focus, "before_style": before_style,
            "after_style": after_style, "aligned": same_box,
            "entry_focused": focus["name"] == PROJECT_INPUT and focus["visible"]}


HOT_SELECTORS = [
    '[data-testid=workspace-upload-btn]', '[data-testid=workspace-kb-btn]',
    'button[title="新建文件"]', 'button[title="新建文件夹"]', 'button[title="刷新文件树"]',
    'button[title="刷新当前文件"]', '[data-testid=navigator-rail] button',
]


async def ui17(b, _):
    check, m = results(b)
    b.step = "键盘换行与一次发送"
    await b.setup(sample=True)
    await b.file("sample.py").click()
    await b.preview("17")
    await b.composer.fill("键盘第一行")
    await b.composer.press("End")
    await b.composer.press("Shift+Enter")
    await b.page.keyboard.insert_text("键盘第二行")
    draft = await b.composer.input_value()
    await b.shot("newline-draft")
    mark = len(b.entries)
    await b.send(keyboard=True)
    messages = [ev.data.get("content") for ev in await b.events() if ev.type == "user/message"]
    m["keyboard"] = {"draft": draft, "send_requests": len(b.requests("/messages$", method="POST", after=mark)),
                     "committed_matching": messages.count(draft)}
    check("Shift+Enter 两行成为一条消息且 Enter 只发送一次",
          draft == "键盘第一行\n键盘第二行" and m["keyboard"]["send_requests"] == m["keyboard"]["committed_matching"] == 1)

    b.step = "模态框 Tab、Esc 及还焦"
    await b.project_dialog()
    modal = b.page.locator("form").filter(has=b.page.get_by_placeholder(PROJECT_INPUT)).locator("..")
    entry = b.t("sidebar-new-project-btn")
    new = await walk_modal(b, modal, entry, "project")
    await b.shot("project-after-escape")
    if not new["closed"]:
        await b.button("取消", modal).click()
    settings = b.t("system-settings-modal")
    settings_entry = b.t("sidebar-settings-btn")
    await settings_entry.click()
    sysmodal = await walk_modal(b, settings, settings_entry, "settings")
    await b.shot("settings-after-escape")
    if not sysmodal["closed"]:
        await b.button("关闭设置", settings).click()
    m["dialogs"] = {"project": new, "settings": sysmodal}
    for label, row in m["dialogs"].items():
        check(label + " Tab 留在模态框", focus_passes(row["walk"]))
        check(label + " Esc 关窗并还焦入口", row["closed"] and row["restored"])

    b.step = "双主题焦点像素与可达热区"
    m["focus"], m["hot_targets"] = {}, {}
    for scheme in ("L", "D"):
        await b.theme(scheme)
        focus = await focus_pixels(b)
        m["focus"][scheme] = focus
        check("键盘焦点同位裁剪像素差 ≥2% 且可见焦点环",
              focus["changed_pct"] >= 2 and focus["aligned"] and focus["entry_focused"]
              and focus["after_style"] != focus["before_style"])
        candidates = await b.page.evaluate(HOT_TARGETS, HOT_SELECTORS)
        row = [{**control, **hot_target(control, [other for other in candidates if other is not control])}
               for control in candidates if control["target"]]
        m["hot_targets"][scheme] = row
        check("高频目标命名、24 px 或间距豁免且邻近中心无误命中",
              bool(row) and all(control["pass"] for control in row))
        await b.shot("target-sizes")
    escaped = sum(not item["inside"] for item in new["walk"])
    m["headline"] = (f"新建项目 Tab 逃逸 {escaped} 次，Esc 关闭 {new['closed']}；"
                     f"系统设置还焦 {sysmodal['restored']}；热区失败 "
                     f"{sum(not row['pass'] for rows in m['hot_targets'].values() for row in rows)} 个次")


async def ui18(b, _):
    check, m = results(b)
    b.step = "空搜索和空名称校验"
    await b.register()
    await b.right()
    await b.t("sidebar-search-btn").click()
    search = b.t("global-search-modal")
    await search.locator("input").fill("ZETA1040907NORESULT")
    empty = search.get_by_text("未找到匹配的项目或会话", exact=True)
    await empty.wait_for()
    check("搜索不存在名称显示空结果", await empty.is_visible())
    await b.shot("search-empty")
    await b.button("关闭搜索", search).click()
    field = await b.project_dialog()
    await b.button("创建").click()
    invalid = b.page.get_by_text("请输入项目名称", exact=True)
    check("项目空名提示指出字段且没有无效 POST",
          await invalid.is_visible() and not b.requests(r"^/api/projects$", method="POST"))
    await b.shot("project-empty-name")

    b.step = "一次性 503 项目创建与重试"
    name, reason = "恢复后的观测站", "服务暂时不可用，请重试"
    await field.fill(name)
    pattern = b.base + "/api/projects"
    hits = 0

    async def fail_once(route):
        nonlocal hits
        if route.request.method == "POST" and hits == 0:
            hits += 1
            await route.fulfill(status=503, json={"error": {"code": "ui_replay_503", "message": reason, "details": {}}})
        else:
            await route.fallback()

    await b.page.route(pattern, fail_once)
    b.injecting = True
    try:
        async with b.page.expect_response(lambda r: r.status == 503 and r.url == pattern):
            await b.button("创建").click()
        message = b.page.get_by_text(reason, exact=True)
        await message.wait_for()
        check("503 显示可读原因并保留项目名", await message.is_visible() and await field.input_value() == name)
        await b.shot("create-503-retained")
    finally:
        b.injecting = False
        await b.page.unroute(pattern, fail_once)
    await b.settle()
    async with b.page.expect_response(lambda r: r.request.method == "POST" and r.url == pattern) as retried:
        await b.button("创建").click()
    m["retry_status"] = (await retried.value).status
    retry = b.project(name)
    await retry.wait_for()
    tree = await b.api("/api/projects/tree")
    created = sum(row["name"] == name for row in tree["projects"])
    responses = b.requests(r"^/api/projects$", method="POST")
    m["fault"] = {"hits": hits, "post_statuses": [row["status"] for row in responses],
                  "created": created, "visible_reason": reason}
    check("仅注入一次并在一次重试后只创建一个项目",
          hits == created == await retry.count() == 1 and m["fault"]["post_statuses"] == [503, 201])
    await b.shot("retry-created")
    b.step = "独立无注入会话控制台与网络"
    mark = len(b.entries)
    async with b.open():
        await b.login()
        await b.new_session(b.project(name))
        await b.send(SHORT)
        check("无故障轮得到可见回复，没有静默失败",
              await b.page.get_by_text(SHORT_REPLY, exact=True).is_visible())
    normal = reconcile_network(b.entries[mark:])
    m["normal_network"] = normal
    check("正常操作中未解释一方网络错误和未处理异常均为零", not normal["unexpected"])
    m["headline"] = (f"创建状态 {m['fault']['post_statuses']}，重试生成 {created} 个项目；"
                     f"独立无故障会话未解释异常 {len(normal['unexpected'])} 条")


FLOWS = {f"UI-{number:02}": flow for number, flow in enumerate(
    (ui01, ui02, ui03, ui04, ui05, ui06, ui07, ui08, ui09, ui10, ui11, ui12, ui13, ui14, ui15, ui16, ui17, ui18), 1)}
