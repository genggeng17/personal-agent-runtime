"""Optional isolated browser smoke test with an installed Chrome."""

import os
import socket
import subprocess
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    env = dict(
        os.environ,
        AGENT_DB=str(Path(tmp) / "demo.sqlite"),
        AGENT_TOKEN="test-owner-only",
        AGENT_MODEL="",
        IMAP_HOST="mock.invalid",
        IMAP_USER="test@example.org",
        IMAP_PASSWORD="test-fixture",
    )
    proc = subprocess.Popen(
        [
            ".venv/bin/python",
            "-c",
            """
import sys,uvicorn
from personal_agent.adapters.imap import Mailbox
from personal_agent.adapters.connector import Page, Message
from personal_agent.runtime import messages
messages.POLL=1
async def fake(self,cursor):
    if cursor is None: return Page("0")
    if cursor=="0": return Page("20",tuple(Message(str(i),"demo@example.org",f"Mock subject {i}") for i in range(20)))
    return Page(cursor)
Mailbox.sync=fake
uvicorn.run("personal_agent.api.app:app",host="127.0.0.1",port=int(sys.argv[1]),log_level="warning",timeout_graceful_shutdown=2)
""",
            str(port),
        ],
        env=env,
    )
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            page = browser.new_context().new_page()
            page.set_default_timeout(6000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{port}")
            page.fill("#username", "agent")
            page.fill("#password", "test-owner-only")
            page.click("#loginButton")
            expect(page.locator("#mode")).to_contain_text("后台在线")
            expect(
                page.locator("#suggestions, #more, .foot [data-page=settings]")
            ).to_have_count(0)
            expect(page.get_by_role("button", name="设置", exact=True)).to_have_count(1)
            for width in (320, 375, 768, 1280):
                page.set_viewport_size(dict(width=width, height=800))
                if os.environ.get("PA_SCREENSHOTS"):
                    page.screenshot(
                        path=f"{os.environ['PA_SCREENSHOTS']}/home-{width}.png"
                    )
                assert page.evaluate(
                    "document.querySelector('#talk').scrollWidth <= document.querySelector('#talk').clientWidth"
                )
            page.click('nav [data-page="calendar"]')
            chat = page.context.new_page()
            chat.goto(page.url)
            chat.fill("#message", "新建日程 今天 14:00-15:00 同步验证")
            chat.click("#send")
            expect(chat.locator("#history")).to_contain_text("已添加到日历")
            expect(page.locator("#agenda")).to_contain_text("同步验证")
            chat.click(".fold")
            expect(chat.locator(".reply")).to_be_hidden()
            expect(chat.locator(".preview")).to_contain_text("同步验证")
            page.click("#agenda [data-edit]")
            page.fill('input[name="title"]', "读回验证")
            page.click("#save")
            expect(page.locator("#agenda")).to_contain_text("读回验证")
            chat.fill("#message", "今天有什么安排？")
            chat.click("#send")
            expect(chat.locator("#history")).to_contain_text("14:00–15:00 读回验证")
            expect(chat.locator(".reply:visible")).to_have_count(1)
            chat.reload()
            expect(chat.locator(".reply:visible")).to_have_count(1)
            chat.click("#foldAll")
            expect(chat.locator(".reply:visible")).to_have_count(0)
            chat.click("#foldAll")
            expect(chat.locator(".reply:visible")).to_have_count(2)
            chat.locator(".fold").last.press("Enter")
            expect(chat.locator(".reply").last).to_be_hidden()
            chat.click("#toggleRecent")
            expect(chat.locator("#recent")).to_be_hidden()
            chat.click("#find")
            expect(chat.locator("#recent")).to_be_visible()
            chat.click('nav [data-page="goals"]')
            expect(chat.locator("#foldAll")).to_be_hidden()
            chat.click("#return")
            expect(chat.locator(".reply").last).to_be_hidden()
            page.click("#agenda [data-remove]")
            page.click("#save")
            expect(page.locator("#agenda")).to_contain_text("当天还没有日程")
            chat.close()
            page.click("#newEvent")
            page.fill('input[name="title"]', "独立日程")
            page.click("#save")
            expect(page.locator("#agenda")).to_contain_text("独立日程")
            page.click("#agenda [data-edit]")
            page.fill('input[name="title"]', "本周讨论")
            page.click("#save")
            expect(page.locator("#agenda")).to_contain_text("本周讨论")
            page.click("#return")
            page.click('header [data-page="settings"]')
            page.click('button[data-do="grant"][data-id="mail"]')
            page.click("#save")
            page.click('[data-do="listen"]')
            page.click("#save")
            expect(page.locator('[data-do="listen"]')).to_have_text("停止监听")
            page.click("#bell")
            expect(page.locator("#letters")).to_contain_text("20 条新消息")
            page.click("#letters summary")
            expect(page.locator(".digest")).to_contain_text("Mock subject 19")
            page.click('header [data-page="settings"]')
            page.click('[data-do="listen"]')
            page.click("#save")
            expect(page.locator('[data-do="listen"]')).to_have_text("开启新消息监听")
            page.click("#inviteButton")
            code = page.input_value("#inviteCode")
            page.click("#back")
            page.click("#return")
            other = browser.new_page(viewport={"width": 375, "height": 760})
            other.set_default_timeout(6000)
            other.on("pageerror", lambda error: errors.append(str(error)))
            other.goto(page.url)
            other.click("#changeMode")
            other.fill("#username", "new_member")
            other.fill("#password", "sandbox-testing-123")
            other.fill("#invite", code)
            other.click("#loginButton")
            expect(other.locator("#accountName")).to_have_text("new_member")
            other.click("#expand")
            other.click('nav [data-page="calendar"]')
            expect(other.locator("#agenda")).to_contain_text("当天还没有日程")
            assert other.evaluate(
                "document.querySelector('#calendar').scrollWidth<=375"
            )
            other.click('header [data-page="settings"]')
            expect(other.locator("#computer")).to_be_hidden()
            expect(other.locator("#inviteButton")).to_be_hidden()
            other.click('[data-do="bind"][data-id="mail"]')
            other.fill('input[name="user"]', "mock@qq.com")
            other.fill('input[name="secret"]', "mock-code")
            other.click("#probe")
            expect(other.locator("#probeResult")).to_contain_text("连接成功")
            other.click("#save")
            expect(other.locator('[data-do="grant"][data-id="mail"]')).to_have_text(
                "撤销授权"
            )
            other.click('[data-do="grant"][data-id="mail"]')
            other.click("#save")
            expect(other.locator('[data-do="grant"][data-id="mail"]')).to_have_text(
                "授权"
            )
            other.click('[data-do="unbind"][data-id="mail"]')
            other.click("#save")
            expect(other.locator('[data-do="bind"][data-id="mail"]')).to_have_text(
                "绑定"
            )
            other.click("#logout")
            expect(other.locator("#loginButton")).to_be_visible()
            other.close()
            page.click('nav [data-page="calendar"]')
            page.click("#agenda [data-remove]")
            page.click("#save")
            expect(page.locator("#agenda")).not_to_contain_text("本周讨论")
            page.click("#return")
            page.fill("#message", "每周追踪 MoE")
            page.click("#talk button.primary")
            expect(page.locator("#history")).to_contain_text("已受理")
            expect(page).to_have_title("Personal Assistant")
            expect(page.locator("nav button")).to_have_text(["Goals", "日历"])
            assert page.locator("button").evaluate_all(
                "buttons=>buttons.every(b=>getComputedStyle(b).borderWidth==='0px')"
            )
            page.click('[data-page="goals"]')
            page.get_by_text("暂停", exact=True).click()
            expect(page.locator("#goalList")).to_contain_text("已暂停")
            page.reload()
            page.click('[data-page="goals"]')
            expect(page.locator("#goalList")).to_contain_text("已暂停")
            page.click('#goals [data-do="create"]')
            expect(page.locator('select[name="source"]')).to_be_hidden()
            page.fill('input[name="topic"]', "搬家准备")
            page.fill('textarea[name="scope"]', "列出预算")
            page.click("#save")
            expect(page.locator("#goalList")).to_contain_text("列出预算")
            move = page.locator("#goalList article").filter(has_text="搬家准备")
            move.get_by_text("取消目标", exact=True).click()
            page.click("#back")
            expect(move).to_be_visible()
            move.get_by_text("取消目标", exact=True).click()
            page.click("#save")
            expect(move).to_have_count(0)
            expect(page.locator("#related")).not_to_contain_text("搬家准备")
            page.reload()
            page.click('nav [data-page="goals"]')
            expect(page.locator("#goalList")).to_contain_text("已暂停")
            expect(move).to_have_count(0)
            page.set_viewport_size(dict(width=375, height=720))
            assert page.evaluate("document.documentElement.scrollWidth<=375")
            page.click("#expand")
            page.click('nav [data-page="calendar"]')
            page.click('[data-page="schedules"]')
            page.click('#schedules [data-do="schedule"]')
            page.fill('input[name="text"]', "开会")
            page.click("#save")
            expect(page.locator("#plans")).to_contain_text("开会")
            page.click("#expand")
            page.click("#theme")
            expect(page.locator("html")).to_have_class("dark")
            page.click("#new")
            page.click("#add")
            page.click('#fields [data-do="create"]')
            page.fill('input[name="topic"]', "Test")
            page.select_option('select[name="kind"]', "weekly")
            page.select_option('select[name="source"]', "demo")
            page.fill('input[name="question"]', "偏好？")
            page.click("#save")
            expect(page.locator("#modal")).not_to_be_visible()
            page.click("#expand")
            page.click('[data-page="goals"]')
            expect(
                page.locator("#goalList .progress").filter(has_text="偏好？")
            ).to_be_visible()
            page.click(".progress button:has-text('回答')")
            page.fill('input[name="answer"]', "性能")
            page.click("#save")
            expect(page.locator(".progress")).to_have_count(0)
            page.click('header [data-page="settings"]')
            expect(page.locator("#sources")).to_contain_text("arXiv")
            expect(page.locator("#sources")).to_contain_text("网页搜索")
            expect(page.locator("#nodeState")).to_have_text("未连接")
            expect(page.locator("#sources [role=switch]")).to_have_count(3)
            page.click('[data-id="github"]')
            expect(page.locator('[data-id="github"]')).to_have_attribute(
                "aria-checked", "false"
            )
            expect(page.locator("#modal")).not_to_be_visible()
            page.click('[data-id="github"]')
            expect(page.locator('[data-id="github"]')).to_have_attribute(
                "aria-checked", "true"
            )
            if os.environ.get("PA_SCREENSHOTS"):
                page.screenshot(path=f"{os.environ['PA_SCREENSHOTS']}/settings.png")
            page.click("#pair")
            expect(page.locator("#pairCommand")).to_contain_text("--pair")
            assert "NODE_TOKEN" not in page.inner_text("#modal")
            code = page.input_value("#pairCode")
            share = Path(tmp) / "AgentShare"
            share.mkdir()
            node = subprocess.Popen(
                [
                    ".venv/bin/python",
                    "-m",
                    "personal_agent.node",
                    f"ws://127.0.0.1:{port}/node",
                    str(share),
                    "--pair",
                ],
                stdin=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            try:
                node.stdin.write(code + "\n")
                node.stdin.close()
                expect(page.locator("#modal")).not_to_be_visible()
                expect(page.locator("#nodeState")).to_have_text("已连接")
                expect(page.locator("#deviceServices")).to_contain_text("Zotero")
                expect(page.locator("#deviceServices")).to_contain_text("Obsidian")
                page.click('[data-id="files"]')
                page.click("#save")
                expect(page.locator('[data-id="files"]')).to_have_text("撤销授权")
                page.click('[data-id="files"]')
                page.click("#save")
                expect(page.locator('[data-id="files"]')).to_have_text("授权")
            finally:
                node.terminate()
                node.wait(timeout=5)
            expect(page.locator("#nodeState")).to_have_text("未连接")
            assert page.evaluate("document.querySelector('#settings').scrollWidth<=375")
            page.click("#return")
            page.click("#expand")
            page.locator("[data-recent]").first.click()
            expect(page.locator("#history")).to_contain_text("已受理")
            demo = browser.new_page(timezone_id="America/New_York")
            demo.on("pageerror", lambda error: errors.append(str(error)))
            demo.goto(f"http://127.0.0.1:{port}/web/demo.html")
            expect(demo.locator("#recent button")).to_have_count(10)
            expect(demo.locator(".preview:visible")).to_have_count(1)
            demo.click('[data-recent="3"]')
            demo.click("#relatedDemo")
            expect(demo.locator("#agenda")).to_contain_text("准备纸箱")
            expect(demo.locator("#agenda")).to_contain_text("11:00")
            demo.click("#source")
            expect(demo.locator("#history")).to_contain_text("已在日历中改到")
            demo.click("#openGoals")
            demo.locator("#goalList button").last.click()
            expect(demo.locator("#history")).to_contain_text("电梯")
            demo.click('[data-recent="4"]')
            expect(demo.locator("table tbody tr")).to_have_count(3)
            demo.click('[data-recent="8"]')
            expect(demo.locator("pre").first).to_contain_text("def ")
            demo.set_viewport_size(dict(width=320, height=720))
            assert demo.evaluate("document.querySelector('#thread').scrollWidth<=320")
            demo.close()
            assert not errors, errors
            browser.close()
    finally:
        proc.terminate()
        proc.wait(timeout=10)
