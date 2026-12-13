"""Offline coverage of self-service binding and opt-in inbox actions."""

from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from personal_agent.adapters.connector import Message, Page
from personal_agent.adapters.imap import Mailbox
from personal_agent.agents.model import MailReview, Suggestion
from personal_agent.api.app import create_app

headers = {"Idempotency-Key": "example"}
mail = "/connections/mail/credentials"
github = "/connections/personal_github/credentials"
code = "only-a-mock-password"
binding = dict(op="bind", version=0, user="sample@qq.com", secret=code)


@pytest.fixture
def fake(monkeypatch):
    async def sync(self, cursor):
        assert self.host == "imap.qq.com"
        if self.password != code:
            raise ValueError(self.password)
        return (
            Page("9:1")
            if cursor is None
            else Page("9:2", (Message("9:2", "a", "meeting"),))
        )

    monkeypatch.setattr(Mailbox, "sync", sync)
    monkeypatch.delenv("IMAP_HOST", raising=False)


def test_bind_reload_revoke_and_unbind(tmp_path, fake):
    path = tmp_path / "member.sqlite"

    def space():
        return create_app(path, owner=False, account="member", background=False)

    app = space()
    with TestClient(app, headers=headers) as c:
        a = app.state.access
        assert c.post(mail, json=dict(binding, op="test")).json() == {"ok": True}
        assert not a.mailbox
        for values in (
            dict(user="a@localhost"),
            dict(user="test@127.0.0.1"),
            dict(host="intranet"),
            dict(secret=code * 40),
        ):
            res = c.post(mail, json=dict(binding, **values))
            assert res.status_code >= 400 and code not in res.text
        res = c.post(mail, json=binding)
        assert res.json()["enabled"] and a.mailbox.user == "sample@qq.com"
        assert code not in res.text + c.get("/state").text + str(a.runtime.events(0))
        assert code not in " ".join(a.db.iterdump())
        assert c.post(mail, json=binding).status_code == 409
        failed = c.post(mail, json=dict(binding, version=1, secret="bad-private-value"))
        assert failed.status_code == 409 and "bad-private-value" not in failed.text
        assert a.mailbox.password == code
    assert (tmp_path / "member.sqlite.key").stat().st_mode & 0o777 == 0o600
    assert code.encode() not in path.read_bytes()
    app = space()
    with TestClient(app, headers=headers) as c:
        a = app.state.access
        old = a.available("mail")[0]
        assert a.mailbox.password == code
        before = a.catalog()["mail"]
        a.update("mail", False, 1, before["scope"])
        assert not a.available("mail") and a.mailbox
        assert c.post(mail, json=dict(op="retest", version=2)).json() == {"ok": True}
        assert not a.available("mail")
        assert "授权已变化" in c.portal.call(old)
        assert c.post(mail, json=dict(op="unbind", version=2)).status_code == 200
        assert not a.mailbox
    with TestClient(space(), headers=headers) as c:
        assert not c.get("/state").json()["mailbox"]


def test_github_separate_keys(tmp_path, monkeypatch):
    seen = []

    async def get(self, url, headers, params):
        assert url == "https://api.github.com/user/repos"
        seen.append(headers["Authorization"])
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json=[dict(full_name="demo", html_url="https://example.org", private=True)],
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    monkeypatch.setenv("AGENT_GITHUB_TOKEN", "admin-default")
    path = tmp_path / "a.sqlite"
    first = create_app(path, owner=False, account="a", background=False)
    second = create_app(":memory:", owner=False, account="b", background=False)
    with (
        TestClient(first, headers=headers) as c,
        TestClient(second, headers=headers) as d,
    ):
        for client, app, token in [
            (c, first, "first-secret"),
            (d, second, "second-secret"),
        ]:
            assert not app.state.access.github_token
            assert client.post(
                github, json=dict(op="bind", version=0, secret=token)
            ).json()["enabled"]
            assert token not in client.get("/state").text
        tool = first.state.access.available("personal_github")[0]
        assert "demo" in c.portal.call(tool)
        assert seen == [
            "Bearer first-secret",
            "Bearer second-secret",
            "Bearer first-secret",
        ]
    # Even access to the same database and key under another identity cannot decrypt.
    other = create_app(path, account="different", background=False)
    with TestClient(other):
        assert other.state.access.catalog()["personal_github"]["locked"]
        assert not other.state.access.github_token


@pytest.mark.parametrize("bodies,revoke", [(False, False), (True, False), (True, True)])
def test_review_and_confirm(fake, monkeypatch, bodies, revoke):
    now = [1000]
    app = create_app(":memory:", clock=lambda: now[0], background=False)
    reads = []

    def read(self, key):
        reads.append(key)
        return "mock-body"

    monkeypatch.setattr(Mailbox, "batch_body", read)
    with TestClient(app, headers=headers) as c:
        a = app.state.access
        q = a.messages
        c.post(mail, json=binding).raise_for_status()
        item = a.catalog()["mail"]
        c.post("/memory", json=dict(text="preference")).raise_for_status()
        c.patch(
            "/connections/mail/listener",
            json=dict(
                enabled=True,
                version=q.status("mail")["version"],
                grant=1,
                review=True,
                bodies=bodies,
            ),
        ).raise_for_status()
        now[0] += 30
        c.portal.call(q.poll, "mail")
        now[0] += 60

        class Mock:
            async def review_mail(self, ctx):
                assert ctx["preferences"] == ["preference"]
                if revoke:
                    a.update("mail", False, 1, item["scope"])
                if ctx["allow_read"]:
                    return MailReview(summary="draft", important=False, read=[0, 0, 99])
                assert ("mock-body" in str(ctx)) == bodies
                return MailReview(
                    summary="meeting",
                    important=True,
                    read=[0],
                    actions=[
                        Suggestion(
                            index=0,
                            kind=kind,
                            title="Meeting",
                            start=datetime.fromtimestamp(2000, UTC),
                            end=datetime.fromtimestamp(3000, UTC),
                        )
                        for kind in ("todo", "appointment", "reminder")
                    ],
                )

        c.portal.call(q.process, "mail", Mock())
        assert reads == (["9:2"] if bodies and not revoke else [])
        notices = a.runtime.rows("notice")
        if revoke:
            assert not notices
            return
        notice = notices[0]
        assert "重要" in notice["text"] and "mock-body" not in str(notice)
        assert not a.runtime.rows("appointment") and not a.runtime.rows("schedule")
        url = "/notices/" + notice["id"] + "/decision"
        for index in range(3):
            payload = dict(action="accept", index=index)
            assert c.post(url, json=payload).status_code == 200
            assert c.post(url, json=payload).status_code == 409
        assert (
            len(a.runtime.rows("appointment")) == len(a.runtime.rows("schedule")) == 1
        )
        c.post(url, json=dict(action="complete", index=0)).raise_for_status()
