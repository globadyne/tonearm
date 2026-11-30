"""EQ and room correction per zone, applied by tonearm-dsp.

  - parametric EQ: peaking, shelves, high/low pass, notch (RBJ biquads, 64-bit)
  - convolution: an impulse response WAV (room correction from REW, Acourate,
    DRC-FIR, Dirac exports...), uploaded per zone; one channel for all, or one per
    channel. Its sample rate is converted to each track's rate.
  - preamp, and automatic headroom: when the EQ or filter boosts anywhere, the level
    is lowered by that much so nothing clips.

The audio stays 64-bit float through EQ and is then upsampled to DSD, or dithered
to the device's PCM format. Bit-perfect playback is off while EQ is on, of course;
the signal path says so.

Settings: DATA_DIR/eq.json by zone id; filters in DATA_DIR/convolution/.
"""
from __future__ import annotations

import hashlib
import json
import re
import struct
import threading
from pathlib import Path

import numpy as np

from . import config

_PATH = config.DATA_DIR / "eq.json"
CONV_DIR = config.DATA_DIR / "convolution"
_RUN_DIR = config.DATA_DIR / "eq"
_lock = threading.Lock()

TYPES = ("peak", "lowshelf", "highshelf", "lowpass", "highpass", "notch")
DEFAULTS = {"enabled": False, "preamp": 0.0, "auto_headroom": True, "bands": [], "convolution": None}
MAX_BANDS = 32


def _load() -> dict:
    try:
        return json.loads(_PATH.read_text())
    except Exception:
        return {}


def settings(zone_id: str) -> dict:
    with _lock:
        return {**DEFAULTS, **_load().get(zone_id, {})}


def _clean_band(b: dict) -> dict | None:
    t = str(b.get("type", "peak"))
    if t not in TYPES:
        return None
    try:
        out = {"type": t, "freq": max(5.0, min(40000.0, float(b.get("freq", 1000)))),
               "gain": max(-30.0, min(20.0, float(b.get("gain", 0) or 0))),
               "q": max(0.05, min(40.0, float(b.get("q", 0.707) or 0.707))),
               "on": bool(b.get("on", True))}
    except (TypeError, ValueError):
        return None
    ch = b.get("channel")
    if ch not in (None, "", "all"):
        out["channel"] = int(ch)
    return out


def save(zone_id: str, patch: dict) -> dict:
    clean = {}
    if "enabled" in patch:
        clean["enabled"] = bool(patch["enabled"])
    if "auto_headroom" in patch:
        clean["auto_headroom"] = bool(patch["auto_headroom"])
    if "preamp" in patch:
        clean["preamp"] = max(-30.0, min(12.0, float(patch["preamp"] or 0)))
    if "bands" in patch:
        clean["bands"] = [b for b in (_clean_band(x) for x in (patch["bands"] or [])[:MAX_BANDS]) if b]
    if "convolution" in patch:
        name = patch["convolution"]
        clean["convolution"] = name if name and (CONV_DIR / Path(name).name).exists() else None
    with _lock:
        all_ = _load()
        all_[zone_id] = {**DEFAULTS, **all_.get(zone_id, {}), **clean}
        _PATH.write_text(json.dumps(all_, indent=1))
        return all_[zone_id]


# ---------------- impulse responses ----------------

def read_wav(path: Path) -> tuple[int, np.ndarray]:
    """(rate, samples[frames, channels]) of a PCM 16/24/32 or float 32/64 WAV."""
    d = path.read_bytes()
    if d[:4] != b"RIFF" or d[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    fmt = data = None
    i = 12
    while i + 8 <= len(d):
        cid, n = d[i:i + 4], struct.unpack("<I", d[i + 4:i + 8])[0]
        if cid == b"fmt ":
            fmt = d[i + 8:i + 8 + n]
        elif cid == b"data":
            data = d[i + 8:i + 8 + n]
        i += 8 + n + (n & 1)
    if not fmt or data is None:
        raise ValueError("WAV without fmt or data")
    tag, ch, rate = struct.unpack("<HHI", fmt[:8])
    bits = struct.unpack("<H", fmt[14:16])[0]
    if tag == 0xFFFE and len(fmt) >= 26:
        tag = struct.unpack("<H", fmt[24:26])[0]
    bps = bits // 8
    n = len(data) // (bps * ch)
    raw = data[:n * bps * ch]
    if tag == 3 and bits == 32:
        x = np.frombuffer(raw, "<f4").astype(np.float64)
    elif tag == 3 and bits == 64:
        x = np.frombuffer(raw, "<f8")
    elif tag == 1 and bits == 16:
        x = np.frombuffer(raw, "<i2") / 32768.0
    elif tag == 1 and bits == 32:
        x = np.frombuffer(raw, "<i4") / 2147483648.0
    elif tag == 1 and bits == 24:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        x = np.where(v >= 1 << 23, v - (1 << 24), v) / 8388608.0
    else:
        raise ValueError(f"unsupported WAV format ({tag}, {bits} bit)")
    return rate, x.reshape(-1, ch)


def store_filter(filename: str, body: bytes) -> dict:
    """Save an uploaded impulse response; returns its description."""
    CONV_DIR.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9._ -]+", "_", Path(filename or "filter.wav").stem)[:60] or "filter"
    name = f"{stem}-{hashlib.sha1(body).hexdigest()[:8]}.wav"
    p = CONV_DIR / name
    p.write_bytes(body)
    try:
        info = filter_info(name)
    except Exception as e:
        p.unlink(missing_ok=True)
        raise ValueError(str(e))
    if info["taps"] > 2_000_000:
        p.unlink(missing_ok=True)
        raise ValueError("filter too long (over 2 million taps)")
    return info


