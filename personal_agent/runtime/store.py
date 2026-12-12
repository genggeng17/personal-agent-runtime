"""Single event-loop owner. No await inside a transaction."""

import fcntl
import json
import sqlite3
import time
from functools import wraps
from uuid import uuid4


def uid():
    return uuid4().hex


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


class Conflict(Exception):
    pass


def require(condition, reason="状态已改变，请刷新"):
    if not condition:
        raise Conflict(reason)


def atomic(fn):
    @wraps(fn)
    def run(self, *args, **kwargs):
        if self.db.in_transaction:
            return fn(self, *args, **kwargs)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return fn(self, *args, **kwargs)

    return run


class Store:
    def __init__(self, path, clock=time.time, fault=lambda point: None):
        self.clock, self.fault = clock, fault
        self.lock = None
        if str(path) != ":memory:":
            self.lock = open(str(path) + ".lock", "a")
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS records(
            kind TEXT, id TEXT, goal TEXT, data TEXT NOT NULL,
            PRIMARY KEY(kind,id));
        CREATE INDEX IF NOT EXISTS by_goal ON records(kind,goal);
        CREATE INDEX IF NOT EXISTS by_status ON records(kind,json_extract(data,'$.status'));
        CREATE TABLE IF NOT EXISTS commands(key TEXT PRIMARY KEY, request TEXT, receipt TEXT);
        CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, at REAL, name TEXT, ref TEXT, detail TEXT);
        """)
        self.recover()

    def close(self):
        self.db.close()
        if self.lock:
            self.lock.close()

    def now(self):
        return int(self.clock())

    def find(self, kind, key):
        row = self.db.execute(
            "SELECT data FROM records WHERE kind=? AND id=?", (kind, key)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def get(self, kind, key):
        obj = self.find(kind, key)
        require(obj is not None, f"{kind} 不存在")
        return obj

    def rows(self, kind, goal=None, status=None, limit=None):
        sql = "SELECT data FROM records WHERE kind=?"
        args = [kind]
        if goal is not None:
            sql += " AND goal=?"
            args.append(goal)
        if status is not None:
            sql += " AND json_extract(data,'$.status')=?"
            args.append(status)
        sql += " ORDER BY rowid DESC"
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        return [json.loads(row[0]) for row in self.db.execute(sql, args)]

    def put(self, kind, obj, event=None):
        assert self.db.in_transaction
        obj.setdefault("id", uid())
        self.db.execute(
            """INSERT INTO records VALUES(?,?,?,?) ON CONFLICT(kind,id)
          DO UPDATE SET data=excluded.data, goal=excluded.goal""",
            (kind, obj["id"], obj.get("goal"), encode(obj)),
        )
        if event:
            self.emit(event, obj["id"])
        return obj

    def emit(self, name, ref, **detail):
        self.db.execute(
            "INSERT INTO events(at,name,ref,detail) VALUES(?,?,?,?)",
            (self.now(), name, ref, encode(detail)),
        )

    def events(self, after):
        return [
            dict(seq=i, at=t, name=n, ref=r, detail=json.loads(d))
            for i, t, n, r, d in self.db.execute(
                "SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT 100", (after,)
            )
        ]

    def command(self, key, operation, **payload):
        result = self._commit(key, operation, payload)
        self.fault("accepted")
        return result

    @atomic
    def _commit(self, key, operation, payload):
        require(key and len(key) <= 150, "缺少有效幂等键")
        request = encode([operation, payload])
        prev = self.db.execute(
            "SELECT request,receipt FROM commands WHERE key=?", (key,)
        ).fetchone()
        if prev:
            require(prev[0] == request, "幂等键已用于其他请求")
            return json.loads(prev[1])
        result = self.apply(operation, **payload)
        self.db.execute(
            "INSERT INTO commands VALUES(?,?,?)", (key, request, encode(result))
        )
        self.fault("before_commit")
        return result
