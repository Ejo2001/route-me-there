"""The Wyoming emulation: one service offering speech to text and text to speech to Home Assistant's Wyoming
integration (and any other Wyoming client), every request routed like /v1/audio/* through `RouterEngine.handle`,
tagged source "wyoming".

Sources (checked 2026-12-18): github.com/OHF-Voice/wyoming v1.12.0 (`event.py`, `info.py`, `asr.py`, `audio.py`,
`tts.py`, `ping.py`, `error.py`); Home Assistant 2026.12.2 `homeassistant/components/wyoming/` (`data.py`,
`coordinator.py`: describe every 30 s; `stt.py`: `transcribe {language}` without a model name, 16 kHz mono 16-bit
audio, streaming transcripts ignored; `tts.py`: synthesize-start/chunk/stop whenever advertised, the format of the
first audio-start / audio-chunk only), which pins wyoming==1.11.0; reference server wyoming-piper v2.5.7.

| Client event                         | RMT                                                                            |
|--------------------------------------|--------------------------------------------------------------------------------|
| describe                             | info: the speech to text models and voices the acting identity may use          |
| transcribe, audio-start/chunk/stop   | the audio (capped) as a WAV upload, endpoint audio.transcriptions -> transcript |
| synthesize                           | endpoint audio.speech (WAV asked for) -> audio-start / audio-chunk / audio-stop |
| synthesize-start/chunk/stop          | a session: sentence by sentence, counted and logged as one request             |
| ping                                 | pong                                                                           |

Transcript streaming (transcript-start/chunk/stop) is not offered: Home Assistant 2026.12.2 ignores it.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from app.api.v1_proxy import ClientIdentity
from app.services.emulation.access import EmulationRefused, identity_for, recheck, visible_models
from app.services.emulation.config import EmulationConfig
from app.services.emulation.listeners import TcpServer
from app.services.emulation.pcm import ConversionImpossible, PcmConverter, PcmFormat
from app.services.emulation.wyoming_codec import (
    BadAudio,
    Event,
    MalformedEvent,
    SentenceBuffer,
    WavReader,
    encode_event,
    read_event,
    refuse_compressed,
    transcription_language,
    voice_languages,
    wav_file,
)
from app.services.multipart import UploadError, upload_from_bytes
from app.services.router_engine import Affinity, ProxyRequest, RequestSession, RoutingError
from app.version import get_version

log = logging.getLogger("rmt.emulation")

SOURCE = "wyoming"
WRITE_TIMEOUT_SECONDS = 30.0
# Every code a streamed reply's log row may carry as `detail.stopped` (a Stop's code, a refusal, RMT's own ending):
# the Logs page has a sentence for each (frontend SpeechSessionTable STOPPED; tests/test_emulation_guards.py keeps
# this list complete).
STOP_CODES = frozenset({
    "timeout", "malformed_event", "stopped", "session_too_long", "quota_exceeded", "not_permitted", "refused", "no_model",
    "routing_error", "upstream_error", "unsupported_audio", "format_changed", "audio_too_long", "bad_audio_format",
    "internal_error", "access_removed", "shutting_down",
})
# The last word to a client whose connection RMT ends (an error event) waits no longer than this.
FAREWELL_SECONDS = 2.0
# Why RMT itself ended a connection (TcpServer.cut_reason) -> the reply's status, the client's text and error code.
CUT_SHORT = {
    "access_removed": (403, "This address may no longer use this Wyoming service.", "forbidden"),
    "shutting_down": (503, "This Wyoming service is stopping; try again.", "unavailable"),
}
INFO_CACHE_SECONDS = 5.0
# Bytes of PCM per audio-chunk sent to the client (a whole number of frames is sent).
AUDIO_CHUNK_BYTES = 2048
# A transcription answer is a short JSON / text document.
MAX_TRANSCRIPT_BYTES = 1024 * 1024
ATTRIBUTION = {"name": "Route Me There", "url": "https://github.com/Ejo2001/route-me-there"}
PROGRAM = "Route Me There"
# Events read ahead of the handler (it may be waiting minutes for a server being woken): at most this many bytes, so
# one connection holds a few MiB at most (this, one event being read, the StreamReader's buffer). Above it the reader
# stops and TCP holds the peer back. One event is always admitted, so the largest allowed one passes.
QUEUE_BYTES = 2 * 1024 * 1024
EVENT_QUEUE = 256
# What the handler acts on; anything else is dropped as it is read, never queued.
HANDLED_EVENTS = frozenset({
    "ping", "describe", "transcribe", "audio-start", "audio-chunk", "audio-stop", "synthesize", "synthesize-start",
    "synthesize-chunk", "synthesize-stop",
})
# The clock and the wait for the client's next event, module level so a test can stand in a clock of its own.
clock = time.monotonic


async def wait_event(awaitable, timeout: float):
    return await asyncio.wait_for(awaitable, timeout)


async def send(
    writer: asyncio.StreamWriter, kind: str, data: dict[str, Any] | None = None, payload: bytes | None = None, timeout: float = WRITE_TIMEOUT_SECONDS,
) -> None:
    """One event to the client; a client that hung up (or stopped reading for `timeout`) is ClientGone."""
    try:
        writer.write(encode_event(kind, data, payload))
        await asyncio.wait_for(writer.drain(), timeout)
    except (ConnectionError, TimeoutError) as exc:
        raise ClientGone() from exc


async def send_error(writer: asyncio.StreamWriter, text: str, code: str, timeout: float = WRITE_TIMEOUT_SECONDS) -> None:
    """Wyoming's `error` event (Home Assistant shows its text); a peer that stopped reading is just dropped."""
    with contextlib.suppress(Exception):
        await send(writer, "error", {"text": text, "code": code}, timeout=timeout)


