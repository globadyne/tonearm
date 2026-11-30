"""Volume as the device shows it, and safety limits that can't be exceeded.

Renderers speak two volume languages over UPnP:
  - 0-100 (SetVolume): every renderer.
  - decibels (SetVolumeDB, in 1/256 dB): some renderers. Tonearm uses it when
    the device offers it, so the number you see matches the device's display.
For a renderer that only takes 0-100 but shows dB on its own screen (the
Eversolo can be set that way, with its own step size), a zone can be calibrated:
what 0 and 100 mean in dB and the step, so Tonearm shows the same dB values.

Safety limits, per zone, enforced on the server so every app obeys them:
  - limit:      the volume never goes above this; requests above it are capped.
  - enforce:    if the device itself is turned up past the limit (its knob or
                its own app), Tonearm turns it straight back down.
  - max_raise:  one change can raise the volume by at most this much
                (a slider dragged to the end by accident can't blast).
  - start_max:  when playback starts, a louder volume is lowered to this.

Settings live in DATA_DIR/volume.json, keyed by zone id.
"""
from __future__ import annotations

import json
import threading

from . import config

_PATH = config.DATA_DIR / "volume.json"
_lock = threading.Lock()

DEFAULTS = {
    "display": "auto",          # auto (dB when the device offers it) | number | db
    "db_min": -80.0,            # calibration for 'db' on a 0-100 renderer: what 0 means
    "db_max": 0.0,              # ... and what 100 means
    "db_step": 0.5,             # the device's step size, in dB
    "limit": None,              # in display units (dB or 0-100), None = no limit
    "enforce": True,
    "max_raise": None,          # in display units, None = no limit
    "start_max": None,          # in display units
}


def _load() -> dict:
    try:
        return json.loads(_PATH.read_text())
    except Exception:
        return {}


def settings(zone_id: str) -> dict:
    with _lock:
        return {**DEFAULTS, **_load().get(zone_id, {})}


def save(zone_id: str, patch: dict) -> dict:
    clean = {}
    for k, v in patch.items():
        if k not in DEFAULTS:
            continue
        if k == "display":
            if v in ("auto", "number", "db"):
                clean[k] = v
        elif k == "enforce":
            clean[k] = bool(v)
        elif v is None or v == "":
            clean[k] = None if k in ("limit", "max_raise", "start_max") else DEFAULTS[k]
        else:
            clean[k] = float(v)
    with _lock:
        allz = _load()
        cur = {**DEFAULTS, **allz.get(zone_id, {})}
        # the unit changed: old limits in the other unit would be meaningless
        if "display" in clean and clean["display"] != cur["display"]:
            for k in ("limit", "max_raise", "start_max"):
                clean.setdefault(k, None)
        allz[zone_id] = {**cur, **clean}
        _PATH.write_text(json.dumps(allz, indent=1))
        return allz[zone_id]


class Scale:
    """Converts between the device's volume and what the user sees."""

    def __init__(self, s: dict, native_db: tuple[float, float] | None):
        self.s = s
        self.native_db = native_db          # (min, max) dB when the device takes SetVolumeDB
        mode = s["display"]
        if mode == "auto":
            mode = "native_db" if native_db else "number"
        elif mode == "db":
            mode = "native_db" if native_db else "calibrated"
        self.mode = mode                     # number | native_db | calibrated

    @property
    def unit(self) -> str:
        return "" if self.mode == "number" else "dB"

    @property
    def lo(self) -> float:
        return {"number": 0.0, "native_db": (self.native_db or (0, 0))[0], "calibrated": self.s["db_min"]}[self.mode]

    @property
    def hi(self) -> float:
        return {"number": 100.0, "native_db": (self.native_db or (0, 0))[1], "calibrated": self.s["db_max"]}[self.mode]

    @property
    def step(self) -> float:
        return 1.0 if self.mode == "number" else (self.s["db_step"] or 0.5)

    def snap(self, x: float) -> float:
        st = self.step
        x = max(self.lo, min(self.hi, x))
        return round(round((x - self.lo) / st) * st + self.lo, 2)

    def from_number(self, v: int) -> float:
        """Device 0-100 to display (number or calibrated dB)."""
        if self.mode == "calibrated":
            return self.snap(self.s["db_min"] + (self.s["db_max"] - self.s["db_min"]) * v / 100)
        return float(v)

    def to_number(self, x: float) -> int:
        if self.mode == "calibrated":
            span = (self.s["db_max"] - self.s["db_min"]) or 1
            return max(0, min(100, round((x - self.s["db_min"]) / span * 100)))
        return max(0, min(100, round(x)))

    def describe(self, value: float | None) -> dict:
        s = self.s
        return {"unit": self.unit, "mode": self.mode, "value": value, "min": self.lo,
                "max": min(self.hi, s["limit"]) if s["limit"] is not None else self.hi,
                "device_max": self.hi, "step": self.step, "limit": s["limit"], "enforce": s["enforce"],
                "max_raise": s["max_raise"], "start_max": s["start_max"]}


def apply_limits(s: dict, current: float | None, wanted: float) -> tuple[float, str | None]:
    """The volume to actually set, and a note if a limit changed it."""
    note = None
    if s["limit"] is not None and wanted > s["limit"]:
        wanted, note = s["limit"], "Capped at the safety limit"
    if s["max_raise"] is not None and current is not None and wanted > current + s["max_raise"]:
        wanted, note = current + s["max_raise"], "Raised in a smaller step (safety limit)"
    return wanted, note
