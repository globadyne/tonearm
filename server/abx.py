"""Comparing versions of a song by ear: level-matched, switching without a gap, and blind.

Each version is decoded whole to a temporary file at one common rate (32-bit float),
so nothing but the recording differs between them: no relay clicks, no change on the
DAC's display, and the same path through the DAC. One continuous stream then goes to the
player; switching only changes which version it's cut from, at the same moment in the
music (server/compare.py lines them up), with a 15 ms crossfade.

Level matching: loudness by ITU-R BS.1770 (ffmpeg's ebur128). The louder ones are turned
down to the quietest; nothing is turned up. Output is 24-bit with TPDF dither.

Blind (ABX): X is secretly A or B in each round. The server keeps the secret, so nothing
in the app or its network traffic gives it away until the answer is in.
"""
from __future__ import annotations

import asyncio
import logging
import math
import re
import secrets
import time
from pathlib import Path

import numpy as np

from . import config, cue
from .analysis import ENV_RATE

log = logging.getLogger("tonearm.abx")

DIR = config.DATA_DIR / "cache" / "compare"
LIMIT = 6 << 30
CHUNK_S = 0.05
FADE_S = 0.015
AHEAD = 0.7               # seconds between a tap and hearing it (plus the driver's own buffer)
MAX_VERSIONS = 6
LETTERS = "ABCDEF"


def common_rate(tracks: list[dict], rates) -> int:
    """The highest rate among the versions that the device takes (DSD counts as 88.2 kHz:
    its music, without the noise above it)."""
    want = max(88200 if t["is_dsd"] else (t.get("sample_rate") or 44100) for t in tracks)
    want = min(want, 192000)
    ok = sorted(r for r in (rates or [want]) if r <= 192000) or [44100]
    return next((r for r in ok if r >= want), ok[-1])


class Lineup:
    """Where a moment of the reference version falls in another one: t = slope * ref + offset."""

    def __init__(self, cmp: dict | None, ref: dict, other: dict):
        la, lb = ref.get("lead_in") or 0.0, other.get("lead_in") or 0.0
        self.sure = bool(cmp and cmp.get("comparable") and not cmp.get("uncertain"))
        if self.sure:
            self.slope = 1 / (1 + cmp["speed_pct"] / 100)
            sa, sb = int(la * ENV_RATE) / ENV_RATE, int(lb * ENV_RATE) / ENV_RATE
            self.offset = cmp["offset_s"] + sb - self.slope * sa
        else:                   # too short or too different to line up: match where the music starts
            self.slope, self.offset = 1.0, lb - la

    def at(self, ref_t: float) -> float:
        return self.slope * ref_t + self.offset

    def back(self, t: float) -> float:
        return (t - self.offset) / self.slope


async def decode(track: dict, rate: int) -> Path:
    """The whole track as 32-bit float stereo at `rate`, cached."""
    DIR.mkdir(parents=True, exist_ok=True)
    part = f"-{track['cue_start']}" if cue.is_cue(track) else ""
    out = DIR / f"{track['id']}-{int(track['mtime'] or 0)}{part}-{rate}.f32"
    if out.exists():
        out.touch()
        return out
    flt = ["pan=stereo|c0=c0|c1=c0"] if track.get("channels") == 1 else []
    if track.get("sample_rate") != rate:
        flt.append(config.resample_filter(rate))
    tmp = out.with_suffix(f".{secrets.token_hex(4)}.part")
    args = [config.FFMPEG, "-nostdin", "-v", "error", "-y", *cue.source_args(track), "-map", "0:a:0",
            *(["-af", ",".join(flt)] if flt else []), "-ac", "2", "-ar", str(rate), "-c:a", "pcm_f32le", "-f", "f32le", str(tmp)]
    p = await asyncio.create_subprocess_exec(*args, stderr=asyncio.subprocess.PIPE)
    try:
        err = (await p.communicate())[1]
    except asyncio.CancelledError:
        p.kill()
        await p.wait()
        tmp.unlink(missing_ok=True)
        raise
    if p.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 8:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"couldn't decode {Path(track['path']).name}: {err.decode(errors='ignore')[-200:]}")
    tmp.replace(out)
    return out


