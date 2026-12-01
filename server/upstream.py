"""Upsampled DSD for network renderers (the Eversolo), as one DFF file per track.

A renderer plays a list of files, so each track becomes its own file, generated
on the fly by tonearm-dsp when the renderer asks for it:

    GET /up/{track}.dff?z={zone}&q={queue index}

DFF (DSDIFF) carries the engine's output as it is: one byte per channel per
frame, interleaved, most significant bit first. Its header states the exact
length, which is known in advance from the source's sample count, so the
renderer gets a normal file with a Content-Length and can ask for byte ranges
(seeking): a range starts a new engine at that point in the track.

Gapless albums: filters reach a little before and after every sample, so a track
cut out of a continuous performance must see its neighbours. When the previous
and next tracks are the adjacent tracks of the same album at the same rate, the
engine is fed the end of the previous one and the start of the next one, and
their output is trimmed away; joined end to end, the tracks then match one
continuous run through the album. Elsewhere silence is used.
"""
from __future__ import annotations

import asyncio
import math
import logging
import struct

from . import config
from . import dsp as dspmod

log = logging.getLogger("tonearm.upstream")

CONTEXT_S = 0.25          # neighbour audio fed before/after each track (longest filter is well under this)


def _ctx_frames(rate: int, grid: int) -> int:
    """About CONTEXT_S of audio, on the grid so it maps to whole DSD bytes."""
    return max(grid, int(rate * CONTEXT_S) // grid * grid)


def _frames_sync(path: str, rate: int) -> int:
    import mutagen
    f = mutagen.File(path)
    info = getattr(f, "info", None)
    if info is None:
        raise RuntimeError(f"can't read the length of {path}")
    n = getattr(info, "total_samples", None)          # FLAC states it exactly
    if n and getattr(info, "sample_rate", rate) == rate:
        return int(n)
    return round(info.length * rate)


async def exact_frames(path: str, rate: int) -> int:
    """The source's sample count (exact for FLAC, from the stated length otherwise)."""
    return await asyncio.to_thread(_frames_sync, path, rate)


def _grid(rate: int, dsd: int) -> int:
    """Smallest frame step that maps to a whole number of DSD bytes."""
    return rate // math.gcd(rate, dsd // 8)


def dff_header(dsd_rate: int, channels: int, data_bytes: int) -> bytes:
    """DSDIFF 1.5 header for uncompressed DSD, big-endian, chunk sizes even."""
    def chunk(cid: bytes, body: bytes) -> bytes:
        pad = b"\0" if len(body) % 2 else b""
        return cid + struct.pack(">Q", len(body)) + body + pad
    fver = chunk(b"FVER", struct.pack(">I", 0x01050000))
    ids = [b"SLFT", b"SRGT", b"C   ", b"LFE ", b"LS  ", b"RS  "][:channels] if channels <= 6 else \
        [b"C%03d" % i for i in range(channels)]
    name = b"not compressed"
    prop_body = (b"SND " + chunk(b"FS  ", struct.pack(">I", dsd_rate))
                 + chunk(b"CHNL", struct.pack(">H", channels) + b"".join(ids))
                 + chunk(b"CMPR", b"DSD " + bytes([len(name)]) + name + (b"\0" if (1 + len(name)) % 2 else b"")))
    prop = chunk(b"PROP", prop_body)
    dsd_hdr = b"DSD " + struct.pack(">Q", data_bytes)
    form_size = 4 + len(fver) + len(prop) + len(dsd_hdr) + data_bytes + (data_bytes % 2)
    return b"FRM8" + struct.pack(">Q", form_size) + b"DSD " + fver + prop + dsd_hdr


def wav_header(rate: int, channels: int, bits: int, data_bytes: int) -> bytes:
    """RIFF/WAVE header for integer PCM of exactly data_bytes."""
    block = channels * bits // 8
    fmt = struct.pack("<HHIIHH", 1, channels, rate, rate * block, block, bits)
    riff = 4 + (8 + len(fmt)) + (8 + data_bytes + data_bytes % 2)
    return (b"RIFF" + struct.pack("<I", riff) + b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt
            + b"data" + struct.pack("<I", data_bytes))


class Plan:
    """Everything needed to produce one track's file: sizes, neighbours, settings.

    kind "dff": upsampled to DSD (with the zone's EQ, if any).
    kind "wav": PCM at the track's own rate, 24-bit, through the zone's EQ."""

    def __init__(self, track, prev, nxt, s, frames, prev_frames, eq=None, kind="dff"):
        self.track, self.prev, self.next, self.s, self.eq, self.kind = track, prev, nxt, s, eq, kind
        self.rate = track["sample_rate"]
        self.ch = track.get("channels") or 2
        self.frames = frames
        self.prev_frames = prev_frames
        if kind == "dff":
            self.dsd = dspmod.DSD_RATES[s["dsd"]]
            self.num, self.den, self.unit = self.dsd, self.rate * 8, 1      # output frames per source frame
            self.grid = _grid(self.rate, self.dsd)
        else:
            self.dsd = 0
            self.num, self.den, self.unit = 1, 1, 3
            self.grid = 1
        self.frame_bytes = self.ch * self.unit
        self.ctx = _ctx_frames(self.rate, self.grid)
        self.data_bytes = self.out_frames(frames) * self.frame_bytes
        self.header = (dff_header(self.dsd, self.ch, self.data_bytes) if kind == "dff"
                       else wav_header(self.rate, self.ch, 24, self.data_bytes))
        self.size = len(self.header) + self.data_bytes + (self.data_bytes % 2)

    def out_frames(self, src_frames: int) -> int:
        return src_frames * self.num // self.den

    def engine(self):
        if self.kind == "dff":
            return dspmod.Engine(self.rate, self.ch, self.s, eq=self.eq)
        return dspmod.Engine(self.rate, self.ch, None, eq=self.eq, pcm="s24le")


def _adjacent(a: dict | None, b: dict | None) -> bool:
    """b follows a directly on the same album at the same rate (a gapless join)."""
    if not a or not b:
        return False
    if a.get("album_id") != b.get("album_id") or a.get("sample_rate") != b.get("sample_rate"):
        return False
    ka = ((a.get("disc_no") or 1), (a.get("track_no") or 0))
    kb = ((b.get("disc_no") or 1), (b.get("track_no") or 0))
    return kb == (ka[0], ka[1] + 1) or (kb[0] == ka[0] + 1 and kb[1] == 1)


async def plan(track: dict, prev: dict | None, nxt: dict | None, s: dict, eq: str | None = None,
               kind: str = "dff") -> Plan:
    frames = await exact_frames(track["path"], track["sample_rate"])
    prev = prev if _adjacent(prev, track) else None
    nxt = nxt if _adjacent(track, nxt) else None
    prev_frames = await exact_frames(prev["path"], prev["sample_rate"]) if prev else 0
    return Plan(track, prev, nxt, s, frames, prev_frames, eq, kind)


async def _decode(path: str, rate: int, ch: int, start: float | None = None, duration: float | None = None):
    args = [config.FFMPEG, "-nostdin", "-v", "error"]
    if start is not None:
        args += ["-ss", f"{start:.6f}"]
    args += ["-i", path]
    if duration is not None:
        args += ["-t", f"{duration:.6f}"]
    args += ["-map", "0:a:0", "-ac", str(ch), "-ar", str(rate), "-c:a", "pcm_f64le", "-f", "f64le", "-"]
    return await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)


