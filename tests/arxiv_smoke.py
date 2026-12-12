"""Opt-in live test with a historical window and temporary SQLite database."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from personal_agent.adapters.papers import Papers
from personal_agent.agents.model import Stub
from personal_agent.runtime.engine import Runtime
from personal_agent.runtime.service import Service


async def main():
    with TemporaryDirectory() as tmp:
        now = [1767830400]
        r = Runtime(Path(tmp) / "live.sqlite", lambda: now[0])
        r.command("live", "create", topic="MoE", sources=["arxiv"], due=now[0] + 60)
        service = Service(r, Stub(), Papers())
        await service.deliberate(*r.review())
        await service.work(r.claim())
        now[0] += 60
        r.tick()
        (report,) = r.rows("report")
        print(report["coverage"], len(report["papers"]), report["gaps"])
        assert report["coverage"] == "matches" and report["success"]
        assert all(
            p["ref"].startswith("https://arxiv.org/abs/") for p in report["papers"]
        )
        r.close()


if __name__ == "__main__":
    asyncio.run(main())