async def refuse(writer: asyncio.StreamWriter, code: str) -> None:
    """A connection turned away at accept (allow-list, connection cap): one error event, nothing read."""
    text = "This address may not use this Wyoming service." if code == "forbidden" else "Too many connections; try again."
    await send_error(writer, text, code)


def wyoming_server(manager, config: EmulationConfig) -> TcpServer:
    return TcpServer(manager, config, handle_connection, refuse)


class Stop(Exception):
    """End the connection (after telling the client why, when `code` is set)."""

    def __init__(self, text: str = "", code: str = ""):
        super().__init__(text)
        self.text = text
        self.code = code


class ClientGone(Exception):
    """The client closed the connection (Home Assistant cancelling a pipeline does): normal, an info line."""


_INFO_CACHE: dict[tuple, tuple[float, dict[str, Any]]] = {}


@dataclass
class Session:
    """A streamed reply (synthesize-start ... synthesize-stop): one request for quotas, one log row."""

    id: str
    identity: ClientIdentity
    voice: dict[str, Any]
    buffer: SentenceBuffer
    started: float = field(default_factory=time.perf_counter)
    log: RequestSession = field(default_factory=RequestSession)
    sentences: int = 0
    chars: int = 0
    format: PcmFormat | None = None
    affinity: Affinity | None = None
    model: str = ""
    notes: dict[str, dict[str, Any]] = field(default_factory=dict)
    stopped: tuple[int, str] | None = None


class EventQueue:
    """The peer's events read ahead of the handler, bounded in bytes (QUEUE_BYTES) and in number (EVENT_QUEUE): `put`
    waits while it is full, so the reader stops reading. Items are events, a MalformedEvent or None (closed)."""

    def __init__(self, max_bytes: int = QUEUE_BYTES, max_items: int = EVENT_QUEUE):
        self.max_bytes = max_bytes
        self.max_items = max_items
        self.bytes = 0
        self._items: deque[tuple[Any, int]] = deque()
        self._changed = asyncio.Condition()

    def pending(self) -> list[Any]:
        return [item for item, _ in self._items]

    async def put(self, item: Any) -> None:
        size = item.size if isinstance(item, Event) else 0
        async with self._changed:
            await self._changed.wait_for(lambda: not self._items or (self.bytes + size <= self.max_bytes and len(self._items) < self.max_items))
            self._items.append((item, size))
            self.bytes += size
            self._changed.notify_all()

    async def get(self) -> Any:
        async with self._changed:
            await self._changed.wait_for(lambda: bool(self._items))
            item, size = self._items.popleft()
            self.bytes -= size
            self._changed.notify_all()
            return item


