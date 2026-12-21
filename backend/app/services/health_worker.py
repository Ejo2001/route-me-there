"""Background health polling, status transitions and WAKING supervision.

Energy-safe by design: this module never imports or calls the WoL service, and Wake-on-LAN backends are
probed with a bare TCP connect (no HTTP request reaches the inference engine) at a relaxed interval so idle
shutdown timers are not reset and Wake-on-Unicast NICs are not woken by a GET /v1/models every 15 seconds.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.net import url_host
from app.core.security import SecretBox
from app.db.models import BackendServer, BackendStatus, ProviderType
from app.services.event_bus import InMemoryEventBus, make_event
from app.services.metrics import Metrics
from app.services.proxy_stream import DEFAULT_CLOUD_BASES, _auth_headers, decrypt_key, join_url

log = logging.getLogger("rmt.health")

AVAILABLE = (BackendStatus.ONLINE, BackendStatus.DEGRADED)


@dataclass
class ProbeResult:
    status: BackendStatus
    latency_ms: float | None
    detail: str | None = None
    method: str = "http"


def health_url(backend: BackendServer) -> str:
    """Where a server's health is checked. A path set by hand (`health_check_path_custom`) wins for every provider;
    otherwise Ollama and Gemini are checked at their fixed URL and every other provider at its stored path."""
    if backend.health_check_path_custom and backend.health_check_path:
        return join_url(backend.base_url or DEFAULT_CLOUD_BASES.get(backend.provider_type, ""), backend.health_check_path)
    if backend.provider_type == ProviderType.OLLAMA:
        return join_url(backend.base_url, "/api/tags")
    if backend.provider_type == ProviderType.GEMINI:
        return join_url(backend.base_url or DEFAULT_CLOUD_BASES[ProviderType.GEMINI], "/v1beta/models")
    path = backend.health_check_path or "/v1/models"
    return join_url(backend.base_url, path)


def tcp_endpoint(base_url: str) -> tuple[str, int]:
    parts = urlsplit(base_url)
    host = parts.hostname or base_url
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return host, port


async def probe_backend(
    client: httpx.AsyncClient,
    backend: BackendServer,
    api_key: str | None,
    timeout: float = 5.0,
    degraded_latency_ms: float = 2000.0,
) -> ProbeResult:
    """Full HTTP health probe against the provider's health/model-list endpoint."""
    url = health_url(backend)
    headers = _auth_headers(backend, api_key)
    started = time.perf_counter()
    try:
        response = await client.get(url, headers=headers, timeout=timeout)
    except httpx.HTTPError as exc:
        return ProbeResult(BackendStatus.OFFLINE, None, f"{exc.__class__.__name__}: {exc}")
    latency = (time.perf_counter() - started) * 1000.0
    if response.status_code < 400:
        if latency > degraded_latency_ms:
            return ProbeResult(BackendStatus.DEGRADED, latency, f"slow response ({latency:.0f} ms)")
        return ProbeResult(BackendStatus.ONLINE, latency, None)
    if response.status_code >= 500 or response.status_code == 429:
        # Reachable but not serving (e.g. llama.cpp still loading a model, vLLM warming up).
        return ProbeResult(BackendStatus.OFFLINE, latency, f"not ready (HTTP {response.status_code})")
    if response.status_code in (401, 403):
        return ProbeResult(BackendStatus.DEGRADED, latency, f"authentication failed (HTTP {response.status_code})")
    if response.status_code == 404 and backend.provider_type not in (ProviderType.ANTHROPIC, ProviderType.GEMINI):
        return ProbeResult(BackendStatus.DEGRADED, latency, f"health path returned 404 ({url})")
    return ProbeResult(BackendStatus.DEGRADED, latency, f"HTTP {response.status_code}")


