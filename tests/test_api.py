import time

from fastapi.testclient import TestClient

from personal_agent.adapters.papers import parse_feed
from personal_agent.api.app import create_app
from personal_agent.runtime.store import uid


def post(client, path, data=None, key=None, method="POST"):
    return client.request(
        method, path, json=data or {}, headers={"Idempotency-Key": key or uid()}
    )


def test_chat(tmp_path):
    path = tmp_path / "api.sqlite"
    with TestClient(create_app(path, background=False)) as c:
        assert c.get("/").status_code == 200
        assert c.get("/openapi.json").status_code == 200
        payload = {"message": "每周追踪 MoE", "session": "A"}
        one = post(c, "/chat", payload, "one")
        assert "已受理" in one.text
        assert one.text == post(c, "/chat", payload, "one").text
        (g,) = c.get("/goals").json()
        for text in ("以后只看开源", "这期只看实测"):
            assert (
                "保存"
                in post(c, "/chat", dict(session="B", goal=g["id"], message=text)).text
            )
        assert (
            "实测"
            in post(c, "/chat", dict(session="A", goal=g["id"], message="进展")).text
        )
        assert (
            post(
                c, "/goals/" + g["id"], dict(version=1, scope="stale"), method="PATCH"
            ).status_code
            == 409
        )
        assert post(c, "/goals", dict(topic=" ")).status_code == 422
    with TestClient(create_app(path, background=False)) as c:
        (g,) = c.get("/goals").json()
        assert g["scope"] == "开源" and g["period_scope"] == "实测"
        assert len(c.get("/history?session=A").json()) == 1


def test_http_worker(tmp_path):
    path = tmp_path / "app.sqlite"
    with TestClient(create_app(path, token="abc")) as c:
        assert c.get("/state").status_code == 401
        c.auth = ("agent", "abc")
        data = dict(topic="MoE", question="优先看什么？")
        first = post(c, "/goals", data, "one")
        assert first.status_code == 200
        assert first.json() == post(c, "/goals", data, "one").json()
        assert post(c, "/goals", dict(topic="other"), "one").status_code == 409
        for _ in range(60):
            state = c.get("/state").json()
            if any(t["status"] == "done" for t in state["task"]):
                break
            time.sleep(0.05)
        assert sorted(t["status"] for t in state["task"]) == ["done", "waiting_input"]
    with TestClient(create_app(path, background=False)) as c:
        q = c.get("/state").json()["question"][0]
        assert post(c, f"/questions/{q['id']}/answer", dict(answer="性能")).json()[
            "accepted"
        ]
        assert post(c, "/permissions/demo/revoke").status_code == 200
        assert not c.get("/goals/" + q["goal"]).json()["evidence"]


def test_memory(tmp_path):
    with TestClient(create_app(tmp_path / "memory.sqlite", background=False)) as c:
        m = post(c, "/memory", dict(text="old")).json()
        for version, body in enumerate([dict(text="new"), dict(enabled=False)], 1):
            assert (
                post(
                    c,
                    "/memory/" + m["id"],
                    dict(version=version, **body),
                    method="PATCH",
                ).status_code
                == 200
            )
            assert not c.get("/memory?q=old").json()
        assert c.get("/memory").json() == []


def test_arxiv():
    xml = b"""<feed xmlns="http://www.w3.org/2005/Atom"><totalResults>2</totalResults>
    <entry><published>2026-01-01T00:00:00Z</published><id>http://arxiv.org/abs/2601.00001v1</id>
    <title>MoE</title><summary>Test</summary></entry></feed>"""
    papers, complete = parse_feed(xml, dict(start=0, end=2000000000))
    assert not complete and papers[0]["ref"].endswith("00001v1")


def test_workspace_assets_and_sessions(tmp_path):
    with TestClient(create_app(tmp_path / "workspace.sqlite", background=False)) as c:
        for asset in ("app.js", "app.css", "art.js"):
            assert c.get("/web/" + asset).status_code == 200
        assert c.get("/sessions").json() == []
        for session, message in [("A", "first"), ("B", "other"), ("A", "latest")]:
            assert (
                post(c, "/chat", dict(session=session, message=message)).status_code
                == 200
            )
        recent = c.get("/sessions").json()
        assert [(x["session"], x["title"]) for x in recent] == [
            ("A", "latest"),
            ("B", "other"),
        ]
        assert "reply" not in recent[0]


def test_general_goal_without_weekly_work(tmp_path):
    app = create_app(tmp_path / "goals.sqlite", background=False)
    with TestClient(app) as c:
        g = post(
            c, "/goals", dict(kind="general", topic="搬家", scope="列出预算")
        ).json()
        url = "/goals/" + g["id"]
        assert g["due"] is None and g["sources"] == []
        assert c.get(url).json()["goal"]["scope"] == "列出预算"
        assert post(c, url + "/review").status_code == 409
        assert post(c, url + "/pause").status_code == 200
        assert post(c, url + "/resume").status_code == 200
        assert (
            post(c, url, dict(version=3, topic="搬家计划"), method="PATCH").status_code
            == 200
        )
        app.state.runtime.tick()
        assert not app.state.runtime.rows("batch")
        assert not c.get("/state").json()["task"]
        reply = post(c, "/chat", dict(session="B", goal=g["id"], message="进度"))
        assert "搬家计划" in reply.text and "列出预算" in reply.text


def test_calendar_chat_persistence(tmp_path):
    path = tmp_path / "calendar.sqlite"
    payload = dict(session="A", message="新建日程 2027-01-02 09:00-10:30 搬家")
    with TestClient(create_app(path, background=False)) as c:
        first = post(c, "/chat", payload, "one")
        assert "已添加到日历" in first.text
        assert first.text == post(c, "/chat", payload, "one").text
        for invalid in ("09:00-08:00", "09:00-25:00"):
            body = dict(payload, message="新建日程 明天 " + invalid + " 无效")
            assert "event: failure" in post(c, "/chat", body).text
        assert len(c.get("/state").json()["appointment"]) == 1

    with TestClient(create_app(path, background=False)) as c:
        body = dict(session="B", message="查看2027-01-02的日程", timezone="UTC")
        assert "01:00–02:30 搬家" in post(c, "/chat", body).text
        (item,) = c.get("/state").json()["appointment"]
        assert post(
            c, f"/appointments/{item['id']}?version=1", method="DELETE"
        ).is_success
        assert "没有安排" in post(c, "/chat", body).text
