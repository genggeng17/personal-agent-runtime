"""User grants are independent of local tool allowlists and account credentials."""

import hashlib
import json
import os
import time
from collections import deque
from functools import wraps

from ..catalog import MCP_SERVICES
from ..runtime.messages import MessageQueue
from ..runtime.store import atomic, require
from .connector import Connector
from .credentials import SERVICES, Vault, verify
from .imap import Mailbox
from .tools import (
    github_search,
    list_repos,
    web_search,
)


def fingerprint(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


class Access:
    def __init__(self, runtime, devices, papers, owner=True, account=None):
        self.probes = deque()
        self.runtime = runtime
        self.owner = owner
        self.legacy_mail = Mailbox.configured(owner, account)
        self.vault = Vault(self.db, account)
        self.bound = {key: self.vault.load(key) for key in SERVICES}
        mail = self.mailbox
        self.connectors = {
            "mail": Connector(
                (mail.search_emails, mail.read_email) if mail else (), mail
            ),
            "web": Connector((web_search,)),
            "arxiv": Connector((papers.arxiv_search,))
            if hasattr(papers, "arxiv_search")
            else Connector(()),
            "github": Connector((github_search,)),
            "personal_github": Connector((self.personal_repos,)),
            "files": Connector((devices.local_files,)),
        }
        self.devices = devices
        self.papers = papers
        self.messages = MessageQueue(self)

    @property
    def db(self):
        return self.runtime.db

    @property
    def mailbox(self):
        entry = self.bound["mail"]
        if entry is None:
            return self.legacy_mail
        if not entry.get("locked"):
            return Mailbox(entry["host"], entry["user"], entry["password"])

    @property
    def github_token(self):
        entry = self.bound["personal_github"]
        if entry is not None:
            return entry.get("token")
        if self.owner:
            return os.getenv("AGENT_GITHUB_TOKEN")

    async def personal_repos(self) -> str:
        """列出授权账号最近更新的 30 个仓库的名称、链接和可见性。"""
        try:
            return await list_repos(self.github_token)
        except Exception:
            return "GitHub 账号读取失败，请检查令牌与仓库权限"

    async def configure(self, key, op, version, user, secret, valid):
        require(
            key in SERVICES and self.catalog()[key]["version"] == version,
            "服务已变更，请刷新",
        )
        if op == "unbind":
            require(self.bound[key], "尚未绑定")
            values = None
        else:
            if op == "retest":
                saved = self.bound[key]
                require(saved and not saved.get("locked"), "请先绑定凭据")
                user = saved.get("user", "")
                secret = saved.get("password") or saved.get("token")
            now = time.monotonic()
            while self.probes and self.probes[0] < now - 60:
                self.probes.popleft()
            require(len(self.probes) < 10, "连接测试频繁，请稍后再试")
            self.probes.append(now)
            values = await verify(key, user, secret)
            require(
                valid() and self.catalog()[key]["version"] == version,
                "会话或授权已变化",
            )
            if op in ("test", "retest"):
                return {"ok": True}
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.vault.save(key, values)
            if key == "mail":
                self.messages.disable(key)
            binding = self.vault.load(key)
            require(not binding or not binding.get("locked"), "无法读取凭据")
            self.runtime.put(
                "access",
                dict(
                    id=key,
                    enabled=bool(binding),
                    scope=binding["scope"] if binding else "",
                    version=version + 1,
                ),
                "AccessChanged",
            )
        self.bound[key] = binding
        if key == "mail":
            mail = self.mailbox
            self.connectors[key] = Connector(
                (mail.search_emails, mail.read_email) if mail else (), mail
            )
        return self.catalog()[key]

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
            entry = self.bound.get(key)
            if entry:
                scope = entry.get("scope", "")
                enabled = bool(
                    ready
                    and previous
                    and previous["enabled"]
                    and previous["scope"] == scope
                )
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
                hint=(entry["user"][:1] + "***@" + entry["user"].split("@")[-1])
                if entry and "user" in entry
                else "",
                bound=bool(entry),
                locked=bool(entry and entry.get("locked")),
            )

        add("arxiv", "arXiv", "web", True, "public")
        add("web", "网页搜索", "web", True, "public")
        add("github", "GitHub 公开搜索", "web", True, "public")
        token = self.github_token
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
            bool(self.mailbox),
            fingerprint(self.mailbox.host, self.mailbox.user) if self.mailbox else "",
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
        if key in self.connectors and self.connectors[key].events:
            self.messages.disable(key)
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

        if mode not in MCP_SERVICES:
            return [
                guard(fn)
                for key in self.connectors
                if key in grants
                for fn in self.connectors[key].tools
            ]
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
