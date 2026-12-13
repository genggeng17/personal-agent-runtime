from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .store import Conflict, Store, atomic, require, uid

WEEK = 604800
SOURCES = ("demo", "archive", "arxiv")
OPEN = {"queued", "running", "waiting_input", "retry"}


def weekly(now, zone):
    try:
        local = datetime.fromtimestamp(now, ZoneInfo(zone))
    except (ValueError, ZoneInfoNotFoundError):
        raise Conflict("时区无效") from None
    friday = local.replace(hour=18, minute=0, second=0, microsecond=0) + timedelta(
        days=(4 - local.weekday()) % 7
    )
    return int((friday if friday > local else friday + timedelta(days=7)).timestamp())


class Control(Store):
    @atomic
    def recover(self):
        for src in SOURCES:
            if not self.find("permission", src):
                self.put("permission", dict(id=src, enabled=True, version=1))
        for task in self.rows("task", status="running"):
            self.finish_attempt(task, "interrupted")
            task.update(status="queued", ready=self.now())
            self.put("task", task, "Recovered")
        for batch in self.rows("batch", status="running"):
            batch.update(status="queued", token=None)
            self.put("batch", batch, "Recovered")

    def allowed(self, source):
        return self.get("permission", source)["enabled"]

    def enqueue(self, g, reason, delay=0, clue=None, rules=None):
        if g["status"] != "active" or g["remaining"] <= 0:
            return
        queued = self.rows("batch", g["id"], "queued")
        due = min(self.now() + delay, g["due"])
        batch = (
            queued[0]
            if queued
            else dict(goal=g["id"], status="queued", due=due, reasons=[], tries=0)
        )
        entry = dict(reason=reason, clue=clue, rules=rules, due=due)
        if entry not in batch["reasons"]:
            batch["reasons"].append(entry)
        batch["due"] = min(batch["due"], due)
        self.put("batch", batch, "ReviewQueued")

    def stop(self, task, status="cancelled"):
        if task["status"] not in OPEN:
            return
        if task["status"] == "running":
            self.finish_attempt(task, status)
        task["status"] = status
        self.put("task", task, "TaskClosed")
        for q in self.rows("question", task["goal"], "open"):
            if q["task"] == task["id"]:
                q["status"] = status
                self.put("question", q, "QuestionClosed")

    def invalidate(self, g):
        for t in self.rows("task", g["id"]):
            t["closure"] = "invalidated"
            self.stop(t)
        for b in self.rows("batch", g["id"]):
            if b["status"] in ("queued", "running"):
                b["status"] = "obsolete"
                self.put("batch", b)
        g.pop("catch_up", None)
        g["next"] = None

    def apply(self, op, id=None, version=None, **p):
        now = self.now()
        if op == "create":
            zone = p.get("zone", "Asia/Shanghai")
            if p.get("kind") == "general":
                require(
                    not p.get("due") and not p.get("question"), "通用目标不使用周报设置"
                )
                return self.put(
                    "goal",
                    dict(
                        id=uid(),
                        kind="general",
                        version=1,
                        revision=1,
                        status="active",
                        topic=p["topic"],
                        session=p.get("session", "main"),
                        scope=p.get("scope", ""),
                        sources=[],
                        due=None,
                        next=None,
                        remaining=0,
                    ),
                    "GoalCreated",
                )
            default = weekly(now, zone)
            due = p.get("due", default)
            require(now < due <= now + WEEK + 3600, "首次截止须在未来一周内")
            sources = p.get("sources", ["demo"])
            require(
                sources and all(s in SOURCES and self.allowed(s) for s in sources),
                "来源不可用",
            )
            budget = p.get("budget", 60)
            g = dict(
                id=uid(),
                version=1,
                revision=1,
                status="active",
                due=due,
                zone=zone,
                topic=p["topic"],
                session=p.get("session", "main"),
                sources=list(dict.fromkeys(sources)),
                scope=p.get("scope", ""),
                period_scope=None,
                question=p.get("question"),
                budget=budget,
                remaining=budget,
                next=None,
                blocked=False,
                cursors={s: due - WEEK - 60 for s in sources},
            )
            self.put("goal", g, "GoalCreated")
            self.enqueue(g, "created")
            return g
        if op in ("edit", "resume", "pause", "review", "cancel"):
            g = self.get("goal", id)
            require(g["status"] != "cancelled")
            if g.get("kind") == "general":
                require(
                    op != "review" and not ({"period_scope", "blocked"} & p.keys()),
                    "仅周报支持此操作",
                )
            if op == "review":
                require(
                    g["status"] == "active" and g["remaining"] > 0 and not g["blocked"]
                )
                self.enqueue(g, "manual")
                return g
            if op == "edit":
                require(version == g["version"], g)
                if "topic" in p and p["topic"] != g["topic"]:
                    g.update(
                        topic=p["topic"],
                        cursors={s: g["due"] - WEEK - 60 for s in g["sources"]},
                    )
                for k in ("scope", "period_scope", "blocked"):
                    if k in p:
                        g[k] = p[k]
                g["revision"] += 1
                g.pop("positions", None)
            else:
                require(op == "cancel" or (g["status"] == "paused") == (op == "resume"))
                g["status"] = {
                    "resume": "active",
                    "pause": "paused",
                    "cancel": "cancelled",
                }[op]
            self.invalidate(g)
            g["version"] += 1
            self.put("goal", g, "GoalUpdated")
            self.enqueue(g, op)
            return g
        if op == "cancel_task":
            t = self.get("task", id)
            require(t["status"] in OPEN)
            self.stop(t)
            if t["kind"] == "search":
                g = self.get("goal", t["goal"])
                g["blocked"] = True
                g["version"] += 1
                for sibling in self.rows("task", g["id"]):
                    if sibling["kind"] == "clarify" and sibling["status"] in OPEN:
                        sibling["version"] = g["version"]
                        self.put("task", sibling)
                g["next"] = None
                for b in self.rows("batch", g["id"]):
                    if b["status"] in ("queued", "running"):
                        b["status"] = "obsolete"
                        self.put("batch", b)
                self.put("goal", g, "SearchBlocked")
            return t
        if op == "answer":
            q = self.get("question", id)
            t = self.get("task", q["task"])
            g = self.get("goal", t["goal"])
            if q["status"] != "open" or now >= q["expires"] or g["status"] != "active":
                self.emit("LateAnswer", id, answer=p["answer"])
                return dict(id=id, accepted=False)
            q.update(status="answered", answer=p["answer"])
            self.put("question", q, "Answered")
            t.update(status="queued", ready=now, answer=p["answer"])
            self.put("task", t, "Resumed")
            return dict(id=id, accepted=True)
        if op in ("grant", "revoke"):
            perm = self.get("permission", id)
            perm.update(enabled=op == "grant", version=perm["version"] + 1)
            self.put("permission", perm, "PermissionChanged")
            for g in self.rows("goal"):
                if id in g["sources"] and g["status"] != "cancelled":
                    self.invalidate(g)
                    if "positions" in g:
                        g["positions"][id] = g["cursors"][id]
                    g["version"] += 1
                    self.put("goal", g, "GoalUpdated")
                    self.enqueue(g, op)
            return perm
        if op in ("appointment", "delete_appointment"):
            old = self.get("appointment", id) if id else None
            if old:
                require(old["version"] == version, "日程已变更，请刷新")
            if op == "delete_appointment":
                require(old)
                self.db.execute(
                    "DELETE FROM records WHERE kind='appointment' AND id=?", (id,)
                )
                self.emit("AppointmentDeleted", id)
                return dict(id=id, deleted=True)
            require(p["end"] > p["start"], "结束时间须晚于开始时间")
            unchanged = (
                old and old["start"] == p["start"] and old["remind"] == p["remind"]
            )
            status = (
                old["status"]
                if unchanged
                else ("pending" if p["remind"] and p["start"] > now else "silent")
            )
            return self.put(
                "appointment",
                dict(id=id or uid(), version=(version or 0) + 1, status=status, **p),
                "AppointmentChanged",
            )
        if op in ("schedule", "trigger", "memory"):
            if id:
                old = self.get(op, id)
                require(old["version"] == version, old)
                obj = {**old, **p, "version": version + 1}
            else:
                obj = dict(**p, version=1, enabled=True)
            if obj.get("goal"):
                g = self.get("goal", obj["goal"])
                if op == "trigger":
                    require(
                        obj["source"] in g["sources"] and self.allowed(obj["source"])
                    )
            return self.put(op, obj, op + "Changed")
        if op == "clue":
            return self.route(p)
        raise Conflict("未知操作")

    def valid_rule(self, r):
        return (
            r["enabled"]
            and self.allowed(r["source"])
            and (not r.get("expires") or r["expires"] > self.now())
        )

    def route(self, p):
        require(self.allowed(p["source"]))
        key = "|".join([p["source"], p["paper"], str(p["revision"])])
        if self.find("clue", key):
            return dict(id=key, duplicate=True)
        matches = {}
        for r in self.rows("trigger"):
            if (
                self.valid_rule(r)
                and r["source"] == p["source"]
                and r["event_type"] == p["event_type"]
                and r["keyword"].casefold() in p["title"].casefold()
            ):
                matches.setdefault(r["goal"], []).append(r)
        self.put(
            "clue",
            dict(
                id=key,
                observed=self.now(),
                permission=self.get("permission", p["source"])["version"],
                matches=list(matches),
                **p,
            ),
            "ClueStored",
        )
        for gid, rules in matches.items():
            fast = [r for r in rules if r["early"] and p["important"]]
            if fast:
                self.enqueue(
                    self.get("goal", gid),
                    "early",
                    min(r["window"] for r in fast),
                    key,
                    {r["id"]: r["version"] for r in fast},
                )
        self.emit(
            "Routed",
            key,
            matches={gid: [r["id"] for r in rs] for gid, rs in matches.items()},
        )
        return dict(id=key, matched=list(matches))
