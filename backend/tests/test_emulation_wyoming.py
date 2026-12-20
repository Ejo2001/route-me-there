"""The Wyoming emulation over a real listener, driven by the official wyoming client at the version Home Assistant
2026.12.2 pins (wyoming==1.11.0, a dev dependency only) in the order Home Assistant sends its events: describe, speech
to text, text to speech (one request, and streamed sessions that count once), plus malformed input on a raw socket."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import wave
from datetime import datetime, timezone

import pytest
import sqlalchemy as sa
from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.client import AsyncTcpClient
from wyoming.error import Error
from wyoming.info import Describe, Info
from wyoming.ping import Ping, Pong
from wyoming.tts import Synthesize, SynthesizeChunk, SynthesizeStart, SynthesizeStop, SynthesizeStopped, SynthesizeVoice

from app.db.models import ApiKey, RequestLog
from app.services.emulation import wyoming_server
from app.services.emulation.pcm import PcmFormat, decode
from app.services.emulation.wyoming_codec import encode_event, read_event, wav_file
from tests.fakes import AUDIO_CHUNKS, FakeBackend
from tests.test_emulation_framework import _put, _user, free_port
from tests.test_emulation_pcm import tone

FIRST = "This is the first sentence of the reply, long enough to stand. "
SECOND = "Here comes the second sentence of the reply, which is also long enough. "
LAST = "Short end."


def _wav_chunks(rate: int, seconds: float = 0.2) -> list[bytes]:
    data = wav_file(tone(rate, seconds), PcmFormat(rate, 2, 1))
    return [data[:30], data[30:200], data[200:]]


async def _media(make_backend, fake_transport, name: str, capabilities: list[str], models: list[str], rate: int = 24000, **fake):
    fb = fake_transport.add(FakeBackend(f"{name}.local", kind="media", media_models=models, **fake))
    fb.chunks = _wav_chunks(rate)
    backend = await make_backend(name, base_url=f"http://{name}.local:8000", provider_type="openai_compat", capabilities=capabilities)
    return backend, fb


async def _setup(admin_client, make_backend, fake_transport, acting=None, **options):
    stt, f_stt = await _media(make_backend, fake_transport, "stt", ["stt"], ["whisper-1"])
    tts, f_tts = await _media(make_backend, fake_transport, "tts", ["tts"], ["kokoro", "en_US-lessac-medium"])
    if acting is None:
        acting = {"acting_kind": "user", "acting_user_id": (await _user(admin_client))["id"]}
    port = free_port()
    resp = await _put(admin_client, "wyoming", enabled=True, bind_host="127.0.0.1", port=port, allow_cidrs=["127.0.0.1"], options=options, **acting)
    assert resp.status_code == 200 and resp.json()["status"][0]["state"] == "listening", resp.text
    return port, f_stt, f_tts, (stt, tts)


class Client:
    def __init__(self, port: int):
        self.inner = AsyncTcpClient("127.0.0.1", port)

    async def __aenter__(self):
        await self.inner.connect()
        return self

    async def __aexit__(self, *exc):
        await self.inner.disconnect()

    async def send(self, *eventables) -> None:
        for e in eventables:
            await self.inner.write_event(e.event())

    async def read(self):
        return await asyncio.wait_for(self.inner.read_event(), 10)

    async def until(self, kind: str) -> list:
        events = []
        while True:
            event = await self.read()
            assert event is not None, f"closed before {kind}: {[e.type for e in events]}"
            events.append(event)
            if event.type in (kind, "error"):
                return events


async def _logs(app) -> list[RequestLog]:
    for _ in range(20):
        await asyncio.sleep(0.01)
    async with app.state.db.session_factory() as session:
        return list((await session.execute(sa.select(RequestLog).order_by(RequestLog.id))).scalars().all())


def _audio(events) -> tuple[list[dict], bytes]:
    starts = [AudioStart.from_event(e) for e in events if e.type == "audio-start"]
    pcm = b"".join(AudioChunk.from_event(e).audio for e in events if e.type == "audio-chunk")
    return [{"rate": s.rate, "width": s.width, "channels": s.channels} for s in starts], pcm


async def test_describe_lists_the_models_and_voices_home_assistant_needs(app, admin_client, make_backend, fake_transport):
    port, *_ = await _setup(admin_client, make_backend, fake_transport, stt_languages=["en", "sv"], tts_languages=["sv"],
                            voice_speakers={"kokoro": ["af_bella", "am_adam"]})
    async with Client(port) as client:
        await client.send(Ping(text="hi"), Describe())
        pong, raw_info = await client.read(), await client.read()
    assert Pong.from_event(pong).text == "hi"
    info = Info.from_event(raw_info)  # what Home Assistant's data.py parses
    assert info.satellite is None and info.handle == [] and info.wake == []
    (asr,) = info.asr
    assert asr.installed and asr.name == "Route Me There" and not asr.supports_transcript_streaming and asr.requires_external_vad
    assert [(m.name, m.languages, m.installed) for m in asr.models] == [("whisper-1", ["en", "sv"], True)]
    (tts,) = info.tts
    assert tts.installed and tts.supports_synthesize_streaming
    voices = {v.name: v for v in tts.voices}
    assert voices["en_US-lessac-medium"].languages == ["en_US"] and voices["en_US-lessac-medium"].speakers is None
    assert voices["kokoro"].languages == ["sv"] and [s.name for s in voices["kokoro"].speakers] == ["af_bella", "am_adam"]


async def test_speech_to_text_the_way_home_assistant_sends_it(app, admin_client, make_backend, fake_transport):
    port, f_stt, _, _ = await _setup(admin_client, make_backend, fake_transport)
    audio = tone(16000, seconds=0.5)
    async with Client(port) as client:
        # stt.py: transcribe with the pipeline's language and no model name, 16 kHz mono 16-bit in 10 ms chunks
        await client.send(Transcribe(language="en-US"), AudioStart(rate=16000, width=2, channels=1))
        for start in range(0, len(audio), 320):
            await client.send(AudioChunk(rate=16000, width=2, channels=1, audio=audio[start:start + 320]))
        await client.send(AudioStop())
        events = await client.until("transcript")
    transcript = Transcript.from_event(events[-1])
    assert transcript.text == "heard by stt.local" and transcript.language == "en-US"
    sent = f_stt.requests[-1]
    assert sent["path"] == "/v1/audio/transcriptions"
    assert sent["body"]["fields"] == {"model": "whisper-1", "response_format": "json", "language": "en"}
    upload = sent["body"]["files"]["file"]
    assert upload["filename"] == "audio.wav" and upload["content_type"] == "audio/wav"
    with wave.open(io.BytesIO(upload["data"])) as wav:
        assert (wav.getframerate(), wav.getsampwidth(), wav.getnchannels()) == (16000, 2, 1)
        assert wav.readframes(wav.getnframes()) == audio
    (log,) = await _logs(app)
    assert log.source == "wyoming" and log.endpoint == "audio.transcriptions" and log.public_model_name == "whisper-1" and log.client_ip == "127.0.0.1"
    assert log.request_content is None and log.response_content is None


async def test_text_to_speech_in_one_request(app, admin_client, make_backend, fake_transport):
    port, _, f_tts, _ = await _setup(admin_client, make_backend, fake_transport, voice_speakers={"kokoro": ["af_bella", "am_adam"]})
    async with Client(port) as client:
        await client.send(Synthesize(text="Hello there.", voice=SynthesizeVoice(name="kokoro", speaker="am_adam")))
        events = await client.until("audio-stop")
        await client.send(Synthesize(text="Again.", voice=SynthesizeVoice(name="kokoro", speaker="not-listed")))
        await client.until("audio-stop")
        await client.send(Synthesize(text="Piper.", voice=SynthesizeVoice(name="en_US-lessac-medium", speaker="free-form")))
        await client.until("audio-stop")
    formats, pcm = _audio(events)
    assert formats == [{"rate": 24000, "width": 2, "channels": 1}] and pcm == tone(24000, 0.2)
    chunks = [AudioChunk.from_event(e) for e in events if e.type == "audio-chunk"]
    assert all((c.rate, c.width, c.channels) == (24000, 2, 1) and len(c.audio) % 2 == 0 for c in chunks)  # tts.py reads the first chunk's format
    bodies = [r["body"] for r in f_tts.requests]
    assert bodies[0] == {"model": "kokoro", "input": "Hello there.", "voice": "am_adam", "response_format": "wav"}
    assert bodies[1]["voice"] == "alloy"  # not an advertised speaker of kokoro: the default speaker
    assert bodies[2]["voice"] == "free-form"  # a voice without a speakers list: as sent
    logs = await _logs(app)
    assert [log.endpoint for log in logs] == ["audio.speech"] * 3 and all(log.source == "wyoming" for log in logs)


async def test_compressed_speech_is_refused_with_a_reason(app, admin_client, make_backend, fake_transport):
    port, _, f_tts, _ = await _setup(admin_client, make_backend, fake_transport)
    f_tts.chunks = list(AUDIO_CHUNKS)  # an MP3, whatever was asked for
    async with Client(port) as client:
        await client.send(Synthesize(text="Hello."))
        events = await client.until("audio-stop")
    error = Error.from_event(events[-1])
    assert error.code == "unsupported_audio" and "MP3" in error.text and "WAV" in error.text


async def test_a_streamed_reply_is_spoken_sentence_by_sentence_and_logged_once(app, admin_client, make_backend, fake_transport, make_api_key):
    key = await make_api_key("ha", rate_limit_rpm=1, rate_limit_rpd=2)
    port, _, f_tts, _ = await _setup(admin_client, make_backend, fake_transport, acting={"acting_kind": "key", "acting_api_key_id": key["id"]})

    async def reply(client, *texts) -> list:
        # tts.py with supports_synthesize_streaming: start, chunks, the whole text again, stop
        await client.send(SynthesizeStart(voice=SynthesizeVoice(name="kokoro")))
        for text in texts:
            await client.send(SynthesizeChunk(text=text))
        await client.send(Synthesize(text="".join(texts), voice=SynthesizeVoice(name="kokoro")), SynthesizeStop())
        return await client.until("synthesize-stopped")

    async with Client(port) as client:
        events = await reply(client, FIRST, SECOND[:20], SECOND[20:], LAST)
    assert events[-1].type == "synthesize-stopped" and not any(e.type == "error" for e in events)
    formats, pcm = _audio(events)
    assert formats == [{"rate": 24000, "width": 2, "channels": 1}] * 3 and pcm == tone(24000, 0.2) * 3
    assert [r["body"]["input"] for r in f_tts.requests] == [FIRST.strip(), SECOND.strip(), LAST]  # the repeated synthesize was ignored
    (row,) = await _logs(app)
    assert row.endpoint == "audio.speech" and row.source == "wyoming" and row.streamed and row.status_code == 200 and row.api_key_id == key["id"]
    assert row.detail["kind"] == "tts_session" and row.detail["count"] == 3 and row.detail["failures"] == 0
    segments = row.detail["segments"]
    assert [s["chars"] for s in segments] == [len(FIRST.strip()), len(SECOND.strip()), len(LAST)]
    assert all(s["status"] == 200 and s["audio_bytes"] == len(tone(24000, 0.2)) for s in segments)
    assert [s["affinity"] for s in segments] == [None, "hit", "hit"]
    # three sentences, one use: the key's rpm of 1 is spent, so the next reply is refused before any audio
    async with app.state.db.session_factory() as session:
        assert (await session.get(ApiKey, key["id"])).uses_count == 1
    async with Client(port) as client:
        await client.send(SynthesizeStart(voice=SynthesizeVoice(name="kokoro")))
        refused = await client.read()
    assert refused.type == "error" and Error.from_event(refused).code == "quota_exceeded"
    assert len(f_tts.requests) == 3


async def test_session_limits_and_a_quota_exhausted_mid_reply(app, admin_client, make_backend, fake_transport):
    user = await _user(admin_client, token_limit_day=100)
    port, _, f_tts, _ = await _setup(admin_client, make_backend, fake_transport, acting={"acting_kind": "user", "acting_user_id": user["id"]},
                                     max_sentence_chars=60, max_session_sentences=3, max_text_chars=400)
    async with Client(port) as client:
        await client.send(SynthesizeStart(), SynthesizeChunk(text=FIRST + "and on " * 30 + ". "), SynthesizeStop())
        events = await client.until("synthesize-stopped")
    assert all(len(r["body"]["input"]) <= 60 for r in f_tts.requests)
    assert any(e.type == "error" and Error.from_event(e).code == "session_too_long" for e in events)
    rows = await _logs(app)
    assert rows[-1].status_code == 413 and rows[-1].detail["stopped"] == "session_too_long" and rows[-1].detail["count"] == 3

    async with Client(port) as client:
        await client.send(SynthesizeStart(), SynthesizeChunk(text="x " * 300))
        events = await client.until("synthesize-stopped")
    assert Error.from_event(events[-1]).code == "session_too_long"

    # another request of the account uses up its daily tokens between two sentences: the next sentence is refused
    asked = len(f_tts.requests)
    async with Client(port) as client:
        await client.send(SynthesizeStart(), SynthesizeChunk(text=FIRST))
        first = await client.until("audio-stop")
        assert first[-1].type == "audio-stop"
        async with app.state.db.session_factory() as session:
            session.add(RequestLog(public_model_name="m", routing_mode="primary", status_code=200, endpoint="chat", total_tokens=150, user_id=user["id"], timestamp=datetime.now(timezone.utc)))
            await session.commit()
        await client.send(SynthesizeChunk(text=SECOND), SynthesizeStop())
        events = await client.until("synthesize-stopped")
    assert Error.from_event(events[-1]).code == "quota_exceeded" and len(f_tts.requests) == asked + 1
    row = (await _logs(app))[-1]
    assert row.source == "wyoming" and row.status_code == 429 and row.detail["stopped"] == "quota_exceeded" and row.detail["count"] == 1


async def test_a_reply_cut_off_by_the_client_or_a_paused_key_is_still_logged(app, admin_client, make_backend, fake_transport, make_api_key):
    key = await make_api_key("ha")
    port, _, f_tts, _ = await _setup(admin_client, make_backend, fake_transport, acting={"acting_kind": "key", "acting_api_key_id": key["id"]})
    async with Client(port) as client:
        await client.send(SynthesizeStart(), SynthesizeChunk(text=FIRST))
        await client.until("audio-stop")
    async with asyncio.timeout(5):
        while not [r for r in await _logs(app) if r.status_code == 499]:
            await asyncio.sleep(0.05)
    row = [r for r in await _logs(app) if r.status_code == 499][0]
    assert row.detail["count"] == 1 and row.source == "wyoming"

    async with Client(port) as client:
        await client.send(SynthesizeStart(), SynthesizeChunk(text=FIRST))
        await client.until("audio-stop")
        assert (await admin_client.patch(f"/api/admin/keys/{key['id']}", json={"is_active": False})).status_code == 200
        await client.send(SynthesizeChunk(text=SECOND), SynthesizeStop())
        events = await client.until("synthesize-stopped")
    assert Error.from_event(events[-1]).code == "not_permitted"


class _Gap:
    """A stand-in clock: the `at`-th wait for the client's next event takes `seconds` (none really passes)."""

    def __init__(self, monkeypatch, at: int, seconds: float):
        self.now, self.calls, self.at, self.seconds, self.timeouts = 1000.0, 0, at, seconds, []
        monkeypatch.setattr(wyoming_server, "clock", lambda: self.now)
        monkeypatch.setattr(wyoming_server, "wait_event", self.wait)

    async def wait(self, awaitable, timeout):
        self.calls += 1
        self.timeouts.append(timeout)
        if self.calls == self.at:
            if timeout < self.seconds:
                awaitable.close()
                raise TimeoutError()
            self.now += self.seconds
        return await asyncio.wait_for(awaitable, 10)


