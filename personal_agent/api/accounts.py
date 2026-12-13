"""Session gateway. Each account owns a separate runtime, event stream and database."""

import asyncio
import hashlib
import os
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from ..adapters.papers import Papers
from ..agents.model import Remote, Stub

SESSION_TTL = 7 * 86400
INVITE_TTL = 86400
OWNER = "agent"
COOKIE = "pa_session"


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(pattern=r"^[A-Za-z0-9_]{3,32}$")
    password: SecretStr = Field(min_length=1, max_length=256)


class Registration(Login):
    invite: str = Field(min_length=1, max_length=128)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def derive(password, salt):
    return hashlib.scrypt(
        password.encode(), salt=salt, n=2**15, r=8, p=3, maxmem=64 * 1024**2
    )


def portal(factory, path=None, token=None, background=True, model=None):
    path = str(path or os.getenv("AGENT_DB", "personal.sqlite"))
    password = token if token is not None else os.getenv("AGENT_TOKEN")

    def database(suffix):
        return path if path == ":memory:" else path + "." + suffix + ".sqlite"

    @asynccontextmanager
    async def lifespan(app):
        accounts = sqlite3.connect(database("accounts"), check_same_thread=False)
        accounts.executescript("""
        CREATE TABLE IF NOT EXISTS members(id TEXT PRIMARY KEY,name TEXT UNIQUE NOT NULL,salt BLOB NOT NULL,verifier BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS invites(hash TEXT PRIMARY KEY,expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(hash TEXT PRIMARY KEY,owner TEXT NOT NULL,expires INTEGER NOT NULL);
        """)
        # Rotating the installation password also invalidates admin sessions and unused invitations.
        accounts.execute(
            "CREATE TABLE IF NOT EXISTS owner_key (salt BLOB, verifier BLOB)"
        )
        previous = accounts.execute("SELECT salt,verifier FROM owner_key").fetchone()
        salt = previous[0] if previous else secrets.token_bytes(16)
        verifier = await asyncio.to_thread(derive, password or "", salt)
        if not previous or not secrets.compare_digest(previous[1], verifier):
            with accounts:
                accounts.execute("DELETE FROM sessions WHERE owner=?", (OWNER,))
                accounts.execute("DELETE FROM invites")
                accounts.execute("DELETE FROM owner_key")
                accounts.execute("INSERT INTO owner_key VALUES(?,?)", (salt, verifier))
        app.state.db = accounts
        app.state.spaces = {}
        app.state.attempts = defaultdict(deque)
        app.state.hash_lock = asyncio.Semaphore(2)
        shared_model = model or (
            Remote(os.environ["AGENT_MODEL"]) if os.getenv("AGENT_MODEL") else Stub()
        )
        papers = Papers()
        async with AsyncExitStack() as stack:
            stack.callback(accounts.close)

            async def start(uid):
                space = factory(
                    path=path if uid == OWNER else database(uid),
                    model=shared_model,
                    papers=papers,
                    background=background,
                    managed=True,
                    owner=uid == OWNER,
                    account=uid,
                )
                await stack.enter_async_context(space.router.lifespan_context(space))
                app.state.spaces[uid] = space

            app.state.start = start
            await start(OWNER)
            for (uid,) in accounts.execute("SELECT id FROM members").fetchall():
                await start(uid)
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def identity(request):
        hashed = digest(request.cookies.get(COOKIE, ""))

        def valid():
            return app.state.db.execute(
                "SELECT owner FROM sessions WHERE hash=? AND expires>?",
                (hashed, int(time.time())),
            ).fetchone()

        record = valid()
        if not record:
            raise HTTPException(401, "请重新登录")
        uid = record[0]
        if request.headers.get("x-account", uid) != uid:
            raise HTTPException(401, "账号已切换")
        return uid, valid

    def profile(uid):
        name = (
            OWNER
            if uid == OWNER
            else app.state.db.execute(
                "SELECT name FROM members WHERE id=?", (uid,)
            ).fetchone()[0]
        )
        return dict(id=uid, username=name, admin=uid == OWNER)

    def signed_in(request, uid):
        key = secrets.token_urlsafe(32)
        db = app.state.db
        now = int(time.time())
        with db:
            db.execute(
                "DELETE FROM sessions WHERE expires<=? OR hash=?",
                (now, digest(request.cookies.get(COOKIE, ""))),
            )
            db.execute(
                "INSERT INTO sessions VALUES(?,?,?)",
                (digest(key), uid, now + SESSION_TTL),
            )
        response = JSONResponse(profile(uid))
        response.set_cookie(
            COOKIE,
            key,
            max_age=SESSION_TTL,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https"
            or request.url.hostname
            not in ("localhost", "127.0.0.1", "::1", "testserver"),
        )
        return response

    def throttle(request):
        now = time.monotonic()
        attempts = app.state.attempts[
            request.client.host if request.client else "local"
        ]
        while attempts and attempts[0] < now - 60:
            attempts.popleft()
        if len(attempts) >= 15:
            raise HTTPException(429, "尝试次数较多，请稍后重试")
        attempts.append(now)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if (
            request.headers.get("sec-fetch-site") in ("cross-site", "same-site")
            and request.url.path != "/"
        ) or (
            request.method not in ("GET", "HEAD")
            and request.headers.get("x-agent-client") != "web"
        ):
            return JSONResponse({"detail": "请求来源无效"}, 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "请检查账号、密码和邀请码格式"}, 422)

    @app.get("/auth/me")
    async def me(request: Request):
        return profile(identity(request)[0])

    @app.post("/auth/login")
    async def login(request: Request, body: Login):
        throttle(request)
        name = body.username.lower()
        supplied = body.password.get_secret_value()
        if name == OWNER:
            if not password:
                raise HTTPException(503, "请在启动服务前配置 AGENT_TOKEN")
            if password and secrets.compare_digest(
                supplied.encode(), password.encode()
            ):
                return signed_in(request, OWNER)
        else:
            row = app.state.db.execute(
                "SELECT id,salt,verifier FROM members WHERE name=?", (name,)
            ).fetchone()
            async with app.state.hash_lock:
                check = await asyncio.to_thread(
                    derive, supplied, row[1] if row else secrets.token_bytes(16)
                )
            if row and secrets.compare_digest(row[2], check):
                return signed_in(request, row[0])
        raise HTTPException(401, "用户名或密码不正确")

    @app.post("/auth/invites")
    async def invite(request: Request):
        if identity(request)[0] != OWNER:
            raise HTTPException(403, "仅管理员可生成邀请码")
        code = secrets.token_urlsafe(18)
        now = int(time.time())
        with app.state.db as db:
            db.execute("DELETE FROM invites WHERE expires<=?", (now,))
            db.execute(
                "INSERT INTO invites VALUES(?,?)", (digest(code), now + INVITE_TTL)
            )
        return dict(code=code, expires=now + INVITE_TTL)

    @app.post("/auth/register")
    async def register(request: Request, body: Registration):
        throttle(request)
        name = body.username.lower()
        secret = body.password.get_secret_value()
        if name == OWNER or len(secret) < 10 or not secret.strip():
            raise HTTPException(400, "用户名不可用或密码少于 10 位")
        key = digest(body.invite.strip())
        db = app.state.db
        if not db.execute(
            "SELECT 1 FROM invites WHERE hash=? AND expires>?", (key, int(time.time()))
        ).fetchone():
            raise HTTPException(400, "邀请码无效或已过期")
        salt = secrets.token_bytes(16)
        async with app.state.hash_lock:
            verifier = await asyncio.to_thread(derive, secret, salt)
        uid = secrets.token_hex(16)
        try:
            with db:
                if not db.execute(
                    "DELETE FROM invites WHERE hash=? AND expires>?",
                    (key, int(time.time())),
                ).rowcount:
                    raise HTTPException(400, "邀请码无效或已过期")
                db.execute(
                    "INSERT INTO members VALUES(?,?,?,?)", (uid, name, salt, verifier)
                )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "用户名已被使用") from None
        await app.state.start(uid)
        return signed_in(request, uid)

    @app.post("/auth/logout")
    async def logout(request: Request):
        identity(request)
        with app.state.db as db:
            db.execute(
                "DELETE FROM sessions WHERE hash=?",
                (digest(request.cookies.get(COOKIE, "")),),
            )
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE)
        return response

    @app.get("/")
    async def home(request: Request):
        try:
            identity(request)
        except HTTPException:
            return FileResponse(Path(__file__).with_name("login.html"))
        return FileResponse(Path(__file__).with_name("index.html"))

    app.mount(
        "/web", StaticFiles(directory=Path(__file__).with_name("web")), name="web"
    )

    async def dispatch(scope, receive, send):
        if scope["type"] == "websocket":
            # The installation's existing NODE_TOKEN belongs only to its original owner.
            if scope["path"] != "/node":
                return await send({"type": "websocket.close", "code": 1008})
            uid = OWNER
        else:
            request = Request(scope)
            uid, valid = identity(request)
            scope["session_valid"] = valid
        await app.state.spaces[uid](scope, receive, send)

    app.mount("/", dispatch)
    return app
