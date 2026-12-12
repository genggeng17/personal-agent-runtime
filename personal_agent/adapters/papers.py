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

    async def read(self, request, allowed=lambda: True):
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
                            max_results=40,
                            sortBy="submittedDate",
                            sortOrder="ascending",
                        ),
                    )
                    res.raise_for_status()
                page, complete = parse_feed(res.content, request, offset)
                for p in page:
                    papers[p["ref"]] = p
                if complete:
                    return list(papers.values()), True
        return list(papers.values()), False