class Connection:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, server: TcpServer):
        self.reader = reader
        self.writer = writer
        self.server = server
        self.deadline = clock() + float(server.config.options.max_connection_s)
        self.events = EventQueue()
        self.closed = asyncio.Event()
        self.client_ip = _peer(writer)
        self.asr: dict[str, Any] = {}
        self.audio_format: PcmFormat | None = None
        self.audio = bytearray()
        self.session: Session | None = None

    @property
    def config(self) -> EmulationConfig:
        return self.server.config

    @property
    def options(self):
        return self.config.options

    @property
    def state(self):
        return self.server.manager.state

    # ------------------------------------------------------------------ event loop
    async def _read(self) -> None:
        """Every event of the peer, one after the other, into the queue (bounded in bytes: a busy handler slows the
        peer down). Events the handler would ignore are dropped here."""
        try:
            while True:
                event = await read_event(self.reader)
                if event is not None and event.type not in HANDLED_EVENTS:
                    continue
                await self.events.put(event)
                if event is None:
                    return
        except MalformedEvent as exc:
            await self.events.put(exc)
        except (ConnectionError, asyncio.IncompleteReadError):
            await self.events.put(None)
        finally:
            self.closed.set()

    def wait_timeout(self) -> float:
        idle = float(self.options.session_idle_timeout_s if self.session is not None else self.options.idle_timeout_s)
        return min(idle, self.deadline - clock())

    async def next_event(self) -> Event | None:
        timeout = self.wait_timeout()
        if timeout <= 0:
            raise Stop("Closed: the connection was open too long.", "timeout")
        try:
            item = await wait_event(self.events.get(), timeout)
        except (asyncio.TimeoutError, TimeoutError):
            raise Stop("Closed: the connection was idle too long.", "timeout") from None
        if isinstance(item, MalformedEvent):
            raise Stop(f"Malformed event: {item}.", "malformed_event")
        return item

    async def run(self) -> None:
        """The connection, event by event, until it ends. Every way it can end is told to the client (an `error`
        event) unless the client is gone, and a streamed reply still open is logged with how it ended: only
        `stop_session` logs one as 200."""
        reader = asyncio.create_task(self._read())
        ended = 500  # a reply still open when the connection ends: cut short, never a success
        try:
            while True:
                event = await self.next_event()
                if event is None:
                    ended = 499
                    return
                await self.handle(event)
        except Stop as stop:
            if self.session is not None and self.session.stopped is None:
                # a reply ended by the connection's own limits (idle, total time, a malformed event): logged as such
                self.session.stopped = (408 if stop.code == "timeout" else 400, stop.code or "stopped")
            if stop.code:
                await send_error(self.writer, stop.text, stop.code)
        except ClientGone:
            ended = 499
            log.info("wyoming client %s closed the connection", self.client_ip)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            why = self.server.cut_reason(task)
            if why is None or task is None:
                raise  # not RMT's own ending of this connection
            task.uncancel()
            status, text, code = CUT_SHORT[why]
            if self.session is not None and self.session.stopped is None:
                self.session.stopped = (status, why)
            await send_error(self.writer, text, code, timeout=FAREWELL_SECONDS)
        except Exception:
            log.exception("wyoming connection from %s failed", self.client_ip)
            if self.session is not None and self.session.stopped is None:
                self.session.stopped = (500, "internal_error")
            await send_error(self.writer, "Route Me There failed to handle this request (see its log).", "internal_error")
        finally:
            if self.session is not None:
                await self.finish_session(ended)
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

    async def handle(self, event: Event) -> None:
        data = event.data
        if event.type == "ping":
            await send(self.writer, "pong", {"text": data.get("text")})
        elif event.type == "describe":
            await send(self.writer, "info", await self.info())
        elif event.type == "transcribe":
            self.asr = {"name": data.get("name"), "language": data.get("language")}
            self.audio_format, self.audio = None, bytearray()
        elif event.type == "audio-start":
            self.audio_format = self._format(data)
            self.audio = bytearray()
        elif event.type == "audio-chunk":
            self._chunk(data, event.payload or b"")
        elif event.type == "audio-stop":
            await self.transcribe()
        elif event.type == "synthesize":
            if self.session is None:  # inside a session it only repeats the streamed text (protocol)
                await self.synthesize(str(data.get("text") or ""), data.get("voice") or {})
        elif event.type == "synthesize-start":
            await self.start_session(data.get("voice") or {})
        elif event.type == "synthesize-chunk":
            if self.session is not None:
                await self.add_text(str(data.get("text") or ""))
        elif event.type == "synthesize-stop":
            if self.session is not None:
                await self.stop_session()

    # ------------------------------------------------------------------ identity, models
    async def identity(self, count_use: bool) -> ClientIdentity:
        try:
            return await identity_for(self.state, self.config, None, self.client_ip, count_use)
        except EmulationRefused as exc:
            raise Stop(exc.message, _refusal_code(exc)) from None

    async def models(self, identity: ClientIdentity, capability: str) -> list[str]:
        return list(await visible_models(self.state, identity, {capability}))

    async def info(self) -> dict[str, Any]:
        config = self.config
        key = (config.kind, config.revision, config.acting_ref, id(self.state))
        cached = _INFO_CACHE.get(key)
        if cached is not None and time.monotonic() - cached[0] < INFO_CACHE_SECONDS:
            return cached[1]
        identity = await self.identity(count_use=False)
        stt, tts = await self.models(identity, "stt"), await self.models(identity, "tts")
        options = self.options
        version = get_version()
        info: dict[str, Any] = {"asr": [], "tts": [], "handle": [], "intent": [], "wake": [], "mic": [], "snd": []}
        if stt:
            info["asr"].append({
                "name": PROGRAM, "attribution": ATTRIBUTION, "installed": True, "description": "Speech to text routed by Route Me There",
                "version": version, "models": [_artifact(name, {"languages": list(options.stt_languages)}) for name in stt],
                "supports_transcript_streaming": False, "requires_external_vad": True,
                "prefers_auto_gain_enabled": True, "prefers_noise_reduction_enabled": True,
            })
        if tts:
            voices = []
            for name in tts:
                speakers = options.voice_speakers.get(name)
                voices.append(_artifact(name, {
                    "languages": voice_languages(name, list(options.tts_languages)),
                    "speakers": [{"name": s} for s in speakers] if speakers else None,
                }))
            info["tts"].append({
                "name": PROGRAM, "attribution": ATTRIBUTION, "installed": True, "description": "Text to speech routed by Route Me There",
                "version": version, "voices": voices, "supports_synthesize_streaming": bool(options.synthesize_streaming),
            })
        now = time.monotonic()
        for stale in [k for k, (at, _) in _INFO_CACHE.items() if now - at >= INFO_CACHE_SECONDS]:
            del _INFO_CACHE[stale]
        _INFO_CACHE[key] = (now, info)
        return info

    # ------------------------------------------------------------------ routing
    async def route(self, proxy_request: ProxyRequest):
        """`RouterEngine.handle`, given up the moment the peer closes the connection (the engine logs a 499)."""
        routing = asyncio.ensure_future(self.state.router_engine.handle(proxy_request))
        gone = asyncio.ensure_future(self.closed.wait())
        try:
            await asyncio.wait({routing, gone}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            gone.cancel()
            if not routing.done():
                routing.cancel()
            await asyncio.gather(routing, gone, return_exceptions=True)
        if routing.cancelled():
            raise ClientGone()
        exc = routing.exception()
        if isinstance(exc, RoutingError):
            raise Stop(exc.message, "routing_error" if exc.status_code < 500 else "upstream_error")
        if exc is not None:
            raise exc
        return routing.result()

    def proxy_request(self, identity: ClientIdentity, endpoint: str, payload: dict[str, Any], request_id: str | None = None, **extra) -> ProxyRequest:
        return ProxyRequest(
            endpoint=endpoint, payload=payload, stream=False, api_key_id=identity.api_key_id, request_id=request_id or uuid.uuid4().hex,
            api_key_name=identity.api_key_name, user_id=identity.user_id, username=identity.username,
            allowed_backend_ids=identity.allowed_backend_ids, client_ip=identity.client_ip, source=SOURCE, **extra,
        )

    # ------------------------------------------------------------------ speech to text
    def _format(self, data: dict[str, Any]) -> PcmFormat:
        try:
            fmt = PcmFormat(int(data.get("rate")), int(data.get("width")), int(data.get("channels")))
        except (TypeError, ValueError):
            raise Stop("audio-start needs rate, width and channels.", "bad_audio_format") from None
        if not (8000 <= fmt.rate <= 48000 and 1 <= fmt.width <= 4 and 1 <= fmt.channels <= 2):
            raise Stop(f"Unsupported audio: {fmt.rate} Hz, {fmt.width} bytes, {fmt.channels} channels.", "bad_audio_format")
        return fmt

    def _audio_limit(self, fmt: PcmFormat) -> int:
        settings = self.server.manager.settings
        return min(fmt.rate * fmt.frame_bytes * int(self.options.max_audio_seconds), settings.max_upload_bytes)

    def _chunk(self, data: dict[str, Any], payload: bytes) -> None:
        fmt = self._format(data) if {"rate", "width", "channels"} <= data.keys() else self.audio_format
        if self.audio_format is None:
            if fmt is None:
                raise Stop("audio-chunk before audio-start.", "bad_audio_format")
            self.audio_format = fmt
        elif fmt != self.audio_format:
            raise Stop("An audio-chunk changed the format of the audio.", "bad_audio_format")
        if len(self.audio) + len(payload) > self._audio_limit(self.audio_format):
            raise Stop(f"Audio longer than {self.options.max_audio_seconds} s.", "audio_too_long")
        self.audio += payload

    async def transcribe(self) -> None:
        fmt, audio = self.audio_format, bytes(self.audio)
        self.audio_format, self.audio = None, bytearray()
        if fmt is None or not audio:
            await send_error(self.writer, "No audio to transcribe.", "no_audio")
            return
        identity = await self.identity(count_use=True)
        models = await self.models(identity, "stt")
        name = self.asr.get("name")
        model = name if name in models else (self.options.stt_model if self.options.stt_model in models else (models[0] if models else None))
        if model is None:
            log.info("wyoming: no speech to text model is available to %s", _who(identity))
            await send_error(self.writer, "No speech to text model is available to the account this service acts as.", "no_model")
            return
        language = transcription_language(self.asr.get("language"))
        fields = {"model": model, "response_format": "json", **({"language": language} if language else {})}
        try:
            upload = await upload_from_bytes(fields, "file", "audio.wav", "audio/wav", wav_file(audio, fmt), self.server.manager.settings.max_upload_bytes)
        except UploadError as exc:
            await send_error(self.writer, exc.message, "bad_audio")
            return
        try:
            routed = await self.route(self.proxy_request(identity, "audio.transcriptions", dict(fields), upload=upload))
            body = await _read_body(routed, MAX_TRANSCRIPT_BYTES)
        finally:
            upload.close()
        if routed.status_code >= 400:
            await send_error(self.writer, _upstream_message(body, routed.status_code), "upstream_error")
            return
        await send(self.writer, "transcript", {"text": _transcript(body, routed.media_type), "language": self.asr.get("language")})

    # ------------------------------------------------------------------ text to speech
    def _voice(self, voices: list[str], voice: dict[str, Any]) -> tuple[str, str | None]:
        name = voice.get("name") if isinstance(voice, dict) else None
        model = name if name in voices else voices[0]
        speaker = voice.get("speaker") if isinstance(voice, dict) else None
        listed = self.options.voice_speakers.get(model)
        if listed is not None and speaker not in listed:
            speaker = None  # only the speakers advertised for this voice
        return model, (speaker or self.options.default_speaker or None)

    def _speech(self, model: str, text: str, speaker: str | None) -> dict[str, Any]:
        return {"model": model, "input": text, "response_format": "wav", **({"voice": speaker} if speaker else {})}

    async def synthesize(self, text: str, voice: dict[str, Any]) -> None:
        text = text.strip()
        if not text:
            await send_error(self.writer, "No text to speak.", "no_text")
            return
        if len(text) > self.options.max_text_chars:
            await send_error(self.writer, f"Text longer than {self.options.max_text_chars} characters.", "text_too_long")
            return
        identity = await self.identity(count_use=True)
        voices = await self.models(identity, "tts")
        if not voices:
            log.info("wyoming: no text to speech voice is available to %s", _who(identity))
            await send_error(self.writer, "No text to speech voice is available to the account this service acts as.", "no_model")
            return
        model, speaker = self._voice(voices, voice)
        routed = await self.route(self.proxy_request(identity, "audio.speech", self._speech(model, text, speaker)))
        await self.stream_audio(routed)

    async def stream_audio(self, routed, target: PcmFormat | None = None) -> tuple[PcmFormat, int, dict[str, Any] | None]:
        """One audio-start / audio-chunk... / audio-stop round from a routed speech answer, in `target`'s format
        when given (a later sentence of a session). Returns the answer's own format, the PCM bytes sent and the
        conversion made, if any."""
        iterator = routed.body_iter.__aiter__()
        reader, converter, converted = WavReader(), None, None
        fmt: PcmFormat | None = None
        sent, pending, received, source_pcm = 0, b"", 0, 0
        started = False
        limit = 0
        try:
            if routed.status_code >= 400:
                body = await _read_body(routed, MAX_TRANSCRIPT_BYTES)
                raise Stop(_upstream_message(body, routed.status_code), "upstream_error")
            async for chunk in iterator:
                if not received:
                    try:
                        refuse_compressed(routed.media_type or "", chunk[:16])
                    except BadAudio as exc:
                        raise Stop(str(exc), "unsupported_audio") from None
                received += len(chunk)
                try:
                    pcm = reader.feed(chunk)
                except BadAudio as exc:
                    raise Stop(str(exc), "unsupported_audio") from None
                if reader.format is None:
                    continue
                if fmt is None:
                    fmt = reader.format
                    out_fmt = target or fmt
                    if target is not None and fmt != target:
                        try:
                            converter = PcmConverter(fmt, target)
                        except ConversionImpossible:
                            raise Stop("A sentence came back in an audio format that cannot be converted to the reply's.", "format_changed") from None
                        converted = {"from": fmt.as_dict(), "to": target.as_dict()}
                    limit = fmt.rate * fmt.frame_bytes * int(self.options.max_audio_seconds)
                    await send(self.writer, "audio-start", {**out_fmt.as_dict(), "timestamp": None})
                    started = True
                source_pcm += len(pcm)
                if source_pcm > limit:
                    raise Stop(f"Speech longer than {self.options.max_audio_seconds} s.", "audio_too_long")
                if converter is not None:
                    pcm = await asyncio.to_thread(converter.convert, pcm)
                pending += pcm
                step = AUDIO_CHUNK_BYTES - AUDIO_CHUNK_BYTES % out_fmt.frame_bytes
                while len(pending) >= step:
                    await send(self.writer, "audio-chunk", {**out_fmt.as_dict(), "timestamp": None}, pending[:step])
                    sent += step
                    pending = pending[step:]
            if fmt is None:
                raise Stop("The text to speech server answered no audio.", "unsupported_audio")
            if converter is not None:
                pending += converter.flush()
            if pending:
                whole = len(pending) - len(pending) % out_fmt.frame_bytes
                if whole:
                    await send(self.writer, "audio-chunk", {**out_fmt.as_dict(), "timestamp": None}, pending[:whole])
                    sent += whole
            await send(self.writer, "audio-stop", {"timestamp": None})
            return fmt, sent, converted
        except Stop:
            if started:
                with contextlib.suppress(Exception):
                    await send(self.writer, "audio-stop", {"timestamp": None})
            raise
        finally:
            aclose = getattr(iterator, "aclose", None)
            if aclose is not None:
                with contextlib.suppress(Exception):
                    await aclose()
            await routed.body_iter.close()

    # ------------------------------------------------------------------ streaming sessions
    async def start_session(self, voice: dict[str, Any]) -> None:
        if self.session is not None:
            return
        # One request for quotas: rate limits, request counts and the key's use are counted here, once.
        identity = await self.identity(count_use=True)
        voices = await self.models(identity, "tts")
        if not voices:
            log.info("wyoming: no text to speech voice is available to %s", _who(identity))
            raise Stop("No text to speech voice is available to the account this service acts as.", "no_model")
        model, _ = self._voice(voices, voice)
        self.session = Session(uuid.uuid4().hex[:24], identity, voice, SentenceBuffer(int(self.options.max_sentence_chars)), model=model)

    async def add_text(self, text: str) -> None:
        session = self.session
        assert session is not None
        session.chars += len(text)
        if session.chars > self.options.max_text_chars:
            session.stopped = (413, "session_too_long")
            raise Stop(f"Reply longer than {self.options.max_text_chars} characters.", "session_too_long")
        for sentence in session.buffer.add(text):
            await self.speak(sentence)

    async def stop_session(self) -> None:
        session = self.session
        assert session is not None
        for sentence in session.buffer.flush():
            await self.speak(sentence)
        await send(self.writer, "synthesize-stopped")
        await self.finish_session(200)

    async def speak(self, sentence: str) -> None:
        session = self.session
        assert session is not None
        if session.sentences >= self.options.max_session_sentences:
            session.stopped = (413, "session_too_long")
            raise Stop(f"Reply longer than {self.options.max_session_sentences} sentences.", "session_too_long")
        try:
            await recheck(self.state, session.identity)  # still allowed, no token quota exhausted; nothing counted
        except EmulationRefused as exc:
            session.stopped = (exc.status, _refusal_code(exc))
            raise Stop(exc.message, _refusal_code(exc)) from None
        session.sentences += 1
        voices = await self.models(session.identity, "tts")
        if session.model not in voices:
            session.stopped = (403, "not_permitted")
            raise Stop(f"The voice '{session.model}' is no longer available.", "no_model")
        _, speaker = self._voice(voices, {**session.voice, "name": session.model})
        request_id = f"{session.id}.{session.sentences}"
        proxy_request = self.proxy_request(
            session.identity, "audio.speech", self._speech(session.model, sentence, speaker), request_id=request_id,
            session=session.log, affinity=session.affinity,
        )
        note: dict[str, Any] = {"chars": len(sentence)}
        session.notes[request_id] = note
        try:
            routed = await self.route(proxy_request)
        except Stop as stop:
            session.stopped = session.stopped or (502, stop.code or "upstream_error")
            raise
        if session.affinity is None and routed.backend_id is not None:
            session.affinity = Affinity(routed.route_id, routed.target_slot, routed.backend_id)
        try:
            fmt, sent, converted = await self.stream_audio(routed, session.format)
        except Stop as stop:
            session.stopped = session.stopped or (502, stop.code or "upstream_error")
            raise
        session.format = session.format or fmt
        note["audio_bytes"] = sent
        if converted:
            note["converted"] = converted

    async def finish_session(self, status: int) -> None:
        session, self.session = self.session, None
        if session is None or not session.log.calls:
            return
        calls = session.log.calls
        failures = [c for c in calls if c["status_code"] >= 400]
        if session.stopped is not None:
            status = session.stopped[0]
        elif failures:
            status = failures[0]["status_code"]
        segments = []
        for call in calls:
            note = session.notes.get(call.get("request_id") or "", {})
            segments.append({
                "backend": call.get("routed_backend_name"), "upstream_model": call.get("upstream_model"), "status": call["status_code"],
                "fallback": call.get("fallback_used", False), "affinity": call.get("affinity"), "ttft_ms": call.get("ttft_ms"),
                "duration_ms": call.get("total_duration_ms"), "chars": note.get("chars"), "audio_bytes": note.get("audio_bytes"),
                **({"converted": note["converted"]} if note.get("converted") else {}),
            })
        detail: dict[str, Any] = {"kind": "tts_session", "count": len(calls), "failures": len(failures), "segments": segments}
        if session.stopped is not None:
            detail["stopped"] = session.stopped[1]
        last = {k: v for k, v in calls[-1].items() if k != "affinity"}
        row = {
            **last, "request_id": session.id, "public_model_name": session.model, "status_code": status,
            "fallback_used": any(c.get("fallback_used") for c in calls), "wol_triggered": any(c.get("wol_triggered") for c in calls),
            "ttft_ms": calls[0].get("ttft_ms"), "total_duration_ms": (time.perf_counter() - session.started) * 1000.0,
            "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "tokens_estimated": False, "streamed": True,
            "source": SOURCE, "detail": detail,
        }
        await self.state.router_engine.write_log(row)


async def advertised(state, identity: ClientIdentity) -> dict[str, list[str]]:
    """The speech to text models and voices describe advertises to a client running as this identity (the Settings
    card's preview: Home Assistant creates a speech to text or text to speech entity only for a kind listed here)."""
    return {"stt": list(await visible_models(state, identity, {"stt"})), "tts": list(await visible_models(state, identity, {"tts"}))}


def _artifact(name: str, extra: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "attribution": ATTRIBUTION, "installed": True, "description": name, "version": None, **extra}


def _peer(writer: asyncio.StreamWriter) -> str | None:
    peer = writer.get_extra_info("peername")
    return str(peer[0])[:64] if isinstance(peer, tuple) and peer else None


def _who(identity: ClientIdentity) -> str:
    """The acting identity, for log lines only: a client is never told whose account the service runs as."""
    if identity.api_key is not None:
        return f"the API key '{identity.api_key_name}'"
    return f"the user '{identity.username}'" if identity.user is not None else "this client"


def _refusal_code(exc: EmulationRefused) -> str:
    if exc.status == 429:
        return "quota_exceeded"
    return "not_permitted" if exc.status in (401, 403) else "refused"


async def _read_body(routed, limit: int) -> bytes:
    if routed.body_iter is None:
        return json.dumps(routed.json_body or {}).encode("utf-8")
    body = bytearray()
    iterator = routed.body_iter.__aiter__()
    try:
        async for chunk in iterator:
            body += chunk
            if len(body) > limit:
                raise Stop("The speech server's answer is too large.", "upstream_error")
    finally:
        aclose = getattr(iterator, "aclose", None)
        if aclose is not None:
            with contextlib.suppress(Exception):
                await aclose()
        await routed.body_iter.close()
    return bytes(body)


def _transcript(body: bytes, media_type: str | None) -> str:
    if (media_type or "").startswith("application/json") or body[:1] == b"{":
        try:
            data = json.loads(body)
            if isinstance(data, dict):
                return str(data.get("text") or "").strip()
        except ValueError:
            pass
    return body.decode("utf-8", "replace").strip()


def _upstream_message(body: bytes, status: int) -> str:
    try:
        data = json.loads(body)
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"]).splitlines()[0][:300]
        if isinstance(error, str):
            return error.splitlines()[0][:300]
        if isinstance(data, dict) and isinstance(data.get("detail"), str):
            return data["detail"].splitlines()[0][:300]
    except ValueError:
        pass
    return f"The speech server answered {status}."


async def handle_connection(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, server: TcpServer) -> None:
    await Connection(reader, writer, server).run()
