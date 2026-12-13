"""Read-only sources. Windows are half-open UTC seconds."""

import asyncio
import math
import re
import time
import unicodedata
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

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


def title_key(text):
    # Ignore typography and spacing, not meaningful words or math symbols.
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.sub(r"[-‐‑–—:.,;?!“”]+", " ", text).split())


class RateLimited(Exception):
    def __init__(self, seconds):
        self.retry_after = max(1, math.ceil(seconds))
        super().__init__(f"arXiv 限流，至少等待 {self.retry_after} 秒")


def cooldown(header):
    if header:
        try:
            if header.isdecimal():
                return max(3, int(header))
            return max(
                3, math.ceil(parsedate_to_datetime(header).timestamp() - time.time())
            )
        except (ValueError, TypeError, OverflowError):
            pass
    return 60


class Papers:
    def __init__(self, fixtures=()):
        self.fixtures = fixtures
        self.lock = asyncio.Lock()
        self.last = 0
        self.blocked_until = 0

    async def arxiv_search(
        self, query: str, days: int = 90, title: bool = False, candidate_id: str = ""
    ) -> str:
        """检索最近 1 至 3650 天的 arXiv 论文。默认仅查90天。指定论文逐篇传完整英文标题、title=True 和可选候选编号 candidate_id（如 2301.01234），仅返回标题核实的论文。"""
        now = int(time.time())
        try:
            if title and (not title_key(query) or len(query) > 240):
                return "请提供不超过240字符的完整标题"
            rows, complete = await self.read(
                dict(
                    source="arxiv",
                    topic=query[:240],
                    title_only=title,
                    candidate_id=candidate_id,
                    start=0 if title else now - min(max(days, 1), 3650) * 86400,
                    end=now,
                ),
                recent=True,
            )
            if title and not rows:
                return (
                    "没有完全匹配的标题"
                    if complete
                    else "检索范围有限，未核实标题；可提供候选编号复核"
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
        except RateLimited as exc:
            return str(exc)
        except Exception:
            return "arXiv 查询失败"

    async def _get(self, client, params, allowed):
        async with self.lock:
            wait = self.blocked_until - time.monotonic()
            if wait > 0:
                raise RateLimited(wait)
            await asyncio.sleep(max(0, 3 + self.last - time.monotonic()))
            if not allowed():
                raise PermissionError
            self.last = time.monotonic()
            res = await client.get("https://export.arxiv.org/api/query", params=params)
            if res.status_code == 429 or (
                res.status_code == 503 and "Retry-After" in res.headers
            ):
                seconds = cooldown(res.headers.get("Retry-After"))
                self.blocked_until = time.monotonic() + seconds
                raise RateLimited(seconds)
            res.raise_for_status()
            return res.content

    async def _title(self, request, allowed, topic):
        key = title_key(request["topic"])
        candidate = request.get("candidate_id", "").strip().removeprefix("arXiv:")
        async with httpx.AsyncClient(timeout=7) as client:
            if re.fullmatch(r"[0-9]{4}[.][0-9]{4,5}(?:v[0-9]+)?", candidate):
                try:
                    raw = await self._get(client, dict(id_list=candidate), allowed)
                    rows, _ = parse_feed(raw, request)
                    for row in rows:
                        ref = row["ref"].rsplit("/", 1)[-1]
                        if (
                            ref.split("v")[0] == candidate.split("v")[0]
                            and title_key(row["title"]) == key
                        ):
                            return [row], True
                except (httpx.HTTPError, ValueError, ElementTree.ParseError):
                    pass
            # Keep interactive lookups bounded, even for common title phrases.
            async with asyncio.timeout(19):
                for offset in (0, 40, 80):
                    raw = await self._get(
                        client,
                        dict(
                            search_query=f'ti:"{topic}"',
                            start=offset,
                            max_results=40,
                            sortBy="relevance",
                            sortOrder="descending",
                        ),
                        allowed,
                    )
                    rows, complete = parse_feed(raw, request, offset)
                    matches = [row for row in rows if title_key(row["title"]) == key]
                    if matches or complete:
                        return matches[:8], complete
            return [], False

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
            return await self._title(request, allowed, topic)
        # Bound page count and retry a truncated window without advancing its cursor.
        papers = {}
        async with httpx.AsyncClient(timeout=18) as client:
            for offset in range(0, 200, 40):
                raw = await self._get(
                    client,
                    dict(
                        search_query=query,
                        start=offset,
                        max_results=8 if recent else 40,
                        sortBy="submittedDate",
                        sortOrder="descending" if recent else "ascending",
                    ),
                    allowed,
                )
                page, complete = parse_feed(raw, request, offset)
                for p in page:
                    papers[p["ref"]] = p
                if recent:
                    return page, complete
                if complete:
                    return list(papers.values()), True
        return list(papers.values()), False
