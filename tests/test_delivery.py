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


def test_title_paginates_past_derivatives(monkeypatch):
    from personal_agent.adapters.papers import Papers

    calls = []

    async def get(self, client, params, allowed):
        assert params["sortBy"] == "relevance"
        calls.append(params["start"])
        if params["start"] == 0:
            return feed(["A Paper on AI (extended)"] * 40, total=41)
        return feed(["A Paper: ON AI"], total=41)

    monkeypatch.setattr(Papers, "_get", get)
    result = asyncio.run(Papers().arxiv_search("A Paper on AI", title=True))
    assert calls == [0, 40] and "extended" not in result and "A Paper: ON AI" in result


def feed(titles, total=1):
    entries = "".join(
        f"<entry><title>{title}</title><published>2020-01-01T00:00:00Z</published><id>http://arxiv.org/abs/2001.00001v1</id></entry>"
        for title in titles
    )
    return f"<feed><totalResults>{total}</totalResults>{entries}</feed>".encode()


@pytest.mark.parametrize("outcome", ["match", "wrong_title", "wrong_id", "timeout"])
def test_candidate_is_only_a_hint(monkeypatch, outcome):
    import httpx

    from personal_agent.adapters.papers import Papers

    calls = []

    async def get(self, client, params, allowed):
        calls.append(params)
        if "id_list" in params:
            if outcome == "timeout":
                raise httpx.ReadTimeout("timeout")
            return feed(["Wrong" if outcome == "wrong_title" else "Original"])
        return feed(["Original Revisited"])

    monkeypatch.setattr(Papers, "_get", get)
    candidate = "2001.00002" if outcome == "wrong_id" else "2001.00001"
    answer = asyncio.run(
        Papers().arxiv_search("Original", title=True, candidate_id=candidate)
    )
    assert calls[0] == {"id_list": candidate}
    if outcome == "match":
        assert len(calls) == 1 and "2001.00001v1" in answer
    else:
        assert len(calls) == 2 and answer == "没有完全匹配的标题"


def test_bounded_title_lookup_and_latest_order(monkeypatch):
    from personal_agent.adapters.papers import Papers

    calls = []

    async def get(self, client, params, allowed):
        calls.append(params)
        return feed(["Unrelated"] * 40, total=900)

    monkeypatch.setattr(Papers, "_get", get)
    papers = Papers()
    result = asyncio.run(papers.arxiv_search("Original", title=True))
    assert len(calls) == 3 and "未核实" in result
    asyncio.run(papers.arxiv_search("AI"))
    assert calls[-1]["sortBy"] == "submittedDate" and calls[-1]["max_results"] == 8
