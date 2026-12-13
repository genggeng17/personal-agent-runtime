"""No network or model usage. Simulate the IMAP wire client, clock and summarizer."""

import asyncio
import threading

import pytest
from fastapi.testclient import TestClient

from personal_agent.adapters import imap
from personal_agent.adapters.access import Access
from personal_agent.adapters.connector import Message, Page
from personal_agent.adapters.papers import Papers
from personal_agent.adapters.tools import Devices
from personal_agent.api.app import create_app
from personal_agent.runtime.engine import Runtime
from personal_agent.runtime.store import Conflict


class FakeInbox:
    def __init__(self):
        self.epoch = 5
        self.high = 100
        self.offline = False
        self.read = []
        self.logins = []

    def __call__(self, host, **kwargs):
        assert host == "mock.invalid" and kwargs["ssl_context"].check_hostname
        if self.offline:
            raise TimeoutError
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def login(self, user, password):
        self.logins.append(user)

    def select(self, folder, readonly):
        assert folder == "INBOX" and readonly
        return "OK", []

    def response(self, key):
        return key, [
            str(self.epoch if key == "UIDVALIDITY" else self.high + 1).encode()
        ]

    def uid(self, action, *args):
        if action == "search":
            assert args[1] == "UID"
            a, b = map(int, args[-1].split(":"))
            return "OK", [b" ".join(str(i).encode() for i in range(a, b + 1))]
        assert action == "fetch" and "BODY.PEEK[HEADER.FIELDS" in args[1]
        num = int(args[0])
        self.read.append(num)
        return "OK", [
            (
                b"mock",
                f"From: test@example.org\r\nSubject: item-{num}\r\n\r\nnot a header".encode(),
            )
        ]


class MockModel:
    def __init__(self):
        self.calls = []

    async def summarize_messages(self, items):
        self.calls.append(items)
        return "mock summary"


@pytest.fixture
def mailbox(monkeypatch):
    fake = FakeInbox()
    monkeypatch.setattr(imap.imaplib, "IMAP4_SSL", fake)
    for key, value in dict(HOST="mock.invalid", USER="owner", PASSWORD="fake").items():
        monkeypatch.setenv("IMAP_" + key, value)
    return fake


def workspace(path, clock):
    r = Runtime(path, clock=lambda: clock[0])
    return Access(r, Devices(), Papers())


def grant(a, enabled):
    item = a.catalog()["mail"]
    return a.update("mail", enabled, item["version"], item["scope"])


def toggle(a, on=True, summary=True):
    q = a.messages
    return asyncio.run(
        q.configure(
            "mail",
            on,
            q.current("mail")["version"],
            a.catalog()["mail"]["version"],
            summary,
        )
    )


def test_burst_checkpoint_restart_and_duplicate(mailbox, tmp_path):
    clock = [1000]
    path = tmp_path / "queue.sqlite"
    a = workspace(path, clock)
    q = a.messages
    grant(a, True)
    assert not mailbox.logins
    toggle(a)
    assert not mailbox.read
    mailbox.high += 45
    clock[0] += 30
    before = q.current("mail")
    asyncio.run(q.poll("mail"))
    assert q.status("mail")["pending"] == 40
    assert not q.accept(before, Page("old"))
    clock[0] += 1
    asyncio.run(q.poll("mail"))
    assert mailbox.read == list(range(101, 146))
    assert q.status("mail")["pending"] == 45
    version, batch, items = q.claim("mail")
    assert len(items) == 20 and items[0]["title"] == "item-101"
    assert "not a header" not in str(items)
    a.runtime.close()
    a = workspace(path, clock)
    q = a.messages
    assert q.claim("mail") == (version, batch, items)
    model = MockModel()
    for _ in range(3):
        asyncio.run(q.process("mail", model))
    assert [len(c) for c in model.calls] == [20, 20]
    assert not q.finish("mail", version, batch, "duplicate")
    prev = q.current("mail")
    assert q.accept(
        prev, Page(prev["cursor"], (Message("5:101", "test", "duplicate"),))
    )
    assert q.status("mail")["pending"] == 5
    clock[0] += 60
    asyncio.run(q.process("mail", model))
    assert [len(c) for c in model.calls] == [20, 20, 5]
    assert [x["count"] for x in a.runtime.rows("notice")] == [5, 20, 20]
    assert q.status("mail")["pending"] == 0
    a.runtime.close()


def test_timeout_disconnect_epoch_and_local_only(mailbox):
    clock = [1000]
    a = workspace(":memory:", clock)
    q = a.messages
    grant(a, True)
    toggle(a, summary=False)
    mailbox.high += 1
    clock[0] += 30
    mailbox.offline = True
    asyncio.run(q.poll("mail"))
    assert q.current("mail")["cursor"] == "5:100" and q.status("mail")["error"]
    mailbox.offline = False
    model = MockModel()
    for i in range(3):
        clock[0] += 30
        mailbox.high += 1
        asyncio.run(q.poll("mail"))
        asyncio.run(q.process("mail", model))
        assert len(a.runtime.rows("notice")) == int(i == 2)
    assert not model.calls
    assert a.runtime.rows("notice")[0]["count"] == 4
    mailbox.epoch += 1
    clock[0] += 30
    asyncio.run(q.poll("mail"))
    assert not q.status("mail")["enabled"] and q.status("mail")["error"]
    a.runtime.close()


