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
    d = tools.Devices()
    for mode in ("none", "device", "mail"):
        assert not d.available(mode)
    assert len(d.available("web")) == 2
