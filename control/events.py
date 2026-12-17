"""In-process publish/subscribe with a bounded replay buffer, for server-sent events."""

from __future__ import annotations

import asyncio
import itertools
from collections import deque
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Event:
    """One published event; ``seq`` increases by one per channel."""

    seq: int
    kind: str
    data: dict[str, Any]


class Channel:
    """A sequence of events that late subscribers can replay from a sequence number."""

    def __init__(self, keep: int = 5000) -> None:
        """Keep the latest ``keep`` events for replay."""
        self._buffer: deque[Event] = deque(maxlen=keep)
        self._seq = itertools.count(1)
        self._subscribers: set[asyncio.Queue[Event | None]] = set()
        self._closed = False

    def publish(self, kind: str, data: dict[str, Any]) -> Event:
        """Record an event and hand it to every subscriber."""
        event = Event(next(self._seq), kind, data)
        self._buffer.append(event)
        for queue in list(self._subscribers):
            if queue.qsize() > 10_000:
                # A subscriber that stopped reading is dropped rather than growing memory.
                self._subscribers.discard(queue)
                queue.put_nowait(None)
            else:
                queue.put_nowait(event)
        return event

    def close(self) -> None:
        """End every subscription after it drains."""
        self._closed = True
        for queue in list(self._subscribers):
            queue.put_nowait(None)
        self._subscribers.clear()

    async def subscribe(self, since: int = 0) -> AsyncGenerator[Event]:
        """Yield buffered events after ``since``, then live ones until the channel closes."""
        queue: asyncio.Queue[Event | None] = asyncio.Queue()
        backlog = [e for e in self._buffer if e.seq > since]
        if not self._closed:
            self._subscribers.add(queue)
        try:
            last = since
            for event in backlog:
                last = event.seq
                yield event
            if self._closed:
                return
            while True:
                event = await queue.get()
                if event is None:
                    return
                if event.seq > last:
                    last = event.seq
                    yield event
        finally:
            self._subscribers.discard(queue)
