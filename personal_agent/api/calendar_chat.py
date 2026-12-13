"""Explicit first-party calendar commands. Never execute model or tool output."""

import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..runtime.store import Conflict, require
from .schemas import Appointment

DAY = r"(?P<day>今天|明天|后天|[0-9]{4}-[0-9]{2}-[0-9]{2})"
CREATE = re.compile(
    r"(?:请)?(?:帮我)?(?:新建|添加|创建)(?:一个|一条)?日程[：: ]*"
    + DAY
    + r"\s*(?P<start>\d{1,2}:\d{2})\s*[-–至到]\s*(?P<end>\d{1,2}:\d{2})\s+(?P<title>.+)"
)
QUERY = re.compile(
    r"(?:请)?(?:帮我)?(?:查看|查询|看看)?\s*"
    + DAY
    + r"(?:我)?(?:有什么|有哪些|的)?(?:日程|安排|日历)[？?。]?"
)


def timestamp(day, clock, zone):
    local = datetime.combine(day, datetime.strptime(clock, "%H:%M").time(), zone)
    stamp = int(local.timestamp())
    require(0 <= stamp < 32503680000, "时间超出日历支持范围")
    require(
        datetime.fromtimestamp(stamp, zone) == local
        and local.replace(fold=1).timestamp() == stamp,
        "该时间处于夏令时切换区间，请在日历中核对",
    )
    return stamp


def calendar_reply(runtime, key, chat):
    create = CREATE.fullmatch(chat.message)
    match = create or QUERY.fullmatch(chat.message)
    if not match:
        if re.match(
            r"(?:请)?(?:帮我)?(?:新建|添加|创建)(?:一个|一条)?日程", chat.message
        ):
            return "尚未创建。请写明日期、起止时间和标题，例如「新建日程 明天 14:00-15:00 项目讨论」。"
        return None
    try:
        zone = ZoneInfo(chat.timezone)
        day = match["day"]
        if day in ("今天", "明天", "后天"):
            offset = ("今天", "明天", "后天").index(day)
            day = datetime.fromtimestamp(runtime.now(), zone).date() + timedelta(
                days=offset
            )
        else:
            day = date.fromisoformat(day)
        if create:
            require(len(create["title"]) <= 100, "日程标题最多 100 个字符")
            item = Appointment(
                title=create["title"],
                start=timestamp(day, create["start"], zone),
                end=timestamp(day, create["end"], zone),
            )
            runtime.command("chat/" + key, "appointment", **item.model_dump())
            return f"已添加到日历：{day} {create['start']}–{create['end']}（{zone}） {item.title}"
        lo = datetime.combine(day, time.min, zone).timestamp()
        hi = datetime.combine(day + timedelta(days=1), time.min, zone).timestamp()
    except (ZoneInfoNotFoundError, ValueError, OverflowError) as exc:
        raise Conflict("请检查日期、时间和时区") from exc

    def display(t):
        dt = datetime.fromtimestamp(t, zone)
        return dt.strftime("%H:%M" if dt.date() == day else "%Y-%m-%d %H:%M")

    entries = [
        (a["start"], f"{display(a['start'])}–{display(a['end'])} {a['title']}")
        for a in runtime.rows("appointment")
        if a["start"] < hi and a["end"] > lo
    ]
    entries.extend(
        (s["at"], f"{display(s['at'])} 提醒：{s['text']}")
        for s in runtime.rows("schedule")
        if s["enabled"] and lo <= s["at"] < hi
    )
    return f"{day}（{zone}）" + (
        "\n" + "\n".join(line for _, line in sorted(entries))
        if entries
        else "没有安排。"
    )