async def test_a_pause_inside_a_reply_waits_longer_than_one_outside(app, admin_client, make_backend, fake_transport, monkeypatch):
    port, _, f_tts, _ = await _setup(admin_client, make_backend, fake_transport)
    gap = _Gap(monkeypatch, at=2, seconds=45)  # the second wait: after synthesize-start, a slow LLM thinking
    async with Client(port) as client:
        await client.send(SynthesizeStart(), SynthesizeChunk(text=FIRST), SynthesizeStop())
        events = await client.until("synthesize-stopped")
    assert events[-1].type == "synthesize-stopped" and gap.timeouts[1] == 120 and len(f_tts.requests) == 1
    server = app.state.emulations.running["wyoming"].server
    async with asyncio.timeout(5):
        while server.active_connections:  # the first connection has seen its client leave
            await asyncio.sleep(0.01)

    gap = _Gap(monkeypatch, at=2, seconds=45)  # the same pause outside a reply: 30 s idle timeout
    async with Client(port) as client:
        await client.send(Describe())
        await client.read()
        closed = await client.read()
    assert gap.timeouts[1] == 30 and closed.type == "error" and Error.from_event(closed).code == "timeout"

    # a reply cut off by its own idle limit is logged as such
    async with asyncio.timeout(5):
        while server.active_connections:
            await asyncio.sleep(0.01)
    gap = _Gap(monkeypatch, at=3, seconds=500)
    async with Client(port) as client:
        await client.send(SynthesizeStart(), SynthesizeChunk(text=FIRST))
        events = await client.until("audio-stop")
        closed = await client.read()
    assert Error.from_event(closed).code == "timeout"
    async with asyncio.timeout(5):
        while not [r for r in await _logs(app) if r.status_code == 408]:
            await asyncio.sleep(0.05)
    row = [r for r in await _logs(app) if r.status_code == 408][0]
    assert row.detail["stopped"] == "timeout" and row.detail["count"] == 1


