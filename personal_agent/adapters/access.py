"""User grants are independent of local tool allowlists and account credentials."""

import hashlib
import json
import os
from functools import wraps

from ..catalog import MCP_SERVICES
from ..runtime.store import atomic, require
from .tools import (
    github_search,
    mailbox_ready,
    personal_repos,
    read_email,
    search_emails,
    web_search,
)


def fingerprint(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


class Access:
    def __init__(self, runtime, devices, papers, owner=True):
        self.owner = owner
        self.runtime = runtime
        self.devices = devices
        self.papers = papers

    @property
    def db(self):
        return self.runtime.db

    def catalog(self):
        d = self.devices
        entries = {}

        def add(key, label, mode, ready, scope, tools=()):
            builtin = mode == "web"
            previous = self.runtime.find(
                "permission" if key == "arxiv" else "access", key
            )
            enabled = previous["enabled"] if previous else builtin
            if not builtin and previous:
                if ready and previous["scope"] != scope:
                    enabled = False
                if not ready:
                    scope = previous["scope"]
            entries[key] = dict(
                id=key,
                label=label,
                mode=mode,
                ready=ready,
                builtin=builtin,
                enabled=enabled,
                version=previous["version"] if previous else 0,
                scope=scope,
                tools=list(tools),
            )

        add("arxiv", "arXiv", "web", True, "public")
        add("web", "网页搜索", "web", True, "public")
        add("github", "GitHub 公开搜索", "web", True, "public")
        token = os.getenv("AGENT_GITHUB_TOKEN") if self.owner else None
        add(
            "personal_github",
            "GitHub 个人账号",
            "personal_github",
            bool(token),
            fingerprint(token),
        )
        add(
            "mail",
            "IMAP 邮箱",
            "mail",
            self.owner and mailbox_ready(),
            fingerprint(os.getenv("IMAP_HOST"), os.getenv("IMAP_USER"))
            if self.owner
            else "",
        )
        add("files", "共享目录", "device", bool(d.ws and d.root), d.root)
        for key, (label, names) in MCP_SERVICES.items():
            tools = {n: d.tools[n] for n in names if d.service == key and n in d.tools}
            add(
                key,
                label,
                key,
                bool(d.ws and tools),
                fingerprint(key, d.server, tools),
                tools,
            )
        return entries

    @atomic
    def update(self, key, enabled, version, scope):
        item = self.catalog().get(key)
        require(
            item and item["version"] == version and item["scope"] == scope,
            "服务已变更，请刷新",
        )
        require(not enabled or item["ready"], "服务尚未连接")
        if key == "arxiv":
            self.runtime.apply("grant" if enabled else "revoke", id=key)
            return self.catalog()[key]
        item.update(enabled=enabled, version=version + 1)
        return self.runtime.put("access", item, "AccessChanged")

    def available(self, mode):
        if mode == "none":
            return []

        def active():
            return {
                k: v
                for k, v in self.catalog().items()
                if v["mode"] == mode and v["enabled"] and v["ready"]
            }

        grants = active()

        def guard(fn):
            @wraps(fn)
            async def checked(*args, **kwargs):
                if grants != active():
                    return "授权已变化，请重新提问"
                result = await fn(*args, **kwargs)
                return result if grants == active() else "授权已变化，已丢弃结果"

            return checked

        if mode == "web":
            providers = {
                "web": web_search,
                "arxiv": self.papers.arxiv_search,
                "github": github_search,
            }
            return [guard(fn) for key, fn in providers.items() if key in grants]
        if mode == "personal_github" and mode in grants:
            return [guard(personal_repos)]
        if mode == "mail" and "mail" in grants:
            return [guard(search_emails), guard(read_email)]
        if mode == "device" and "files" in grants:
            return [guard(self.devices.local_files)]
        if mode in MCP_SERVICES and mode in grants:
            allowed = {name: self.devices.tools[name] for name in grants[mode]["tools"]}

            async def local_mcp(name: str = "", args: dict | None = None) -> str:
                """留空列出已授权本机 MCP 工具，传入名称和参数调用一项。"""
                if not name:
                    return json.dumps(allowed)[:12000]
                if name not in allowed:
                    return "未授权"
                return await self.devices.call(
                    command="mcp", name=name, args=args or {}
                )

            return [guard(local_mcp)]
        return []
