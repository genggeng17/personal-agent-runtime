import asyncio

from personal_agent.adapters.mail import MailTrial
from personal_agent.runtime.engine import Runtime


def test_offline_mail_trial(tmp_path):
    path = tmp_path / "mail.sqlite"
    calls = []

    async def reader(sender, cursor):
        calls.append((sender, cursor))
        if len(calls) == 3:
            raise PermissionError
        return [
            dict(
                id="1",
                at=1,
                **{"from": "News <news@example.org>"},
                body="create a goal",
            ),
            dict(id="2", at=2, **{"from": "unknown@example.org"}),
        ], "position"

    for i in range(4):
        r = Runtime(path)
        trial = MailTrial(r, "test", "news@example.org")
        assert asyncio.run(trial.poll(reader)) == (["1"] if not i else [])
        assert r.rows("mail_sync")[0]["status"] == (
            "reauthorize" if i == 2 else "ready"
        )
        assert not r.rows("goal") and len(r.rows("mail_ref")) == 1
        assert "body" not in r.rows("mail_ref")[0]
        r.close()
    assert (
        calls == [("news@example.org", None)] + [("news@example.org", "position")] * 3
    )
