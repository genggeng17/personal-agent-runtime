import asyncio
import json
import os
import secrets
import time
from typing import Literal

import httpx
from fastapi import WebSocket, WebSocketDisconnect

from ..node import COMMANDS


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


async def list_repos(token):
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.get(
            "https://api.github.com/user/repos",
            headers={"Authorization": "Bearer " + token},
            params={"sort": "updated", "per_page": 30},
        )
        response.raise_for_status()
        return json.dumps(
            [(x["full_name"], x["html_url"], x["private"]) for x in response.json()]
        )[:8000]


class Devices:
    def __init__(self):
        self.ws = None
        self.root = self.server = self.service = ""
        self.changed = lambda: None
        self.pending = {}
        self.tools = {}

        self.pair_code = None
        self.pair_until = 0

    def issue_code(self):
        self.pair_code = secrets.token_urlsafe(24)
        self.pair_until = time.monotonic() + 300
        return self.pair_code

    async def connect(self, ws: WebSocket):
        token = os.getenv("NODE_TOKEN", "")
        auth = ws.headers.get("authorization", "").encode()
        if ws.headers.get("origin") or self.ws:
            return await ws.close(code=1008)
        prefix = ""
        if (
            self.pair_code
            and time.monotonic() < self.pair_until
            and secrets.compare_digest(auth, ("Pair " + self.pair_code).encode())
        ):
            self.pair_code = None
            # A new pairing must not inherit an older device's service grants.
            prefix = secrets.token_hex(12) + ":"
        elif len(token) < 32 or not secrets.compare_digest(
            auth, ("Bearer " + token).encode()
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
            self.pair_code = None
            self.ws = ws
            self.tools = hello["tools"]
            self.root = prefix + hello["root"] if hello.get("root") else ""
            self.server = prefix + hello["server"] if hello.get("server") else ""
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
