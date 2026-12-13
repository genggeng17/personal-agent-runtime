import asyncio
import threading

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from personal_agent.adapters import imap
from personal_agent.api.app import create_app
from personal_agent.node import files


def test_files(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "notes").mkdir()
    (root / "notes" / "paper").write_text("MoE")
    (root / ".private").write_text("secret")
    (root / "link").symlink_to(tmp_path)
    assert files(root, "list_files") == ["notes/"]
    assert files(root, "read_file", "notes/paper") == "MoE"
    assert files(root, "search_file_content", query="moe") == ["notes/paper"]
    assert files(root, "search_files", query="pap") == ["notes/paper"]
    for path in ("../x", "/etc/hosts", "link/root/notes/paper", ".private"):
        with pytest.raises((ValueError, OSError)):
            files(root, "read_file", path)


def test_device(monkeypatch):
    token = "a" * 40
    monkeypatch.setenv("NODE_TOKEN", token)
    app = create_app(":memory:", background=False, token="pass")
    with TestClient(app) as c:
        c.auth = ("agent", "pass")
        with pytest.raises(WebSocketDisconnect), c.websocket_connect("/node"):
            pass
        c.auth = None
        with c.websocket_connect(
            "/node", headers={"Authorization": "Bearer " + token}
        ) as ws:
            ws.send_json({"tools": {}})
            c.auth = ("agent", "pass")
            assert c.get("/state").json()["device"]
            devices = next(
                r.endpoint.__self__
                for r in app.routes
                if getattr(r, "path", "") == "/node"
            )
            reply = []
            t = threading.Thread(
                target=lambda: reply.append(
                    c.portal.call(devices.local_files, "list_files")
                )
            )
            t.start()
            msg = ws.receive_json()
            ws.send_json({"id": msg["id"], "result": "ok"})
            t.join(3)
            assert reply == ["ok"]
        assert not c.get("/state").json()["device"]


def test_mail(monkeypatch):
    class Mail:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def login(self, *a):
            pass

        def select(self, name, readonly):
            assert readonly
            return ("OK", [])

        def uid(self, action, *args):
            if action == "search":
                return ("OK", [b"45"])
            assert "BODY.PEEK" in args[1]
            return ("OK", [(b"45", b"Subject: Research\r\n\r\nhello")])

    monkeypatch.setattr(imap.imaplib, "IMAP4_SSL", Mail)
    for k in ("HOST", "USER", "PASSWORD"):
        monkeypatch.setenv("IMAP_" + k, "demo")
    assert "Research" in asyncio.run(imap.Mailbox.configured().search_emails("search"))
    assert "hello" in asyncio.run(imap.Mailbox.configured().read_email(45))


def test_missing_access(monkeypatch):
    monkeypatch.delenv("IMAP_HOST", raising=False)
    app = create_app(":memory:", background=False)
    with TestClient(app):
        access = app.state.access
        for mode in ("none", "device", "mail", "mcp"):
            assert not access.available(mode)
        assert [t.__name__ for t in access.available("web")] == [
            "web_search",
            "arxiv_search",
            "github_search",
        ]


def change(c, item, enable=True):
    return c.patch(
        "/connections/" + item["id"],
        headers={"Idempotency-Key": "access-" + str(item["version"])},
        json=dict(enabled=enable, version=item["version"], scope=item["scope"]),
    )


def test_builtins_persist_and_control_weekly_search(tmp_path):
    app = create_app(tmp_path / "access.sqlite", background=False)
    with TestClient(app) as c:
        access = app.state.access
        state = c.get("/state").json()
        assert [
            i["id"] for i in state["connections"] if i["builtin"] and i["enabled"]
        ] == ["arxiv", "web", "github"]
        search = access.available("web")[-1]
        github = access.catalog()["github"]
        assert change(c, github, False).status_code == 200
        assert change(c, github, False).status_code == 409
        assert "授权已变化" in asyncio.run(search("test"))
        assert len(access.available("web")) == 2
        for key in ("web", "arxiv"):
            assert change(c, access.catalog()[key], False).status_code == 200
        assert not access.available("web")
        assert not app.state.runtime.allowed("arxiv")
        assert (
            c.post(
                "/goals",
                json={"topic": "test", "sources": ["arxiv"]},
                headers={"Idempotency-Key": "new1"},
            ).status_code
            == 409
        )
    with TestClient(app) as c:
        access = app.state.access
        assert not access.available("web")
        assert not app.state.runtime.allowed("arxiv")
        assert change(c, access.catalog()["arxiv"]).status_code == 200
        assert [t.__name__ for t in access.available("web")] == ["arxiv_search"]
        assert (
            c.post(
                "/goals",
                json={"topic": "test", "sources": ["arxiv"]},
                headers={"Idempotency-Key": "new2"},
            ).status_code
            == 200
        )


