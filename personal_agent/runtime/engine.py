from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .control import OPEN, WEEK, Control
from .store import atomic, require, uid


def retry_delay(task, remaining):
    """Preserve normal exponential backoff away from the final window."""
    normal = 5 * 2 ** task["tries"]
    if "arxiv" not in task["sources"] or remaining > 120:
        return normal
    # Reserve time for a useful last attempt, not just another queue entry.
    return min(normal, max(1, min(2 ** task["tries"], remaining // 8)))


def read_budget(task, now):
    """Limit short arXiv tail reads, including connector queue time."""
    remaining = task["period"] - now
    if task["end"] != task["period"] - 60 or task["end"] - task["start"]["arxiv"] > 300:
        return None  # allow full windows the normal source timeout
    attempts = max(1, 4 - task["tries"])
    # Leave two seconds for checkpoint/sealing and three per further retry.
    available = remaining - 2 - 3 * (attempts - 1)
    if available < attempts * 5:
        # With a very short deadline a single useful read beats tiny slices.
        return max(0.1, remaining - 2)
    return available / attempts


class Runtime(Control):
    def stages(self, g):
        return [
            s
            for s in self.rows("stage", g["id"])
            if s["period"] == g["due"]
            and s["revision"] == g["revision"]
            and self.allowed(s["source"])
            and self.get("permission", s["source"])["version"] == s["permission"]
        ]

    def facts(self, g):
        """Only changes that invalidate a decision, never unrelated new clues."""
        return {
            "memory": [[m["id"], m["version"]] for m in self.memories(g["id"])],
            "work": [
                [t["id"], t["status"], t["done"]]
                for t in self.rows("task", g["id"])
                if t["period"] == g["due"]
            ],
        }

    def required_sources(self, g):
        # Scope revisions and permission changes invalidate old evidence.
        # A complete empty read counts. At cutoff also cover the final interval.
        checked = {
            stage["source"]
            for stage in self.stages(g)
            if stage["complete"]
            and (self.now() < g["due"] - 60 or stage["end"] >= g["due"] - 60)
        }
        return [s for s in g["sources"] if self.allowed(s) and s not in checked]

    def context(self, g):
        gid = g["id"]
        if g.get("kind") == "general":
            return dict(
                goal=g,
                now=self.now(),
                memories=self.memories(gid),
                tasks=[],
                questions=[],
            )
        last = self.rows("report", gid, limit=1)
        decisions = [
            b
            for b in self.rows("batch", gid, "done", limit=1)
            if b["version"] == g["version"]
        ]

        return dict(
            goal=g,
            seconds_until_due=max(0, g["due"] - self.now()),
            required_sources=self.required_sources(g),
            now=self.now(),
            sources=[s for s in g["sources"] if self.allowed(s)],
            tasks=[
                t
                for t in self.rows("task", gid)
                if t["period"] == g["due"] and t["revision"] == g["revision"]
            ],
            questions=self.rows("question", gid, "open"),
            last=last[0]["gaps"] if last else {},
            decision=decisions[0]["plan"] if decisions else None,
            memories=self.memories(gid),
            evidence=[
                {
                    **stage,
                    "papers": [
                        {k: p[k] for k in ("ref", "title") if k in p}
                        for p in stage["papers"][:15]
                    ],
                }
                for stage in self.stages(g)[:10]
            ],
        )

    def memories(self, gid, query=""):
        return [
            m
            for m in self.rows("memory")
            if m["enabled"]
            and m.get("goal") in (None, gid)
            and query.casefold() in m["text"].casefold()
            and (not m.get("expires") or m["expires"] > self.now())
        ][:20]

    def seal(self, g):
        now = self.now()
        due = g["due"]
        local = datetime.fromtimestamp(due, ZoneInfo(g["zone"]))
        skipped = max(0, (now - due) // WEEK)
        while skipped and (local + timedelta(weeks=skipped)).timestamp() > now:
            skipped -= 1
        while (local + timedelta(weeks=skipped + 1)).timestamp() <= now:
            skipped += 1
        end = int((local + timedelta(weeks=skipped)).timestamp())
        papers = {}
        start = g["cursors"].copy()
        for s in reversed(self.stages(g)):
            if s["at"] >= due:
                continue
            src = s["source"]
            if s["complete"] and s["start"] <= g["cursors"][src]:
                g["cursors"][src] = max(s["end"], g["cursors"][src])
            for paper in s["papers"]:
                papers[paper["ref"]] = paper
        cutoff = end - 60
        gaps = {src: [pos, cutoff] for src, pos in g["cursors"].items() if pos < cutoff}
        coverage = (
            "partial"
            if gaps and (papers or start != g["cursors"])
            else "unknown"
            if gaps
            else "matches"
            if papers
            else "empty"
        )
        notes = [
            t["answer"]
            for t in self.rows("task", g["id"])
            if t["period"] == due and t.get("answer") and t["revision"] == g["revision"]
        ]
        if self.rows("question", g["id"], "open"):
            notes.append("未及时答复，采用原授权范围")
        report = dict(
            id=f"{g['id']}/{end}",
            goal=g["id"],
            session=g["session"],
            topic=g["topic"],
            scope=g["period_scope"] if g["period_scope"] is not None else g["scope"],
            start=start,
            cutoff=cutoff,
            until=g["cursors"].copy(),
            due=end,
            at=now,
            late=now > end,
            skipped=skipped,
            coverage=coverage,
            success=not gaps,
            gaps=gaps,
            papers=list(papers.values()),
            notes=notes,
        )
        require(not self.find("report", report["id"]))
        self.put("report", report, "Delivered")
        self.fault("sealing")
        self.invalidate(g)
        g.pop("positions", None)
        g.update(
            due=int((local + timedelta(weeks=skipped + 1)).timestamp()),
            remaining=g["budget"],
            period_scope=None,
            version=g["version"] + 1,
        )
        self.put("goal", g, "NewPeriod")
        self.enqueue(g, "new_period")

    @atomic
    def tick(self):
        now = self.now()
        for g in self.rows("goal", status="active"):
            if g.get("kind") == "general":
                continue
            if now >= g["due"]:
                self.seal(g)
            elif g["next"] is not None and now >= g["next"]:
                g["next"] = None
                self.put("goal", g)
                self.enqueue(g, "due")
        for q in self.rows("question", status="open"):
            if q["expires"] <= now:
                q["status"] = "expired"
                self.put("question", q, "Expired")
                t = self.get("task", q["task"])
                t.update(status="done", answer="未及时答复，采用原授权范围")
                self.put("task", t, "DefaultUsed")
        for item in self.rows("appointment", status="pending"):
            if item["start"] <= now:
                self.put(
                    "notice",
                    dict(appointment=item["id"], text=item["title"], at=item["start"]),
                    "Reminder",
                )
                item["status"] = "sent"
                self.put("appointment", item, "AppointmentReminded")
        for s in self.rows("schedule"):
            if s["enabled"] and s["at"] <= now:
                interval = s["interval"]
                missed = (now - s["at"]) // interval if interval else 0
                fire = s["at"] + missed * interval
                if s.get("goal"):
                    self.enqueue(self.get("goal", s["goal"]), "schedule")
                else:
                    self.put(
                        "notice",
                        dict(schedule=s["id"], text=s["text"], at=fire, missed=missed),
                        "Reminder",
                    )
                s.update(
                    at=fire + interval,
                    enabled=bool(interval),
                    missed=missed,
                    version=s["version"] + 1,
                )
                self.put("schedule", s, "ScheduleFired")

    def reasons(self, b):
        def valid(e):
            if not e["rules"]:
                return True
            for key, v in e["rules"].items():
                r = self.get("trigger", key)
                if r["version"] == v and self.valid_rule(r):
                    return True
            return False

        return [e for e in b["reasons"] if valid(e)]

    @atomic
    def review(self):
        if self.rows("batch", status="running"):
            return
        now = self.now()
        for b in sorted(self.rows("batch", status="queued"), key=lambda b: b["due"]):
            if b["due"] > now:
                break
            g = self.get("goal", b["goal"])
            reasons = self.reasons(b)
            if (
                not reasons
                or g["status"] != "active"
                or g["blocked"]
                or not g["remaining"]
                or b["tries"] >= 3
            ):
                b["status"] = "obsolete"
                self.put("batch", b, "Skipped")
                continue
            if not any(self.allowed(s) for s in g["sources"]):
                b["status"] = "blocked"
                self.put("batch", b, "NoSources")
                continue
            if now >= g["due"] or min(e["due"] for e in reasons) > now:
                continue
            g["remaining"] -= 1
            self.put("goal", g)
            b.update(
                status="running",
                token=uid(),
                tries=b["tries"] + 1,
                version=g["version"],
                reasons=reasons,
                facts=self.facts(g),
            )
            self.put("batch", b, "ReviewStarted")
            ctx = self.context(g)
            ctx["reasons"] = reasons
            live_rules = [
                r for r in self.rows("trigger", g["id"]) if self.valid_rule(r)
            ]
            ctx["clues"] = [
                c
                for c in self.rows("clue")
                if g["id"] in c["matches"]
                and self.allowed(c["source"])
                and c.get("permission")
                == self.get("permission", c["source"])["version"]
                and any(
                    r["source"] == c["source"]
                    and r["event_type"] == c["event_type"]
                    and r["keyword"].casefold() in c["title"].casefold()
                    for r in live_rules
                )
                and c["observed"] >= g["due"] - WEEK
            ][:20]
            return b, ctx

    @atomic
    def decide(self, b, plan):
        live = self.get("batch", b["id"])
        g = self.get("goal", b["goal"])
        now = self.now()
        if (
            live["status"] != "running"
            or live["token"] != b["token"]
            or g["version"] != b["version"]
            or now >= g["due"]
        ):
            return False
        if self.facts(g) != b["facts"]:
            live.update(status="queued", due=now, tries=0)
            self.put("batch", live, "FactsChanged")
            return False
        required = self.required_sources(g)
        # Never depend on a planner response for a mandatory first/final read.
        fallback = bool(required) and (not plan or not plan["search"])
        if fallback:
            plan = dict(
                search=True,
                delay=plan["delay"] if plan else 300,
                reason="运行时补查未覆盖来源：" + ", ".join(required),
                planner_search=False if plan else None,
                planner_reason=plan.get("reason") if plan else None,
            )
        if not plan or self.reasons(b) != b["reasons"]:
            live.update(status="queued", due=now + 2 ** b["tries"])
            self.put("batch", live, "ReviewDeferred")
            return False
        live.update(status="done", plan=plan, at=now)
        self.put("batch", live, "Decided")
        tasks = self.context(g)["tasks"]
        if plan["search"] and any(
            t["kind"] == "search"
            and t["status"] in OPEN
            and t["end"] < min(now, g["due"] - 60)
            for t in tasks
        ):
            g["catch_up"] = True
        if plan["search"] and not any(
            t["kind"] == "search" and t["status"] in OPEN for t in tasks
        ):
            sources = (
                required if fallback else [s for s in g["sources"] if self.allowed(s)]
            )
            if sources and g["remaining"]:
                self.delegate(g, b, "search", sources)
        if g["question"] and not any(
            t["kind"] == "clarify" and t.get("closure") != "invalidated" for t in tasks
        ):
            self.delegate(g, b, "clarify", [])
        when = (
            min(now + max(30, plan["delay"]), g["due"] - 60)
            if now < g["due"] - 60
            else g["due"]
        )
        g["next"] = when if when < g["due"] and g["remaining"] else None
        self.put("goal", g, "ReviewScheduled")
        return True

    def delegate(self, g, b, kind, sources, parent=None):
        # Only a root review has a dispatch capability, never a task or job.
        require(
            parent is None and self.get("batch", b["id"])["goal"] == g["id"],
            "禁止递归委派",
        )
        now = self.now()
        t = dict(
            goal=g["id"],
            batch=b["id"],
            kind=kind,
            depth=1,
            version=g["version"],
            revision=g["revision"],
            period=g["due"],
            sources=sources,
            start=g.get("positions", g["cursors"]).copy(),
            end=min(now, g["due"] - 60),
            ready=now,
            status="waiting_input" if kind == "clarify" else "queued",
            tries=0,
            done=[],
        )
        self.put("task", t, "TaskCreated")
        if kind == "clarify":
            self.put(
                "question",
                dict(
                    task=t["id"],
                    goal=g["id"],
                    text=g["question"],
                    at=now,
                    expires=min(now + 3600, g["due"]),
                    status="open",
                    session=g["session"],
                ),
                "Asked",
            )
        return t

    @atomic
    def claim(self):
        now = self.now()
        queue = self.rows("task", status="queued") + self.rows("task", status="retry")
        for t in sorted(queue, key=lambda t: (t["period"], t["ready"])):
            if t["ready"] > now or t["period"] <= now:
                continue
            g = self.get("goal", t["goal"])
            if (
                g["status"] != "active"
                or g["version"] != t["version"]
                or (g["blocked"] and t["kind"] == "search")
            ):
                self.stop(t)
                continue
            if t["tries"] >= 3 or not g["remaining"]:
                self.stop(t, "failed")
                continue
            # A retry without checkpoints can absorb the final interval.
            # Never change the range of a partially committed multi-source task.
            cutoff = t["period"] - 60
            if (
                t["status"] == "retry"
                and t["sources"] == ["arxiv"]
                and not t["done"]
                and t["end"] < cutoff <= now
            ):
                t["end"] = cutoff
                g.pop("catch_up", None)
                self.emit("RetryExtended", t["id"], end=cutoff)
            g["remaining"] -= 1
            self.put("goal", g)
            t.update(status="running", attempt=uid(), tries=t["tries"] + 1)
            self.put(
                "attempt",
                dict(
                    id=t["attempt"],
                    goal=t["goal"],
                    task=t["id"],
                    at=now,
                    status="running",
                ),
            )
            return self.put("task", t, "Claimed")

    def valid(self, t):
        current = self.get("task", t["id"])
        g = self.get("goal", t["goal"])
        return (
            current["status"] == "running"
            and current["attempt"] == t["attempt"]
            and g["version"] == t["version"]
            and g["status"] == "active"
            and self.now() < t["period"]
        )

    @atomic
    def tool(self, t, src):
        require(self.valid(t) and src in t["sources"] and self.allowed(src))
        g = self.get("goal", t["goal"])
        self.emit("Reading", t["id"], attempt=t["attempt"], source=src)
        return dict(
            topic=g["topic"],
            source=src,
            start=t["start"][src],
            end=t["end"],
            scope=g["period_scope"] if g["period_scope"] is not None else g["scope"],
            preferences=[
                x["answer"] for x in self.context(g)["tasks"] if x.get("answer")
            ],
        )

    @atomic
    def checkpoint(self, t, src, papers, complete=True):
        if not self.valid(t) or src not in t["sources"] or not self.allowed(src):
            self.emit("LateReceipt", t["id"], attempt=t["attempt"])
            return False
        task = self.get("task", t["id"])
        if src in task["done"]:
            return True
        self.put(
            "stage",
            dict(
                id=t["id"] + "/" + src,
                goal=t["goal"],
                attempt=t["attempt"],
                revision=t["revision"],
                permission=self.get("permission", src)["version"],
                source=src,
                start=t["start"][src],
                end=t["end"],
                at=self.now(),
                period=t["period"],
                papers=papers,
                complete=complete,
            ),
            "Checkpoint",
        )
        task["done"].append(src)
        self.put("task", task, "Progress")
        if complete:
            g = self.get("goal", t["goal"])
            # Keep the original period boundary for reporting, resume from each saved read.
            positions = g.setdefault("positions", g["cursors"].copy())
            positions[src] = max(positions[src], t["end"])
            self.put("goal", g)
        return True

    def finish_attempt(self, t, state):
        a = self.get("attempt", t["attempt"])
        a.update(status=state, ended=self.now())
        self.put("attempt", a)

    @atomic
    def finish(self, t, error=None, *, retry_at=0):
        if not self.valid(t):
            self.emit("LateReceipt", t["id"], attempt=t["attempt"])
            return
        t = self.get("task", t["id"])
        g = self.get("goal", t["goal"])
        if error:
            now = self.now()
            delay = max(retry_delay(t, t["period"] - now), retry_at - now)
            can_retry = (
                t["tries"] < 3 and g["remaining"] and now + delay < t["period"] - 1
            )
            t.update(
                error=error,
                status="retry" if can_retry else "failed",
                ready=now + delay if can_retry else now,
            )
        else:
            require(set(t["sources"]) == set(t["done"]))
            t.update(status="done", error=None)
        self.finish_attempt(t, t["status"])
        self.put("task", t, "TaskUpdated")
        # A cutoff review may have waited for an older read. A failed read
        # must release it too, starting at the last committed cursor.
        if (
            t["kind"] == "search"
            and t["status"] in ("done", "failed")
            and g.pop("catch_up", False)
        ):
            self.put("goal", g)
            if not error or (
                t["end"] < g["due"] - 60 and max(self.now(), retry_at) < g["due"] - 2
            ):
                self.enqueue(g, "catch_up", max(0, retry_at - self.now()))
                return
        if t["status"] == "failed" or t["kind"] == "clarify":
            if not error:
                self.enqueue(g, "answer")
            elif max(self.now() + 60, retry_at) < g["due"]:
                self.enqueue(g, "gap", max(60, retry_at - self.now()))
