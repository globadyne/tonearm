"""Decoding and gapless streaming.

A Segment is one track's audio in one output format. A Program walks a queue
and yields segments back to back with no silence inserted between them, which
is what makes playback gapless. Consumers (zones) decide what to do when the
format changes between tracks (the Windows agent reopens its device; AirPlay
never sees a change because it always receives 44.1/16).

Modes:
  native  - bit-perfect: PCM at the file's own rate and depth, DSD as native
            DSD where the endpoint supports it, otherwise DoP
  airplay - 44.1 kHz / 16-bit stereo, the most AirPlay can carry
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator, Callable

from . import config, dsd
from . import dsp as dspmod

log = logging.getLogger("tonearm.stream")

CHUNK_SECONDS = 0.1
SAMPLE_WIDTH = {"s16le": 2, "s32le": 4, "u8": 1}


@dataclass
class Format:
    kind: str            # 'pcm', 'dop' or 'dsd' (raw native DSD)
    rate: int            # frames per second; for 'dsd' a frame is one byte (8 DSD bits) per channel
    channels: int
    sample_fmt: str      # 's16le', 's32le' (left-justified) or 'u8' (DSD bytes, MSB first)
    bits: int            # valid bits in the container (16, 24, 32; 1 for DSD)

    @property
    def frame_bytes(self) -> int:
        return self.channels * SAMPLE_WIDTH[self.sample_fmt]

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


STANDARD_RATES = (44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000, 705600, 768000)


def best_rate(rates, limit: int, family: int = 44100) -> int | None:
    """Highest supported rate not above limit, preferring the source's rate family
    (44.1k multiples for 44.1k/DSD material) so any conversion is an integer ratio."""
    fam = [r for r in rates if r % family == 0 and r <= limit]
    if fam:
        return max(fam)
    other = [r for r in rates if r <= limit]
    return max(other) if other else (min(rates) if rates else None)


def plan(track: dict, mode: str, rates: set | None = None,
         dsd_rates: set | None = None) -> tuple[Format, SignalPath]:
    """Decide output format and describe the signal path for one track.

    rates: sample rates the endpoint device accepts (None = assume anything).
    dsd_rates: DSD rates (Hz) the device plays natively (ASIO DSD mode); these
    are preferred over DoP because they need no PCM rate at all (DSD512 as DoP
    would need 1.4 MHz PCM, which no DAC takes).
    When the untouched format isn't accepted, convert to the best one that is
    and say so in the signal path, rather than failing."""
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

    # native: players open the DAC as stereo. Mono goes to both channels (samples
    # unchanged); multichannel is folded down (a 2-channel DAC can't open 6).
    if ch == 1 and not track["is_dsd"]:
        sp.steps.append("Mono → both channels (samples unchanged)")
        ch = 2
    elif ch > 2:
        sp.steps.append(f"{ch}ch → stereo downmix")
        if track["is_dsd"]:
            rate = 176400 if track["sample_rate"] <= 2822400 else 352800
            if rates and rate not in rates:
                rate = best_rate(rates, rate)
            sp.steps.insert(0, "Multichannel DSD → PCM (DSD can't be downmixed as DSD)")
            sp.output = f"PCM 24/{rate / 1000:g}"
            sp.quality = "converted"
            return Format("pcm", rate, 2, "s32le", 24), sp
        ch = 2
    if track["is_dsd"]:
        if track.get("codec") == "DST":
            rate = 176400 if track["sample_rate"] <= 2822400 else 352800
            if rates and rate not in rates:
                rate = best_rate(rates, rate)
            sp.steps.append("DST decompression → PCM (no raw DSD available)")
            sp.output = f"PCM 24/{rate / 1000:g}"
            sp.quality = "converted"
            return Format("pcm", rate, ch, "s32le", 24), sp
        dop_rate = track["sample_rate"] // 16
        mult = round(track["sample_rate"] / 44100)
        if dsd_rates and track["sample_rate"] in dsd_rates:
            sp.steps.append("Native DSD (DSD bits untouched)")
            sp.output = f"Native DSD{mult} · ASIO"
            return Format("dsd", track["sample_rate"] // 8, ch, "u8", 1), sp
        if rates and dop_rate not in rates:
            target = best_rate(rates, track["sample_rate"] // 8)
            sp.steps.append(f"DSD{mult} → PCM {target / 1000:g} kHz ({config.resampler_name()}): "
                            f"the device doesn't accept DoP at {dop_rate / 1000:g} kHz")
            sp.output = f"PCM 24/{target / 1000:g}"
            sp.quality = "converted"
            return Format("pcm", target, ch, "s32le", 24), sp
        if dsd_rates and dop_rate > 384000 and (not rates or dop_rate not in rates):
            sp.steps.append(f"(native DSD{mult} isn't offered by this driver)")
        fmt = Format("dop", dop_rate, ch, "s32le", 24)
        sp.steps.append("DoP packing (DSD bits untouched)")
        sp.output = f"DoP · native DSD{mult}"
        return fmt, sp
    bits = track.get("bit_depth") or 16
    rate = track.get("sample_rate") or 44100
    if rates and rate not in rates:
        target = best_rate(rates, rate, 44100 if rate % 44100 == 0 else 48000)
        sp.steps.append(f"Resample {_rate_s(rate)} → {_rate_s(target)} ({config.resampler_name()}): "
                        f"the device doesn't accept {_rate_s(rate)}")
        sp.output = f"PCM 24/{target / 1000:g}"
        sp.quality = "converted"
        return Format("pcm", target, ch, "s32le", 24), sp
    if bits <= 16:
        fmt = Format("pcm", rate, ch, "s16le", 16)
    else:
        fmt = Format("pcm", rate, ch, "s32le", min(bits, 32))
    if any("downmix" in x for x in sp.steps):
        sp.quality = "converted"
    sp.steps.append("Decode (lossless, no processing)")
    sp.output = f"PCM {fmt.bits}/{rate / 1000:g}"
    if track.get("codec") in ("MP3", "AAC", "Vorbis", "Opus"):
        sp.quality = "lossless"  # lossy file, delivered without further change
    return fmt, sp


def mono_to_stereo(src_ch, out_ch) -> str | None:
    """ffmpeg's own mono->stereo lowers the level 3 dB; this copies the samples as they are."""
    return "pan=stereo|c0=c0|c1=c0" if src_ch == 1 and out_ch == 2 else None