def test_personal_github_requires_grant(monkeypatch):
    monkeypatch.setenv("AGENT_GITHUB_TOKEN", "test-only")
    app = create_app(":memory:", background=False)
    with TestClient(app) as c:
        a = app.state.access
        assert not a.available("personal_github")
        assert "test-only" not in c.get("/state").text
        assert change(c, a.catalog()["personal_github"]).status_code == 200
        assert [t.__name__ for t in a.available("personal_github")] == [
            "personal_repos"
        ]
        monkeypatch.setenv("AGENT_GITHUB_TOKEN", "changed")
        assert not a.available("personal_github")


def test_static_catalog_and_device_scope(monkeypatch):
    token = "z" * 40
    monkeypatch.setenv("NODE_TOKEN", token)
    app = create_app(":memory:", background=False)
    with TestClient(app) as c:
        access = app.state.access
        before = list(access.catalog())
        assert {"zotero", "obsidian", "mail", "personal_github", "files"} <= set(before)
        assert change(c, access.catalog()["obsidian"]).status_code == 409
        headers = {"Authorization": "Bearer " + token}
        with c.websocket_connect("/node", headers=headers) as ws:
            ws.send_json(
                dict(
                    root="first",
                    server="notes",
                    service="obsidian",
                    tools={"search_notes": {}, "unknown": {}},
                )
            )
            state = c.get("/state").json()
            assert [x["id"] for x in state["connections"]] == before
            assert "unknown" not in str(state["connections"])
            assert not access.available("obsidian")
            assert change(c, access.catalog()["obsidian"]).status_code == 200
            assert not access.available("device")
            mcp = access.available("obsidian")[0]
            assert "search_notes" in asyncio.run(mcp())
            assert asyncio.run(mcp("unknown")) == "未授权"
            assert change(c, access.catalog()["files"]).status_code == 200
            assert [t.__name__ for t in access.available("device")] == ["local_files"]
        assert not access.available("obsidian")
        with c.websocket_connect("/node", headers=headers) as ws:
            ws.send_json(
                dict(
                    root="second",
                    server="notes",
                    service="obsidian",
                    tools={"search_notes": {"type": "object"}},
                )
            )
            assert c.get("/state").json()["device"]
            assert not access.available("device")
            assert not access.available("obsidian")
        assert change(c, access.catalog()["obsidian"], False).status_code == 200
        with c.websocket_connect("/node", headers=headers) as ws:
            ws.send_json(
                dict(
                    root="first",
                    server="notes",
                    service="unlisted",
                    tools={"search_notes": {}},
                )
            )
            assert c.get("/state").json()["device"]
            assert not access.catalog()["obsidian"]["ready"]
            assert list(access.catalog()) == before


def test_disable_arxiv_blocks_weekly_work():
    app = create_app(":memory:", background=False)
    with TestClient(app):
        access = app.state.access
        runtime = app.state.runtime
        goal = runtime.command("weekly", "create", topic="MoE", sources=["arxiv"])

        def toggle(enabled):
            item = access.catalog()["arxiv"]
            access.update("arxiv", enabled, item["version"], item["scope"])

        toggle(False)
        assert runtime.review() is None
        assert runtime.claim() is None
        toggle(True)
        batch, ctx = runtime.review()
        assert ctx["goal"]["id"] == goal["id"]
        assert ctx["sources"] == ["arxiv"]