async def loudness(path: Path, rate: int) -> float | None:
    """Integrated loudness in LUFS (BS.1770)."""
    p = await asyncio.create_subprocess_exec(
        config.FFMPEG, "-nostdin", "-hide_banner", "-f", "f32le", "-ar", str(rate), "-ac", "2", "-i", str(path),
        "-af", "ebur128=framelog=quiet", "-f", "null", "-", stderr=asyncio.subprocess.PIPE)
    err = (await p.communicate())[1].decode(errors="ignore")
    m = re.findall(r"I:\s*(-?[\d.]+)\s*LUFS", err)
    v = float(m[-1]) if m else None
    return v if v is not None and v > -69 else None


def trim(keep: set[Path]):
    files = sorted(DIR.glob("*.f32"), key=lambda f: f.stat().st_mtime) if DIR.exists() else []
    total = sum(f.stat().st_size for f in files)
    for f in files:
        if total <= LIMIT:
            break
        if f not in keep:
            total -= f.stat().st_size
            try:
                f.unlink()
            except OSError:
                pass            # still open (Windows)


def guess_chance(right: int, rounds: int) -> float:
    """How likely a score at least this good is by guessing alone."""
    return sum(math.comb(rounds, k) for k in range(right, rounds + 1)) / 2 ** rounds


class Version:
    def __init__(self, track: dict, lineup: Lineup):
        self.track, self.lineup = track, lineup
        self.data: np.ndarray | None = None
        self.lufs: float | None = None
        self.peak = 0.0
        self.gain_db = 0.0