def filter_info(name: str) -> dict:
    rate, x = read_wav(CONV_DIR / Path(name).name)
    peak = int(np.argmax(np.abs(x[:, 0])))
    return {"name": Path(name).name, "rate": rate, "channels": x.shape[1], "taps": x.shape[0],
            "seconds": round(x.shape[0] / rate, 3), "delay_ms": round(1000 * peak / rate, 1)}


def filters() -> list[dict]:
    if not CONV_DIR.exists():
        return []
    out = []
    for p in sorted(CONV_DIR.glob("*.wav")):
        try:
            out.append(filter_info(p.name))
        except Exception:
            pass
    return out


# ---------------- response and headroom ----------------

def _biquad_db(b: dict, f: np.ndarray, fs: float) -> np.ndarray:
    w0 = 2 * np.pi * b["freq"] / fs
    s, c = np.sin(w0), np.cos(w0)
    A = 10 ** (b.get("gain", 0) / 40)
    al = s / (2 * max(0.05, b.get("q", 0.707)))
    t = b["type"]
    if t == "peak":
        B, Aa = [1 + al * A, -2 * c, 1 - al * A], [1 + al / A, -2 * c, 1 - al / A]
    elif t in ("lowshelf", "highshelf"):
        k = 2 * np.sqrt(A) * al
        sg = 1 if t == "lowshelf" else -1
        B = [A * ((A + 1) - sg * (A - 1) * c + k), 2 * sg * A * ((A - 1) - sg * (A + 1) * c), A * ((A + 1) - sg * (A - 1) * c - k)]
        Aa = [(A + 1) + sg * (A - 1) * c + k, -2 * sg * ((A - 1) + sg * (A + 1) * c), (A + 1) + sg * (A - 1) * c - k]
    elif t == "lowpass":
        B, Aa = [(1 - c) / 2, 1 - c, (1 - c) / 2], [1 + al, -2 * c, 1 - al]
    elif t == "highpass":
        B, Aa = [(1 + c) / 2, -(1 + c), (1 + c) / 2], [1 + al, -2 * c, 1 - al]
    else:  # notch
        B, Aa = [1, -2 * c, 1], [1 + al, -2 * c, 1 - al]
    z = np.exp(-1j * 2 * np.pi * f / fs)
    h = (B[0] + B[1] * z + B[2] * z ** 2) / (Aa[0] + Aa[1] * z + Aa[2] * z ** 2)
    return 20 * np.log10(np.maximum(np.abs(h), 1e-12))


def _conv_db(name: str, f: np.ndarray) -> np.ndarray | None:
    try:
        rate, x = read_wav(CONV_DIR / Path(name).name)
    except Exception:
        return None
    n = 1 << int(np.ceil(np.log2(max(len(x), 8192))))
    out = []
    for c in range(x.shape[1]):
        H = np.abs(np.fft.rfft(x[:, c], n))
        fr = np.fft.rfftfreq(n, 1 / rate)
        out.append(np.interp(f, fr, 20 * np.log10(np.maximum(H, 1e-12)), right=np.nan))
    return np.array(out)


