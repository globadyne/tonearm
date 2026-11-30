"""Raw DSD reading (DSF and DSDIFF) and DoP (DSD over PCM) encoding.

DSD data is handed around as a uint8 array shaped (bytes_per_channel, channels),
with bits in time order MSB-first, i.e. the DSDIFF convention. DSF files store
bits LSB-first, so their bytes are bit-reversed on read.

DoP (v1.1): each PCM frame carries 16 DSD bits per channel in a 24-bit sample
whose top byte is a marker alternating 0x05 / 0xFA between frames. A DAC that
detects the markers plays the DSD bits natively; the bits are never altered.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np

# Byte bit-reversal table (LSB-first -> MSB-first)
_REV = np.array([int(f"{i:08b}"[::-1], 2) for i in range(256)], dtype=np.uint8)

DOP_MARKERS = (0x05, 0xFA)


@dataclass
class DsdInfo:
    path: Path
    container: str          # 'dsf' or 'dff'
    rate: int               # DSD bit rate per channel, e.g. 2822400
    channels: int
    total_bits: int         # valid DSD bits per channel
    data_offset: int
    data_size: int
    block_size: int = 0     # DSF only
    compressed: bool = False  # DST in DSDIFF

    @property
    def total_bytes(self) -> int:
        return self.total_bits // 8

    @property
    def duration(self) -> float:
        return self.total_bits / self.rate

    @property
    def dop_rate(self) -> int:
        return self.rate // 16

    @property
    def multiple(self) -> int:
        return round(self.rate / 44100)


def probe(path: Path) -> DsdInfo:
    path = Path(path)
    with open(path, "rb") as f:
        magic = f.read(4)
        if magic == b"DSD ":
            return _probe_dsf(path, f)
        if magic == b"FRM8":
            return _probe_dff(path, f)
    raise ValueError(f"not a DSD file: {path}")


def _probe_dsf(path, f) -> DsdInfo:
    f.seek(28)
    fmt_id, fmt_size = struct.unpack("<4sQ", f.read(12))
    if fmt_id != b"fmt ":
        raise ValueError("DSF: missing fmt chunk")
    (_ver, _fid, _ctype, channels, rate, bits, sample_count, block, _r) = struct.unpack(
        "<IIIIIIQII", f.read(40))
    f.seek(28 + fmt_size)
    data_id, data_size = struct.unpack("<4sQ", f.read(12))
    if data_id != b"data":
        raise ValueError("DSF: missing data chunk")
    if bits != 1:
        # bits==8 (MSB-first) is legal but essentially never used; handle anyway
        pass
    info = DsdInfo(path, "dsf", rate, channels, sample_count,
                   28 + fmt_size + 12, data_size - 12, block)
    info._lsb_first = bits == 1  # type: ignore[attr-defined]
    return info


def _probe_dff(path, f) -> DsdInfo:
    f.seek(0)
    _id, _size, form = struct.unpack(">4sQ4s", f.read(16))
    if form != b"DSD ":
        raise ValueError("DFF: bad form type")
    rate = channels = 0
    compressed = False
    end = 16 + _size - 4
    pos = 16
    while pos < end:
        f.seek(pos)
        hdr = f.read(12)
        if len(hdr) < 12:
            break
        cid, csize = struct.unpack(">4sQ", hdr)
        body = pos + 12
        if cid == b"PROP":
            p = body + 4  # skip 'SND '
            pend = body + csize
            while p < pend:
                f.seek(p)
                sid, ssize = struct.unpack(">4sQ", f.read(12))
                if sid == b"FS  ":
                    rate = struct.unpack(">I", f.read(4))[0]
                elif sid == b"CHNL":
                    channels = struct.unpack(">H", f.read(2))[0]
                elif sid == b"CMPR":
                    compressed = f.read(4) != b"DSD "
                p += 12 + ssize + (ssize & 1)
        elif cid in (b"DSD ", b"DST "):
            if cid == b"DST ":
                compressed = True
            total_bits = (csize // max(channels, 1)) * 8
            return DsdInfo(path, "dff", rate, channels, total_bits, body, csize,
                           compressed=compressed)
        pos = body + csize + (csize & 1)
    raise ValueError("DFF: no sound data chunk")


class DsdReader:
    """Sequential reader returning (n_bytes_per_channel, channels) MSB-first arrays."""

    def __init__(self, info: DsdInfo, start_seconds: float = 0.0):
        if info.compressed:
            raise ValueError("DST-compressed DSDIFF cannot be read raw")
        self.info = info
        self.f = open(info.path, "rb")
        # byte position per channel; keep it even so DoP frames stay aligned
        start = int(start_seconds * info.rate / 8) & ~1
        self.pos = min(start, info.total_bytes)

    def close(self):
        self.f.close()

    def read(self, n_bytes: int) -> np.ndarray | None:
        """Read up to n_bytes per channel. Returns None at end of track."""
        info = self.info
        n = min(n_bytes, info.total_bytes - self.pos)
        if n <= 0:
            return None
        if info.container == "dff":
            ch = info.channels
            self.f.seek(info.data_offset + self.pos * ch)
            raw = self.f.read(n * ch)
            n = len(raw) // ch
            if n == 0:
                return None
            out = np.frombuffer(raw[: n * ch], dtype=np.uint8).reshape(n, ch)
        else:
            out = self._read_dsf(n)
        self.pos += len(out)
        return out

    def _read_dsf(self, n: int) -> np.ndarray:
        info = self.info
        bs, ch = info.block_size, info.channels
        out = np.empty((n, ch), dtype=np.uint8)
        done = 0
        while done < n:
            p = self.pos + done
            blk, off = divmod(p, bs)
            take = min(bs - off, n - done)
            base = info.data_offset + blk * bs * ch
            for c in range(ch):
                self.f.seek(base + c * bs + off)
                chunk = self.f.read(take)
                out[done:done + len(chunk), c] = np.frombuffer(chunk, dtype=np.uint8)
            done += take
        if getattr(info, "_lsb_first", True):
            out = _REV[out]
        return out


class DopEncoder:
    """Turns MSB-first DSD bytes into DoP frames as left-justified int32 (S32_LE).

    The marker phase carries across calls so consecutive tracks stay valid DoP.
    """

    def __init__(self):
        self.phase = 0
        self._carry: np.ndarray | None = None

    def encode(self, dsd: np.ndarray) -> bytes:
        if self._carry is not None:
            dsd = np.concatenate([self._carry, dsd])
            self._carry = None
        if len(dsd) & 1:
            self._carry = dsd[-1:].copy()
            dsd = dsd[:-1]
        if len(dsd) == 0:
            return b""
        frames = len(dsd) // 2
        hi = dsd[0::2].astype(np.uint32)
        lo = dsd[1::2].astype(np.uint32)
        markers = np.where((np.arange(frames) + self.phase) % 2 == 0,
                           DOP_MARKERS[0], DOP_MARKERS[1]).astype(np.uint32)[:, None]
        self.phase = (self.phase + frames) % 2
        s24 = (markers << 16) | (hi << 8) | lo
        return (s24 << 8).astype("<u4").tobytes()

    def flush(self) -> bytes:
        """Pad an odd trailing byte with DSD silence (0x69) to finish a frame."""
        if self._carry is None:
            return b""
        pad = np.full_like(self._carry, 0x69)
        return self.encode(pad)


def dop_silence(frames: int, channels: int, phase: int) -> tuple[bytes, int]:
    """DoP-encoded DSD silence, used to keep a DAC locked in DSD mode."""
    m = np.where((np.arange(frames) + phase) % 2 == 0, 0x05, 0xFA).astype(np.uint32)
    s24 = (m << 16) | (0x69 << 8) | 0x69
    out = np.repeat((s24 << 8)[:, None], channels, axis=1).astype("<u4").tobytes()
    return out, (phase + frames) % 2
