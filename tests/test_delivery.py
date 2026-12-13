import asyncio

import pytest
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from personal_agent.agents.model import Remote
from personal_agent.runtime.engine import Runtime


def test_text_before_tool_is_not_the_answer():
    calls = []

    async def lookup() -> str:
        calls.append("lookup")
        return "confirmed"

    async def stream(messages, info):
        if not calls:
            yield "准备检索"
            yield {0: DeltaToolCall("lookup", "{}", tool_call_id="t")}
        else:
            yield "最终结果"

    async def chat():
        agent = Remote(FunctionModel(stream_function=stream))
        return "".join([x async for x in agent.chat({}, "检索", [lookup])])

    assert asyncio.run(chat()) == "最终结果"
    assert calls == ["lookup"]


@pytest.mark.parametrize("plan", [None, {"search": False, "delay": 30}])
def test_first_read_and_cutoff_even_when_planner_skips(tmp_path, plan):
    now = [1000]
    r = Runtime(tmp_path / "run.sqlite", lambda: now[0])
    g = r.command("new", "create", topic="MoE", due=1120)
    batch, ctx = r.review()
    assert ctx["seconds_until_due"] == 120 and ctx["required_sources"] == ["demo"]
    assert r.decide(batch, plan)
    task = r.claim()
    assert r.checkpoint(task, "demo", [])
    r.finish(task)
    r.command("check", "review", id=g["id"])
    batch, ctx = r.review()
    assert ctx["required_sources"] == []
    r.decide(batch, {"search": False, "delay": 30})
    assert not r.claim()
    now[0] = 1060
    r.tick()
    batch, ctx = r.review()
    r.decide(batch, plan)
    t = r.claim()
    assert t["start"]["demo"] == 1000 and t["end"] == 1060
    assert r.checkpoint(t, "demo", [])
    r.finish(t)
    now[0] = 1120
    r.tick()
    assert r.rows("report")[0]["coverage"] == "empty"
    r.close()


def test_edit_rechecks_but_pause_invalidates_review(tmp_path):
    r = Runtime(tmp_path / "run.sqlite", lambda: 1000)
    g = r.command("new", "create", topic="MoE", due=1120)
    skip = dict(search=False, delay=30)
    r.decide(r.review()[0], skip)
    t = r.claim()
    assert r.checkpoint(t, "demo", [])
    r.finish(t)
    r.command("edit", "edit", id=g["id"], version=1, scope="new")
    batch, ctx = r.review()
    assert ctx["required_sources"] == ["demo"]
    r.command("stop", "pause", id=g["id"])
    assert not r.decide(batch, skip)
    assert not r.claim()
    r.close()


def test_historical_title_uses_all_years(monkeypatch):
    import httpx

    from personal_agent.adapters.papers import Papers

    async def get(self, url, params):
        assert params["search_query"] == 'ti:"Attention Is All You Need"'
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            content=b"""<feed><totalResults>1</totalResults>
        <entry><published>2017-06-12T00:00:00Z</published>
        <id>http://arxiv.org/abs/1706.03762</id><title>Attention Is All You Need</title></entry></feed>""",
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    answer = asyncio.run(Papers().arxiv_search("Attention Is All You Need", title=True))
    assert "2017-06-12" in answer and "1706.03762" in answer