async def tcp_probe(base_url: str, timeout: float = 3.0, degraded_latency_ms: float = 2000.0) -> ProbeResult:
    """Sleep-safe probe: open and immediately close a TCP connection. No bytes are sent."""
    host, port = tcp_endpoint(base_url)
    started = time.perf_counter()
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
    except (OSError, asyncio.TimeoutError) as exc:
        return ProbeResult(BackendStatus.OFFLINE, None, f"tcp {url_host(host)}:{port} unreachable ({exc.__class__.__name__})", "tcp")
    latency = (time.perf_counter() - started) * 1000.0
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    if latency > degraded_latency_ms:
        return ProbeResult(BackendStatus.DEGRADED, latency, f"slow tcp handshake ({latency:.0f} ms)", "tcp")
    return ProbeResult(BackendStatus.ONLINE, latency, None, "tcp")


class HealthWorker:
    """Periodic prober. Deliberately has no reference to the WoL service: health checks never wake servers."""

    def __init__(
        self,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        http_client: httpx.AsyncClient,
        secret_box: SecretBox,
        event_bus: InMemoryEventBus,
        metrics: Metrics,
    ):
        self._settings = settings
        self._sessions = session_factory
        self._http = http_client
        self._box = secret_box
        self._bus = event_bus
        self._metrics = metrics
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.cycles = 0
        self.synced_models: dict[int, list[str]] = {}

    # ------------------------------------------------------------- probing
    @staticmethod
    def uses_sleep_safe_probe(backend: BackendServer) -> bool:
        return bool(backend.wol_enabled)

    def is_due(self, backend: BackendServer, now: datetime | None = None) -> bool:
        """WoL backends are only probed every wol_check_interval_seconds (WAKING ones every cycle)."""
        if not self.uses_sleep_safe_probe(backend) or backend.status == BackendStatus.WAKING:
            return True
        if backend.last_checked_at is None:
            return True
        now = now or datetime.now(timezone.utc)
        last = backend.last_checked_at
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        interval = max(int(backend.wol_check_interval_seconds or 60), int(self._settings.health_check_interval_seconds))
        return now - last >= timedelta(seconds=interval)

    async def probe(self, backend: BackendServer, force_http: bool = False) -> ProbeResult:
        if self.uses_sleep_safe_probe(backend) and not force_http:
            return await tcp_probe(
                backend.base_url,
                timeout=self._settings.health_probe_timeout_seconds,
                degraded_latency_ms=self._settings.health_degraded_latency_ms,
            )
        try:
            api_key = decrypt_key(self._box, backend)
        except ValueError as exc:
            return ProbeResult(BackendStatus.DEGRADED, None, str(exc))
        return await probe_backend(
            self._http,
            backend,
            api_key,
            timeout=self._settings.health_probe_timeout_seconds,
            degraded_latency_ms=self._settings.health_degraded_latency_ms,
        )

    async def _publish_status(self, backend: BackendServer, previous: BackendStatus, detail: str | None) -> None:
        """Emit BACKEND_STATUS only on real transitions; latency refreshes go out as BACKEND_LATENCY."""
        self._metrics.set_backend_status(backend.name, backend.provider_type.value, backend.status)
        if previous != backend.status:
            await self._bus.publish(
                make_event(
                    "BACKEND_STATUS",
                    backend_id=backend.id,
                    backend=backend.name,
                    status=backend.status.value,
                    previous_status=previous.value,
                    latency_ms=backend.last_latency_ms,
                    detail=detail,
                    changed=True,
                )
            )
        else:
            await self._bus.publish(
                make_event(
                    "BACKEND_LATENCY",
                    backend_id=backend.id,
                    backend=backend.name,
                    status=backend.status.value,
                    latency_ms=backend.last_latency_ms,
                )
            )

    async def apply_result(
        self, backend: BackendServer, result: ProbeResult, session: AsyncSession, publish: bool = True
    ) -> BackendStatus:
        previous = backend.status
        now = datetime.now(timezone.utc)
        new_status = result.status
        if previous == BackendStatus.WAKING and new_status not in AVAILABLE:
            waking_since = backend.waking_since or now
            if waking_since.tzinfo is None:
                waking_since = waking_since.replace(tzinfo=timezone.utc)
            if now - waking_since < timedelta(seconds=backend.wol_timeout_seconds or 60):
                new_status = BackendStatus.WAKING  # still within the wake window
        if new_status != BackendStatus.WAKING:
            backend.waking_since = None
        backend.status = new_status
        backend.last_latency_ms = result.latency_ms
        backend.last_checked_at = now
        await session.commit()
        if publish:
            await self._publish_status(backend, previous, result.detail)
        if previous != new_status:
            log.info(
                "backend %s: %s -> %s%s", backend.name, previous.value, new_status.value,
                f" ({result.detail})" if result.detail else "",
            )
            if new_status in AVAILABLE and previous not in AVAILABLE:
                await self._sync_models(backend, session)
        return new_status

    async def _sync_models(self, backend: BackendServer, session: AsyncSession) -> None:
        """A server just came online: refresh the list of models it hosts (best effort, never wakes anything)."""
        from app.services.model_sync import sync_discovered_models
        from app.services.proxy_stream import UpstreamError, discover_backend_models

        try:
            models = await discover_backend_models(self._http, backend, self._box)
        except (UpstreamError, ValueError) as exc:
            log.debug("model discovery skipped for %s: %s", backend.name, exc)
            return
        new = await sync_discovered_models(session, backend, [m["id"] for m in models])
        self.synced_models[backend.id] = list(backend.discovered_models or [])
        if new:
            await self._bus.publish(
                make_event("MODELS_SYNCED", backend_id=backend.id, backend=backend.name, models=new, all_models=backend.discovered_models)
            )

    def rebind_sessions(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        """Point the worker at a different database (used when the setup wizard hot-swaps the engine)."""
        self._sessions = session_factory

    async def check_backend(
        self,
        backend: BackendServer,
        session: AsyncSession | None = None,
        publish: bool = True,
        force_http: bool = False,
    ) -> ProbeResult:
        """Probe one backend now and persist the result. force_http bypasses the sleep-safe TCP probe."""
        result = await self.probe(backend, force_http=force_http)
        if session is not None:
            await self.apply_result(backend, result, session, publish)
        else:
            async with self._sessions() as own:
                row = await own.get(BackendServer, backend.id)
                if row is not None:
                    await self.apply_result(row, result, own, publish)
                    backend.status = row.status
                    backend.last_latency_ms = row.last_latency_ms
                    backend.last_checked_at = row.last_checked_at
        return result

    async def mark_waking(self, backend: BackendServer, session: AsyncSession | None = None) -> None:
        previous = backend.status
        now = datetime.now(timezone.utc)
        if session is not None:
            backend.status = BackendStatus.WAKING
            backend.waking_since = now
            await session.commit()
        else:
            async with self._sessions() as own:
                row = await own.get(BackendServer, backend.id)
                if row is None:
                    return
                row.status = BackendStatus.WAKING
                row.waking_since = now
                await own.commit()
            backend.status = BackendStatus.WAKING
            backend.waking_since = now
        await self._publish_status(backend, previous, "wake-on-lan triggered")

    # ------------------------------------------------------------- loop
    async def run_once(self) -> int:
        """Probe every due backend once. Returns the number of backends probed."""
        async with self._sessions() as session:
            backends = (await session.execute(select(BackendServer))).scalars().all()
            now = datetime.now(timezone.utc)
            due = [b for b in backends if self.is_due(b, now)]
            results = await asyncio.gather(*(self.probe(b) for b in due), return_exceptions=True)
            for backend, result in zip(due, results):
                if isinstance(result, BaseException):
                    result = ProbeResult(BackendStatus.OFFLINE, None, f"probe error: {result}")
                await self.apply_result(backend, result, session, publish=True)
        self.cycles += 1
        return len(due)

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("health cycle failed: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._settings.health_check_interval_seconds)
            except asyncio.TimeoutError:
                continue

    async def start(self) -> None:
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="rmt-health-worker")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
