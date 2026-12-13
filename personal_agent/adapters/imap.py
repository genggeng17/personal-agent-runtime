"""IMAP read-only queries and header-only incremental event polling."""

import asyncio
import email
import imaplib
import json
import os
import ssl
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.policy import default

from .connector import CursorReset, Message, Page


@dataclass(frozen=True)
class Mailbox:
    host: str
    user: str
    password: str = field(repr=False)

    @classmethod
    def configured(cls, owner=True, account=None):
        prefix = "IMAP_" if owner else f"IMAP_{account}_"
        if not owner and not account:
            return None
        values = [os.getenv(prefix + k) for k in ("HOST", "USER", "PASSWORD")]
        return cls(*values) if all(values) else None

    @contextmanager
    def open(self):
        with imaplib.IMAP4_SSL(
            self.host, timeout=12, ssl_context=ssl.create_default_context()
        ) as client:
            client.login(self.user, self.password)
            if client.select("INBOX", readonly=True)[0] != "OK":
                raise ValueError("select")
            yield client

    @staticmethod
    def fetch(client, key, body=False):
        fields = (
            "BODY.PEEK[]<0.65536>"
            if body
            else "BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)]<0.16384>"
        )
        typ, data = client.uid("fetch", key, "(" + fields + ")")
        if typ != "OK" or not data or not isinstance(data[0], tuple):
            raise ValueError("fetch")
        msg = email.message_from_bytes(data[0][1], policy=default)
        item = dict(
            uid=int(key),
            sender=str(msg.get("From", ""))[:180],
            subject=str(msg.get("Subject", ""))[:350],
            date=str(msg.get("Date", ""))[:100],
        )
        if body:
            part = msg.get_body(preferencelist=("plain", "html"))
            item["body"] = part.get_content()[:8000] if part else ""
        return item

    def inbox(self, query="", uid=0):
        with self.open() as client:
            ids = (
                [str(uid).encode()]
                if uid > 0
                else client.uid("search", None, "ALL")[1][0].split()[-30:][::-1]
            )
            matches = []
            for key in ids:
                item = self.fetch(client, key, bool(uid))
                if (
                    query.casefold()
                    in (item["sender"] + " " + item["subject"]).casefold()
                ):
                    matches.append(item)
            return json.dumps(matches, ensure_ascii=False)[:12000]

    async def call(self, **kwargs):
        try:
            async with asyncio.timeout(25):
                return await asyncio.to_thread(self.inbox, **kwargs)
        except Exception:
            return "邮箱读取失败，请检查 IMAP 设置"

    async def search_emails(self, query: str = "") -> str:
        """按发件人或主题筛选收件箱最近30封邮件，返回 UID。"""
        return await self.call(query=query)

    async def read_email(self, uid: int) -> str:
        """按正整数 UID 读取收件箱邮件，正文可能截断。"""
        return await self.call(uid=uid) if uid > 0 else "无效 UID"

    def batch_body(self, external_id):
        epoch, key = external_id.split(":")
        with self.open() as client:
            if int(client.response("UIDVALIDITY")[1][0]) != int(epoch):
                raise CursorReset
            return self.fetch(client, key.encode(), True)["body"][:3000]

    def poll(self, cursor):
        with self.open() as client:
            # Bound the scan to the snapshot taken at SELECT. Never use N:* when
            # N exceeds the last existing UID (IMAP treats that as a reverse range).
            validity = int(client.response("UIDVALIDITY")[1][0])
            high = int(client.response("UIDNEXT")[1][0]) - 1
            if cursor is None:
                return Page(f"{validity}:{high}")
            epoch, last = map(int, cursor.split(":"))
            if epoch != validity or last > high:
                raise CursorReset
            if last == high:
                return Page(cursor)
            status, rows = client.uid("search", None, "UID", f"{last + 1}:{high}")
            if status != "OK" or not rows or not isinstance(rows[0], bytes):
                raise ValueError("search")
            ids = sorted({int(k) for k in rows[0].split() if last < int(k) <= high})
            events = []
            for key in ids[:40]:
                item = self.fetch(client, str(key).encode())
                events.append(
                    Message(f"{validity}:{key}", item["sender"], item["subject"])
                )
            more = len(ids) > 40
            return Page(f"{validity}:{ids[39] if more else high}", tuple(events), more)

    async def sync(self, cursor):
        return await asyncio.to_thread(self.poll, cursor)
