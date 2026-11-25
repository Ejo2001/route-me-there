"""CPU and memory of the machine the gateway runs on, for the live topology's gateway card (and the kiosk).

Read with psutil on demand, when a topology socket asks, never in a background loop: an idle gateway does no work.
Samples are cached for `SAMPLE_TTL_SECONDS`, so any number of open topologies costs one reading per second.
Purely local: the numbers only go to the gateway's own topology sockets, nothing leaves the machine.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import psutil

SAMPLE_TTL_SECONDS = 1.0


class HardwareMonitor:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._sample: dict[str, Any] | None = None
        self._taken_at = 0.0
        # cpu_percent(interval=None) compares against the previous call: the first one has nothing to compare with.
        psutil.cpu_percent(interval=None)

    def sample(self) -> dict[str, Any]:
        """`cpu_percent` (all cores, since the previous reading), `cpu_count`, `memory_percent`, `memory_used_bytes`
        (total minus available, so it agrees with the percentage) and `memory_total_bytes`."""
        now = self._clock()
        if self._sample is not None and now - self._taken_at < SAMPLE_TTL_SECONDS:
            return self._sample
        memory = psutil.virtual_memory()
        self._sample = {
            "cpu_percent": round(float(psutil.cpu_percent(interval=None)), 1),
            "cpu_count": int(psutil.cpu_count() or 0),
            "memory_percent": round(float(memory.percent), 1),
            "memory_used_bytes": int(memory.total - memory.available),
            "memory_total_bytes": int(memory.total),
        }
        self._taken_at = now
        return self._sample
