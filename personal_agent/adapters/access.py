"""User grants are independent of local tool allowlists and account credentials."""

import hashlib
import json
import os
from functools import wraps

from ..runtime.store import atomic, require
from .tools import github_search, mailbox_ready, read_email, search_emails, web_search


def fingerprint(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


class Access:
    def __init__(self, runtime, devices, papers):
        self.runtime = runtime
        self.devices = devices
        self.papers = papers

    @property
    def db(self):
        return self.runtime.db

    def catalog(self):
        d = self.devices
        entries = {}

        def add(key, label, mode, ready, scope):
            previous = self.runtime.find("access", key)
            entries[key] = dict(
                id=key,
                label=label,
                mode=mode,
                ready=ready,
                enabled=bool(
                    previous
                    and previous["enabled"]
                    and (not ready or previous["scope"] == scope)
                ),
                version=previous["version"] if previous else 0,
                scope=scope if ready or not previous else previous["scope"],
            )

        add("github", "GitHub", "web", True, "public")
        add(
            "mail",
            "IMAP 邮箱",
            "mail",
            mailbox_ready(),
            fingerprint(os.getenv("IMAP_HOST"), os.getenv("IMAP_USER")),
        )
        add("files", "共享目录", "device", bool(d.ws and d.root), d.root)
        for name, schema in d.tools.items():
            key = fingerprint(d.server, name, schema)
            add(key, name, "mcp", True, key)
        for item in self.runtime.rows("access"):
            if item["mode"] == "mcp" and item["enabled"] and item["id"] not in entries:
                entries[item["id"]] = dict(item, ready=False)
        return entries

    @atomic
    def update(self, key, enabled, version, scope):
        item = self.catalog().get(key)
        require(
            item and item["version"] == version and item["scope"] == scope,
            "服务已变更，请刷新",
        )
        require(not enabled or item["ready"], "服务尚未连接")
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
            return [web_search, self.papers.arxiv_search] + (
                [guard(github_search)] if "github" in grants else []
            )
        if mode == "mail" and "mail" in grants:
            return [guard(search_emails), guard(read_email)]
        if mode == "device" and "files" in grants:
            return [guard(self.devices.local_files)]
        if mode == "mcp" and grants:
            allowed = {
                v["label"]: self.devices.tools[v["label"]] for v in grants.values()
            }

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
