"""Decoding and gapless streaming.

A Segment is one track's audio in one output format. A Program walks a queue
and yields segments back to back with no silence inserted between them, which
is what makes playback gapless. Consumers (zones) decide what to do when the
format changes between tracks (the Windows agent reopens its device; AirPlay
never sees a change because it always receives 44.1/16).

Modes:
  native  - bit-perfect: PCM at the file's own rate and depth, DSD as DoP
  airplay - 44.1 kHz / 16-bit stereo, the most AirPlay can carry
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator, Callable

from . import config, dsd

log = logging.getLogger("tonearm.stream")

CHUNK_SECONDS = 0.1


@dataclass
class Format:
    kind: str            # 'pcm' or 'dop'
    rate: int
    channels: int
    sample_fmt: str      # 's16le' or 's32le' (left-justified)
    bits: int            # valid bits in the container (16, 24, 32)

    @property
    def frame_bytes(self) -> int:
        return self.channels * (2 if self.sample_fmt == "s16le" else 4)

    def same_as(self, other: "Format | None") -> bool:
        return other is not None and (self.kind, self.rate, self.channels, self.sample_fmt) == \
            (other.kind, other.rate, other.channels, other.sample_fmt)

    def to_dict(self):
        return {"kind": self.kind, "rate": self.rate, "channels": self.channels,
                "sample_fmt": self.sample_fmt, "bits": self.bits}


@dataclass
class SignalPath:
    """What happens to the audio between file and endpoint, for the UI."""
    source: str
    steps: list[str] = field(default_factory=list)
    output: str = ""
    quality: str = "bit-perfect"   # 'bit-perfect' | 'lossless' | 'converted'

    def to_dict(self):
        return {"source": self.source, "steps": self.steps, "output": self.output,
                "quality": self.quality}


def _rate_s(r: int) -> str:
    return f"{r / 1000:g} kHz"


def plan(track: dict, mode: str) -> tuple[Format, SignalPath]:
    """Decide output format and describe the signal path for one track."""
    label = track.get("format") or ""
    ch = track.get("channels") or 2
    sp = SignalPath(source=f"{label} · {Path(track['path']).suffix[1:].upper()}")
    if mode == "airplay":
        fmt = Format("pcm", 44100, 2, "s16le", 16)
        if track["is_dsd"]:
            sp.steps.append(f"DSD{round(track['sample_rate'] / 44100)} → PCM conversion")
        elif (track.get("sample_rate") or 44100) != 44100:
            sp.steps.append(f"Resample {_rate_s(track['sample_rate'])} → 44.1 kHz ({config.resampler_name()})")
        if (track.get("bit_depth") or 16) > 16 and not track["is_dsd"]:
            sp.steps.append(f"{track['bit_depth']}-bit → 16-bit (TPDF dither)")
        if ch != 2:
            sp.steps.append(f"{ch}ch → stereo downmix")
        sp.output = "AirPlay · ALAC 16/44.1"
        lossy = track.get("codec") in ("MP3", "AAC", "Vorbis", "Opus")
        sp.quality = "lossless" if not sp.steps else "converted"
        if lossy:
            sp.quality = "converted" if sp.steps else "lossless"
        return fmt, sp

    # native
    if track["is_dsd"]:
        if track.get("codec") == "DST":
            rate = 176400 if track["sample_rate"] <= 2822400 else 352800
            sp.steps.append("DST decompression → PCM (no raw DSD available)")
            sp.output = f"PCM 24/{rate / 1000:g}"
            sp.quality = "converted"
            return Format("pcm", rate, ch, "s32le", 24), sp
        fmt = Format("dop", track["sample_rate"] // 16, ch, "s32le", 24)
        sp.steps.append("DoP packing (DSD bits untouched)")
        sp.output = f"DoP · native DSD{round(track['sample_rate'] / 44100)}"
        return fmt, sp
    bits = track.get("bit_depth") or 16
    rate = track.get("sample_rate") or 44100
    if bits <= 16:
        fmt = Format("pcm", rate, ch, "s16le", 16)
    else:
        fmt = Format("pcm", rate, ch, "s32le", min(bits, 32))
    sp.steps.append("Decode (lossless, no processing)")
    sp.output = f"PCM {fmt.bits}/{rate / 1000:g}"
    if track.get("codec") in ("MP3", "AAC", "Vorbis", "Opus"):
        sp.quality = "lossless"  # lossy file, delivered without further change
    return fmt, sp


async def _ffmpeg_pcm(path: str, fmt: Format, start: float, mode: str) -> AsyncIterator[bytes]:
    args = [config.FFMPEG, "-nostdin", "-v", "error"]
    if start > 0:
        args += ["-ss", f"{start:.3f}"]
    args += ["-i", path, "-map", "0:a:0"]
    afilter = []
    if mode == "airplay":
        afilter.append(config.resample_filter(44100, dither=True))
        args += ["-ac", "2"]
    args += ["-af", ",".join(afilter)] if afilter else []
    codec = "pcm_s16le" if fmt.sample_fmt == "s16le" else "pcm_s32le"
    args += ["-ar", str(fmt.rate), "-c:a", codec, "-f", fmt.sample_fmt, "-"]
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    chunk = max(4096, int(fmt.rate * CHUNK_SECONDS) * fmt.frame_bytes)
    try:
        carry = b""
        while True:
            data = await proc.stdout.read(chunk)
            if not data:
                break
            data = carry + data
            cut = len(data) - (len(data) % fmt.frame_bytes)
            carry = data[cut:]
            if cut:
                yield data[:cut]
        await proc.wait()
        if proc.returncode not in (0, None):
            err = (await proc.stderr.read()).decode(errors="ignore")[-300:]
            log.warning("ffmpeg %s exited %s: %s", path, proc.returncode, err)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def _dop(path: str, fmt: Format, start: float, encoder: dsd.DopEncoder) -> AsyncIterator[bytes]:
    info = await asyncio.to_thread(dsd.probe, Path(path))
    reader = dsd.DsdReader(info, start)
    per_chunk = max(2, int(info.rate / 8 * CHUNK_SECONDS) & ~1)
    try:
        while True:
            block = await asyncio.to_thread(reader.read, per_chunk)
            if block is None:
                break
            out = encoder.encode(block)
            if out:
                yield out
        tail = encoder.flush()
        if tail:
            yield tail
    finally:
        reader.close()


@dataclass
class Segment:
    index: int              # queue index
    track: dict
    fmt: Format
    path: SignalPath
    start: float            # seconds into the track this segment begins at
    chunks: AsyncIterator[bytes]


class Program:
    """Gapless producer over a zone's queue.

    get_track(i) returns the track dict at queue index i, or None at the end;
    it is called lazily so queue edits made during playback are honoured.
    """

    def __init__(self, get_track: Callable[[int], dict | None], mode: str,
                 index: int = 0, start: float = 0.0):
        self.get_track = get_track
        self.mode = mode
        self.index = index
        self.start = start
        self.encoder = dsd.DopEncoder()   # shared: DoP marker phase continues across tracks

    async def segments(self) -> AsyncIterator[Segment]:
        i, start = self.index, self.start
        while True:
            track = self.get_track(i)
            if track is None:
                return
            fmt, sp = plan(track, self.mode)
            if fmt.kind == "dop":
                chunks = _dop(track["path"], fmt, start, self.encoder)
            else:
                chunks = _ffmpeg_pcm(track["path"], fmt, start, self.mode)
            yield Segment(i, track, fmt, sp, start, chunks)
            i, start = i + 1, 0.0
