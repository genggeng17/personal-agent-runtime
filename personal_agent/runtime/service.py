import asyncio
import logging

from ..adapters.papers import RateLimited
from .engine import read_budget
from .store import Conflict

log = logging.getLogger(__name__)


class Service:
    def __init__(self, runtime, model, papers):
        self.r = runtime
        self.model = model
        self.papers = papers
        self.active = {}

    async def work(self, t):
        r = self.r
        try:
            async with asyncio.timeout(90):
                errors = []
                retry_at = 0
                for src in t["sources"]:
                    if src in t["done"]:
                        continue
                    req = r.tool(t, src)
                    try:
                        timeout = read_budget(t, r.now()) if src == "arxiv" else None
                        async with asyncio.timeout(timeout):
                            papers, complete = await self.papers.read(
                                req, lambda src=src: r.valid(t) and r.allowed(src)
                            )
                        r.fault("read:" + src)
                        selected = []
                        for offset in range(0, len(papers), 40):
                            req = r.tool(t, src)
                            selected.extend(
                                await self.model.select(
                                    req, papers[offset : offset + 40]
                                )
                            )
                    except RateLimited as exc:
                        retry_at = max(retry_at, r.now() + exc.retry_after + 1)
                        errors.append(f"{src}: RateLimited")
                        continue
                    except Exception as exc:
                        errors.append(f"{src}: {type(exc).__name__}")
                        continue
                    if not r.checkpoint(t, src, selected, complete):
                        return
                    r.fault("saved:" + src)
            r.finish(t, ", ".join(errors) or None, retry_at=retry_at)
        except Conflict:
            r.finish(t, "授权或状态改变")
        except Exception as e:
            log.warning("worker %s: %s", t["id"], type(e).__name__)
            r.finish(t, type(e).__name__)

    async def deliberate(self, b, ctx):
        try:
            # At cutoff the runtime can dispatch missing coverage even without
            # a model plan. Do not consume the whole tail window waiting for it.
            remaining = ctx.get("seconds_until_due", 3600)
            urgent = remaining <= 60 and ctx.get("required_sources")
            async with asyncio.timeout(min(5, remaining / 4) if urgent else 45):
                plan = await self.model.review(ctx)
        except Exception as exc:
            log.warning("review: %s", type(exc).__name__)
            plan = None
        self.r.decide(b, plan.model_dump() if plan else None)

    async def run(self):
        try:
            while True:
                self.r.tick()
                for key, (handle, obj) in list(self.active.items()):
                    if handle.done():
                        del self.active[key]
                        if not handle.cancelled():
                            handle.result()
                    elif (
                        key == "review"
                        and self.r.get("batch", obj["id"])["status"] != "running"
                        or key != "review"
                        and not self.r.valid(obj)
                    ):
                        handle.cancel()
                if "review" not in self.active and (item := self.r.review()):
                    self.active["review"] = (
                        asyncio.create_task(self.deliberate(*item)),
                        item[0],
                    )
                while len(self.active) - int("review" in self.active) < 3 and (
                    t := self.r.claim()
                ):
                    self.active[t["id"]] = (asyncio.create_task(self.work(t)), t)
                await asyncio.sleep(0.2)
        finally:
            for handle, _ in self.active.values():
                handle.cancel()
            await asyncio.gather(
                *(h for h, _ in self.active.values()), return_exceptions=True
            )
