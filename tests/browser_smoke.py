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
            page = browser.new_page()
            page.set_default_timeout(6000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{port}")
            page.fill("#username", "agent")
            page.fill("#password", "test-owner-only")
            page.click("#loginButton")
            expect(page.locator("#mode")).to_contain_text("后台在线")
            page.click('nav [data-page="calendar"]')
            page.click("#newEvent")
            page.fill('input[name="title"]', "独立日程")
            page.click("#save")
            expect(page.locator("#agenda")).to_contain_text("独立日程")
            page.click("#agenda [data-edit]")
            page.fill('input[name="title"]', "本周讨论")
            page.click("#save")
            expect(page.locator("#agenda")).to_contain_text("本周讨论")
            page.click("#return")
            page.click('.foot [data-page="settings"]')
            page.click('button[data-do="grant"][data-id="mail"]')
            page.click("#save")
            page.click('[data-do="listen"]')
            page.click("#save")
            expect(page.locator('[data-do="listen"]')).to_have_text("停止监听")
            page.click("#bell")
            expect(page.locator("#letters")).to_contain_text("20 条新消息")
            page.click("#letters summary")
            expect(page.locator(".digest")).to_contain_text("Mock subject 19")
            page.click('.foot [data-page="settings"]')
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
            other.click("#more")
            other.click('#options [data-page="settings"]')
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
            page.set_viewport_size(dict(width=375, height=720))
            assert page.evaluate("document.documentElement.scrollWidth<=375")
            page.click("#more")
            page.click('[data-page="schedules"]')
            page.click('#schedules [data-do="schedule"]')
            page.fill('input[name="text"]', "开会")
            page.click("#save")
            expect(page.locator("#plans")).to_contain_text("开会")
            page.click("#expand")
            page.click("#theme")
            expect(page.locator("html")).to_have_class("dark")
            page.click("#new")
            page.click('#suggestions [data-do="create"]')
            page.fill('input[name="topic"]', "Test")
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
            page.click("#more")
            page.click('#options [data-page="settings"]')
            expect(page.locator("#sources")).to_contain_text("arXiv")
            expect(page.locator("#sources")).to_contain_text("网页搜索")
            expect(page.locator("#connections")).to_contain_text("Zotero")
            expect(page.locator("#connections")).to_contain_text("Obsidian")
            expect(page.locator("#nodeState")).to_have_text("设备离线")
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
            page.click('[data-id="zotero"]')
            expect(page.locator("#modal")).to_contain_text("zotero_search_items")
            page.click("#back")
            assert page.evaluate("document.querySelector('#settings').scrollWidth<=375")
            page.click("#return")
            page.click("#expand")
            page.locator("[data-recent]").first.click()
            expect(page.locator("#history")).to_contain_text("已受理")
            assert not errors, errors
            browser.close()
    finally:
        proc.terminate()
        proc.wait(timeout=10)
