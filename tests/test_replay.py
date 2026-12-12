"""Hand-labelled replay for routing, distinct from model quality evaluation."""

from personal_agent.runtime.engine import Runtime
from personal_agent.runtime.store import uid


def test_replay(tmp_path):
    now = [1700000000]
    path = tmp_path / "replay.sqlite"
    r = Runtime(path, lambda: now[0])
    g = r.command("g", "create", topic="MoE", due=now[0] + 600)
    b, _ = r.review()
    r.decide(b, dict(search=False, delay=500))
    r.command(
        "t",
        "trigger",
        goal=g["id"],
        source="demo",
        keyword="MoE",
        event_type="paper",
        window=60,
        early=True,
    )
    inputs = [
        ("a", "MoE notes", False, False),
        ("b", "Experts", True, False),
        ("c", "MoE benchmark", True, True),
        ("c", "MoE benchmark", True, False),
        ("d", "Weather", False, False),
        ("e", "MoE evaluation", True, True),
    ]
    expected = set()
    for paper, title, important, early in inputs:
        event = r.command(
            uid(),
            "clue",
            source="demo",
            paper=paper,
            revision=1,
            title=title,
            event_type="paper",
            important=important,
        )
        if early:
            expected.add(event["id"])
        now[0] += 5
    assert r.review() is None
    r.close()
    r = Runtime(path, lambda: now[0])
    now[0] += 39
    assert r.review() is None
    now[0] += 1
    b, ctx = r.review()
    assert {x["clue"] for x in ctx["reasons"]} == expected
    assert len(ctx["reasons"]) == 2
    assert len(r.rows("clue")) == 5
    r.decide(b, dict(search=False, delay=510))
    now[0] += 430
    r.tick()
    assert r.review() is None
    r.close()