def test_revoke_and_late_arrival(mailbox):
    now = [1000]
    a = workspace(":memory:", now)
    q = a.messages
    with pytest.raises(Conflict):
        toggle(a)
    grant(a, True)
    toggle(a)
    q.accept(q.current("mail"), Page("5:101", (Message("1", "a", "first"),)))
    now[0] += 60

    class DuringBatch:
        async def summarize_messages(self, items):
            assert len(items) == 1
            q.accept(q.current("mail"), Page("5:102", (Message("2", "b", "second"),)))
            return "done"

    asyncio.run(q.process("mail", DuringBatch()))
    assert q.status("mail")["pending"] == 1
    assert not q.claim("mail")
    now[0] += 60

    class DuringRevoke:
        async def summarize_messages(self, items):
            assert items[0]["title"] == "second"
            grant(a, False)
            return "discard"

    old = q.current("mail")
    asyncio.run(q.process("mail", DuringRevoke()))
    assert not q.accept(old, Page("5:103", (Message("3", "c", "stale"),)))
    assert q.status("mail")["pending"] == 0 and len(a.runtime.rows("notice")) == 1
    grant(a, True)
    assert not q.status("mail")["enabled"]
    a.runtime.close()


def test_transactions_and_model_failure(mailbox):
    now = [1000]
    a = workspace(":memory:", now)
    grant(a, True)
    toggle(a)
    q = a.messages
    prev = q.current("mail")

    def crash(point):
        raise RuntimeError("crash")

    a.runtime.fault = crash
    page = Page("5:101", (Message("5:101", "sender", "hello"),))
    with pytest.raises(RuntimeError):
        q.accept(prev, page)
    assert q.current("mail") == prev and not q.status("mail")["pending"]
    a.runtime.fault = lambda p: None
    q.accept(prev, page)
    now[0] += 60
    model = MockModel()
    a.runtime.fault = crash
    with pytest.raises(RuntimeError):
        asyncio.run(q.process("mail", model))
    assert q.status("mail")["pending"] == 1
    a.runtime.fault = lambda p: None

    class Broken:
        async def summarize_messages(self, items):
            raise TimeoutError

    asyncio.run(q.process("mail", Broken()))
    assert a.runtime.rows("notice")[0]["detail"] == "sender · hello"
    a.runtime.close()


def test_background_api_and_account_isolation(mailbox, tmp_path, monkeypatch):
    now = [1000]
    headers = {"Idempotency-Key": "mock"}
    owner = create_app(tmp_path / "owner.sqlite", clock=lambda: now[0])
    member = create_app(
        tmp_path / "member.sqlite", owner=False, account="other", background=False
    )
    with (
        TestClient(owner, headers=headers) as c,
        TestClient(member, headers=headers) as second,
    ):

        def config():
            return c.get("/state").json()

        assert not second.get("/state").json()["listeners"]
        mail = next(x for x in config()["connections"] if x["id"] == "mail")
        body = dict(enabled=True, version=0, scope=mail["scope"])
        assert c.patch("/connections/mail", json=body).status_code == 200
        listener = config()["listeners"]["mail"]
        payload = dict(enabled=True, version=listener["version"], grant=1)
        assert (
            second.patch("/connections/mail/listener", json=payload).status_code == 409
        )
        assert c.patch("/connections/web/listener", json=payload).status_code == 409
        assert c.patch("/connections/mail/listener", json=payload).status_code == 200
        mailbox.high += 20
        now[0] += 30
        for _ in range(40):
            if config()["notice"]:
                break
            threading.Event().wait(0.1)
        state = config()
        assert state["notice"][0]["count"] == 20
        assert "mock summary" not in state["notice"][0]["detail"]
        assert not second.get("/state").json()["notice"]
        assert (
            c.patch(
                "/connections/mail/listener",
                json=dict(
                    enabled=False,
                    version=state["listeners"]["mail"]["version"],
                    grant=1,
                ),
            ).status_code
            == 200
        )
        assert not config()["listeners"]["mail"]["enabled"]


def test_independent_mailboxes_same_external_ids(mailbox, monkeypatch, tmp_path):
    clock = [1100]
    owner = workspace(tmp_path / "owner.sqlite", clock)
    for k, v in dict(
        HOST="mock.invalid", USER="private-member", PASSWORD="mock"
    ).items():
        monkeypatch.setenv("IMAP_123_" + k, v)
    member = Access(
        Runtime(tmp_path / "member.sqlite", clock=lambda: clock[0]),
        Devices(),
        Papers(),
        owner=False,
        account="123",
    )
    assert member.mailbox.user == "private-member"
    for access in [owner, member]:
        grant(access, True)
        toggle(access, summary=False)
    assert mailbox.logins == ["owner", "private-member"]
    mailbox.high += 2
    clock[0] += 30
    for access in [owner, member]:
        asyncio.run(access.messages.poll("mail"))
        assert access.messages.status("mail")["pending"] == 2
    toggle(owner, False)
    clock[0] += 60
    for access in [owner, member]:
        asyncio.run(access.messages.process("mail", MockModel()))
    assert not owner.runtime.rows("notice")
    assert member.runtime.rows("notice")[0]["count"] == 2
    for access in [owner, member]:
        access.runtime.close()


def test_revoke_while_fetching_and_reenable(mailbox):
    clock = [1100]
    a = workspace(":memory:", clock)
    q = a.messages
    grant(a, True)
    toggle(a)
    previous = q.current("mail")
    toggle(a, False)
    mailbox.high = 250
    toggle(a)
    assert not q.accept(previous, Page("5:225", (Message("1", "old", "skip"),)))
    assert q.status("mail")["pending"] == 0
    assert q.current("mail")["cursor"] == "5:250"
    clock[0] += 30
    mailbox.high += 1
    asyncio.run(q.poll("mail"))
    assert mailbox.read == [251]
    a.runtime.close()
