"""Live load of every backend server, as seen by this gateway: requests in flight, the gateway queue and recent
responsiveness.

The router engine uses it to spot busy servers (in flight >= `max_concurrent_requests`), to overflow to fallbacks
and to rank the members of a Group / Load Balancer rule. It is also the hard limit: `acquire_slot` lets at most
`max_concurrent_requests` requests reach a server at once and holds the others at the gateway, first come first
served, until a slot frees (a per-server semaphore whose size follows the stored limit, so an edited limit applies
at once). Purely in memory and per replica: it starts empty with the process.
"""
from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from typing import Any

# Weight of the newest time-to-first-token sample in the moving average.
TTFT_ALPHA = 0.3


def _limit_of(backend: Any) -> int | None:
    limit = getattr(backend, "max_concurrent_requests", None)
    return int(limit) if limit else None  # NULL and 0 both mean unlimited


class BackendLoad:
    def __init__(self) -> None:
        self._active: dict[int, int] = defaultdict(int)
        self._ttft_ms: dict[int, float] = {}
        # Requests held at the gateway per server, oldest first; a waiter's future resolves once it owns a slot.
        self._waiters: dict[int, deque[asyncio.Future[None]]] = defaultdict(deque)
        self._limits: dict[int, int | None] = {}

    def acquire(self, backend_id: int) -> None:
        """Count a request on the server unconditionally (no limit check, never waits)."""
        self._active[backend_id] += 1

    async def acquire_slot(self, backend: Any, on_queued: Callable[[int], Awaitable[None]] | None = None) -> None:
        """Take one of the server's `max_concurrent_requests` slots. While every slot is taken the request waits
        here, behind the requests that came first; `on_queued(position)` is awaited once when it starts waiting.
        Cancelled while waiting, it simply leaves the line."""
        backend_id = backend.id
        self._limits[backend_id] = _limit_of(backend)
        self._drain(backend_id)  # a raised limit frees slots for the requests already waiting first
        if self._has_room(backend_id) and not self.queued(backend_id):
            self._active[backend_id] += 1
            return
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiters[backend_id].append(waiter)
        try:
            if on_queued is not None:
                await on_queued(self.queued(backend_id))
            await waiter
        except BaseException:
            if waiter.done() and not waiter.cancelled():
                self.release(backend_id)  # the slot was handed over just as the request was cancelled: pass it on
            else:
                waiter.cancel()
                self._forget(backend_id, waiter)
            raise

    def release(self, backend_id: int) -> None:
        self._active[backend_id] = max(0, self._active[backend_id] - 1)
        self._drain(backend_id)

    def set_limit(self, backend_id: int, limit: int | None) -> None:
        """The admin changed the server's limit: requests waiting for a slot that now exists go at once."""
        self._limits[backend_id] = int(limit) if limit else None
        self._drain(backend_id)

    def _has_room(self, backend_id: int) -> bool:
        limit = self._limits.get(backend_id)
        return limit is None or self._active[backend_id] < limit

    def _drain(self, backend_id: int) -> None:
        """Hand free slots to the waiting requests in arrival order. The slot is counted for the waiter before it
        resumes, so a request arriving in between can never jump the line."""
        line = self._waiters.get(backend_id)
        while line and self._has_room(backend_id):
            waiter = line.popleft()
            if waiter.done():
                continue
            self._active[backend_id] += 1
            waiter.set_result(None)

    def _forget(self, backend_id: int, waiter: asyncio.Future[None]) -> None:
        line = self._waiters.get(backend_id)
        if line is not None and waiter in line:
            line.remove(waiter)

    def active(self, backend_id: int) -> int:
        return self._active.get(backend_id, 0)

    def queued(self, backend_id: int) -> int:
        """Requests held at the gateway waiting for a slot on this server."""
        return sum(1 for waiter in self._waiters.get(backend_id, ()) if not waiter.done())

    def record_ttft(self, backend_id: int, ttft_ms: float) -> None:
        previous = self._ttft_ms.get(backend_id)
        self._ttft_ms[backend_id] = ttft_ms if previous is None else previous + TTFT_ALPHA * (ttft_ms - previous)

    def ttft_ms(self, backend_id: int) -> float | None:
        return self._ttft_ms.get(backend_id)

    def forget_ttft(self, backend_id: int) -> None:
        """The server was deleted: a server that gets its id later starts without its first-token history. Requests
        still in flight on it keep their slots and release them as usual."""
        self._ttft_ms.pop(backend_id, None)

    def is_busy(self, backend: Any) -> bool:
        """True when the server has as many requests in flight as its concurrency limit allows (or a queue)."""
        limit = _limit_of(backend)
        return bool(limit) and (self.active(backend.id) >= limit or self.queued(backend.id) > 0)

    def utilisation(self, backend: Any) -> float:
        """In flight plus queued relative to the limit (a server without a limit counts each request as a full slot)."""
        limit = _limit_of(backend)
        load = self.active(backend.id) + self.queued(backend.id)
        return load / float(limit) if limit else float(load)

    def rank_key(self, backend: Any) -> tuple[int, float, float, float, int]:
        """Load balancer order: not busy first, least loaded, fastest recent first token, lowest probe latency."""
        ttft = self._ttft_ms.get(backend.id)
        latency = getattr(backend, "last_latency_ms", None)
        degraded = 1 if str(getattr(getattr(backend, "status", None), "value", "")) == "DEGRADED" else 0
        return (
            1 if self.is_busy(backend) else 0,
            self.utilisation(backend) + degraded,
            ttft if ttft is not None else float("inf"),
            float(latency) if latency is not None else float("inf"),
            backend.id,
        )

    def snapshot(self) -> dict[int, dict[str, Any]]:
        ids = set(self._active) | set(self._ttft_ms) | {i for i in self._waiters if self.queued(i)}
        return {i: {"active": self.active(i), "queued": self.queued(i), "ttft_ms": self._ttft_ms.get(i)} for i in sorted(ids)}
