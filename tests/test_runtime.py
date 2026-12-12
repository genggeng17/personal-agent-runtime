import asyncio
import subprocess
import sys

import pytest

from personal_agent.adapters.papers import Papers
from personal_agent.agents.model import Stub
from personal_agent.runtime.engine import Runtime
from personal_agent.runtime.service import Service
from personal_agent.runtime.store import Conflict, uid


@pytest.fixture
def env(tmp_path):
    clock = [1700000000]
    r = Runtime(tmp_path / "test.sqlite", lambda: clock[0])
    yield r, clock
    r.close()


def create(r, **kwargs):
    return r.command(uid(), "create", topic="MoE", due=r.now() + 120, **kwargs)


def plan(r):
    b, c = r.review()
    assert r.decide(b, asyncio.run(Stub().review(c)).model_dump())
    return b


def run(r, papers=()):
    asyncio.run(Service(r, Stub(), Papers(papers)).work(r.claim()))


@pytest.mark.parametrize(
    "fault", ["before_commit", "accepted", "saved:demo", "read:archive", "sealing"]
)
def test_kill(tmp_path, fault):
    path = tmp_path / "kill.sqlite"
    code = """
from personal_agent.runtime.engine import Runtime
import os,sys
def crash(point):
    if point==sys.argv[2]:
        os._exit(77)
r=Runtime(sys.argv[1],lambda:1000,crash)
g=r.command('one','create',topic='x',due=1100,sources=['demo','archive'])
b,c=r.review()
r.decide(b,dict(search=True,delay=60))
t=r.claim()
r.checkpoint(t,'demo',[])
crash("saved:demo")
r.tool(t,"archive")
crash("read:archive")
r.clock=lambda:1101
r.tick()
"""
    assert (
        subprocess.run([sys.executable, "-c", code, str(path), fault]).returncode == 77
    )
    r = Runtime(path, lambda: 1001)
    assert len(r.rows("goal")) == int(fault != "before_commit")
    g = r.command("one", "create", topic="x", due=1100, sources=["demo", "archive"])
    assert len(r.rows("goal")) == 1
    if fault == "sealing":
        r.clock = lambda: 1102
        r.tick()
        r.tick()
        assert len(r.rows("report")) == 1 and r.rows("report")[0]["late"]
    elif fault in ("read:archive", "saved:demo"):
        old = r.rows("attempt")[0]
        t = r.claim()
        assert old["status"] == "interrupted" and t["done"] == ["demo"]
        assert not r.checkpoint({**t, "attempt": old["id"]}, "archive", [])
        assert r.checkpoint(t, "archive", [])
        r.finish(t)
    else:
        plan(r)
        assert r.claim()["goal"] == g["id"]
    r.close()


def test_period(env):
    r, c = env
    g = create(r)
    plan(r)
    run(
        r, [dict(title="MoE paper", published=r.now() - 1, source="demo", ref="demo:1")]
    )
    assert not r.review()
    c[0] += 60
    r.tick()
    plan(r)
    run(r)
    c[0] += 60
    r.tick()
    r.tick()
    (report,) = r.rows("report")
    assert report["coverage"] == "matches" and not report["late"]
    assert r.get("goal", g["id"])["cursors"]["demo"] == c[0] - 60


@pytest.mark.parametrize("action", ["pause", "cancel", "revoke", "cancel_task", "edit"])
def test_stop(env, action):
    r, c = env
    g = create(r)
    plan(r)
    t = r.claim()
    r.tool(t, "demo")
    r.command(
        uid(),
        action,
        id="demo"
        if action == "revoke"
        else t["id"]
        if action == "cancel_task"
        else g["id"],
        version=1,
    )
    with pytest.raises(Conflict):
        r.tool(t, "demo")
    assert not r.checkpoint(t, "demo", [])
    if action == "cancel_task":
        assert not r.review()


@pytest.mark.parametrize("action", ["answer", "expire", "cancel"])
def test_wait(env, action):
    r, c = env
    g = create(r, question="性能还是落地？")
    plan(r)
    run(r)
    assert not r.claim()
    (q,) = r.rows("question")
    if action == "expire":
        c[0] += 120
    if action == "cancel":
        r.command(uid(), "cancel", id=g["id"])
    for n in range(2):
        receipt = r.command(uid(), "answer", id=q["id"], answer="性能")
        assert receipt["accepted"] == (n == 0 and action == "answer")
    r.tick()
    if action == "answer":
        assert r.claim()["answer"] == "性能"


