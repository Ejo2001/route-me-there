"""Requests the router engine is working on right now, kept so a topology that connects mid-request can draw them.

The engine hands every event it publishes to `InFlightRequests.observe`: `REQUEST_STARTED` opens an entry, every
later event of that `request_id` is appended (routing decision, race, fallback, first token), and the end of the
stream / the request (`STREAM_FINISHED`, `REQUEST_COMPLETED`, `REQUEST_FAILED`) removes it. The topology WebSockets
send `snapshot()` in their opening `SNAPSHOT`, and the frontend replays each request's events through its reducer.
Entries whose end was never seen (a crashed or cancelled request) are dropped after `REQUEST_TTL_SECONDS` /
`STREAM_TTL_SECONDS` of silence. A request queued inside its upstream publishes nothing while it waits, so the
topology heartbeats carry `ids()`: the UI keeps every listed request alive however long it waits. A request held at
the gateway for a free slot (`REQUEST_QUEUED`, until its `ROUTE_DECISION`) is never aged out: the engine always ends
it itself (released, or cancelled and closed as 499), and a long queue can outlast the TTL. In memory and per
replica: with Redis fan-out, only the requests of the replica the socket is on."""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

TERMINAL_EVENTS = frozenset({"STREAM_FINISHED", "REQUEST_COMPLETED", "REQUEST_FAILED"})
# The engine sees every end in-process, so these only guard against crashes. A request waiting in an upstream's queue
# is silent: it must outlive the UI's `GHOST_MS` (90 s), which the heartbeat's `in_flight_ids` keep refreshing.
REQUEST_TTL_SECONDS = 600.0
STREAM_TTL_SECONDS = 600.0
MAX_EVENTS_PER_REQUEST = 64
MAX_REQUESTS = 2000


@dataclass
class _Entry:
    started: float
    last: float
    events: list[dict[str, Any]] = field(default_factory=list)
    streaming: bool = False
    # Waiting at the gateway for a slot on a server at its concurrency limit.
    queued: bool = False


class InFlightRequests:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._requests: dict[str, _Entry] = {}

    def __len__(self) -> int:
        return len(self._requests)

    def observe(self, event: dict[str, Any]) -> None:
        request_id = event.get("request_id")
        if not request_id:
            return
        kind = event.get("type")
        now = self._clock()
        if kind == "REQUEST_STARTED":
            if len(self._requests) >= MAX_REQUESTS:
                self._prune(now)
            if len(self._requests) < MAX_REQUESTS:
                self._requests[request_id] = _Entry(started=now, last=now, events=[event])
            return
        entry = self._requests.get(request_id)
        if entry is None:
            return
        if kind in TERMINAL_EVENTS:
            del self._requests[request_id]
            return
        entry.last = now
        entry.streaming = entry.streaming or kind == "STREAM_STARTED"
        if kind == "REQUEST_QUEUED":
            entry.queued = True
        elif kind == "ROUTE_DECISION":
            entry.queued = False
        if len(entry.events) < MAX_EVENTS_PER_REQUEST:
            entry.events.append(event)

    def discard(self, request_id: str | None) -> None:
        if request_id:
            self._requests.pop(request_id, None)

    def _prune(self, now: float) -> None:
        stale = [
            rid for rid, e in self._requests.items()
            if not e.queued and now - e.last > (STREAM_TTL_SECONDS if e.streaming else REQUEST_TTL_SECONDS)
        ]
        for rid in stale:
            del self._requests[rid]

    def ids(self, visible: Callable[[dict[str, Any]], bool] | None = None) -> list[str]:
        """Ids of every request in flight, oldest first (sent with each topology HEARTBEAT as `in_flight_ids`)."""
        return [r["request_id"] for r in self.snapshot(visible)]

    def snapshot(self, visible: Callable[[dict[str, Any]], bool] | None = None) -> list[dict[str, Any]]:
        """Every request in flight, oldest first: `request_id`, `age_ms` (server clock, so client clock skew does
        not matter) and the events published about it so far. `visible(started_event)` filters whole requests."""
        now = self._clock()
        self._prune(now)
        out = []
        for request_id, entry in sorted(self._requests.items(), key=lambda item: item[1].started):
            if visible is not None and not visible(entry.events[0]):
                continue
            out.append({"request_id": request_id, "age_ms": round((now - entry.started) * 1000), "events": list(entry.events)})
        return out