async def test_a_session_keeps_its_server_and_converts_a_fallback_with_another_rate(app, admin_client, make_backend, make_route, fake_transport):
    port, _, _, _ = await _setup(admin_client, make_backend, fake_transport)
    primary, f_primary = await _media(make_backend, fake_transport, "pri", ["tts"], ["voice-a"], rate=24000)
    backup, f_backup = await _media(make_backend, fake_transport, "bak", ["tts"], ["voice-a"], rate=16000)
    await make_route(public_model_name="house", primary_backend_id=primary["id"], primary_upstream_model="voice-a",
                     fallback_backend_id=backup["id"], fallback_upstream_model="voice-a", offline_policy="FALLBACK_MODEL")

    async def reply(*texts):
        async with Client(port) as client:
            await client.send(SynthesizeStart(voice=SynthesizeVoice(name="house")))
            events = []
            for text in texts:
                await client.send(SynthesizeChunk(text=text))
                events += await client.until("audio-stop")
            await client.send(SynthesizeStop())
            events += await client.until("synthesize-stopped")
            return events

    # sentence 1 on the backup (the primary is down), sentences 2 and 3 stay there once the primary is back
    f_primary.fail_connect = True
    first_done = asyncio.Event()

    async def heal():
        await first_done.wait()
        f_primary.fail_connect = False

    healer = asyncio.create_task(heal())
    async with Client(port) as client:
        await client.send(SynthesizeStart(voice=SynthesizeVoice(name="house")), SynthesizeChunk(text=FIRST))
        await client.until("audio-stop")
        first_done.set()
        await healer
        await client.send(SynthesizeChunk(text=SECOND), SynthesizeChunk(text=FIRST), SynthesizeStop())
        events = await client.until("synthesize-stopped")
    assert [r["body"]["input"] for r in f_backup.requests] == [FIRST.strip(), SECOND.strip(), FIRST.strip()]
    row = (await _logs(app))[-1]
    assert [s["affinity"] for s in row.detail["segments"]] == [None, "hit", "hit"] and row.fallback_used

    # sentence 1 on the 24 kHz primary; it fails for sentence 2, the 16 kHz backup answers, converted to 24 kHz
    events = []
    async with Client(port) as client:
        await client.send(SynthesizeStart(voice=SynthesizeVoice(name="house")), SynthesizeChunk(text=FIRST))
        events += await client.until("audio-stop")
        f_primary.status = 500
        await client.send(SynthesizeChunk(text=SECOND), SynthesizeStop())
        events += await client.until("synthesize-stopped")
    formats, pcm = _audio(events)
    assert formats == [{"rate": 24000, "width": 2, "channels": 1}] * 2
    first_pcm = tone(24000, 0.2)
    converted = pcm[len(first_pcm):]
    assert pcm[:len(first_pcm)] == first_pcm and abs(len(converted) // 2 - len(tone(16000, 0.2)) // 2 * 1.5) <= 2
    segments = (await _logs(app))[-1].detail["segments"]
    assert segments[1]["affinity"] == "miss" and segments[1]["backend"] == "bak"
    assert segments[1]["converted"] == {"from": {"rate": 16000, "width": 2, "channels": 1}, "to": {"rate": 24000, "width": 2, "channels": 1}}
    assert "converted" not in segments[0]


async def test_malformed_and_oversized_input_ends_the_connection_never_the_listener(app, admin_client, make_backend, fake_transport):
    port, *_ = await _setup(admin_client, make_backend, fake_transport, max_audio_seconds=5, max_connections=1)

    async def raw(data: bytes) -> list:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(data)
            await writer.drain()
            out = []
            while (event := await asyncio.wait_for(read_event(reader), 10)) is not None:
                out.append(event)
            return out
        finally:
            writer.close()

    cases = [
        (b"x" * 20_000 + b"\n", "malformed_event"),
        (b'{"type": "audio-chunk", "payload_length": 1000000000}\n', "malformed_event"),
        (b"[1]\n", "malformed_event"),
        (b"[" * 10_000 + b"\n", "malformed_event"),
        (b'{"type": "x", "data_length": "a lot"}\n', "malformed_event"),
        (encode_event("audio-start", {"rate": 1000, "width": 2, "channels": 1}), "bad_audio_format"),
        (encode_event("audio-chunk", {"rate": 16000, "width": 2, "channels": 1}, b"\x00\x00") + encode_event("audio-chunk", {"rate": 8000, "width": 2, "channels": 1}, b"\x00\x00"), "bad_audio_format"),
        (encode_event("audio-start", {"rate": 16000, "width": 2, "channels": 1}) + b"".join(
            encode_event("audio-chunk", {"rate": 16000, "width": 2, "channels": 1}, bytes(32000)) for _ in range(6)), "audio_too_long"),
    ]
    for data, code in cases:
        events = await raw(data)
        assert events and events[-1].type == "error" and events[-1].data["code"] == code, (data[:40], events)
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:  # nothing recorded: an error, and the connection stays usable
        writer.write(encode_event("audio-stop") + encode_event("ping"))
        assert (await asyncio.wait_for(read_event(reader), 5)).data["code"] == "no_audio"
        assert (await asyncio.wait_for(read_event(reader), 5)).type == "pong"
    finally:
        writer.close()
    server = app.state.emulations.running["wyoming"].server
    async with asyncio.timeout(5):
        while server.active_connections:
            await asyncio.sleep(0.01)
    # still listening, and the connection cap holds
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(encode_event("ping"))
        assert (await asyncio.wait_for(read_event(reader), 5)).type == "pong"
        busy = await raw(b"")  # refused at accept, before anything is read
        assert busy[0].data["code"] == "busy"
    finally:
        writer.close()
    status = (await admin_client.get("/api/admin/emulations")).json()["emulations"][1]["status"][0]
    assert status["state"] == "listening" and status["last_rejected"]["reason"] == "too many connections"


async def test_a_busy_connection_holds_a_few_mib_and_slows_its_peer_down(app, admin_client, make_backend, fake_transport, monkeypatch):
    """While the handler waits (a slow or sleeping text to speech server), the reader stops once the events read ahead
    reach QUEUE_BYTES: TCP then holds the peer back. Event types RMT does not handle are never kept."""
    port, _, f_tts, _ = await _setup(admin_client, make_backend, fake_transport)
    f_tts.ttfb = 8.0
    made = []
    original = wyoming_server.Connection.__init__

    def record(self, *args, **kwargs):
        original(self, *args, **kwargs)
        made.append(self)

    monkeypatch.setattr(wyoming_server.Connection, "__init__", record)
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    fmt = {"rate": 16000, "width": 2, "channels": 1}
    writer.write(encode_event("synthesize", {"text": "Hello there."}) + encode_event("transcribe") + encode_event("audio-start", fmt))
    chunk, junk = encode_event("audio-chunk", fmt, bytes(1024 * 1024)), encode_event("x-junk", None, bytes(1024 * 1024))
    for i in range(40):
        writer.write(chunk if i % 2 else junk)
    try:
        await asyncio.wait_for(writer.drain(), 3)
        stalled = False
    except asyncio.TimeoutError:
        stalled = True
    await asyncio.sleep(0.3)
    connection = made[0]
    assert stalled, "RMT kept reading everything the peer sent"
    assert 0 < connection.events.bytes <= wyoming_server.QUEUE_BYTES
    assert "x-junk" not in {event.type for event in connection.events.pending() if event is not None}
    writer.transport.abort()


async def test_only_what_the_acting_identity_may_use_is_offered_and_routed(app, admin_client, make_backend, fake_transport):
    user = await _user(admin_client, allowed_models=["kokoro"])
    port, f_stt, f_tts, _ = await _setup(admin_client, make_backend, fake_transport, acting={"acting_kind": "user", "acting_user_id": user["id"]})
    async with Client(port) as client:
        await client.send(Describe())
        info = Info.from_event(await client.read())
        assert info.asr == [] and [v.name for v in info.tts[0].voices] == ["kokoro"]
        await client.send(Transcribe(), AudioStart(rate=16000, width=2, channels=1), AudioChunk(rate=16000, width=2, channels=1, audio=bytes(320)), AudioStop())
        events = await client.until("transcript")
        assert Error.from_event(events[-1]).code == "no_model" and "homeassistant" not in Error.from_event(events[-1]).text  # never whose account
        await client.send(Synthesize(text="Hi.", voice=SynthesizeVoice(name="en_US-lessac-medium")))
        await client.until("audio-stop")
    assert not f_stt.requests and [r["body"]["model"] for r in f_tts.requests] == ["kokoro"]  # an unknown voice: the first one allowed


def _float_wav(samples: list[float], rate: int = 22050, channels: int = 1) -> bytes:
    import struct

    data = struct.pack(f"<{len(samples)}f", *samples)
    fmt = struct.pack("<HHIIHH", 3, channels, rate, rate * 4 * max(channels, 1), 4 * max(channels, 1), 32)
    return b"RIFF" + struct.pack("<I", 4 + 8 + len(fmt) + 8 + len(data)) + b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(data)) + data


