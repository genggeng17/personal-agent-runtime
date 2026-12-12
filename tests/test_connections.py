import asyncio
import threading

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from personal_agent.adapters import tools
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

    monkeypatch.setattr(tools.imaplib, "IMAP4_SSL", Mail)
    for k in ("HOST", "USER", "PASSWORD"):
        monkeypatch.setenv("IMAP_" + k, "demo")
    assert "Research" in asyncio.run(tools.search_emails("search"))
    assert "hello" in asyncio.run(tools.read_email(45))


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
        ]


def change(c, item, enable=True):
    return c.patch(
        "/connections/" + item["id"],
        headers={"Idempotency-Key": "access-" + str(item["version"])},
        json=dict(enabled=enable, version=item["version"], scope=item["scope"]),
    )


def test_github_persistent_and_revocable(tmp_path):
    path = tmp_path / "access.sqlite"
    app = create_app(path, background=False)
    with TestClient(app) as c:
        state = c.get("/state").json()
        github = next(i for i in state["connections"] if i["id"] == "github")
        assert not github["enabled"]
        assert change(c, github).status_code == 200
        assert change(c, github).status_code == 409
        assert (
            c.post(
                "/permissions/arxiv/revoke", headers={"Idempotency-Key": "one"}
            ).status_code
            == 409
        )
    with TestClient(app) as c:
        access = app.state.access
        search = access.available("web")[-1]
        assert search.__name__ == "github_search"
        assert change(c, access.catalog()["github"], False).status_code == 200
        assert "授权已变化" in asyncio.run(search("test"))
        assert len(access.available("web")) == 2


def test_mcp_isolation(monkeypatch):
    token = "z" * 40
    monkeypatch.setenv("NODE_TOKEN", token)
    app = create_app(":memory:", background=False)
    with TestClient(app) as c:
        access = app.state.access
        with c.websocket_connect(
            "/node", headers={"Authorization": "Bearer " + token}
        ) as ws:
            ws.send_json(
                dict(
                    root="first",
                    server="notes",
                    tools={"search_notes": {}, "list_notes": {}},
                )
            )
            items = c.get("/state").json()["connections"]
            assert not access.available("mcp")
            assert (
                change(
                    c, next(i for i in items if i["label"] == "search_notes")
                ).status_code
                == 200
            )
            assert not access.available("device")
            mcp = access.available("mcp")[0]
            assert "list_notes" not in asyncio.run(mcp())
            assert asyncio.run(mcp("list_notes")) == "未授权"
            assert change(c, access.catalog()["files"]).status_code == 200
            assert [t.__name__ for t in access.available("device")] == ["local_files"]
        assert not access.available("mcp")
        with c.websocket_connect(
            "/node", headers={"Authorization": "Bearer " + token}
        ) as ws:
            ws.send_json(
                dict(
                    root="second",
                    server="notes",
                    tools={"search_notes": {"type": "object"}},
                )
            )
            assert c.get("/state").json()["device"]
            assert not access.available("device")
            assert not access.available("mcp")
