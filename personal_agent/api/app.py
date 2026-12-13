import asyncio
import os
import re
import secrets
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from weakref import WeakValueDictionary

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from ..adapters.access import Access
from ..adapters.papers import Papers
from ..adapters.tools import Devices
from ..agents.model import Remote, Stub
from ..runtime.engine import Runtime
from ..runtime.service import Service
from ..runtime.store import Conflict, atomic, encode, require
from . import schemas as s
from .accounts import portal
from .calendar_chat import calendar_reply


class AppRuntime(Runtime):
    def context_version(self, gid):
        g = self.get("goal", gid) if gid else None
        return [
            g["version"] if g else None,
            g["due"] if g else None,
            [[m["id"], m["version"]] for m in self.memories(gid)],
        ]

    @atomic
    def device_changed(self):
        self.emit("DeviceChanged", "node")

    @atomic
    def turn(self, key, chat, reply=None, grants=None):
        data = chat.model_dump()
        prev = self.find("turn", key)
        if prev:
            require(prev["request"] == data, "对话幂等键冲突")
            require(
                prev.get("context_version") == self.context_version(chat.goal)
                or prev.get("controlled"),
                "上下文已变化",
            )
            return prev
        text = chat.message
        controlled = reply is None
        calendar = False
        if controlled:
            reply = calendar_reply(self, key, chat)
            calendar = reply is not None
        if reply is None:
            if match := re.fullmatch(r"每周追踪\s*(.{1,120})", text):
                require(self.allowed(self.default_source), "请先在设置中启用论文来源")
                g = self.command(
                    "chat/" + key,
                    "create",
                    topic=match[1],
                    session=chat.session,
                    sources=[self.default_source],
                )
                reply = f"周报已受理，目标 {g['id']}，来源 {self.default_source}。"
            elif (
                chat.goal
                and self.get("goal", chat.goal).get("kind") != "general"
                and (text.startswith("这期只看") or text.startswith("以后只看"))
                and len(text) > 4
            ):
                g = self.get("goal", chat.goal)
                field = "period_scope" if text.startswith("这期") else "scope"
                self.command(
                    "chat/" + key,
                    "edit",
                    id=g["id"],
                    version=g["version"],
                    **{field: text[4:]},
                )
                reply = (
                    "已保存"
                    + ("当期" if field == "period_scope" else "长期")
                    + "要求。"
                )
            else:
                return None
        return self.put(
            "turn",
            dict(
                id=key,
                request=data,
                context_version=self.context_version(chat.goal),
                controlled=controlled,
                calendar=calendar,
                grants=grants,
                reply=reply,
                session=chat.session,
                goal=chat.goal,
                at=self.now(),
            ),
            "Replied",
        )

    def history(self, session, goal):
        return [
            t
            for t in self.rows("turn", goal)
            if t["session"] == session and t["goal"] == goal
        ][:30]

    def snapshot(self):
        result = {
            kind: self.rows(
                kind,
                limit=100 if kind in ("report", "task", "notice", "question") else None,
            )
            for kind in (
                "goal",
                "task",
                "question",
                "schedule",
                "appointment",
                "notice",
                "permission",
                "report",
                "trigger",
            )
        }

        for report in result["report"]:
            report["papers"] = [
                p
                for p in report["papers"]
                if p["source"] == "arxiv" or self.allowed(p["source"])
            ]
        return result


def stream(data, event="message", seq=None):
    prefix = f"id: {seq}\n" if seq is not None else ""
    return f"{prefix}event: {event}\ndata: {encode(data)}\n\n"


