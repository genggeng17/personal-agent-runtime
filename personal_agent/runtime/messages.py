"""One event queue per workspace. No network calls while a transaction is open."""

import asyncio
import logging

from ..adapters.connector import CursorReset
from .store import atomic, require, uid

log = logging.getLogger(__name__)
WINDOW = 60
LIMIT = 20
POLL = 30


class MessageQueue:
    def __init__(self, access):
        self.access = access
        self.r = access.runtime
        self.db = self.r.db
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS incoming(
            source TEXT, external_id TEXT, queued INTEGER, sender TEXT, title TEXT,
            batch TEXT, PRIMARY KEY(source,external_id));
        CREATE INDEX IF NOT EXISTS incoming_batch ON incoming(source,batch,queued);
        CREATE INDEX IF NOT EXISTS incoming_pending ON incoming(source) WHERE queued IS NOT NULL;
        """)
        self.reconcile()

    def source(self, key):
        connector = self.access.connectors.get(key)
        return connector.events if connector else None

    def current(self, key):
        return self.r.find("listener", key) or dict(id=key, version=0, enabled=False)

    def permitted(self, item):
        key = item["id"]
        if not item["enabled"]:
            return False
        grant = self.access.catalog().get(key)
        return bool(
            self.source(key)
            and grant
            and grant["enabled"]
            and grant["ready"]
            and grant["version"] == item["grant"]
            and grant["scope"] == item["scope"]
        )

    @atomic
    def reconcile(self):
        for item in self.r.rows("listener"):
            if item["enabled"] and not self.permitted(item):
                self.disable(item["id"])

    def status(self, key):
        s = self.current(key)
        count, oldest = self.db.execute(
            "SELECT count(*),min(queued) FROM incoming WHERE source=? AND queued IS NOT NULL",
            (key,),
        ).fetchone()
        return dict(
            enabled=self.permitted(s),
            version=s["version"],
            pending=count,
            window=WINDOW,
            limit=LIMIT,
            oldest=oldest,
            last=s.get("last"),
            error=s.get("error"),
            summarize=s.get("summarize", False),
        )

    @atomic
    def disable(self, key):
        s = self.current(key)
        self.db.execute("DELETE FROM incoming WHERE source=?", (key,))
        self.r.put(
            "listener",
            dict(id=key, enabled=False, version=s["version"] + 1),
            "ListenerStopped",
        )

    async def configure(self, key, enabled, version, grant, summarize=False):
        source = self.source(key)
        require(source, "此连接不支持消息触发")
        item = self.access.catalog()[key]
        require(
            self.current(key)["version"] == version and item["version"] == grant,
            "授权已变化",
        )
        if not enabled:
            self.disable(key)
            return self.status(key)
        require(item["ready"] and item["enabled"], "请先授权此服务")
        require(not self.current(key)["enabled"], "已在监听")
        try:
            async with asyncio.timeout(25):
                page = await source.sync(None)
        except Exception:
            require(False, "初始化失败，请检查服务配置与授权")
        self.start(key, item, version, page.cursor, summarize)
        return self.status(key)

    @atomic
    def start(self, key, grant, version, cursor, summarize):
        require(
            self.current(key)["version"] == version
            and grant == self.access.catalog()[key],
            "授权已变化",
        )
        now = self.r.now()
        self.r.put(
            "listener",
            dict(
                id=key,
                enabled=True,
                version=version + 1,
                scope=grant["scope"],
                grant=grant["version"],
                cursor=cursor,
                last=now,
                next=now + POLL,
                failures=0,
                summarize=summarize,
            ),
            "ListenerStarted",
        )

    @atomic
    def accept(self, previous, page):
        key = previous["id"]
        if previous != self.current(key) or not self.permitted(previous):
            return False
        now = self.r.now()
        added = 0
        for message in page.messages:
            row = self.db.execute(
                """INSERT OR IGNORE INTO incoming
                (source,external_id,queued,sender,title) VALUES (?,?,?,?,?)""",
                (key, message.key, now, message.sender[:180], message.title[:350]),
            )
            added += row.rowcount
        self.r.fault("messages:before_cursor")
        self.r.put(
            "listener",
            dict(
                previous,
                cursor=page.cursor,
                next=now + (1 if page.more else POLL),
                last=now,
                error=None,
                failures=0,
            ),
            "MessagesQueued" if added else "ListenerSynced",
        )
        return True

    @atomic
    def failure(self, previous, reset):
        if previous != self.current(previous["id"]):
            return
        if reset:
            self.disable(previous["id"])
            stopped = self.current(previous["id"])
            stopped["error"] = "来源标识已变，请重新启用监听"
            self.r.put("listener", stopped, "ListenerReset")
            return
        n = min(previous["failures"] + 1, 6)
        self.r.put(
            "listener",
            dict(
                previous,
                failures=n,
                next=self.r.now() + min(600, 15 * 2**n),
                error="同步失败，将自动重试",
            ),
            "ListenerRetry",
        )

    async def poll(self, key):
        s = self.current(key)
        if not s["enabled"] or self.r.now() < s["next"] or not self.permitted(s):
            return
        try:
            async with asyncio.timeout(45):
                page = await self.source(key).sync(s["cursor"])
        except Exception as exc:
            self.failure(s, isinstance(exc, CursorReset))
            return
        self.accept(s, page)

    @atomic
    def claim(self, key):
        s = self.current(key)
        if not self.permitted(s):
            return
        # Only one consumer per source. Resume a frozen batch after restart.
        rows = self.db.execute(
            """SELECT rowid,sender,title,queued,batch FROM incoming
            WHERE source=? AND queued IS NOT NULL ORDER BY rowid LIMIT ?""",
            (key, LIMIT),
        ).fetchall()
        if not rows:
            return
        batch = rows[0][4]
        if batch:
            rows = [row for row in rows if row[4] == batch]
        else:
            if len(rows) < LIMIT and self.r.now() < rows[0][3] + WINDOW:
                return
            batch = uid()
            self.db.executemany(
                "UPDATE incoming SET batch=? WHERE rowid=?",
                [(batch, row[0]) for row in rows],
            )
        return s["version"], batch, [dict(sender=row[1], title=row[2]) for row in rows]

    @atomic
    def finish(self, key, version, batch, text):
        item = self.current(key)
        if version != item["version"] or not self.permitted(item):
            return False
        count = self.db.execute(
            """UPDATE incoming SET queued=NULL,sender=NULL,title=NULL,batch=NULL
            WHERE source=? AND batch=?""",
            (key, batch),
        ).rowcount
        if not count:
            return False
        self.r.fault("messages:before_notice")
        self.r.put(
            "notice",
            dict(
                id=batch,
                source=key,
                count=count,
                at=self.r.now(),
                text=f"{self.access.catalog()[key]['label']} · {count} 条新消息",
                detail=text[:13000],
            ),
            "MessageDigest",
        )
        return True

    async def process(self, key, model):
        work = self.claim(key)
        if not work:
            return
        version, batch, messages = work
        text = "\n".join(
            f"{m['sender'] or '未知发件人'} · {m['title'] or '无主题'}"
            for m in messages
        )
        if self.current(key)["summarize"]:
            try:
                async with asyncio.timeout(35):
                    summary = await model.summarize_messages(messages)
                if summary.strip():
                    text = summary[:1200] + "\n\n" + text
            except Exception:
                log.warning("Message digest fallback: %s", key)
        self.finish(key, version, batch, text)

    async def run(self, model):
        async def loop(key, polling):
            while True:
                try:
                    if polling:
                        await self.poll(key)
                    else:
                        await self.process(key, model)
                except Exception as exc:
                    log.warning("Message worker %s: %s", key, type(exc).__name__)
                    await asyncio.sleep(5)
                await asyncio.sleep(1)

        async with asyncio.TaskGroup() as group:
            for key, connector in self.access.connectors.items():
                if connector.events:
                    group.create_task(loop(key, True))
                    group.create_task(loop(key, False))
            await asyncio.Event().wait()
