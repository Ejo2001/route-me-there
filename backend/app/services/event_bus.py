"""Pub/sub event bus feeding the real-time topology WebSocket.

In-memory by default; optional Redis pub/sub so events fan out across multiple replicas.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

log = logging.getLogger("rmt.events")

Event = dict[str, Any]


def make_event(event_type: str, **payload: Any) -> Event:
    return {"type": event_type, "ts": time.time(), **payload}


class Subscription:
    def __init__(self, bus: "InMemoryEventBus", maxsize: int):
        self._bus = bus
        self.queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=maxsize)
        self.dropped = 0

    def push(self, event: Event) -> None:
        if self.queue.full():
            try:
                self.queue.get_nowait()
                self.dropped += 1
            except asyncio.QueueEmpty:
                pass
        self.queue.put_nowait(event)

    async def get(self) -> Event:
        return await self.queue.get()

    def __aiter__(self) -> AsyncIterator[Event]:
        return self

    async def __anext__(self) -> Event:
        return await self.queue.get()

    def close(self) -> None:
        self._bus.unsubscribe(self)

    async def __aenter__(self) -> "Subscription":
        return self

    async def __aexit__(self, *exc) -> None:
        self.close()


class InMemoryEventBus:
    def __init__(self, maxsize: int = 1000):
        self._subscribers: set[Subscription] = set()
        self._maxsize = maxsize
        self.published = 0

    def subscribe(self) -> Subscription:
        sub = Subscription(self, self._maxsize)
        self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self._subscribers.discard(sub)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def _deliver(self, event: Event) -> None:
        self.published += 1
        for sub in list(self._subscribers):
            sub.push(event)

    async def publish(self, event: Event) -> None:
        self._deliver(event)

    def publish_nowait(self, event: Event) -> None:
        """Schedule a publish from sync code or without awaiting."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.call_soon(self._deliver, event)

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


class RedisEventBus(InMemoryEventBus):
    """Fan-out via Redis pub/sub so every replica's WebSocket clients see every event."""

    CHANNEL = "rmt:events"

    def __init__(self, redis_url: str, maxsize: int = 1000):
        super().__init__(maxsize)
        import redis.asyncio as aioredis

        self._redis = aioredis.from_url(redis_url, decode_responses=True)
        self._listener: asyncio.Task | None = None
        self._stopping = False

    async def publish(self, event: Event) -> None:
        try:
            await self._redis.publish(self.CHANNEL, json.dumps(event, default=str))
        except Exception as exc:  # pragma: no cover - network failure path
            log.warning("Redis publish failed, delivering locally only: %s", exc)
            self._deliver(event)

    def publish_nowait(self, event: Event) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self.publish(event))

    async def _listen(self) -> None:
        while not self._stopping:
            try:
                pubsub = self._redis.pubsub()
                await pubsub.subscribe(self.CHANNEL)
                async for message in pubsub.listen():
                    if self._stopping:
                        break
                    if message.get("type") != "message":
                        continue
                    try:
                        self._deliver(json.loads(message["data"]))
                    except (TypeError, ValueError):
                        log.debug("Ignoring malformed event from Redis")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - reconnect path
                log.warning("Redis subscription error (%s); reconnecting in 2s", exc)
                await asyncio.sleep(2)

    async def start(self) -> None:
        self._stopping = False
        self._listener = asyncio.create_task(self._listen(), name="rmt-redis-events")

    async def stop(self) -> None:
        self._stopping = True
        if self._listener:
            self._listener.cancel()
            try:
                await self._listener
            except (asyncio.CancelledError, Exception):
                pass
        try:
            await self._redis.aclose()
        except Exception:  # pragma: no cover
            pass


def create_event_bus(redis_url: str | None) -> InMemoryEventBus:
    if redis_url:
        log.info("Using Redis event bus at %s", redis_url.split("@")[-1])
        return RedisEventBus(redis_url)
    return InMemoryEventBus()
