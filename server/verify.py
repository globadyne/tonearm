"""Proof that a player passed the music on unchanged.

The server keeps a running CRC-32 of every segment it sends, noted once a second.
The player keeps its own, computed from the finished output buffer (converted back to
the wire format), i.e. from what the audio driver is actually given. Equal checksums
mean equal samples: none changed, lost, repeated or out of order.

For FLAC there is one more link: the file stores an MD5 of its original samples. A
track sent from its beginning to its end is checked against that too, which covers
the decoding (and finds damaged files).
"""
from __future__ import annotations

import hashlib
import logging
import zlib
from pathlib import Path

import numpy as np

log = logging.getLogger("tonearm.verify")


def flac_md5(path: str) -> int | None:
    """The MD5 of the original samples stored in a FLAC file (None: not a FLAC, or not stored)."""
    if Path(path).suffix.lower() != ".flac":
        return None
    try:
        from mutagen.flac import FLAC
        return FLAC(path).info.md5_signature or None
    except Exception:
        return None


class SegmentCheck:
    """The server's side: checksums of one segment as it's sent."""

    def __init__(self, fmt, track: dict, whole: bool):
        self.fb, self.rate, self.bits = fmt.frame_bytes, fmt.rate, fmt.bits
        self.crc, self.frames = 0, 0
        self.marks: dict[int, int] = {}
        self.total: tuple[int, int] | None = None
        self.result: bool | None = None       # None until the player's first checksum arrives
        self.file_ok: bool | None = None      # against the FLAC's own MD5
        self._want = self._md5 = None
        if (whole and track.get("cue_end") is None and fmt.kind == "pcm" and fmt.bits in (16, 20, 24) and (track.get("channels") or 0) == fmt.channels
                and fmt.bits == (track.get("bit_depth") or 0) and fmt.rate == track.get("sample_rate")):
            self._want = flac_md5(track["path"])
            self._md5 = hashlib.md5() if self._want else None

    def add(self, data: bytes):
        view, off = memoryview(data), 0
        while off < len(view):
            take = min((len(view) - off) // self.fb, self.rate - self.frames % self.rate)
            if take <= 0:
                break
            self.crc = zlib.crc32(view[off:off + take * self.fb], self.crc)
            self.frames += take
            off += take * self.fb
            if self.frames % self.rate == 0:
                self.marks[self.frames] = self.crc
        if self._md5:
            if self.bits == 16:
                self._md5.update(data)
            else:           # FLAC hashes 20/24-bit samples as 3 bytes, right-justified
                v = (np.frombuffer(data, "<i4") >> (32 - self.bits)).astype("<i4")
                self._md5.update(v.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())

    def finish(self):
        self.total = (self.frames, self.crc)
        if self._md5:
            self.file_ok = int.from_bytes(self._md5.digest(), "big") == self._want

    def compare(self, frames: int, crc: int, done: bool = False) -> bool:
        """Check one checksum from the player. True when the verdict changed."""
        if done:
            if not self.total:
                return False          # stopped or skipped before the end was sent
            ok = self.total == (frames, crc)
        else:
            want = self.marks.get(frames)
            if want is None:
                return False
            ok = want == crc
        before = self.result
        self.result = ok and before is not False      # one mismatch settles it
        return self.result != before


def describe(check: SegmentCheck | None, quality: str, gaps: int = 0) -> dict | None:
    """For the signal path: {"ok", "text"}, or None while nothing is known."""
    if check is None or check.result is None:
        return None
    if not check.result:
        return {"ok": False, "text": "Checked: the player's output differs from what Tonearm sent it"}
    if check.file_ok is False:
        return {"ok": False, "text": "The audio doesn't match the checksum stored in this FLAC: the file may be damaged"}
    if quality == "bit-perfect":
        text = "Verified: the audio driver gets the file's exact samples"
        if check.file_ok:
            text += ", and they match the checksum stored in the FLAC"
    else:
        text = "Verified: the audio driver gets exactly what Tonearm sent"
    if gaps:
        text += f" ({gaps} dropout{'s' if gaps != 1 else ''}: audio arrived late)"
    return {"ok": True, "text": text}
