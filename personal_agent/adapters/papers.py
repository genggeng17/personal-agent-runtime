"""Read-only sources. Windows are half-open UTC seconds."""

import asyncio
import time
from datetime import UTC, datetime

import httpx
from defusedxml import ElementTree


def parse_feed(data, request, offset=0):
    feed = ElementTree.fromstring(data)
    total = int(feed.findtext("{*}totalResults", default="-1"))
    entries = feed.findall("{*}entry")
    if total < 0 or (total and not entries):
        raise ValueError("invalid arXiv response")
    result = []
    for entry in entries:
        published = int(
            datetime.fromisoformat(entry.findtext("{*}published")).timestamp()
        )
        if request["start"] <= published < request["end"]:
            ref = entry.findtext("{*}id").replace(
                "http://arxiv.org/", "https://arxiv.org/"
            )
            if not ref.startswith("https://arxiv.org/abs/"):
                raise ValueError("invalid reference")
            result.append(
                dict(
                    ref=ref,
                    title=" ".join(entry.findtext("{*}title").split()),
                    abstract=entry.findtext("{*}summary", "")[:2500],
                    published=published,
                    source="arxiv",
                )
            )
    return result, total == offset + len(entries)


class Papers:
    def __init__(self, fixtures=()):
        self.fixtures = fixtures
        self.lock = asyncio.Lock()
        self.last = 0

    async def arxiv_search(
        self, query: str, days: int = 90, title: bool = False
    ) -> str:
        """检索最近 1 至 3650 天的 arXiv 论文。默认仅查90天。查已知历史论文用 title=True，每篇单独传英文标题，按标题查全部年份。"""
        now = int(time.time())
        try:
            rows, _ = await self.read(
                dict(
                    source="arxiv",
                    topic=query[:240],
                    title_only=title,
                    start=0 if title else now - min(max(days, 1), 3650) * 86400,
                    end=now,
                ),
                recent=True,
            )
            return (
                "\n".join(
                    p["title"]
                    + " "
                    + datetime.fromtimestamp(p["published"], UTC).date().isoformat()
                    + " "
                    + p["ref"]
                    + " "
                    + p["abstract"][:650]
                    for p in rows
                )
                or "没有匹配的论文"
            )
        except Exception:
            return "arXiv 查询失败"

    async def read(self, request, allowed=lambda: True, *, recent=False):
        if request["start"] >= request["end"]:
            return [], True
        if request["source"] != "arxiv":
            return [
                p
                for p in self.fixtures
                if p["source"] == request["source"]
                and request["start"] <= p["published"] < request["end"]
                and request["topic"].casefold() in p["title"].casefold()
            ], True

        def date(ts):
            return datetime.fromtimestamp(ts, UTC).strftime("%Y%m%d%H%M")

        topic = request["topic"].replace('"', " ").replace("\\", " ")
        query = f'all:"{topic}" AND submittedDate:[{date(request["start"])} TO {date(request["end"])}]'
        if request.get("title_only"):
            query = f'ti:"{topic}"'
        # Bound page count and retry a truncated window without advancing its cursor.
        papers = {}
        async with httpx.AsyncClient(timeout=18) as client:
            for offset in range(0, 200, 40):
                async with self.lock:
                    await asyncio.sleep(max(0, 3 + self.last - time.monotonic()))
                    if not allowed():
                        raise PermissionError
                    self.last = time.monotonic()
                    res = await client.get(
                        "https://export.arxiv.org/api/query",
                        params=dict(
                            search_query=query,
                            start=offset,
                            max_results=8 if recent else 40,
                            sortBy="submittedDate",
                            sortOrder="descending" if recent else "ascending",
                        ),
                    )
                    res.raise_for_status()
                page, complete = parse_feed(res.content, request, offset)
                for p in page:
                    papers[p["ref"]] = p
                if recent:
                    return page, complete
                if complete:
                    return list(papers.values()), True
        return list(papers.values()), False
