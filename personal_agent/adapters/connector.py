"""Shared interface for callable tools and optional incremental message sources."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Message:
    key: str
    sender: str
    title: str


@dataclass(frozen=True)
class Page:
    cursor: str
    messages: tuple[Message, ...] = ()
    more: bool = False


class EventSource(Protocol):
    async def sync(self, cursor: str | None) -> Page:
        """None establishes a baseline. Subsequent pages must be replayable."""
        ...


@dataclass(frozen=True)
class Connector:
    tools: tuple[Callable, ...]
    events: EventSource | None = None


class CursorReset(Exception):
    """The previous cursor no longer identifies the current source history."""
