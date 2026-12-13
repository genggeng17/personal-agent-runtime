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