def test_routes(env):
    r, c = env
    g = create(r)
    plan(r)
    rule = r.command(
        uid(),
        "trigger",
        goal=g["id"],
        source="demo",
        keyword="moe",
        early=True,
        window=5,
        event_type="paper",
    )

    def clue(i, important=True, title="MoE"):
        return r.command(
            uid(),
            "clue",
            source="demo",
            paper=str(i),
            revision=1,
            important=important,
            title=title,
            event_type="paper",
        )

    clue(1, False)
    clue(2, title="unrelated")
    assert not r.rows("batch", status="queued")
    clue(3)
    assert clue(3)["duplicate"]
    c[0] += 3
    clue(4)
    assert not r.review()
    c[0] += 2
    b, ctx = r.review()
    assert len(ctx["reasons"]) == 2 and len(ctx["clues"]) == 3
    clue(5)
    r.decide(b, dict(search=False, delay=50))
    r.command(uid(), "trigger", id=rule["id"], version=1, enabled=False)
    c[0] += 5
    assert not r.review()


def test_conflict_schedule(env):
    r, c = env
    g = create(r)
    with pytest.raises(Conflict):
        r.command("bad", "edit", id=g["id"], version=0, scope="x")
    s = r.command("s", "schedule", text="提醒", interval=60, at=c[0])
    c[0] += 125
    r.tick()
    assert r.rows("notice")[0]["missed"] == 2
    r.command(uid(), "schedule", id=s["id"], version=2, enabled=False)
    c[0] += 60
    r.tick()
    assert len(r.rows("notice")) == 1


def test_missing_source_and_retry(env):
    r, clock = env
    g = create(r, sources=["archive", "demo"])
    plan(r)

    class Broken(Papers):
        async def read(self, req, allowed):
            if req["source"] == "archive":
                raise TimeoutError
            return [], True

    service = Service(r, Stub(), Broken())
    t = r.claim()
    asyncio.run(service.work(t))
    assert r.get("task", t["id"])["done"] == ["demo"]
    assert r.claim() is None
    clock[0] += 10
    assert r.claim()["done"] == ["demo"]
    clock[0] += 110
    r.tick()
    report = r.rows("report")[0]
    assert report["coverage"] == "partial"
    assert r.get("goal", g["id"])["cursors"]["archive"] == g["cursors"]["archive"]


def test_deadline_during_review_and_multiple_periods(env):
    r, clock = env
    g = create(r)
    b, _ = r.review()
    clock[0] += 120 + 2 * 604800 + 1
    r.tick()
    assert not r.decide(b, dict(search=True, delay=30))
    (report,) = r.rows("report")
    assert report["skipped"] == 2 and report["coverage"] == "unknown"
    assert r.get("goal", g["id"])["due"] > clock[0]


def test_depth_and_isolation(env):
    r, clock = env
    g = create(r)
    b = plan(r)
    t = r.claim()
    with pytest.raises(Conflict):
        r.delegate(g, b, "search", ["demo"], parent=t["id"])
    assert set(r.tool(t, "demo")) == {
        "topic",
        "source",
        "start",
        "end",
        "scope",
        "preferences",
    }
    with pytest.raises(Conflict):
        r.tool(t, "arxiv")


def test_mock_provider():
    from pydantic_ai.models.test import TestModel

    from personal_agent.agents.model import Remote

    model = Remote(
        TestModel(custom_output_args=dict(search=True, delay=60, reason="test"))
    )
    assert asyncio.run(model.review({})).search
    model = Remote(TestModel(custom_output_args=dict(indices=[1])))
    assert asyncio.run(model.select({}, [1, 2])) == [2]

    async def read():
        return [
            x
            async for x in Remote(TestModel(custom_output_text="hello")).chat(
                {}, "test"
            )
        ]

    assert "".join(asyncio.run(read())) == "hello"


def test_question_survives_search_cancel(env):
    r, clock = env
    create(r, question="偏好？")
    plan(r)
    t = r.claim()
    q = r.rows("question")[0]
    r.command(uid(), "cancel_task", id=t["id"])
    assert r.command(uid(), "answer", id=q["id"], answer="吞吐")["accepted"]
    assert r.claim()["kind"] == "clarify"


def test_inflight_memory_correction(env):
    r, clock = env
    create(r)
    m = r.command(uid(), "memory", text="old")
    b, ctx = r.review()
    r.command(uid(), "memory", id=m["id"], version=1, text="new")
    assert not r.decide(b, dict(search=True, delay=30))
    assert not r.rows("task")
    _, ctx = r.review()
    assert ctx["memories"][0]["text"] == "new"


def test_timeout_and_empty(env):
    r, clock = env
    g = create(r, question="实验？")
    clock[0] += 60
    plan(r)
    run(r)
    clock[0] += 60
    r.tick()
    (report,) = r.rows("report")
    assert report["coverage"] == "empty" and report["notes"]
    assert r.get("goal", g["id"])["due"] == clock[0] + 604800


def test_paused_wait_resume(env):
    r, clock = env
    g = create(r, question="研究方向？")
    plan(r)
    r.command(uid(), "pause", id=g["id"])
    r.command(uid(), "resume", id=g["id"])
    plan(r)
    assert len(r.rows("question", status="open")) == 1