async def _exchange(port: int, *events: bytes, limit: int = 200, until=("audio-stop", "error", "info")) -> list:
    """Send raw events and read what comes back, up to the first event of a type in `until` (or until RMT closes)."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(b"".join(events))
        await writer.drain()
        out = []
        while len(out) < limit and (event := await asyncio.wait_for(read_event(reader), 10)) is not None:
            out.append(event)
            if event.type in until:
                break
        return out
    finally:
        writer.close()


def _errors(caplog) -> list:
    return [r for r in caplog.records if r.name.startswith("rmt") and r.levelno >= logging.ERROR]


async def test_float_speech_with_nan_or_infinite_samples_is_spoken(app, admin_client, make_backend, fake_transport, caplog):
    port, _, f_tts, _ = await _setup(admin_client, make_backend, fake_transport)
    f_tts.chunks = [_float_wav([0.5, float("nan"), float("inf"), float("-inf"), -0.5] * 100)]
    events = await _exchange(port, encode_event("synthesize", {"text": "Hello there."}))
    assert [e.type for e in events][0] == "audio-start" and events[-1].type == "audio-stop", [e.type for e in events]
    pcm = b"".join(e.payload or b"" for e in events if e.type == "audio-chunk")
    assert decode(pcm[:10], 2) == [16384, 0, 32767, -32767, -16384]  # NaN as silence, infinity clamped
    assert not _errors(caplog)


async def test_a_float_wav_with_an_unusable_format_is_refused_with_an_error_event(app, admin_client, make_backend, fake_transport, caplog):
    port, _, f_tts, _ = await _setup(admin_client, make_backend, fake_transport)
    for wav in (_float_wav([0.1] * 100, rate=0), _float_wav([0.1] * 100, channels=0)):
        f_tts.chunks = [wav]
        events = await _exchange(port, encode_event("synthesize", {"text": "Hello there."}))
        assert events and events[-1].type == "error" and events[-1].data["code"] == "unsupported_audio", [e.type for e in events]
        assert "audio-start" not in [e.type for e in events]
    assert not _errors(caplog)


async def test_a_client_hanging_up_mid_speech_is_an_info_line_not_an_error(app, admin_client, make_backend, fake_transport, caplog):
    caplog.set_level(logging.INFO)
    port, _, f_tts, _ = await _setup(admin_client, make_backend, fake_transport)
    big = wav_file(tone(24000, 20.0), PcmFormat(24000, 2, 1))
    f_tts.chunks = [big[i:i + 4096] for i in range(0, len(big), 4096)]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(encode_event("synthesize", {"text": "Hello there."}))
    await writer.drain()
    assert (await asyncio.wait_for(read_event(reader), 5)).type == "audio-start"
    writer.transport.abort()  # Home Assistant cancelled the pipeline
    server = app.state.emulations.running["wyoming"].server
    async with asyncio.timeout(5):
        while server.active_connections:
            await asyncio.sleep(0.02)
    assert not _errors(caplog), [(r.getMessage(), r.exc_info) for r in _errors(caplog)]
    assert any("closed the connection" in r.getMessage() and r.levelno == logging.INFO for r in caplog.records if r.name == "rmt.emulation")


async def test_a_failure_inside_rmt_still_tells_the_client_and_never_logs_a_cut_reply_as_200(app, admin_client, make_backend, fake_transport, monkeypatch, caplog):
    port, _, f_tts, _ = await _setup(admin_client, make_backend, fake_transport)

    async def broken(self):
        raise RuntimeError("a bug")

    with monkeypatch.context() as patch:
        patch.setattr(wyoming_server.Connection, "info", broken)
        events = await _exchange(port, encode_event("describe"))
    assert events and events[-1].type == "error" and events[-1].data["code"] == "internal_error"
    assert len(_errors(caplog)) == 1  # a bug is an ERROR with its traceback, once

    original, calls = wyoming_server.Connection.stream_audio, []

    async def second_sentence_breaks(self, routed, target=None):
        calls.append(1)
        if len(calls) == 2:
            await routed.body_iter.close()
            raise RuntimeError("a bug")
        return await original(self, routed, target)

    monkeypatch.setattr(wyoming_server.Connection, "stream_audio", second_sentence_breaks)
    events = await _exchange(
        port, encode_event("synthesize-start", {"voice": {"name": "kokoro"}}), encode_event("synthesize-chunk", {"text": FIRST + SECOND}),
        encode_event("synthesize-stop"), limit=50, until=("error", "synthesize-stopped"),
    )
    assert events[-1].type == "error" and events[-1].data["code"] == "internal_error", [e.type for e in events]
    (row,) = [r for r in await _logs(app) if r.detail]
    assert row.status_code == 500 and row.detail["stopped"] == "internal_error" and row.detail["count"] == 2


async def test_a_reply_rmt_cuts_short_tells_the_client_why_and_is_logged_so(app, admin_client, make_backend, fake_transport, monkeypatch):
    from app.services.emulation import listeners

    monkeypatch.setattr(listeners, "STOP_GRACE_SECONDS", 0.5)
    port, *_ = await _setup(admin_client, make_backend, fake_transport)

    async def first_sentence_then(change) -> list:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(encode_event("synthesize-start", {"voice": {"name": "kokoro"}}) + encode_event("synthesize-chunk", {"text": FIRST + "And then "}))
            await writer.drain()
            events = []
            while (event := await asyncio.wait_for(read_event(reader), 5)).type != "audio-stop":
                events.append(event)
            await change()  # the reply is still open: the client is waiting to send more text
            while (event := await asyncio.wait_for(read_event(reader), 5)) is not None:
                events.append(event)
            return events
        finally:
            writer.close()

    async def remove_the_address():
        assert (await _put(admin_client, "wyoming", allow_cidrs=["10.9.9.9"])).status_code == 200

    events = await first_sentence_then(remove_the_address)
    assert events[-1].type == "error" and events[-1].data["code"] == "forbidden"
    (row,) = [r for r in await _logs(app) if r.detail]
    assert row.status_code == 403 and row.detail["stopped"] == "access_removed" and row.detail["count"] == 1

    assert (await _put(admin_client, "wyoming", allow_cidrs=["127.0.0.1"])).status_code == 200

    async def switch_off():
        assert (await _put(admin_client, "wyoming", enabled=False)).status_code == 200

    events = await first_sentence_then(switch_off)
    assert events[-1].type == "error" and events[-1].data["code"] == "unavailable"
    row = [r for r in await _logs(app) if r.detail][-1]
    assert row.status_code == 503 and row.detail["stopped"] == "shutting_down"


async def test_a_wyoming_refusal_never_names_the_acting_identity(app, admin_client, make_backend, fake_transport, caplog):
    caplog.set_level(logging.INFO)
    user = await _user(admin_client, "ops-acct-x7", rate_limit_rpm=1, allowed_models=["whisper-1", "kokoro"])
    port, *_ = await _setup(admin_client, make_backend, fake_transport, acting={"acting_kind": "user", "acting_user_id": user["id"]})
    synthesize = encode_event("synthesize", {"text": "Hello there.", "voice": {"name": "kokoro"}})
    assert (await _exchange(port, synthesize))[-1].type == "audio-stop"
    limited = (await _exchange(port, synthesize))[-1]  # the account's rate limit
    assert limited.type == "error" and limited.data["code"] == "quota_exceeded" and "ops-acct-x7" not in json.dumps(limited.data)
    assert (await admin_client.patch(f"/api/admin/users/{user['id']}", json={"allowed_models": ["whisper-1"], "rate_limit_rpm": None})).status_code == 200
    no_voice = (await _exchange(port, synthesize))[-1]  # no voice this account may use
    assert no_voice.type == "error" and no_voice.data["code"] == "no_model" and "ops-acct-x7" not in json.dumps(no_voice.data)
    logged = " ".join(r.getMessage() for r in caplog.records if r.name == "rmt.emulation")
    assert "ops-acct-x7" not in logged  # the log names the account by id, with the reason's code
    assert f"refused for user #{user['id']}, the identity it acts as: rate_limit_exceeded" in logged
    assert f"no text to speech voice is available to user #{user['id']} (no_model)" in logged


async def test_the_card_previews_what_describe_advertises(app, admin_client, make_backend, fake_transport, make_api_key):
    """The speech to text models and voices Home Assistant will be told of, for the identity chosen on the card, the
    same as describe answers. Home Assistant creates an entity only for a kind that is advertised."""
    voices_only = await _user(admin_client, "voices-only", allowed_models=["kokoro"])
    port, *_ = await _setup(admin_client, make_backend, fake_transport, acting={"acting_kind": "user", "acting_user_id": voices_only["id"]})
    async with Client(port) as client:
        await client.send(Describe())
        info = Info.from_event(await client.read())

    async def visible(**params) -> dict:
        resp = await admin_client.get("/api/admin/emulations/wyoming/visible", params=params)
        assert resp.status_code == 200, resp.text
        return resp.json()

    seen = await visible(user_id=voices_only["id"])
    assert seen == {"identity": "the user 'voices-only'", "refused": None, "models": {"stt": [], "tts": ["kokoro"]}}
    assert seen["models"]["stt"] == [m.name for asr in info.asr for m in asr.models] and seen["models"]["tts"] == [v.name for v in info.tts[0].voices]
    everything = await make_api_key("everything")
    assert (await visible(api_key_id=everything["id"]))["models"] == {"stt": ["whisper-1"], "tts": ["en_US-lessac-medium", "kokoro"]}
    nothing = await make_api_key("nothing", allowed_models=["not-served"])
    assert (await visible(api_key_id=nothing["id"]))["models"] == {"stt": [], "tts": []}
