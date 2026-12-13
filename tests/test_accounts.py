from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from personal_agent.api.accounts import portal
from personal_agent.api.app import create_app

HEAD = {"X-Agent-Client": "web", "Idempotency-Key": "same"}
OWNER = {"username": "agent", "password": "example-owner"}
USER = {"username": "member", "password": "just-a-test-pass"}
EVENT = {"title": "private", "start": 2000000000, "end": 2000003600, "remind": True}


def test_accounts(tmp_path, monkeypatch):
    for k in ("IMAP_USER", "IMAP_PASSWORD", "IMAP_HOST", "AGENT_GITHUB_TOKEN"):
        monkeypatch.setenv(k, "owner-only")
    path = tmp_path / "runtime.sqlite"
    with TestClient(create_app(path, background=False)) as legacy:
        legacy.post(
            "/memory",
            headers={"Idempotency-Key": "before"},
            json={"text": "before upgrade"},
        )
    app = portal(create_app, path, token=OWNER["password"], background=False)
    with TestClient(app, headers=HEAD) as c:
        assert c.get("/state").status_code == 401
        assert c.post("/auth/login", json=OWNER).status_code == 200
        assert c.get("/memory").json()[0]["text"] == "before upgrade"
        original = c.cookies.get("pa_session")
        event = c.post("/appointments", json=EVENT).json()
        code = c.post("/auth/invites").json()["code"]
        assert (
            c.post(
                "/auth/register", json={**USER, "invite": code, "admin": True}
            ).status_code
            == 422
        )
        c.cookies.clear()
        member = c.post("/auth/register", json={**USER, "invite": code}).json()
        assert not member["admin"]
        assert (
            c.post(
                "/auth/register", json={**USER, "username": "bob", "invite": code}
            ).status_code
            == 400
        )
        assert c.post("/auth/invites").status_code == 403
        assert c.post("/device/pair").status_code == 403
        assert c.get("/memory").json() == []
        assert c.get("/state", headers={"X-Account": "agent"}).status_code == 401
        snap = c.get("/state").json()
        assert not snap["appointment"] and not snap["mailbox"]
        for service in snap["connections"]:
            if not service["builtin"]:
                assert not service["ready"]
                assert (
                    c.patch(
                        "/connections/" + service["id"],
                        json={
                            "enabled": True,
                            "scope": service["scope"],
                            "version": service["version"],
                        },
                    ).status_code
                    == 409
                )
        assert (
            c.delete(
                "/appointments/" + event["id"] + "?version=1",
                headers={"Idempotency-Key": "delete"},
            ).status_code
            == 409
        )
        assert (
            c.post("/appointments", json={**EVENT, "title": "mine"}).status_code == 200
        )
        cookie = c.cookies.get("pa_session")
        assert c.post("/auth/logout").status_code == 200
        assert (
            c.get("/state", headers={"Cookie": "pa_session=" + cookie}).status_code
            == 401
        )
        assert c.get("/state", headers={"Cookie": "pa_session=" + original}).json()[
            "appointment"
        ] == [event]
        assert (
            c.post("/auth/login", json={**USER, "password": "wrong"}).status_code == 401
        )
    with TestClient(app, headers=HEAD) as c:
        assert c.post("/auth/login", json=USER).status_code == 200
        assert [x["title"] for x in c.get("/state").json()["appointment"]] == ["mine"]


def test_race_and_csrf(tmp_path):
    with TestClient(
        portal(
            create_app,
            tmp_path / "race.sqlite",
            token=OWNER["password"],
            background=False,
        )
    ) as c:
        assert c.post("/auth/login", json=OWNER).status_code == 403
        c.headers.update(HEAD)
        assert c.post("/auth/login", json=OWNER).status_code == 200
        assert (
            c.post(
                "/auth/invites", headers={"Sec-Fetch-Site": "cross-site"}
            ).status_code
            == 403
        )
        code = c.post("/auth/invites").json()["code"]

        def register(name):
            return c.post(
                "/auth/register", json={**USER, "invite": code, "username": name}
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(register, ["alice", "bob"])) == [200, 400]


def test_calendar(tmp_path):
    now = [EVENT["start"] - 5]
    app = create_app(tmp_path / "cal.sqlite", background=False, clock=lambda: now[0])
    with TestClient(app) as c:
        bad = {**EVENT, "end": 1}
        assert c.post("/appointments", headers=HEAD, json=bad).status_code == 409
        saved = c.post("/appointments", headers=HEAD, json=EVENT).json()
        assert c.post("/appointments", headers=HEAD, json=EVENT).json() == saved
        url = "/appointments/" + saved["id"]
        edit = {**EVENT, "version": 1, "title": "changed"}
        assert (
            c.patch(url, headers={"Idempotency-Key": "edit"}, json=edit).status_code
            == 200
        )
        assert (
            c.patch(url, headers={"Idempotency-Key": "stale"}, json=edit).status_code
            == 409
        )
        now[0] += 10
        app.state.runtime.tick()
        app.state.runtime.tick()
        assert [n["text"] for n in c.get("/state").json()["notice"]] == ["changed"]
        assert (
            c.delete(
                url + "?version=2", headers={"Idempotency-Key": "delete"}
            ).status_code
            == 200
        )
        assert not c.get("/state").json()["appointment"]


def test_two_devices_same_user_and_invite_expiry(tmp_path):
    app = portal(
        create_app,
        tmp_path / "shared.sqlite",
        token=OWNER["password"],
        background=False,
    )
    with TestClient(app, headers=HEAD) as c:
        c.post("/auth/login", json=OWNER)
        first = c.cookies.get("pa_session")
        c.cookies.clear()
        c.post("/auth/login", json=OWNER)
        assert first != c.cookies.get("pa_session")
        c.post("/appointments", json=EVENT)
        first_headers = {"Cookie": "pa_session=" + first}
        assert (
            c.get("/state", headers=first_headers).json()["appointment"][0]["title"]
            == "private"
        )
        code = c.post("/auth/invites").json()["code"]
        with app.state.db as db:
            db.execute("UPDATE invites SET expires=0")
        assert (
            c.post("/auth/register", json={**USER, "invite": code}).status_code == 400
        )
        c.post("/auth/logout")
        assert c.get("/state").status_code == 401
        assert c.get("/state", headers=first_headers).status_code == 200


def test_pair_code(tmp_path, monkeypatch):
    monkeypatch.delenv("NODE_TOKEN", raising=False)
    app = portal(
        create_app, tmp_path / "test.sqlite", token=OWNER["password"], background=False
    )
    with TestClient(app, headers=HEAD) as c:
        assert c.post("/device/pair").status_code == 401
        assert c.post("/auth/login", json=OWNER).is_success

        def issue():
            return {"Authorization": "Pair " + c.post("/device/pair").json()["code"]}

        old = issue()
        new = issue()
        with (
            pytest.raises(WebSocketDisconnect),
            c.websocket_connect("/node", headers=old),
        ):
            pass
        with c.websocket_connect("/node", headers=new) as ws:
            ws.send_json(dict(root="first", tools={}))
            assert c.get("/state").json()["device"]
            assert c.post("/device/pair").status_code == 409
        with (
            pytest.raises(WebSocketDisconnect),
            c.websocket_connect("/node", headers=new),
        ):
            pass
        expired = issue()
        space = app.state.spaces["agent"]
        space.state.access.devices.pair_until = 0
        with (
            pytest.raises(WebSocketDisconnect),
            c.websocket_connect("/node", headers=expired),
        ):
            pass
