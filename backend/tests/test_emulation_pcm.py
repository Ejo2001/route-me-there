"""The pure parts of the Wyoming emulation: PCM conversion (width, channels, sample rate, chunk after chunk), the WAV
answer read as it arrives, the bounded event reader, and sentences cut from streamed text."""
from __future__ import annotations

import asyncio
import json
import math
import struct

import pytest

from app.services.emulation.pcm import ConversionImpossible, PcmConverter, PcmFormat, decode, encode, float32_to_s16
from app.services.emulation.wyoming_codec import (
    BadAudio,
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


def tone(rate: int, seconds: float = 0.1, width: int = 2, channels: int = 1) -> bytes:
    peak = (1 << (8 * width - 1)) - 1
    samples = []
    for i in range(int(rate * seconds)):
        value = int(peak * 0.5 * math.sin(2 * math.pi * 440 * i / rate))
        samples += [value] * channels
    return encode(samples, width)


@pytest.mark.parametrize("width", [1, 2, 3, 4])
def test_samples_survive_every_width(width):
    peak = (1 << (8 * width - 1)) - 1
    samples = [0, 1, -1, peak, -peak - 1, peak // 3]
    assert decode(encode(samples, width), width) == samples


@pytest.mark.parametrize("src,dst", [(1, 2), (2, 1), (2, 3), (3, 2), (2, 4), (4, 2), (1, 4)])
def test_width_conversion_keeps_the_signal(src, dst):
    converter = PcmConverter(PcmFormat(16000, src, 1), PcmFormat(16000, dst, 1))
    out = decode(converter.convert(tone(16000, width=src)), dst)
    original = decode(tone(16000, width=src), src)
    shift = 8 * (dst - src)
    assert len(out) == len(original)
    assert out == [s << shift if shift > 0 else s >> -shift for s in original]


def test_channels_are_mixed_down_and_duplicated():
    stereo = encode([100, 300, -50, -150], 2)
    assert decode(PcmConverter(PcmFormat(16000, 2, 2), PcmFormat(16000, 2, 1)).convert(stereo), 2) == [200, -100]
    mono = encode([7, -9], 2)
    assert decode(PcmConverter(PcmFormat(16000, 2, 1), PcmFormat(16000, 2, 2)).convert(mono), 2) == [7, 7, -9, -9]


@pytest.mark.parametrize("src_rate,dst_rate", [(16000, 24000), (48000, 22050), (22050, 24000), (24000, 16000)])
def test_the_sample_rate_is_converted_and_chunking_changes_nothing(src_rate, dst_rate):
    src, dst = PcmFormat(src_rate, 2, 1), PcmFormat(dst_rate, 2, 1)
    audio = tone(src_rate, seconds=0.25)
    whole = PcmConverter(src, dst)
    one_shot = whole.convert(audio) + whole.flush()
    chunked = PcmConverter(src, dst)
    pieces = b""
    for start in range(0, len(audio), 333):  # odd sizes: frames split across chunks
        pieces += chunked.convert(audio[start:start + 333])
    pieces += chunked.flush()
    assert pieces == one_shot
    expected = len(audio) // 2 * dst_rate / src_rate
    assert abs(len(one_shot) // 2 - expected) <= 2
    # still a 440 Hz tone: zero crossings per second about 880
    samples = decode(one_shot, 2)
    crossings = sum(1 for a, b in zip(samples, samples[1:]) if (a < 0) != (b < 0))
    assert abs(crossings / 0.25 - 880) < 40


def test_float_samples_become_16_bit_and_impossible_formats_are_refused():
    floats = struct.pack("<4f", 0.0, 1.0, -1.0, 0.5)
    assert decode(float32_to_s16(floats), 2) == [0, 32767, -32767, 16384]
    with pytest.raises(ConversionImpossible):
        PcmConverter(PcmFormat(16000, 5, 1), PcmFormat(16000, 2, 1))
    with pytest.raises(ConversionImpossible):
        PcmConverter(PcmFormat(16000, 2, 1), PcmFormat(4000, 2, 1))
    with pytest.raises(ConversionImpossible):
        PcmConverter(PcmFormat(16000, 2, 9), PcmFormat(16000, 2, 1))


def _wav(pcm: bytes, rate=24000, width=2, channels=1, *, data_size=None, extra=b"", tag=1, bits=None) -> bytes:
    bits = bits or width * 8
    fmt = struct.pack("<HHIIHH", tag, channels, rate, rate * width * channels, width * channels, bits)
    size = len(pcm) if data_size is None else data_size
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + extra + b"data" + struct.pack("<I", size) + pcm
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _read(data: bytes, step: int = 7) -> tuple[PcmFormat | None, bytes]:
    reader = WavReader()
    out = b"".join(reader.feed(data[i:i + step]) for i in range(0, len(data), step))
    return reader.format, out


def test_a_wav_answer_is_read_as_it_arrives():
    pcm = tone(24000)
    assert _read(_wav(pcm)) == (PcmFormat(24000, 2, 1), pcm)
    assert _read(wav_file(pcm, PcmFormat(16000, 2, 1)))[1] == pcm  # what RMT itself writes
    # a streamed WAV (no size), another chunk before the data, a trailing chunk after it
    assert _read(_wav(pcm, data_size=0xFFFFFFFF))[1] == pcm
    listed = b"LIST" + struct.pack("<I", 5) + b"INFOx\x00"  # odd size: padded
    assert _read(_wav(pcm, extra=listed))[1] == pcm
    assert _read(_wav(pcm, data_size=len(pcm)) + b"LIST\x04\x00\x00\x00junk")[1] == pcm
    floats = struct.pack("<3f", 0.0, 1.0, -1.0)
    fmt, out = _read(_wav(floats, width=4, tag=3))
    assert fmt == PcmFormat(24000, 2, 1) and decode(out, 2) == [0, 32767, -32767]


def test_audio_that_is_not_plain_wav_is_refused():
    with pytest.raises(BadAudio, match="MP3"):
        WavReader().feed(b"ID3\x04\x00\x00\x00\x00\x00\x00\x00\x00\x00")
    with pytest.raises(BadAudio, match="not plain PCM"):
        _read(_wav(b"\x00" * 10, tag=2))
    with pytest.raises(BadAudio, match="too long"):
        WavReader().feed(b"RIFF\x00\x00\x00\x00WAVE" + b"JUNK" + struct.pack("<I", 10**6) + bytes(70_000))
    for head, name in ((b"OggS\x00", "Ogg"), (b"fLaC\x00", "FLAC"), (b"\xff\xfb\x90", "MP3"), (b"\x00\x00\x00\x18ftypM4A ", "MP4")):
        with pytest.raises(BadAudio, match=name):
            refuse_compressed("audio/wav", head)
    with pytest.raises(BadAudio, match="audio/mpeg"):
        refuse_compressed("audio/mpeg", b"\x00\x01\x02\x03")
    refuse_compressed("audio/wav", b"RIFF\x00\x00\x00\x00WAVE")  # fine


async def _events(raw: bytes) -> list:
    reader = asyncio.StreamReader(limit=16 * 1024)
    reader.feed_data(raw)
    reader.feed_eof()
    out = []
    while True:
        event = await read_event(reader)
        if event is None:
            return out
        out.append(event)


async def test_events_are_read_with_their_data_and_payload():
    raw = encode_event("audio-chunk", {"rate": 16000, "width": 2, "channels": 1}, b"\x01\x02") + encode_event("describe")
    chunk, describe = await _events(raw)
    assert chunk.type == "audio-chunk" and chunk.data == {"rate": 16000, "width": 2, "channels": 1} and chunk.payload == b"\x01\x02"
    assert describe.type == "describe" and describe.data == {} and describe.payload is None
    header = json.loads(raw.split(b"\n", 1)[0])
    assert header["version"] == "1.11.0" and header["data_length"] > 0 and header["payload_length"] == 2
    # data inline in the header, merged with a segment
    inline = b'{"type": "transcribe", "data": {"language": "en", "name": "x"}, "data_length": 15}\n{"name": "big"}'
    (event,) = await _events(inline)
    assert event.data == {"language": "en", "name": "big"}


@pytest.mark.parametrize("raw,reason", [
    (b"x" * 20_000 + b"\n", "too long"),
    (b'{"type": "audio-chunk", "payload_length": 1000000000}\n', "above the limit"),
    (b'{"type": "info", "data_length": 70000}\n', "above the limit"),
    (b'{"type": "x", "data_length": "12"}\n', "non-negative integer"),
    (b'{"type": "x", "payload_length": -1}\n', "non-negative integer"),
    (b'{"type": "x", "data_length": true}\n', "non-negative integer"),
    (b"[1, 2]\n", "not a JSON object"),
    (b'{"type": 5}\n', "no valid type"),
    (b'{"type": "x", "data": [1]}\n', "not a JSON object"),
    (b"{nope\n", "not JSON"),
    (b"[" * 5000 + b"\n", "not JSON"),
    (b'{"type": "x", "data_length": 10}\n{"a": 1', "closed inside"),
    (b'{"type": "x", "data_length": 4}\n[12]', "not a JSON object"),
    (b"\n", "empty header"),
    (b'{"type": "x"', "closed inside a header"),
])
async def test_a_malformed_event_is_refused_without_an_unbounded_read(raw, reason):
    with pytest.raises(MalformedEvent, match=reason):
        await _events(raw)


def test_streamed_text_is_cut_into_sentences():
    buffer = SentenceBuffer(max_chars=80, min_chars=20)
    assert buffer.add("Hi. ") == []  # too short to speak alone
    assert buffer.add("The lamp in the kitchen is on now. And the") == ["Hi. The lamp in the kitchen is on now."]
    assert buffer.add(" door is locked!\nAnything else?") == ["And the door is locked!"]
    assert buffer.flush() == ["Anything else?"]
    long = SentenceBuffer(max_chars=30)
    pieces = long.add("word " * 20)
    assert pieces and all(len(p) <= 30 for p in pieces)
    assert all(len(p) <= 30 for p in long.flush())
    assert SentenceBuffer(max_chars=10).flush() == []


def test_voice_languages_and_transcription_languages():
    assert voice_languages("en_US-lessac-medium", ["sv"]) == ["en_US"]
    assert voice_languages("de_DE-thorsten-high", ["en"]) == ["de_DE"]
    assert voice_languages("kokoro", ["en", "sv"]) == ["en", "sv"]
    assert transcription_language("en-US") == "en" and transcription_language("sv_SE") == "sv" and transcription_language("yue") == "yue"
    assert transcription_language(None) is None and transcription_language("") is None