async def _produce(p: Plan, start_byte: int = 0, end_byte: int | None = None):
    """Bytes start_byte..end_byte (inclusive) of the track's DFF file, made fresh."""
    end_byte = p.size - 1 if end_byte is None else min(end_byte, p.size - 1)
    pos = start_byte
    hdr = p.header
    if pos < len(hdr):
        piece = hdr[pos:end_byte + 1]
        yield piece
        pos += len(piece)
    if pos > end_byte:
        return
    data_off = pos - len(hdr)                       # byte offset into the interleaved audio data
    frame_bytes = p.frame_bytes
    want_from = data_off // frame_bytes             # output frame index
    # start the engine at a source frame (rounded down to the context grid) before that point
    grid = p.grid
    src_start = (want_from * p.den // p.num) // grid * grid
    skip_out = p.out_frames(src_start)              # output frames before the engine's first one
    pre = p.ctx
    frame = 8 * p.ch
    eng = p.engine()
    await eng.start()

    async def writer():
        w = eng.proc.stdin
        try:
            # context before: end of the previous track, or of this one before a seek point
            ctx_src, ctx_from = (None, 0)
            if src_start > 0:
                ctx_src, ctx_from = p.track, src_start - pre
            elif p.prev:
                ctx_src, ctx_from = p.prev, p.prev_frames - pre
            data = b""
            if ctx_src is not None:
                dec = await _decode(ctx_src["path"], p.rate, p.ch, start=max(0, ctx_from) / p.rate)
                need = pre * frame
                while len(data) < need:
                    chunk = await dec.stdout.read(need - len(data))
                    if not chunk:
                        break
                    data += chunk
                try:
                    dec.kill()
                except ProcessLookupError:
                    pass
                await dec.wait()
            data = b"\0" * (pre * frame - len(data)) + data         # pad at the front if short
            w.write(data)
            # the track itself (from the seek point), exactly p.frames - src_start frames
            left = (p.frames - src_start) * frame
            dec = await _decode(p.track["path"], p.rate, p.ch, start=src_start / p.rate if src_start else None)
            while left > 0:
                chunk = await dec.stdout.read(min(1 << 18, left))
                if not chunk:
                    break
                w.write(chunk)
                left -= len(chunk)
                await w.drain()
            try:
                dec.kill()
            except ProcessLookupError:
                pass
            await dec.wait()
            if left > 0:
                w.write(b"\0" * left)                                # shorter than stated: pad
            # context after: start of the next track
            data = b""
            if p.next:
                dec = await _decode(p.next["path"], p.rate, p.ch, duration=pre / p.rate + 0.01)
                need = pre * frame
                while len(data) < need:
                    chunk = await dec.stdout.read(need - len(data))
                    if not chunk:
                        break
                    data += chunk
                try:
                    dec.kill()
                except ProcessLookupError:
                    pass
                await dec.wait()
            w.write(data[:pre * frame] + b"\0" * (pre * frame - min(len(data), pre * frame)))
            await w.drain()
            w.close()
        except (BrokenPipeError, ConnectionResetError, asyncio.CancelledError):
            pass
        except Exception as e:
            log.warning("upsampled stream input failed: %s", e)
            try:
                w.close()
            except Exception:
                pass

    eng.writer = asyncio.create_task(writer())
    try:
        out = eng.proc.stdout
        # drop the engine's output for the context before the start point
        drop = p.out_frames(pre) * frame_bytes
        while drop > 0:
            b = await out.read(min(drop, 1 << 18))
            if not b:
                break
            drop -= len(b)
        # then from the start point: skip to the exact requested byte, stop at the end
        cur = skip_out * frame_bytes                # data offset of the next engine byte
        stop = min(end_byte + 1 - len(hdr), p.data_bytes)
        while cur < stop:
            b = await out.read(min(1 << 18, stop - cur))
            if not b:
                break
            lo = max(0, data_off - cur)
            if lo < len(b):
                yield b[lo:]
            cur += len(b)
        if cur < stop:                              # engine ended early: keep the promised length
            yield (b"\x69" if p.kind == "dff" else b"\0") * (stop - max(cur, data_off))
        if end_byte >= len(hdr) + p.data_bytes and p.data_bytes % 2:
            yield b"\0"
    finally:
        await eng.close()


MAX_SOURCE_RATE = 768000


def wanted(track: dict, s: dict) -> bool:
    """Should this track go to the renderer upsampled? (PCM only; DSD files stay native.)"""
    return bool(s.get("enabled")) and not track.get("is_dsd") and track.get("codec") != "DST" \
        and 0 < (track.get("sample_rate") or 0) <= MAX_SOURCE_RATE


def size_sync(track: dict, s: dict, kind: str = "dff") -> int:
    """The file's exact size, for the renderer's metadata (reads only the file header)."""
    frames = _frames_sync(track["path"], track["sample_rate"])
    return Plan(track, None, None, s, frames, 0, None, kind).size


# ---------------- consecutive ranges ----------------
# Many renderers read a file as a chain of byte ranges (0-1M, 1M-2M, ...). Restarting
# the engine for each would be wasteful, so a stream that's read to the end of a
# range is kept for a few seconds: a request starting exactly there continues it.
_cursors: dict[tuple, "Cursor"] = {}
IDLE_S = 20


class Cursor:
    def __init__(self, key, p: Plan, start: int):
        self.key, self.p, self.pos = key, p, start
        self.gen = _produce(p, start)
        self.left = b""
        self.busy = False
        self.reaper: asyncio.TimerHandle | None = None

    async def take(self, n: int):
        """Yield the next n bytes."""
        while n > 0:
            if not self.left:
                try:
                    self.left = await self.gen.__anext__()
                except StopAsyncIteration:
                    return
            piece, self.left = self.left[:n], self.left[n:]
            n -= len(piece)
            self.pos += len(piece)
            yield piece

    async def close(self):
        if _cursors.get(self.key) is self:
            del _cursors[self.key]
        await self.gen.aclose()


def _park(c: Cursor):
    old = _cursors.get(c.key)
    if old is not None and old is not c:
        asyncio.ensure_future(old.close())
    _cursors[c.key] = c
    loop = asyncio.get_running_loop()
    c.reaper = loop.call_later(IDLE_S, lambda: asyncio.ensure_future(c.close()) if not c.busy else None)


async def stream(p: Plan, start_byte: int = 0, end_byte: int | None = None, key=None):
    """Bytes start_byte..end_byte (inclusive) of the track's DFF, continuing an earlier
    request's stream when this one starts where it stopped."""
    end_byte = p.size - 1 if end_byte is None else min(end_byte, p.size - 1)
    key = (key, p.size)
    c = _cursors.get(key)
    if c is not None and c.pos == start_byte and not c.busy:
        if c.reaper:
            c.reaper.cancel()
    else:
        c = Cursor(key, p, start_byte)
    c.busy = True
    done = False
    try:
        async for piece in c.take(end_byte + 1 - start_byte):
            yield piece
        done = True
    finally:
        c.busy = False
        if done and c.pos < p.size:
            _park(c)                    # the renderer will likely ask for the next range
        else:
            await c.close()
