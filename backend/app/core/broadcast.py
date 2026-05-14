"""
In-process pub/sub for WebSocket fan-out.

A lightweight asyncio-based hub used by the scanner to push new signals,
status updates, and stats deltas to every connected dashboard client. Each
subscriber gets its own `asyncio.Queue` so a slow client cannot block fast
ones.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, Set


class Broadcaster:
    def __init__(self) -> None:
        self._subscribers: Set[asyncio.Queue] = set()
        self._lock = asyncio.Lock()

    async def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        async with self._lock:
            self._subscribers.add(q)
        return q

    async def unsubscribe(self, q: asyncio.Queue) -> None:
        async with self._lock:
            self._subscribers.discard(q)

    async def publish(self, event: str, data: Dict[str, Any]) -> None:
        payload = json.dumps({"event": event, "data": data}, default=str)
        async with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                # Drop oldest to keep up
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except Exception:
                    pass


broadcaster = Broadcaster()
