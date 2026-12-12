import asyncio
import email
import imaplib
import json
import os
import secrets
from email.policy import default
from typing import Literal

import httpx
from fastapi import WebSocket, WebSocketDisconnect

from ..node import COMMANDS


def mailbox_ready():
    return all(os.getenv("IMAP_" + k) for k in ("HOST", "USER", "PASSWORD"))


def inbox(query="", uid=0):
    with imaplib.IMAP4_SSL(os.environ["IMAP_HOST"], timeout=10) as client:
        client.login(os.environ["IMAP_USER"], os.environ["IMAP_PASSWORD"])
        if client.select("INBOX", readonly=True)[0] != "OK":
            raise ValueError
        ids = (
            [str(uid).encode()]
            if uid > 0
            else client.uid("search", None, "ALL")[1][0].split()[-30:][::-1]
        )
        matches = []
        for key in ids:
            fields = (
                "BODY.PEEK[]<0.65536>"
                if uid
                else "BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)]"
            )
            typ, data = client.uid("fetch", key, "(" + fields + ")")
            if typ != "OK" or not isinstance(data[0], tuple):
                continue
            msg = email.message_from_bytes(data[0][1], policy=default)
            sender = str(msg.get("From", ""))
            subject = str(msg.get("Subject", ""))
            if query.casefold() not in (sender + " " + subject).casefold():
                continue
            item = dict(
                uid=int(key),
                sender=sender,
                subject=subject,
                date=str(msg.get("Date", "")),
            )
            if uid:
                body = msg.get_body(preferencelist=("plain", "html"))
                item["body"] = body.get_content()[:8000] if body else ""
            matches.append(item)
        return json.dumps(matches, ensure_ascii=False)[:12000]


async def search_emails(query: str = "") -> str:
    """按发件人或主题筛选收件箱最近30封邮件，返回 UID。"""
    return await mail_call(query=query)


async def read_email(uid: int) -> str:
    """按正整数 UID 读取收件箱邮件，正文可能截断。"""
    return await mail_call(uid=uid) if uid > 0 else "无效 UID"


async def mail_call(**kwargs):
    try:
        async with asyncio.timeout(25):
            return await asyncio.to_thread(inbox, **kwargs)
    except Exception:
        return "邮箱读取失败，请检查 IMAP 设置"


async def web_search(query: str) -> str:
    """通过 Exa 搜索公开网页，返回带链接的结果。禁止发送私人信息。"""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    try:
        async with (
            asyncio.timeout(18),
            streamable_http_client("https://mcp.exa.ai/mcp?tools=web_search_exa") as (
                read,
                write,
                _,
            ),
            ClientSession(read, write) as client,
        ):
            await client.initialize()
            r = await client.call_tool(
                "web_search_exa", {"query": query[:500], "numResults": 5}
            )
            return "\n".join(x.text for x in r.content if x.type == "text")[:10000]
    except Exception:
        return "网页检索不可用"


async def github_search(query: str) -> str:
    """按关键词搜索公开 GitHub 仓库。"""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(
                "https://api.github.com/search/repositories",
                params={"q": query[:240], "per_page": 6},
            )
            r.raise_for_status()
            return json.dumps(
                [(x["html_url"], x["description"]) for x in r.json()["items"]],
                ensure_ascii=False,
            )[:6000]
    except Exception:
        return "GitHub 检索不可用"


async def personal_repos() -> str:
    """列出当前 GitHub 账号可见、最近更新的 30 个仓库的名称、链接和可见性。"""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(
                "https://api.github.com/user/repos",
                headers={"Authorization": "Bearer " + os.environ["AGENT_GITHUB_TOKEN"]},
                params={"sort": "updated", "per_page": 30},
            )
            response.raise_for_status()
            return json.dumps(
                [(x["full_name"], x["html_url"], x["private"]) for x in response.json()]
            )[:8000]
    except Exception:
        return "GitHub 账号读取失败，请检查令牌与仓库权限"


class Devices:
    def __init__(self):
        self.ws = None
        self.root = self.server = self.service = ""
        self.changed = lambda: None
        self.pending = {}
        self.tools = {}

    async def connect(self, ws: WebSocket):
        token = os.getenv("NODE_TOKEN", "")
        if (
            len(token) < 32
            or ws.headers.get("origin")
            or not secrets.compare_digest(
                ws.headers.get("authorization", "").encode(),
                ("Bearer " + token).encode(),
            )
        ):
            return await ws.close(code=1008)
        await ws.accept()
        try:
            async with asyncio.timeout(6):
                hello = await ws.receive_json()
            if (
                self.ws
                or not isinstance(hello, dict)
                or not isinstance(hello.get("tools"), dict)
                or not all(
                    isinstance(hello.get(k, ""), str)
                    for k in ("root", "server", "service")
                )
                or (hello["tools"] and not hello.get("server"))
                or len(hello["tools"]) > 100
                or any(
                    not k or len(k) > 150 or not isinstance(v, dict)
                    for k, v in hello["tools"].items()
                )
                or len(json.dumps(hello)) > 48000
            ):
                return await ws.close(code=1008)
            self.ws = ws
            self.tools = hello["tools"]
            self.root = hello.get("root", "")
            self.server = hello.get("server", "")
            self.service = hello.get("service", "")
            self.changed()
            while True:
                msg = await ws.receive_json()
                future = self.pending.get(msg["id"])
                if future and not future.done():
                    future.set_result(str(msg["result"])[:16000])
        except (TimeoutError, WebSocketDisconnect, ValueError, KeyError, TypeError):
            pass
        finally:
            if self.ws is ws:
                self.ws = None
                self.tools = {}
                self.root = self.server = self.service = ""
                self.changed()
                for f in self.pending.values():
                    if not f.done():
                        f.set_result("设备已断开")

    async def call(self, **params):
        if not self.ws:
            return "设备离线"
        key = secrets.token_hex(16)
        self.pending[key] = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(16):
                await self.ws.send_json({"id": key, **params})
                return await self.pending[key]
        except (TimeoutError, WebSocketDisconnect, RuntimeError):
            return "设备请求超时或断开"
        finally:
            self.pending.pop(key, None)

    async def local_files(
        self,
        command: Literal[
            "list_files", "read_file", "search_files", "search_file_content"
        ],
        path: str = ".",
        query: str = "",
    ) -> str:
        """在已配对电脑的共享目录下列目录、读文本、按名称或内容搜索。path 是相对路径。搜索返回匹配路径。"""
        if command not in COMMANDS:
            return "未知命令"
        return await self.call(command=command, path=path, query=query)