def create_app(
    path=None,
    clock=None,
    model=None,
    papers=None,
    background=True,
    token=None,
    managed=False,
    owner=True,
    account=None,
):
    locks = WeakValueDictionary()
    capacity = asyncio.Semaphore(4)

    @asynccontextmanager
    async def lifespan(app):
        nonlocal r, agent
        agent = model or (
            Remote(os.environ["AGENT_MODEL"]) if os.getenv("AGENT_MODEL") else Stub()
        )
        r = AppRuntime(
            path or os.getenv("AGENT_DB", "personal.sqlite"),
            **({"clock": clock} if clock else {}),
        )
        app.state.runtime = r
        r.default_source = "arxiv" if isinstance(agent, Remote) else "demo"
        adapter = papers or Papers()
        app.state.access = Access(r, devices, adapter, owner=owner, account=account)
        devices.changed = r.device_changed
        r.tick()
        runner = (
            asyncio.create_task(Service(r, agent, adapter).run())
            if background
            else None
        )
        app.state.runner = runner
        queue = app.state.access.messages
        listener = asyncio.create_task(queue.run(agent)) if background else None
        try:
            yield
        finally:
            if listener:
                listener.cancel()
                with suppress(asyncio.CancelledError):
                    await listener
            if runner:
                runner.cancel()
                with suppress(asyncio.CancelledError):
                    await runner
            r.close()

    r = agent = None
    app = FastAPI(lifespan=lifespan, title="Personal Agent")
    devices = Devices()
    app.websocket("/node")(devices.connect)
    password = token if token is not None else os.getenv("AGENT_TOKEN")

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if managed:
            if "session_valid" not in request.scope:
                return JSONResponse({}, 401)
        elif password:
            import base64

            expected = (
                "Basic " + base64.b64encode(("agent:" + password).encode()).decode()
            )
            if not secrets.compare_digest(
                request.headers.get("Authorization", "").encode(), expected.encode()
            ):
                return JSONResponse(
                    {},
                    401,
                    headers={"WWW-Authenticate": 'Basic realm="Personal Agent"'},
                )
        elif (
            request.url.hostname not in ("127.0.0.1", "localhost", "testserver", "::1")
            or request.client
            and request.client.host not in ("127.0.0.1", "::1", "testclient")
        ):
            return JSONResponse({"detail": "请配置 AGENT_TOKEN"}, 403)
        if request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
            return JSONResponse({}, 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Conflict)
    async def conflict(req, exc):
        return JSONResponse({"detail": exc.args[0]}, 409)

    app.mount(
        "/web", StaticFiles(directory=Path(__file__).with_name("web")), name="web"
    )

    @app.get("/sessions")
    async def sessions():
        recent = {}
        for turn in r.rows("turn", limit=500):
            key = (turn["session"], turn["goal"])
            recent.setdefault(
                key,
                dict(
                    session=turn["session"],
                    goal=turn["goal"],
                    at=turn["at"],
                    title=turn["request"]["message"][:55],
                ),
            )
        return list(recent.values())[:60]

    @app.get("/")
    async def index():
        return FileResponse(Path(__file__).with_name("index.html"))

    @app.post("/device/pair")
    async def pair_device():
        if not managed or not owner:
            raise HTTPException(403, "仅管理员可配对电脑")
        require(not devices.ws, "请先断开当前电脑")
        return {"code": devices.issue_code()}

    @app.get("/state")
    async def state():
        return dict(
            **r.snapshot(),
            connections=list(app.state.access.catalog().values()),
            device=bool(devices.ws),
            mailbox=bool(app.state.access.mailbox),
            listeners={
                k: app.state.access.messages.status(k)
                for k, c in app.state.access.connectors.items()
                if c.events
            },
            model=getattr(agent, "label", None),
            mode="stub" if isinstance(agent, Stub) else "model",
            running=bool(app.state.runner and not app.state.runner.done()),
        )

    @app.get("/goals")
    async def goals():
        return r.rows("goal")

    @app.get("/goals/{id}")
    async def goal(id: str):
        return r.context(r.get("goal", id))

    @app.get("/tasks/{id}")
    async def task(id: str):
        t = r.get("task", id)
        return dict(
            **t, attempts=[a for a in r.rows("attempt", t["goal"]) if a["task"] == id]
        )

    @app.get("/tasks")
    async def tasks():
        return r.rows("task")

    @app.get("/memory")
    async def memory(goal: str | None = None, q: str = ""):
        return r.memories(goal, q)

    @app.get("/history")
    async def history(session: str, goal: str | None = None, q: str = ""):
        return [
            t
            for t in r.history(session, goal)
            if q.casefold() in (t["request"]["message"] + t["reply"]).casefold()
        ]

    key = Header(alias="Idempotency-Key", min_length=1, max_length=120)

    def register(route, operation, schema, edit=False):
        if edit:

            async def update(id: str, body: schema, k: str = key):
                return r.command(
                    k, operation, id=id, **body.model_dump(exclude_none=True)
                )

            app.patch(route + "/{id}", name="update_" + operation)(update)
        else:

            async def create(body: schema, k: str = key):
                fields = body.model_dump(exclude_none=True)
                if operation == "create" and "sources" not in body.model_fields_set:
                    fields["sources"] = [r.default_source]
                return r.command(k, operation, **fields)

            app.post(route, name="add_" + operation)(create)

    for route, op, schema, patch in [
        ("/goals", "create", s.Goal, s.Edit),
        ("/appointments", "appointment", s.Appointment, s.AppointmentEdit),
        ("/schedules", "schedule", s.Schedule, s.ScheduleEdit),
        ("/triggers", "trigger", s.Trigger, s.Toggle),
        ("/memory", "memory", s.Memory, s.MemoryEdit),
        ("/clues", "clue", s.Clue, None),
    ]:
        register(route, op, schema)
        if patch:
            register(route, "edit" if op == "create" else op, patch, True)

    @app.delete("/appointments/{id}")
    async def delete_appointment(id: str, version: int, k: str = key):
        return r.command(k, "delete_appointment", id=id, version=version)

    @app.post("/goals/{id}/{action}")
    async def control(id: str, action: str, k: str = key):
        if action not in ("pause", "resume", "cancel", "review"):
            raise HTTPException(404)
        return r.command(k, action, id=id)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        # FastAPI default errors include the input, which can contain credentials.
        return JSONResponse({"detail": "请检查输入格式"}, 422)

    @app.post("/connections/{id}/credentials")
    async def configure(id: str, body: s.Binding, request: Request, k: str = key):
        if request.url.scheme != "https" and request.url.hostname not in (
            "testserver",
            "127.0.0.1",
            "localhost",
            "::1",
        ):
            raise HTTPException(403, "绑定凭据需要 HTTPS")
        return await app.state.access.configure(
            id,
            valid=request.scope.get("session_valid", lambda: True),
            **body.model_dump(),
        )

    @app.post("/notices/{id}/decision")
    async def decision(id: str, body: s.Decision, k: str = key):
        return app.state.access.messages.decide(id, **body.model_dump())

    @app.patch("/connections/{id}/listener")
    async def listen(id: str, body: s.Listener, k: str = key):
        return await app.state.access.messages.configure(id, **body.model_dump())

    @app.patch("/connections/{id}")
    async def connection(id: str, body: s.Grant, k: str = key):
        return app.state.access.update(id, **body.model_dump(exclude_none=True))

    @app.post("/permissions/{id}/{action}")
    async def permission(id: str, action: str, k: str = key):
        if id == "arxiv":
            raise HTTPException(409, "请在设置页管理 arXiv")
        if action not in ("grant", "revoke"):
            raise HTTPException(404)
        return r.command(k, action, id=id)

    @app.post("/tasks/{id}/cancel")
    async def cancel(id: str, k: str = key):
        return r.command(k, "cancel_task", id=id)

    @app.post("/questions/{id}/answer")
    async def answer(id: str, body: s.Answer, k: str = key):
        return r.command(k, "answer", id=id, answer=body.answer)

    @app.get("/events")
    async def events(
        request: Request, after: int = 0, last_event_id: int | None = Header(None)
    ):
        async def feed():
            cursor = last_event_id if last_event_id is not None else after
            high = r.db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]
            if cursor <= 0 or cursor > high:
                cursor = high
                yield stream(r.snapshot(), "snapshot", cursor)
            idle = 0
            while request.scope.get("session_valid", lambda: True)():
                items = r.events(cursor)
                for item in items:
                    cursor = item["seq"]
                    yield stream(item, "change", cursor)
                if len(items) < 100:
                    await asyncio.sleep(0.5)
                    idle += 1
                    if idle % 30 == 0:
                        yield ": heartbeat\n\n"

        return StreamingResponse(
            feed(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    @app.post("/chat")
    async def chat(request: Request, body: s.Chat, k: str = key):
        lock = locks.setdefault(body.session, asyncio.Lock())

        async def respond():
            async with lock:
                try:
                    if body.goal:
                        g = r.get("goal", body.goal)
                    receipt = r.turn(k, body)
                    if receipt:
                        yield stream(receipt["reply"])
                        return
                    version = r.context_version(body.goal)

                    def grants():
                        return (
                            sorted(
                                (x["id"], x["version"])
                                for x in app.state.access.catalog().values()
                                if x["mode"] == body.tools
                                and x["ready"]
                                and x["enabled"]
                            )
                            if body.tools not in ("web", "none")
                            else []
                        )

                    scope = encode(grants())
                    ctx = r.context(g) if body.goal else dict(memories=r.memories(None))
                    if body.goal and g.get("kind") == "general":
                        ctx["goal"] = {
                            k: g[k] for k in ("kind", "topic", "scope", "status")
                        }
                    ctx["history"] = [
                        dict(user=t["request"]["message"], assistant=t["reply"])
                        for t in reversed(r.history(body.session, body.goal)[:8])
                        if not t.get("calendar")
                        and t.get("context_version") == version
                        and t["request"].get("tools", "none") == body.tools
                        and (body.tools in ("web", "none") or t.get("grants") == scope)
                    ]
                    reply = ""
                    async with capacity, asyncio.timeout(60):
                        require(encode(grants()) == scope, "授权已变化，请重试")
                        tools = (
                            app.state.access.available(body.tools)
                            if isinstance(agent, Remote)
                            else []
                        )
                        if body.tools not in ("none", "web"):
                            require(
                                tools and isinstance(agent, Remote),
                                "所选工具未连接或处于演示模式",
                            )
                        response = (
                            agent.chat(ctx, body.message, tools)
                            if tools
                            else agent.chat(ctx, body.message)
                        )
                        async for part in response:
                            require(
                                request.scope.get("session_valid", lambda: True)()
                                and r.context_version(body.goal) == version
                                and encode(grants()) == scope,
                                "上下文已变化，请重试",
                            )
                            reply += part
                            yield stream(part)
                    r.turn(k, body, reply, scope)
                except Exception as exc:
                    yield stream(
                        str(exc) if isinstance(exc, Conflict) else "回复中断，请重试",
                        "failure",
                    )

        return StreamingResponse(
            respond(),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )

    return app


app = portal(create_app)
