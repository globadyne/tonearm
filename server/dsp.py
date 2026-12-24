"""Upsampling to DSD with Tonearm's own engine (dsp/, the tonearm-dsp program).

PCM is decoded by ffmpeg to 64-bit float and fed to tonearm-dsp, which returns
native DSD. One engine process runs across consecutive tracks of the same source
rate, so its filters see one continuous signal and track changes stay gapless,
exactly as on the original album. A change of source rate starts a new engine.

Per-zone settings live in DATA_DIR/dsp.json.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import shutil
import subprocess
import threading
from functools import lru_cache
from pathlib import Path

from . import config

log = logging.getLogger("tonearm.dsp")

ROOT = Path(__file__).resolve().parent.parent
DSD_RATES = {"DSD64": 2822400, "DSD128": 5644800, "DSD256": 11289600, "DSD512": 22579200}
DEFAULTS = {"enabled": False, "dsd": "DSD256", "filter": "poly-sinc-mp", "modulator": "sdm7",
            "gain_db": -3.0, "dsd_sources": "native"}   # 'native': DSD files play untouched
# -3 dB: peaks between samples go over full scale on about half of all modern masters, and a
# 1-bit modulator has to clip them. A fixed -3 dB leaves room on ~99% of tracks
# (measured over 1,267 tracks by ZeeFlow, docs/research/dsp/11).


def _exe(name: str) -> str:
    return name + (".exe" if platform.system() == "Windows" else "")


def _platform_asset() -> str:
    """Name of the prebuilt engine for this computer, as published by CI into dsp/bin."""
    sysname = {"Windows": "windows", "Darwin": "macos", "Linux": "linux"}.get(platform.system(), "linux")
    mach = platform.machine().lower()
    arch = "arm64" if mach in ("arm64", "aarch64") else "x64"
    return f"tonearm-dsp-{sysname}-{arch}" + (".exe" if sysname == "windows" else "")


@lru_cache(maxsize=1)
def engine_path() -> str | None:
    """TONEARM_DSP, a local build (dsp/target/release), a prebuilt copy (dsp/bin), or PATH."""
    cands = [os.environ.get("TONEARM_DSP"),
             str(ROOT / "dsp" / "target" / "release" / _exe("tonearm-dsp")),
             str(ROOT / "dsp" / "bin" / _platform_asset()),
             str(ROOT / "dsp" / "bin" / _exe("tonearm-dsp")),
             str(config.DATA_DIR / "bin" / _exe("tonearm-dsp")),
             shutil.which("tonearm-dsp")]
    for c in cands:
        if c and Path(c).is_file():
            if not os.access(c, os.X_OK):
                try:          # unzipped on a Mac or Linux box: restore the execute bit
                    os.chmod(c, 0o755)
                except OSError:
                    continue
            return c
    return None


@lru_cache(maxsize=1)
def catalogue() -> dict | None:
    """Filters and modulators the engine offers, with their measured noise."""
    exe = engine_path()
    if not exe:
        return None
    try:
        return json.loads(subprocess.run([exe, "--list"], capture_output=True, text=True, timeout=10).stdout)
    except Exception as e:
        log.warning("tonearm-dsp --list failed: %s", e)
        return None


# ---------------- settings ----------------
_PATH = config.DATA_DIR / "dsp.json"
_lock = threading.Lock()


def _load() -> dict:
    try:
        return json.loads(_PATH.read_text())
    except Exception:
        return {}


def settings(zone_id: str) -> dict:
    with _lock:
        return _with_defaults(_load().get(zone_id, {}))


def _with_defaults(saved: dict) -> dict:
    # Until headroom became the default, "0" was saved along with every other setting,
    # so an old 0 is the old default, not a choice. "headroom_set" marks a real choice.
    s = {**DEFAULTS, **saved}
    if not saved.get("headroom_set") and saved.get("gain_db") == 0:
        s["gain_db"] = DEFAULTS["gain_db"]
    return s


def save(zone_id: str, patch: dict) -> dict:
    cat = catalogue() or {}
    clean = {}
    for k, v in patch.items():
        if k == "enabled":
            clean[k] = bool(v)
        elif k == "dsd" and v in DSD_RATES:
            clean[k] = v
        elif k == "filter" and v in {f["id"] for f in cat.get("filters", [])}:
            clean[k] = v
        elif k == "modulator" and v in {m["id"] for m in cat.get("modulators", [])}:
            clean[k] = v
        elif k == "gain_db":
            clean[k] = max(-12.0, min(0.0, float(v)))
            clean["headroom_set"] = True
        elif k == "dsd_sources" and v in ("native", "upsample"):
            clean[k] = v
    with _lock:
        all_ = _load()
        all_[zone_id] = {**_with_defaults(all_.get(zone_id, {})), **clean}
        _PATH.write_text(json.dumps(all_, indent=1))
        return all_[zone_id]


def describe(s: dict) -> tuple[str, str]:
    """(filter name, modulator name) for the signal path."""
    cat = catalogue() or {}
    f = next((x["name"] for x in cat.get("filters", []) if x["id"] == s["filter"]), s["filter"])
    m = next((x["name"] for x in cat.get("modulators", []) if x["id"] == s["modulator"]), s["modulator"])
    return f, m


# ---------------- streaming ----------------
class Engine:
    """One tonearm-dsp process fed with consecutive tracks of one source rate.

    The writer decodes tracks into the engine's input ahead of playback; segments
    read exactly the number of DSD bytes that correspond to their own samples, so
    the boundary between tracks falls on the right byte."""

    def __init__(self, in_rate: int, channels: int, s: dict | None, eq: str | None = None, pcm: str | None = None):
        """s: upsampling settings (DSD out); or pcm="s16le"/"s24le"/"s32le" for EQ only, PCM
        out at the input rate. eq: the zone's EQ config file (server.eq.engine_config)."""
        self.in_rate, self.channels, self.s = in_rate, channels, s
        self.eq, self.pcm = eq, pcm
        self.width = {"s16le": 2, "s24le": 3, "s32le": 4}.get(pcm or "", 1)
        self.dsd = DSD_RATES[s["dsd"]] if not pcm else 0
        self.proc: asyncio.subprocess.Process | None = None
        self.frames_in = 0          # source frames fed so far (by the writer)
        self.bytes_out = 0          # DSD bytes per channel handed to segments
        self.frames_claimed = 0     # source frames whose output segments have claimed
        self.writer: asyncio.Task | None = None
        self.closed = False

    async def start(self):
        args = [engine_path(), "--in-rate", str(self.in_rate), "--channels", str(self.channels)]
        if self.pcm:
            args += ["--out", "pcm", "--format", self.pcm]
        else:
            args += ["--dsd", self.s["dsd"], "--filter", self.s["filter"], "--modulator", self.s["modulator"],
                     "--gain-db", str(self.s.get("gain_db", 0.0))]
        if self.eq:
            args += ["--eq", self.eq]
        self.proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=1 << 22)
        asyncio.create_task(self._log_stderr())

    async def _log_stderr(self):
        while self.proc and self.proc.stderr:
            line = await self.proc.stderr.readline()
            if not line:
                return
            log.info("%s", line.decode(errors="ignore").strip())

    def claim(self, frames: int) -> int:
        """Bytes per channel that belong to the next `frames` source frames."""
        end = self.frames_claimed + frames
        total = end if self.pcm else end * self.dsd // (self.in_rate * 8)
        n = total - self.bytes_out
        self.frames_claimed = end
        self.bytes_out = total
        return n

    async def read(self, nbytes_per_ch: int, chunk_seconds: float = 0.1):
        """Yield the next n output frames (DSD bytes or PCM samples per channel), interleaved, in chunks."""
        frame = self.channels * self.width
        left = nbytes_per_ch * frame
        per_s = self.in_rate if self.pcm else self.dsd / 8
        step = max(frame, int(per_s * chunk_seconds) * frame)
        while left > 0:
            data = await self.proc.stdout.readexactly(min(step, left))
            left -= len(data)
            yield data

    async def feed(self, path: str, start: float = 0.0, src_rate: int | None = None, src_ch: int | None = None):
        """Decode one track into the engine (called by the writer, in order)."""
        args = [config.FFMPEG, "-nostdin", "-v", "error"]
        if start > 0:
            args += ["-ss", f"{start:.3f}"]
        args += ["-i", path, "-map", "0:a:0", "-ac", str(self.channels)]
        filters = []
        if src_ch == 1 and self.channels == 2:
            filters.append("pan=stereo|c0=c0|c1=c0")                  # mono to both channels at its own level
        if src_rate and src_rate != self.in_rate:
            filters.append(config.resample_filter(self.in_rate))      # the device can't take the file's rate
        if filters:
            args += ["-af", ",".join(filters)]
        args += ["-ar", str(self.in_rate), "-c:a", "pcm_f64le", "-f", "f64le", "-"]
        dec = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        frame = 8 * self.channels
        carry = b""
        try:
            while True:
                data = await dec.stdout.read(1 << 18)
                if not data:
                    break
                data = carry + data
                cut = len(data) - len(data) % frame
                carry = data[cut:]
                if cut:
                    self.proc.stdin.write(data[:cut])
                    await self.proc.stdin.drain()
                    self.frames_in += cut // frame
        finally:
            if dec.returncode is None:
                try:
                    dec.kill()
                except ProcessLookupError:
                    pass
            await dec.wait()

    async def close(self):
        self.closed = True
        if self.writer and not self.writer.done():
            self.writer.cancel()
        if self.proc and self.proc.returncode is None:
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass
            await self.proc.wait()
