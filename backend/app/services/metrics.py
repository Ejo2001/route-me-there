"""Prometheus metrics registry shared by the router engine, health worker and /metrics endpoint."""
from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from prometheus_client.exposition import CONTENT_TYPE_LATEST

from app.db.models import BackendStatus

STATUS_TO_UP_VALUE = {
    BackendStatus.ONLINE: 1,
    BackendStatus.DEGRADED: 1,
    BackendStatus.OFFLINE: 0,
    BackendStatus.WAKING: 2,
}

LATENCY_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300)
TTFT_BUCKETS = (0.05, 0.1, 0.2, 0.5, 1, 2, 3, 5, 10, 20, 30, 60)


class Metrics:
    def __init__(self, registry: CollectorRegistry | None = None):
        self.registry = registry or CollectorRegistry()
        r = self.registry
        self.requests_total = Counter(
            "rmt_requests_total",
            "Total proxied requests",
            ["model", "backend", "routing_mode", "status_code", "fallback_used"],
            registry=r,
        )
        self.active_connections = Gauge(
            "rmt_active_connections", "In-flight proxied requests", ["model", "backend"], registry=r
        )
        self.request_duration_seconds = Histogram(
            "rmt_request_duration_seconds",
            "End-to-end proxied request duration",
            ["model", "backend"],
            buckets=LATENCY_BUCKETS,
            registry=r,
        )
        self.time_to_first_token_seconds = Histogram(
            "rmt_time_to_first_token_seconds",
            "Time to first token/payload from the routed backend",
            ["model", "backend"],
            buckets=TTFT_BUCKETS,
            registry=r,
        )
        self.race_wins_total = Counter("rmt_race_wins_total", "Race-mode wins", ["model", "backend"], registry=r)
        self.race_cancelled_total = Counter(
            "rmt_race_cancelled_total", "Race-mode cancelled losers", ["model", "backend"], registry=r
        )
        self.tokens_processed_total = Counter(
            "rmt_tokens_processed_total", "Tokens processed", ["model", "backend", "direction"], registry=r
        )
        self.backend_up = Gauge(
            "rmt_backend_up", "Backend status (1 online, 0 offline, 2 waking)", ["backend", "provider_type"], registry=r
        )
        self.wol_triggers_total = Counter(
            "rmt_wol_triggers_total", "Wake-on-LAN triggers", ["backend", "result"], registry=r
        )
        # Emulated providers (Ollama API, Wyoming speech): listener up, open connections, connections refused at accept.
        self.emulation_listener_up = Gauge("rmt_emulation_listener_up", "Emulation listener (1 listening, 0 not)", ["kind"], registry=r)
        self.emulation_connections_active = Gauge("rmt_emulation_connections_active", "Open emulation connections", ["kind"], registry=r)
        self.emulation_rejected_total = Counter("rmt_emulation_rejected_total", "Emulation connections refused", ["kind", "reason"], registry=r)
        self._active_total = 0

    # Convenience helpers -------------------------------------------------
    def connection_opened(self, model: str, backend: str) -> None:
        self.active_connections.labels(model=model, backend=backend).inc()
        self._active_total += 1

    def connection_closed(self, model: str, backend: str) -> None:
        self.active_connections.labels(model=model, backend=backend).dec()
        self._active_total = max(0, self._active_total - 1)

    def active_connections_total(self) -> int:
        return self._active_total

    def set_backend_status(self, backend_name: str, provider_type: str, status: BackendStatus) -> None:
        self.backend_up.labels(backend=backend_name, provider_type=provider_type).set(STATUS_TO_UP_VALUE[status])

    def remove_backend(self, backend_name: str, provider_type: str) -> None:
        try:
            self.backend_up.remove(backend_name, provider_type)
        except KeyError:
            pass

    def render(self) -> tuple[bytes, str]:
        return generate_latest(self.registry), CONTENT_TYPE_LATEST
