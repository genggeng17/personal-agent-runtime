"""Reproduce the final 34-second gap from the live 95-second test."""

import asyncio

import pytest

from personal_agent.agents.model import Stub
from personal_agent.runtime.engine import Runtime, read_budget, retry_delay
from personal_agent.runtime.service import Service


@pytest.fixture
def tail(tmp_path):
    clock = [1000]
    r = Runtime(tmp_path / "tail.sqlite", lambda: clock[0])
    g = r.command("new", "create", topic="MoE", sources=["arxiv"], due=1094)
    r.decide(r.review()[0], dict(search=True, delay=300))
    t = r.claim()
    assert r.checkpoint(t, "arxiv", [])
    r.finish(t)
    clock[0] = 1055
    r.tick()
    r.decide(r.review()[0], dict(search=False, delay=30))
    yield r, clock, g
    r.close()


@pytest.mark.parametrize("recover", [True, False])
def test_last_read(tail, recover):
    r, clock, g = tail
    starts = []
    for i in range(3):
        task = r.claim()
        starts.append(clock[0])
        assert task["tries"] == i + 1
        assert task["end"] - task["start"]["arxiv"] == 34
        budget = read_budget(task, clock[0])
        if i == 2 and recover:
            assert budget >= 6
            clock[0] += 6
            assert r.checkpoint(task, "arxiv", [])
            r.finish(task)
        else:
            clock[0] += min([6, 19, 6][i], int(budget))
            r.finish(task, "arxiv: ReadTimeout")
            if i < 2:
                assert r.claim() is None
                clock[0] = r.get("task", task["id"])["ready"]
    assert starts == [1055, 1063, 1078]
    assert not r.claim()
    clock[0] = 1094
    r.tick()
    (report,) = r.rows("report")
    assert report["success"] is recover
    assert not report["late"]
    assert report["gaps"] == ({} if recover else {"arxiv": [1000, 1034]})


def test_near_deadline_no_impossible_retry(tail):
    r, clock, _ = tail
    t = r.claim()
    clock[0] = 1092
    r.finish(t, "arxiv: timeout")
    assert r.get("task", t["id"])["status"] == "failed"


def test_normal_backoff_and_long_windows(tail):
    r, clock, _ = tail
    t = r.claim()
    assert retry_delay(t, 600) == 10
    assert retry_delay(dict(t, sources=["demo"]), 39) == 10
    assert read_budget(dict(t, start={"arxiv": 0}), clock[0]) is None


def test_slow_source_is_cancelled_without_checkpoint(tail, monkeypatch):
    r, clock, _ = tail

    class Slow:
        async def read(self, req, allowed):
            await asyncio.sleep(3)
            return [], True

    monkeypatch.setattr("personal_agent.runtime.service.read_budget", lambda *_: 0.01)
    t = r.claim()
    asyncio.run(Service(r, Stub(), Slow()).work(t))
    saved = r.get("task", t["id"])
    assert saved["status"] == "retry" and not saved["done"]
    assert saved["error"] == "arxiv: TimeoutError"
    assert len(r.rows("stage")) == 1


def test_cutoff_waits_for_failed_older_read(tmp_path):
    now = [1000]
    r = Runtime(tmp_path / "test.sqlite", lambda: now[0])
    g = r.command("g", "create", topic="MoE", sources=["arxiv"], due=1095)
    r.decide(r.review()[0], dict(search=True, delay=300))
    t = r.claim()
    for i in range(3):
        if i == 2:
            now[0] = 1035
            r.tick()
            r.decide(r.review()[0], dict(search=False, delay=300))
        r.finish(t, "arxiv: ReadTimeout")
        if i < 2:
            now[0] = r.get("task", t["id"])["ready"]
            t = r.claim()
    b, ctx = r.review()
    assert ctx["reasons"][0]["reason"] == "catch_up"
    r.decide(b, None)
    new = r.claim()
    assert new["start"] == g["cursors"] and new["end"] == 1035
    assert r.checkpoint(new, "arxiv", [])
    r.finish(new)
    now[0] = 1095
    r.tick()
    assert r.rows("report")[0]["success"]
    r.close()


def test_rate_limit_shared_by_chat_and_worker(monkeypatch, tail):
    import httpx

    from personal_agent.adapters.papers import Papers

    r, clock, _ = tail
    calls = []

    async def limited(self, url, params):
        calls.append(url)
        return httpx.Response(429, headers={"Retry-After": "12"})

    monkeypatch.setattr(httpx.AsyncClient, "get", limited)
    source = Papers()
    t = r.claim()
    asyncio.run(Service(r, Stub(), source).work(t))
    saved = r.get("task", t["id"])
    assert saved["status"] == "retry" and saved["ready"] >= clock[0] + 12
    assert "限流" in asyncio.run(source.arxiv_search("test"))
    assert len(calls) == 1
    r.close()


def test_no_retry_during_cooldown_beyond_deadline(tail):
    from personal_agent.adapters.papers import cooldown

    r, clock, _ = tail
    t = r.claim()
    assert cooldown(None) == 60
    r.finish(t, "arxiv: RateLimited", retry_at=clock[0] + 60)
    assert r.get("task", t["id"])["status"] == "failed"
    assert not r.claim()
    clock[0] = 1094
    r.tick()
    assert r.rows("report")[0]["gaps"] == {"arxiv": [1000, 1034]}
    r.close()


def test_retry_absorbs_tail_without_replaying_window(tmp_path):
    now = [1000]
    r = Runtime(tmp_path / "retry.sqlite", lambda: now[0])
    g = r.command("g", "create", topic="MoE", sources=["arxiv"], due=1095)
    r.decide(r.review()[0], dict(search=True, delay=300))
    t = r.claim()
    now[0] = 1033
    r.finish(t, "arxiv: ReadTimeout")
    now[0] = 1035
    r.tick()
    r.decide(r.review()[0], dict(search=False, delay=300))
    retry = r.claim()
    assert retry["id"] == t["id"] and retry["tries"] == 2
    assert retry["start"] == g["cursors"] and retry["end"] == 1035
    assert r.checkpoint(retry, "arxiv", [])
    r.finish(retry)
    assert not r.review()
    now[0] = 1095
    r.tick()
    assert r.rows("report")[0]["success"]
    r.close()


@pytest.mark.parametrize("total,complete", [(0, True), (201, False)])
def test_snapshot_never_overstates_coverage(monkeypatch, total, complete):
    from personal_agent.adapters.papers import Papers

    calls = []

    async def get(self, client, params, allowed):
        calls.append(params)
        entry = (
            "<entry><published>2020-01-01T00:00:00Z</published><id>http://arxiv.org/abs/2001.00001</id><title>test</title></entry>"
            if total
            else ""
        )
        return f"<feed><totalResults>{total}</totalResults>{entry}</feed>".encode()

    monkeypatch.setattr(Papers, "_get", get)
    _, ok = asyncio.run(
        Papers().read(dict(source="arxiv", topic="MoE", start=0, end=1700000000))
    )
    assert len(calls) == 1 and calls[0]["max_results"] == 200
    assert ok is complete
