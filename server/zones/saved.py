"""Each zone's queue, kept across restarts (DATA_DIR/queues.json)."""
from __future__ import annotations

import json
import logging
import threading
import time

from .. import config

log = logging.getLogger("tonearm.queues")
_PATH = config.DATA_DIR / "queues.json"
_lock = threading.Lock()
_data: dict | None = None
_written = 0.0
EVERY = 10.0            # seconds between writes that only move the position


def _load() -> dict:
    global _data
    if _data is None:
        try:
            _data = json.loads(_PATH.read_text())
        except Exception:
            _data = {}
    return _data


def note(zone, now: bool = False):
    """Remember a zone's queue. Written at once when it changed, else every few seconds."""
    global _written
    if not zone.restored:
        return
    rec = {"queue": list(zone.queue), "index": zone.index, "repeat": zone.repeat, "base": list(zone.base),
           "position": round(zone.current_position(), 1)}
    with _lock:
        d = _load()
        old = d.get(zone.id) or {}
        if old == rec or (not rec["queue"] and not old):
            return
        d[zone.id] = rec
        same = all(old.get(k) == rec[k] for k in ("queue", "index", "repeat"))
        if same and not now and time.monotonic() - _written < EVERY:
            return
        try:
            tmp = _PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(d))
            tmp.replace(_PATH)
            _written = time.monotonic()
        except OSError as e:
            log.info("couldn't save the queues: %s", e)


def restore(zone):
    """Give a zone back the queue it had. Tracks no longer in the library are dropped."""
    zone.restored = True
    with _lock:
        rec = _load().get(zone.id)
    if not rec or zone.queue or not rec.get("queue"):
        return
    here = {t["id"] for t in zone.library.tracks(list(set(rec["queue"])))}
    kept = [(i, t) for i, t in enumerate(rec["queue"]) if t in here]
    if not kept:
        return
    zone.queue = [t for _, t in kept]
    zone.base = [t for t in rec.get("base") or rec["queue"] if t in here]
    zone.repeat = bool(rec.get("repeat"))
    zone.index = min(sum(1 for i, _ in kept if i < rec["index"]), len(zone.queue) - 1)
    if rec["queue"][rec["index"]] in here:
        zone.position = float(rec.get("position") or 0)
