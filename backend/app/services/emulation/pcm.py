"""Raw PCM conversion without dependencies: sample width, channel count and sample rate.

The Wyoming emulation needs it when a streamed reply changes format halfway (a later sentence fell back to a server
with another sample rate): Home Assistant reads the format of the first `audio-start` only, so every later sentence
is converted to it. Linear interpolation is speech quality, not hi-fi; it keeps its position and the last frame across
chunks, so converting a stream piece by piece gives the same samples as converting it whole. Pure Python: callers on
the event loop run `convert` in a thread.
"""
from __future__ import annotations

import sys
from array import array
from dataclasses import dataclass


class ConversionImpossible(ValueError):
    """A format this converter cannot read or write."""


@dataclass(frozen=True)
class PcmFormat:
    rate: int
    width: int
    channels: int

    @property
    def frame_bytes(self) -> int:
        return self.width * self.channels

    def valid(self) -> bool:
        return 8000 <= self.rate <= 192000 and 1 <= self.width <= 4 and 1 <= self.channels <= 8

    def as_dict(self) -> dict[str, int]:
        return {"rate": self.rate, "width": self.width, "channels": self.channels}


_TYPECODES = {2: "h", 4: "i"}


def decode(data: bytes, width: int) -> list[int]:
    """Little-endian signed samples (8-bit WAV / Wyoming audio is unsigned, centred on 128)."""
    if width == 1:
        return [b - 128 for b in data]
    if width == 3:
        return [int.from_bytes(data[i:i + 3], "little", signed=True) for i in range(0, len(data) - len(data) % 3, 3)]
    samples = array(_TYPECODES[width])
    samples.frombytes(data[: len(data) - len(data) % width])
    if sys.byteorder == "big":  # pragma: no cover - every supported platform is little-endian
        samples.byteswap()
    return samples.tolist()


def encode(samples: list[int], width: int) -> bytes:
    if width == 1:
        return bytes(s + 128 for s in samples)
    if width == 3:
        return b"".join(s.to_bytes(3, "little", signed=True) for s in samples)
    out = array(_TYPECODES[width], samples)
    if sys.byteorder == "big":  # pragma: no cover
        out.byteswap()
    return out.tobytes()


def rescale(samples: list[int], src_width: int, dst_width: int) -> list[int]:
    shift = 8 * (dst_width - src_width)
    if shift > 0:
        return [s << shift for s in samples]
    if shift < 0:
        return [s >> -shift for s in samples]
    return samples


def float32_to_s16(data: bytes) -> bytes:
    """IEEE float samples (-1.0 .. 1.0, a WAV with format 3) as 16-bit integers. Out of range is clamped (infinity
    too) before converting, and NaN is silence: a broken sample never stops the speech."""
    samples = array("f")
    samples.frombytes(data[: len(data) - len(data) % 4])
    if sys.byteorder == "big":  # pragma: no cover
        samples.byteswap()
    return encode([0 if v != v else int(round(max(-1.0, min(1.0, v)) * 32767.0)) for v in samples], 2)


class PcmConverter:
    """Converts a stream of `src` PCM to `dst`, chunk by chunk; `flush()` returns what the last chunk left over."""

    def __init__(self, src: PcmFormat, dst: PcmFormat):
        if not src.valid() or not dst.valid():
            raise ConversionImpossible(f"cannot convert {src.as_dict()} to {dst.as_dict()}")
        self.src = src
        self.dst = dst
        # Exact positions (integers, no drifting float): output frame k lies at input frame k * src.rate / dst.rate.
        self.emitted = 0  # output frames so far
        self.base = 0  # input frame number of the first frame in the buffer (`previous` once there is one)
        self.previous: list[int] | None = None  # the last input frame of the previous chunk (per channel)
        self.leftover = b""

    def _frames(self, data: bytes) -> list[list[int]]:
        samples = rescale(decode(data, self.src.width), self.src.width, self.dst.width)
        n = self.src.channels
        frames = [samples[i:i + n] for i in range(0, len(samples) - len(samples) % n, n)]
        if n == self.dst.channels:
            return frames
        mono = [[sum(frame) // n] for frame in frames] if n > 1 else frames
        if self.dst.channels == 1:
            return mono
        return [frame * self.dst.channels for frame in mono]

    def convert(self, data: bytes) -> bytes:
        data = self.leftover + data
        whole = len(data) - len(data) % self.src.frame_bytes
        self.leftover = data[whole:]
        frames = self._frames(data[:whole])
        if not frames:
            return b""
        if self.src.rate == self.dst.rate:
            out = frames
        else:
            out = self._resample(frames)
        return encode([s for frame in out for s in frame], self.dst.width)

    def _resample(self, frames: list[list[int]]) -> list[list[int]]:
        buffer = ([self.previous] if self.previous is not None else []) + frames
        last = len(buffer) - 1
        src, dst = self.src.rate, self.dst.rate
        channels = range(self.dst.channels)
        out: list[list[int]] = []
        while True:
            position = self.emitted * src
            i = position // dst - self.base
            if i >= last:
                break
            fraction = (position % dst) / dst
            a, b = buffer[i], buffer[i + 1]
            out.append([int(round(a[c] + (b[c] - a[c]) * fraction)) for c in channels])
            self.emitted += 1
        self.base += last
        self.previous = buffer[last]
        return out

    def flush(self) -> bytes:
        """The last input frame, when the next output frame falls exactly on it."""
        if self.src.rate == self.dst.rate or self.previous is None:
            return b""
        position = self.emitted * self.src.rate
        if position % self.dst.rate or position // self.dst.rate != self.base:
            return b""
        frame, self.previous = self.previous, None
        self.emitted += 1
        return encode(frame, self.dst.width)