class Session:
    """One comparison on one zone."""

    def __init__(self, song: str, tracks: list[dict], cmps: list[dict | None], rates, position: float = 0.0):
        ref = tracks[0]
        self.id = secrets.token_hex(4)
        self.song, self.rate = song, common_rate(tracks, rates)
        self.versions = [Version(t, Lineup(c, ref, t)) for t, c in zip(tracks, cmps)]
        self.ready = False
        self.error: str | None = None
        self.match = True
        self.loop: tuple[float, float] | None = None
        self.current = 0
        self.ref_t = max(0.0, position)       # the moment being sent, in the reference's time
        self.frames = 0                       # frames sent
        self._marks: list[tuple[int, float, float]] = []     # (frame, ref time, ref seconds per second)
        self.blind: dict | None = None
        self._x = 0
        self._playing_x = False
        self._rng = np.random.default_rng()

    # ----- getting ready -----
    async def prepare(self, progress=lambda: None):
        async def one(v: Version):
            path = await decode(v.track, self.rate)
            v.lufs = await loudness(path, self.rate)
            v.data = np.memmap(path, "<f4", "r").reshape(-1, 2)
            v.peak = await asyncio.to_thread(lambda: float(max(v.data.max(), -v.data.min())))
            progress()
        await asyncio.gather(*(one(v) for v in self.versions))
        known = [v.lufs for v in self.versions if v.lufs is not None]
        for v in self.versions:
            v.gain_db = min(known) - v.lufs if v.lufs is not None else 0.0
        self.ready = True
        trim({Path(v.data.filename) for v in self.versions if hasattr(v.data, "filename")})

    def _gain(self, v: Version) -> float:
        g = 10 ** (v.gain_db / 20) if self.match or self.blind else 1.0
        # resampling can uncover peaks over full scale: one common trim, so the match stays exact
        top = max((10 ** (x.gain_db / 20) if self.match or self.blind else 1.0) * x.peak for x in self.versions)
        return g * min(1.0, 0.989 / top) if top > 0 else g

    # ----- the stream -----
    def _length(self) -> float:
        """The end of what every version has, in reference time."""
        return max(1.0, min(v.lineup.back(len(v.data) / self.rate) for v in self.versions))

    def _cut(self, i: int, ref_t: float, n: int) -> np.ndarray:
        v = self.versions[i]
        a = round(v.lineup.at(ref_t) * self.rate)
        out = np.zeros((n, 2))
        lo, hi = max(a, 0), min(a + n, len(v.data))
        if hi > lo:
            out[lo - a: hi - a] = v.data[lo:hi]
        return out * self._gain(v)

    def _next(self) -> bytes:
        n = int(self.rate * CHUNK_S)
        i, jump = self._want()
        slope = self.versions[i].lineup.slope
        if jump is None:
            x = self._cut(i, self.ref_t, n)
        else:
            old_i, old_t, new_t = jump
            f = int(self.rate * FADE_S)
            x = self._cut(i, new_t, n)
            up = (0.5 - 0.5 * np.cos(np.pi * (np.arange(f) + 0.5) / f))[:, None]
            x[:f] = x[:f] * up + self._cut(old_i, old_t, f) * (1 - up)
            self.ref_t = new_t
        if jump is not None or not self._marks:
            self._marks = self._marks[-40:] + [(self.frames, self.ref_t, 1 / slope)]
        self.frames += n
        self.ref_t += CHUNK_S / slope
        d = self._rng.random(x.shape) - self._rng.random(x.shape)
        y = np.clip(np.round(x * 8388608 + d), -8388608, 8388607).astype("<i4") << 8
        return y.tobytes()

    _sent_i: int | None = None
    _seek: float | None = None

    def _want(self):
        """(version to cut from, how to join it to what came before)."""
        i = self._x if self._playing_x else self.current
        old_i, old_t = self._sent_i, self.ref_t
        new_t = self._seek if self._seek is not None else old_t
        self._seek = None
        lo, hi = self.loop or (0.0, self._length())
        if new_t >= hi - CHUNK_S or new_t < lo - 0.001:
            new_t = lo
        self._sent_i = i
        if old_i is None:
            self.ref_t = new_t
            return i, None
        return i, ((old_i, old_t, new_t) if i != old_i or new_t != old_t else None)

    async def chunks(self):
        while True:
            yield await asyncio.to_thread(self._next)

    def position_at(self, frames: int) -> float:
        """Reference time of a frame the player is at."""
        at = next((m for m in reversed(self._marks) if m[0] <= frames), self._marks[0] if self._marks else (0, 0.0, 1.0))
        return max(0.0, at[1] + (frames - at[0]) / self.rate * at[2])

    # ----- controls -----
    def select(self, i: int):
        if not 0 <= i < len(self.versions):
            raise ValueError("no such version")
        self.current, self._playing_x = i, False

    def seek(self, t: float):
        self._seek = max(0.0, min(t, self._length() - 1))
        if self.loop and not self.loop[0] <= self._seek < self.loop[1]:
            self.loop = None

    def set_loop(self, start: float | None, seconds: float = 15.0):
        if start is None:
            self.loop = None
            return
        end = self._length()
        start = max(0.0, min(start, end - 3))
        self.loop = (start, min(end, start + max(3.0, seconds)))
        self._seek = start

    # ----- blind test -----
    def start_blind(self, a: int, b: int):
        if a == b or not all(0 <= k < len(self.versions) for k in (a, b)):
            raise ValueError("choose two different versions")
        self.blind = {"a": a, "b": b, "answers": [], "done": False}
        self._x = secrets.choice((a, b))
        self.current, self._playing_x = a, False

    def play_x(self):
        if not self.blind or self.blind["done"]:
            raise ValueError("start a blind test first")
        self._playing_x = True

    def answer(self, k: str):
        b = self.blind
        if not b or b["done"]:
            raise ValueError("start a blind test first")
        b["answers"].append({"said": k, "was": "A" if self._x == b["a"] else "B"})
        # back to A: X changing under your ears (or not) would be a clue for the next round
        self.current, self._playing_x = b["a"], False
        self._x = secrets.choice((b["a"], b["b"]))

    def end_blind(self):
        if self.blind:
            self.blind["done"] = True
            if self._playing_x:
                self.current, self._playing_x = self.blind["a"], False

    def close_blind(self):
        self.end_blind()
        self.blind = None

    def to_dict(self) -> dict:
        out = {"id": self.id, "song": self.song, "ready": self.ready, "error": self.error, "rate": self.rate,
               "match": self.match, "loop": self.loop, "current": None if self._playing_x else self.current,
               "playing_x": self._playing_x,
               "versions": [{"letter": LETTERS[i], "track_id": v.track["id"], "album_id": v.track["album_id"],
                             "format": v.track.get("format"), "lufs": v.lufs, "gain_db": round(v.gain_db, 1),
                             "lined_up": i == 0 or v.lineup.sure, "loaded": v.data is not None}
                            for i, v in enumerate(self.versions)], "blind": None}
        if self.blind:
            ans = self.blind["answers"]
            right = sum(x["said"] == x["was"] for x in ans)
            out["blind"] = {"a": self.blind["a"], "b": self.blind["b"], "rounds": len(ans), "done": self.blind["done"]}
            if self.blind["done"]:            # the score only at the end: knowing it along the way steers people
                out["blind"].update(right=right, chance=round(guess_chance(right, len(ans)), 4) if ans else None, answers=ans)
        return out
