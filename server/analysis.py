"""Background analysis: waveform, dynamic range, lead-in, loudness envelope and
tuning per track. The envelope and tuning drive version comparison (relative
speed, pitch and offset between two transfers of the same recording).

Analysis decodes a copy of the audio for measurement only; it never touches
what is streamed. DR follows the classic DR-meter method (3 s blocks, RMS of
the loudest 20 %, second-highest block peak). Measured on a 44.1 kHz float
decode, so treat values for hi-res and DSD sources as close estimates.
"""
from __future__ import annotations

import logging
import subprocess
import threading
import time

import numpy as np

from . import config, cue

log = logging.getLogger("tonearm.analysis")

PEAK_BUCKETS = 1200
RATE = 44100
ENV_RATE = 20          # loudness envelope samples per second (used for alignment)
ENV_FLOOR = -90.0      # dB mapped to 0 in the stored uint8 envelope


def envelope_db(x: np.ndarray) -> np.ndarray:
    """RMS loudness in dB, ENV_RATE times a second, from a stereo float array."""
    hop = RATE // ENV_RATE
    m = (x[: len(x) // hop * hop].astype(np.float64) ** 2).mean(axis=1).reshape(-1, hop).mean(axis=1)
    return 10 * np.log10(np.maximum(m, 1e-12))


def pack_env(db: np.ndarray) -> bytes:
    return np.clip((db - ENV_FLOOR) / -ENV_FLOOR * 255, 0, 255).astype(np.uint8).tobytes()


def unpack_env(b: bytes) -> np.ndarray:
    return np.frombuffer(b, np.uint8).astype(np.float64) / 255 * -ENV_FLOOR + ENV_FLOOR


def music_bounds(db: np.ndarray) -> tuple[float, float]:
    """Seconds of near-silence before the music starts and after it ends.
    Threshold is relative to the track's own level, so tape hiss isn't 'music'."""
    if len(db) == 0:
        return 0.0, 0.0
    thr = max(-60.0, np.percentile(db, 95) - 30)
    loud = np.where(db > thr)[0]
    if len(loud) == 0:
        return 0.0, 0.0
    return loud[0] / ENV_RATE, (len(db) - 1 - loud[-1]) / ENV_RATE


def tuning_cents(mono: np.ndarray, rate: int = RATE) -> tuple[float | None, float]:
    """Where the music sits against A=440 equal temperament, in cents (-50..+50),
    from the strongest spectral peaks; plus a 0..1 confidence. A speed error in a
    transfer shows up directly as a tuning offset (1% fast = +17 cents)."""
    n = 16384
    if len(mono) < n * 4:
        return None, 0.0
    win = np.hanning(n)
    freqs = np.fft.rfftfreq(n, 1 / rate)
    band = np.where((freqs > 110) & (freqs < 1800))[0]
    starts = np.linspace(0, len(mono) - n, min(160, (len(mono) - n) // (n // 2))).astype(int)
    vec, total = 0j, 0.0
    for s in starts:
        f = np.abs(np.fft.rfft(mono[s:s + n] * win))
        mag = f[band]
        cut = np.percentile(mag, 99)
        loc = band[1:-1][(mag[1:-1] > mag[:-2]) & (mag[1:-1] > mag[2:]) & (mag[1:-1] > cut)]
        for i in loc:
            a, b, c = f[i - 1], f[i], f[i + 1]
            den = a - 2 * b + c
            d = 0.5 * (a - c) / den if den else 0.0
            freq = (i + d) * rate / n
            cents = 1200 * np.log2(freq / 440.0)
            vec += b * np.exp(2j * np.pi * cents / 100)
            total += b
    if total == 0:
        return None, 0.0
    return float(np.angle(vec) / (2 * np.pi) * 100), float(abs(vec) / total)


def analyse_file(track: dict) -> dict:
    proc = subprocess.run(
        [config.FFMPEG, "-nostdin", "-v", "error", *cue.source_args(track), "-map", "0:a:0",
         "-ac", "2", "-ar", str(RATE), "-f", "f32le", "-"],
        capture_output=True, timeout=900)
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(proc.stderr.decode(errors="ignore")[-300:] or "decode failed")
    x = np.frombuffer(proc.stdout, dtype="<f4").reshape(-1, 2)
    n = len(x)
    if n == 0:
        raise RuntimeError("empty audio")
    mono_abs = np.abs(x).max(axis=1)

    # waveform: max abs per bucket, mapped to 0..255 on a perceptual (sqrt) scale
    edges = np.linspace(0, n, PEAK_BUCKETS + 1).astype(int)
    peaks = np.maximum.reduceat(mono_abs, edges[:-1]) if n >= PEAK_BUCKETS else \
        np.interp(np.linspace(0, n - 1, PEAK_BUCKETS), np.arange(n), mono_abs)
    peaks = np.clip(np.sqrt(np.clip(peaks, 0, 1)) * 255, 0, 255).astype(np.uint8).tobytes()

    peak = float(mono_abs.max())
    rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))
    peak_db = 20 * np.log10(peak) if peak > 0 else None
    rms_db = 20 * np.log10(rms) if rms > 0 else None

    blk = RATE * 3
    nblk = n // blk
    dr = None
    if nblk >= 1:
        drs = []
        for c in range(2):
            ch = x[: nblk * blk, c].astype(np.float64).reshape(nblk, blk)
            b_rms = np.sqrt(2 * np.mean(ch ** 2, axis=1))
            b_peak = np.abs(ch).max(axis=1)
            top = np.sort(b_rms)[-max(1, int(round(nblk * 0.2))):]
            rms_top = np.sqrt(np.mean(top ** 2))
            p2 = np.sort(b_peak)[-2] if nblk >= 2 else b_peak[-1]
            if rms_top > 0 and p2 > 0:
                drs.append(20 * np.log10(p2 / rms_top))
        if drs:
            dr = int(round(float(np.mean(drs))))
    env = envelope_db(x)
    lead_in, tail = music_bounds(env)
    cents, conf = tuning_cents(x.mean(axis=1))
    return {
        "peaks": peaks, "dr": dr,
        "peak_db": round(peak_db, 2) if peak_db is not None else None,
        "rms_db": round(rms_db, 2) if rms_db is not None else None,
        "env": pack_env(env), "lead_in": round(lead_in, 2), "tail": round(tail, 2),
        "tune_cents": round(cents, 1) if cents is not None else None, "tune_conf": round(conf, 2),
    }


def verify_track(track: dict) -> dict:
    """Integrity check.

    FLAC stores an MD5 of its original audio; decoding the file and hashing
    the samples proves the audio is intact. Other formats get a full decode,
    which catches corruption without a reference hash.
    """
    path = track["path"]
    if track.get("codec") == "FLAC" and track.get("md5") and track["md5"] != "0" * 32:
        bits = track.get("bit_depth") or 16
        codec = {8: "pcm_s8", 16: "pcm_s16le", 24: "pcm_s24le", 32: "pcm_s32le"}.get(bits, "pcm_s24le")
        proc = subprocess.run([config.FFMPEG, "-nostdin", "-v", "error", "-i", path, "-map", "0:a:0",
                               "-c:a", codec, "-f", "md5", "-"], capture_output=True, timeout=1800)
        out = proc.stdout.decode().strip()
        if proc.returncode != 0 or not out.startswith("MD5="):
            return {"status": "error", "detail": proc.stderr.decode(errors="ignore")[-200:]}
        got = out[4:]
        return {"status": "ok" if got == track["md5"] else "mismatch",
                "expected": track["md5"], "actual": got}
    proc = subprocess.run([config.FFMPEG, "-nostdin", "-v", "error", "-xerror", "-i", path,
                           "-map", "0:a:0", "-f", "null", "-"], capture_output=True, timeout=1800)
    err = proc.stderr.decode(errors="ignore").strip()
    if proc.returncode != 0 or err:
        return {"status": "error", "detail": err[-200:]}
    return {"status": "decodes", "detail": "no reference checksum in this format"}


class Analyzer(threading.Thread):
    def __init__(self, library):
        super().__init__(daemon=True, name="analyzer")
        self.library = library
        self.on_done = None   # callback(track_id) when a priority track is ready
        self.wake = threading.Event()
        self.state = {"running": False, "done": 0, "current": None}
        self._times: list[tuple[float, int]] = []    # (time, done) samples for the rate
        self.priority: list[int] = []
        self.plock = threading.Lock()
        self.pwake = threading.Event()
        threading.Thread(target=self._priority_loop, daemon=True, name="analyzer-now").start()

    def rate(self) -> float | None:
        """Tracks per second over the last few minutes."""
        now = time.monotonic()
        recent = [x for x in self._times if now - x[0] < 300]
        if len(recent) < 3 or not self.state["running"]:
            return None
        (t0, d0), (t1, d1) = recent[0], recent[-1]
        return (d1 - d0) / (t1 - t0) if t1 > t0 else None

    def kick(self):
        self.wake.set()

    def request(self, track_ids: list[int]):
        """Analyse these first (now playing + next), so their waveform shows right away."""
        with self.plock:
            for t in track_ids:
                if t not in self.priority:
                    self.priority.append(t)
        self.pwake.set()

    def _priority_loop(self):
        while True:
            self.pwake.wait(5)
            self.pwake.clear()
            while True:
                with self.plock:
                    if not self.priority:
                        break
                    tid = self.priority.pop(0)
                if self.library.peaks(tid):
                    continue
                t = self.library.track(tid)
                if not t:
                    continue
                try:
                    res = analyse_file(t)
                except Exception as e:
                    log.info("analysis failed %s: %s", t["path"], e)
                    continue
                self.library.store_analysis(t["id"], t["mtime"], res)
                if self.on_done:
                    self.on_done(t["id"])

    def run(self):
        while True:
            pending = [] if self.library.scan_state["running"] else \
                self.library.pending_analysis(limit=max(50, config.ANALYSIS_WORKERS * 25))
            if config.ANALYSIS_WORKERS <= 0:
                pending = []
            if not pending:
                if self.state["running"]:
                    self.state.update(running=False, current=None)
                    self.library.rebuild_albums()  # refresh album DR
                self.wake.wait(60)
                self.wake.clear()
                continue
            self.state["running"] = True

            def work(t):
                try:
                    return t, analyse_file(t)
                except Exception as e:
                    log.info("analysis failed %s: %s", t["path"], e)
                    return t, {"peaks": b""}

            from concurrent.futures import ThreadPoolExecutor
            # ffmpeg does the decoding in its own process, so threads run truly in parallel
            with ThreadPoolExecutor(max_workers=config.ANALYSIS_WORKERS) as pool:
                for t, res in pool.map(work, pending):
                    self.state["current"] = t["path"]
                    self.library.store_analysis(t["id"], t["mtime"], res)
                    self.state["done"] += 1
                    self._times.append((time.monotonic(), self.state["done"]))
                    if len(self._times) > 400:
                        del self._times[:200]