async def _ffmpeg_pcm(path: str, fmt: Format, start: float, mode: str, convert: bool = False,
                      src_ch: int | None = None, src_rate: int | None = None) -> AsyncIterator[bytes]:
    args = [config.FFMPEG, "-nostdin", "-v", "error"]
    if start > 0:
        args += ["-ss", f"{start:.3f}"]
    args += ["-i", path, "-map", "0:a:0"]
    afilter = []
    if mode == "airplay":
        afilter.append(config.resample_filter(44100, dither=True) if src_rate == 44100
                       else config.convert_filter(44100, dither=True))
        args += ["-ac", "2"]
    else:
        if mono_to_stereo(src_ch, fmt.channels):
            afilter.append(mono_to_stereo(src_ch, fmt.channels))
        if convert:
            afilter.append(config.convert_filter(fmt.rate))
    args += ["-af", ",".join(afilter)] if afilter else []
    codec = "pcm_s16le" if fmt.sample_fmt == "s16le" else "pcm_s32le"
    if mode != "airplay":
        args += ["-ac", str(fmt.channels)]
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


async def _dsd_raw(path: str, start: float) -> AsyncIterator[bytes]:
    """Native DSD: interleaved bytes, one per channel per frame, MSB first."""
    info = await asyncio.to_thread(dsd.probe, Path(path))
    reader = dsd.DsdReader(info, start)
    per_chunk = max(1, int(info.rate / 8 * CHUNK_SECONDS))
    try:
        while True:
            block = await asyncio.to_thread(reader.read, per_chunk)
            if block is None or not len(block):
                break
            yield block.astype("u1", copy=False).tobytes()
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