def response(s: dict, fs: float = 96000.0, points: int = 240) -> dict:
    """Frequency response per channel (dB) on a log grid, before preamp; plus headroom."""
    f = np.geomspace(10, min(40000, fs / 2 * 0.98), points)
    chans = 2
    conv = _conv_db(s["convolution"], f) if s.get("convolution") else None
    if conv is not None:
        chans = max(chans, conv.shape[0])
    curves = []
    for c in range(chans):
        db = np.zeros_like(f)
        for b in s.get("bands", []):
            if b.get("on", True) and b.get("channel") in (None, c) and b["freq"] < fs / 2:
                db = db + _biquad_db(b, f, fs)
        if conv is not None:
            db = db + conv[min(c, conv.shape[0] - 1)]
        curves.append(db)
    arr = np.array(curves)
    audible = f <= 20000
    boost = float(np.nanmax(arr[:, audible])) if arr.size else 0.0
    return {"freq": [round(x, 1) for x in f.tolist()],
            "db": [[None if np.isnan(v) else round(float(v), 2) for v in c] for c in arr],
            "max_boost": round(max(0.0, boost), 2)}


def effective_preamp(s: dict) -> float:
    pre = float(s.get("preamp", 0.0))
    if s.get("auto_headroom", True):
        pre -= response(s)["max_boost"]
    return round(pre, 2)


def active(s: dict) -> bool:
    return bool(s.get("enabled")) and bool(
        s.get("preamp") or any(b.get("on", True) for b in s.get("bands", [])) or s.get("convolution"))


def engine_supports() -> bool:
    """The installed tonearm-dsp knows --eq (older builds don't)."""
    from . import dsp
    return "eq" in ((dsp.catalogue() or {}).get("features") or [])


def engine_config(zone_id: str) -> str | None:
    """Path of the engine's --eq file for this zone, or None when EQ is off."""
    s = settings(zone_id)
    if not active(s) or not engine_supports():
        return None
    cfg = {"preamp": effective_preamp(s), "bands": [b for b in s["bands"] if b.get("on", True)]}
    if s.get("convolution"):
        p = CONV_DIR / Path(s["convolution"]).name
        if p.exists():
            cfg["convolution"] = str(p)
    _RUN_DIR.mkdir(parents=True, exist_ok=True)
    text = json.dumps(cfg, sort_keys=True)
    path = _RUN_DIR / f"{hashlib.sha1(zone_id.encode()).hexdigest()[:12]}-{hashlib.sha1(text.encode()).hexdigest()[:8]}.json"
    if not path.exists():
        path.write_text(text)
    return str(path)


def tag(zone_id: str) -> str:
    """Short fingerprint of the zone's EQ (for URLs and caches); '' when off."""
    p = engine_config(zone_id)
    return Path(p).stem.split("-")[-1] if p else ""


def describe(s: dict) -> str:
    parts = []
    on = [b for b in s.get("bands", []) if b.get("on", True)]
    if on:
        parts.append(f"{len(on)} EQ band{'s' if len(on) != 1 else ''}")
    if s.get("convolution"):
        parts.append("room correction")
    pre = effective_preamp(s)
    if pre:
        parts.append(f"preamp {pre:+.1f} dB")
    return ", ".join(parts) or "EQ"


# ---------------- import ----------------

_REW = re.compile(
    r"Filter\s*\d*\s*:\s*(ON|OFF)\s+([A-Z]+)(?:\s+\d+\s*dB)?\s+Fc\s+([\d.]+)\s*Hz"
    r"(?:\s+Gain\s+([-\d.]+)\s*dB)?(?:\s+Q\s+([\d.]+))?", re.I)
_KIND = {"PK": "peak", "PEQ": "peak", "LS": "lowshelf", "LSC": "lowshelf", "LSQ": "lowshelf",
         "HS": "highshelf", "HSC": "highshelf", "HSQ": "highshelf", "LP": "lowpass", "LPQ": "lowpass",
         "HP": "highpass", "HPQ": "highpass", "NO": "notch"}


def import_text(text: str) -> dict:
    """Parametric EQ from REW / AutoEQ / Equalizer APO text:
        Preamp: -6.2 dB
        Filter 1: ON PK Fc 105 Hz Gain -3.5 dB Q 1.41
    Returns {preamp, bands, skipped}."""
    pre = 0.0
    m = re.search(r"Preamp\s*:\s*([-\d.]+)\s*dB", text, re.I)
    if m:
        pre = float(m.group(1))
    bands, skipped = [], 0
    for m in _REW.finditer(text):
        on, kind, fc, gain, q = m.groups()
        t = _KIND.get(kind.upper())
        if not t:
            skipped += 1
            continue
        bands.append({"type": t, "freq": float(fc), "gain": float(gain or 0), "q": float(q or 0.707),
                      "on": on.upper() == "ON"})
    return {"preamp": pre, "bands": bands[:MAX_BANDS], "skipped": skipped}
