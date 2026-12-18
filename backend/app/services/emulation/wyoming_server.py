"""The Wyoming emulation: one service offering speech to text and text to speech to Home Assistant's Wyoming
integration (and any other Wyoming client), every request routed like /v1/audio/* (see docs/ARCHITECTURE.md).

Sources (checked 2026-12-18): github.com/OHF-Voice/wyoming v1.12.0 (`event.py`, `info.py`, `asr.py`, `audio.py`,
`tts.py`, `ping.py`, `error.py`); Home Assistant 2026.12.2 `homeassistant/components/wyoming/` (`data.py`,
`coordinator.py`, `stt.py`, `tts.py`), which pins wyoming==1.11.0.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from app.services.emulation.config import EmulationConfig
from app.services.emulation.listeners import TcpServer
from app.services.emulation.wyoming_codec import Event, MalformedEvent, encode_event, read_event

log = logging.getLogger("rmt.emulation")

WRITE_TIMEOUT_SECONDS = 30.0


async def send(writer: asyncio.StreamWriter, kind: str, data: dict[str, Any] | None = None, payload: bytes | None = None) -> None:
    writer.write(encode_event(kind, data, payload))
    await asyncio.wait_for(writer.drain(), WRITE_TIMEOUT_SECONDS)


async def send_error(writer: asyncio.StreamWriter, text: str, code: str) -> None:
    """Wyoming's `error` event (Home Assistant shows its text); a peer that stopped reading is just dropped."""
    with contextlib.suppress(Exception):
        await send(writer, "error", {"text": text, "code": code})


async def refuse(writer: asyncio.StreamWriter, code: str) -> None:
    """A connection turned away at accept (allow-list, connection cap): one error event, nothing read."""
    text = "This address may not use this Wyoming service." if code == "forbidden" else "Too many connections; try again."
    await send_error(writer, text, code)


def wyoming_server(manager, config: EmulationConfig) -> TcpServer:
    return TcpServer(manager, config, handle_connection, refuse)


class Connection:
    """One Wyoming connection: events are read one at a time under the idle and total deadlines."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, server: TcpServer):
        self.reader = reader
        self.writer = writer
        self.server = server
        self.loop = asyncio.get_running_loop()
        options = server.config.options
        self.deadline = self.loop.time() + float(options.max_connection_s)

    @property
    def config(self) -> EmulationConfig:
        return self.server.config

    def idle_timeout(self) -> float:
        return float(self.config.options.idle_timeout_s)

    async def next_event(self) -> Event | None:
        remaining = self.deadline - self.loop.time()
        if remaining <= 0:
            raise TimeoutError("connection time limit")
        return await asyncio.wait_for(read_event(self.reader), min(self.idle_timeout(), remaining))

    async def run(self) -> None:
        while True:
            try:
                event = await self.next_event()
            except MalformedEvent as exc:
                await send_error(self.writer, f"Malformed event: {exc}.", "malformed_event")
                return
            except (asyncio.TimeoutError, TimeoutError):
                await send_error(self.writer, "Closed: the connection was idle or open too long.", "timeout")
                return
            if event is None:
                return
            if not await self.handle(event):
                return

    async def handle(self, event: Event) -> bool:
        """False ends the connection. Unknown events are ignored, as the protocol says."""
        if event.type == "ping":
            await send(self.writer, "pong", {"text": event.data.get("text")})
        elif event.type == "describe":
            await send(self.writer, "info", await self.info())
        return True

    async def info(self) -> dict[str, Any]:
        return {"asr": [], "tts": [], "handle": [], "intent": [], "wake": [], "mic": [], "snd": []}


async def handle_connection(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, server: TcpServer) -> None:
    await Connection(reader, writer, server).run()