def plan_upsample(track: dict, s: dict | None, dsd_rates: set | None):
    """Format and signal path when the zone upsamples this track to DSD, else None."""
    if not s or not s.get("enabled") or not dspmod.engine_path():
        return None
    target = dspmod.DSD_RATES.get(s["dsd"])
    if not target or not dsd_rates or target not in dsd_rates:
        return None
    rate = track.get("sample_rate") or 0
    if track.get("is_dsd") or not rate or rate > 705600:
        return None          # DSD files play natively (bit-perfect)
    ch = track.get("channels") or 2
    fname, mname = dspmod.describe(s)
    sp = SignalPath(source=f"{track.get('format') or ''} · {Path(track['path']).suffix[1:].upper()}")
    sp.steps = ["Decode to 64-bit float",
                f"Upsample {rate / 1000:g} kHz → {s['dsd']}: {fname}",
                f"Delta-sigma modulator: {mname}"]
    if s.get("gain_db"):
        sp.steps.append(f"Headroom {s['gain_db']:g} dB")
    sp.output = f"Native {s['dsd']} · upsampled"
    sp.quality = "upsampled"
    return Format("dsd", target // 8, ch, "u8", 1), sp


class Program:
    """Gapless producer over a zone's queue.

    get_track(i) returns the track dict at queue index i, or None at the end;
    it is called lazily so queue edits made during playback are honoured.
    """

    def __init__(self, get_track: Callable[[int], dict | None], mode: str,
                 index: int = 0, start: float = 0.0, rates: set | None = None,
                 dsd_rates: set | None = None, upsample: dict | None = None, eq: str | None = None,
                 eq_label: str = ""):
        self.get_track = get_track
        self.mode = mode
        self.index = index
        self.start = start
        self.encoder = dsd.DopEncoder()   # shared: DoP marker phase continues across tracks
        self.rates = rates
        self.dsd_rates = dsd_rates
        self.upsample = upsample
        self.eq = eq                  # the zone's EQ config for the engine, or None
        self.eq_label = eq_label
        self.engine: dspmod.Engine | None = None

    def _route(self, track):
        """How a track goes through the engine: (key, fmt, signal path), or None when it
        doesn't (bit-perfect, native DSD, DoP). Tracks with the same key share one
        engine, so their joins stay gapless."""
        if track is None:
            return None
        ch = track.get("channels") or 2
        up = plan_upsample(track, self.upsample, self.dsd_rates)
        if up:
            fmt, sp = up
            if self.eq:
                sp.steps.insert(1, f"EQ: {self.eq_label}")
            return ("dsd", track.get("sample_rate"), ch), fmt, sp
        if not self.eq or self.mode != "native" or not dspmod.engine_path():
            return None
        fmt, sp = plan(track, self.mode, self.rates, self.dsd_rates)
        if fmt.kind != "pcm":
            return None
        sp.steps = [s for s in sp.steps if "bit-perfect" not in s.lower()]
        sp.steps.append(f"EQ in 64-bit float: {self.eq_label}")
        if fmt.sample_fmt == "s16le":
            sp.steps.append("TPDF dither to 16 bit")
        sp.quality = "eq"
        return ("pcm", fmt.rate, fmt.channels, fmt.sample_fmt), fmt, sp

    def _up_key(self, track):
        r = self._route(track)
        return r[0] if r else None

    async def _start_engine(self, i: int, start: float, track: dict):
        if self.engine:
            await self.engine.close()
        key = self._up_key(track)
        if key[0] == "dsd":
            eng = dspmod.Engine(key[1], key[2], self.upsample, eq=self.eq)
        else:
            eng = dspmod.Engine(key[1], key[2], None, eq=self.eq, pcm=key[3])
        await eng.start()
        eng.tracks = {}

        async def writer():
            j, st = i, start
            try:
                while True:
                    t = self.get_track(j)
                    if self._up_key(t) != key:
                        break
                    rec = {"track_id": t["id"], "frames": 0, "done": asyncio.Event(), "progress": asyncio.Event()}
                    eng.tracks[j] = rec
                    before = eng.frames_in

                    feed = asyncio.create_task(eng.feed(t["path"], st, t.get("sample_rate"), t.get("channels")))
                    try:
                        while not feed.done():
                            await asyncio.sleep(0.05)
                            rec["frames"] = eng.frames_in - before
                            rec["progress"].set()
                        await feed
                    finally:
                        if not feed.done():
                            feed.cancel()
                    rec["frames"] = eng.frames_in - before
                    rec["done"].set()
                    rec["progress"].set()
                    j, st = j + 1, 0.0
                eng.proc.stdin.close()      # engine pads and flushes the end
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("upsampler input failed: %s", e)
                try:
                    eng.proc.stdin.close()
                except Exception:
                    pass
        eng.writer = asyncio.create_task(writer())
        self.engine = eng

    async def _engine_chunks(self, eng, j: int):
        """DSD for queue index j: exactly the bytes its own samples produced."""
        while j not in eng.tracks:
            await asyncio.sleep(0.01)
        rec = eng.tracks[j]
        claimed = 0
        while True:
            done = rec["done"].is_set()
            avail = rec["frames"] - claimed
            if avail > 0:
                n = eng.claim(avail)
                claimed += avail
                async for chunk in eng.read(n):
                    yield chunk
            elif done:
                return
            else:
                rec["progress"].clear()
                await rec["progress"].wait()

    async def close(self):
        if self.engine:
            await self.engine.close()
            self.engine = None

    async def segments(self) -> AsyncIterator[Segment]:
        i, start = self.index, self.start
        try:
            async for seg in self._segments(i, start):
                yield seg
        finally:
            await self.close()

    async def _segments(self, i, start) -> AsyncIterator[Segment]:
        while True:
            track = self.get_track(i)
            if track is None:
                return
            up = self._route(track)
            if up:
                _, fmt, sp = up
                ready = getattr(self.engine, "tracks", {}).get(i) if self.engine else None
                # the queue can change while the engine works ahead: never use another track's audio
                if not ready or ready["track_id"] != track["id"]:
                    await self._start_engine(i, start, track)
                yield Segment(i, track, fmt, sp, start, self._engine_chunks(self.engine, i))
                i, start = i + 1, 0.0
                continue
            fmt, sp = plan(track, self.mode, self.rates, self.dsd_rates)
            if fmt.kind == "dsd":
                chunks = _dsd_raw(track["path"], start)
            elif fmt.kind == "dop":
                chunks = _dop(track["path"], fmt, start, self.encoder)
            else:
                chunks = _ffmpeg_pcm(track["path"], fmt, start, self.mode,
                                     convert=self.mode == "native" and sp.quality == "converted",
                                     src_ch=track.get("channels"), src_rate=track.get("sample_rate"))
            yield Segment(i, track, fmt, sp, start, chunks)
            i, start = i + 1, 0.0
