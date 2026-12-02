"""In-process publish/subscribe bus used to stream state and progress to clients."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any

log = logging.getLogger(__name__)


class EventBus:
    def __init__(self, history: int = 200) -> None:
        self._subscribers: set[asyncio.Queue] = set()
        self.history: deque[dict[str, Any]] = deque(maxlen=history)

    def publish(self, event_type: str, **data: Any) -> dict[str, Any]:
        event = {"type": event_type, "ts": time.time(), **data}
        if event_type in ("step", "log", "activity_status"):
            self.history.append(event)
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                # Slow client: drop the oldest event rather than block the controller.
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except Exception:  # pragma: no cover - defensive
                    pass
        return event

    def log(self, message: str, level: str = "info", **data: Any) -> None:
        getattr(log, level if level in ("debug", "info", "warning", "error") else "info")(message)
        self.publish("log", level=level, message=message, **data)

    def subscribe(self, maxsize: int = 500) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)
