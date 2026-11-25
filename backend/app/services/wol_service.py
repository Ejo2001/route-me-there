"""Wake-on-LAN: Layer-2 UDP magic packets and Kubernetes-friendly HTTP webhook relays."""
from __future__ import annotations

import asyncio
import logging
import ipaddress
import socket
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app.core.security import SecretBox
from app.db.models import BackendServer
from app.services.event_bus import InMemoryEventBus, make_event
from app.services.metrics import Metrics

log = logging.getLogger("rmt.wol")


def parse_mac(mac: str) -> bytes:
    cleaned = mac.strip().replace(":", "").replace("-", "").replace(".", "")
    if len(cleaned) != 12:
        raise ValueError(f"invalid MAC address: {mac!r}")
    try:
        return bytes.fromhex(cleaned)
    except ValueError as exc:
        raise ValueError(f"invalid MAC address: {mac!r}") from exc


def build_magic_packet(mac: str) -> bytes:
    """6 bytes of 0xFF followed by the MAC address repeated 16 times (102 bytes)."""
    return b"\xff" * 6 + parse_mac(mac) * 16


async def send_magic_packet(mac: str, broadcast_ip: str = "255.255.255.255", port: int = 9) -> None:
    packet = build_magic_packet(mac)
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setblocking(False)
        await loop.sock_sendto(sock, packet, (broadcast_ip, port))
    finally:
        sock.close()


async def send_webhook(
    client: httpx.AsyncClient, url: str, mac: str | None, backend_name: str, token: str | None = None
) -> int:
    headers = {"Content-Type": "application/json", "User-Agent": "rmt-wol/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    response = await client.post(url, json={"mac": mac, "backend_name": backend_name}, headers=headers, timeout=10.0)
    response.raise_for_status()
    return response.status_code


ARP_TABLE = Path("/proc/net/arp")


def mac_from_arp_table(ip: str, table: Path = ARP_TABLE) -> str | None:
    """Look an IPv4 address up in the kernel's neighbour cache (Linux `/proc/net/arp`)."""
    try:
        lines = table.read_text().splitlines()[1:]
    except OSError:
        return None
    for line in lines:
        parts = line.split()
        # IP address, HW type, Flags, HW address, Mask, Device; flags 0x0 = incomplete entry
        if len(parts) >= 4 and parts[0] == ip and parts[2] != "0x0" and parts[3] != "00:00:00:00:00:00":
            return parts[3].upper()
    return None


async def detect_mac(base_url: str, table: Path = ARP_TABLE, timeout: float = 1.5) -> str | None:
    """Best-effort MAC discovery for the server behind `base_url`, so Wake-on-LAN works without manual setup.

    Resolves the host to IPv4, touches it once with a bare TCP connect (fills the neighbour cache without an HTTP
    request) and reads the ARP table. Returns None for loopback, other subnets (routers answer ARP there) or
    containers without host networking.
    """
    parts = urlsplit(base_url)
    host = parts.hostname
    if not host:
        return None
    port = parts.port or (443 if parts.scheme == "https" else 80)
    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(loop.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_STREAM), timeout)
    except (OSError, asyncio.TimeoutError):
        return None
    if not infos:
        return None
    ip = infos[0][4][0]
    if ipaddress.ip_address(ip).is_loopback:
        return None
    found = mac_from_arp_table(ip, table)
    if found:
        return found
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
        writer.close()
    except (OSError, asyncio.TimeoutError):
        pass  # a refused or timed-out connect still triggers the ARP exchange
    return mac_from_arp_table(ip, table)


@dataclass
class WakeOutcome:
    ok: bool
    methods: list[str] = field(default_factory=list)
    detail: str | None = None


class WolService:
    def __init__(
        self,
        http_client: httpx.AsyncClient,
        secret_box: SecretBox,
        event_bus: InMemoryEventBus,
        metrics: Metrics,
    ):
        self._http = http_client
        self._box = secret_box
        self._bus = event_bus
        self._metrics = metrics
        self._background: set[asyncio.Task] = set()

    async def trigger(self, backend: BackendServer, reason: str = "manual") -> WakeOutcome:
        """Fire every configured wake method for the backend. Never raises."""
        methods: list[str] = []
        errors: list[str] = []
        if backend.mac_address:
            try:
                await send_magic_packet(backend.mac_address, backend.broadcast_ip or "255.255.255.255", backend.wol_port or 9)
                methods.append("magic_packet")
            except (OSError, ValueError) as exc:
                errors.append(f"magic_packet: {exc}")
        if backend.wol_webhook_url:
            token = None
            if backend.encrypted_wol_webhook_token:
                try:
                    token = self._box.decrypt(backend.encrypted_wol_webhook_token)
                except ValueError as exc:
                    errors.append(f"webhook token: {exc}")
            try:
                await send_webhook(self._http, backend.wol_webhook_url, backend.mac_address, backend.name, token)
                methods.append("webhook")
            except (httpx.HTTPError, ValueError) as exc:
                errors.append(f"webhook: {exc}")
        ok = bool(methods)
        if not methods and not errors:
            errors.append("no wake method configured")
        detail = "; ".join(errors) if errors else None
        self._metrics.wol_triggers_total.labels(backend=backend.name, result="success" if ok else "timeout").inc()
        await self._bus.publish(
            make_event(
                "WOL_TRIGGERED",
                backend_id=backend.id,
                backend=backend.name,
                methods=methods,
                ok=ok,
                reason=reason,
                detail=detail,
            )
        )
        if ok:
            log.info("WoL trigger for %s via %s (%s)", backend.name, ",".join(methods), reason)
        else:
            log.warning("WoL trigger for %s failed: %s", backend.name, detail)
        return WakeOutcome(ok=ok, methods=methods, detail=detail)

    def trigger_in_background(self, backend: BackendServer, reason: str = "background") -> asyncio.Task:
        task = asyncio.create_task(self.trigger(backend, reason), name=f"rmt-wol-{backend.id}")
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    def record_timeout(self, backend: BackendServer) -> None:
        self._metrics.wol_triggers_total.labels(backend=backend.name, result="timeout").inc()

    async def shutdown(self) -> None:
        for task in list(self._background):
            task.cancel()
        if self._background:
            await asyncio.gather(*self._background, return_exceptions=True)
