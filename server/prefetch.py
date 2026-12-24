"""RAM cache for the music that's queued.

Music lives on hard drives, which can be seeking for another job or spun down.
When a track starts, the rest of the queue is read into memory in playing order,
as far as the memory allowance goes, so the renderer (or decoder) gets each one
instantly and the drives can go back to sleep. Bytes are cached verbatim:
serving from RAM is still bit-identical.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections import OrderedDict

from . import config

log = logging.getLogger("tonearm.prefetch")

SOON = 3             # the current and next two tracks: read at once
SETTLE = 12.0        # seconds of listening before the rest of the queue is read
MAX_AHEAD = 2000     # tracks of a queue considered, however long it is
STALE = 3 * 3600.0   # a zone that hasn't moved on for this long no longer holds memory


class FileCache:
    def __init__(self, limit_mb: int):
        self.limit = limit_mb * 1024 * 1024
        self.items: OrderedDict[str, tuple[float, bytes]] = OrderedDict()   # path -> (mtime, data)
        self.size = 0
        self.lock = threading.Lock()
        self.wants: dict[str, dict] = {}        # zone -> {since, paths (or (key, lookup) pairs), skip}
        self.known: dict = {}                   # key -> path, once looked up
        self.wake = threading.Event()
        self.thread: threading.Thread | None = None

    def get(self, path: str) -> bytes | None:
        with self.lock:
            hit = self.items.get(path)
            if not hit:
                return None
            try:
                if os.stat(path).st_mtime != hit[0]:
                    self._drop(path)
                    return None
            except OSError:
                return None
            self.items.move_to_end(path)
            return hit[1]

    def _drop(self, path):
        _, data = self.items.pop(path)
        self.size -= len(data)

    # ---------- what to hold ----------
    def want(self, who: str, paths: list):
        """`who` will play these files in this order. Entries are paths, or
        (key, function giving the path or None), looked up only when it's their turn."""
        with self.lock:
            if len(self.known) > 50_000:
                self.known.clear()
            self.wants[who] = {"since": time.monotonic(), "paths": list(paths[:MAX_AHEAD]), "skip": set()}
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._run, daemon=True, name="prefetch")
                self.thread.start()
        self.wake.set()

    def forget(self, who: str):
        with self.lock:
            self.wants.pop(who, None)

    def _rank(self) -> dict[str, int]:
        """How soon each wanted file is needed (0 = playing now). Lock held."""
        out: dict[str, int] = {}
        now = time.monotonic()
        for w in self.wants.values():
            if now - w["since"] > STALE:
                continue
            for i, p in enumerate(w["paths"]):
                if not isinstance(p, str):
                    p = self.known.get(p[0])
                if p:
                    out[p] = min(i, out.get(p, i))
        return out

    def _next(self):
        """The file to read now, or how long to wait before looking again."""
        with self.lock:
            now = time.monotonic()
            wants = [w for w in self.wants.values() if now - w["since"] <= STALE]
        best, wait = None, None
        for w in wants:
            for i, p in enumerate(w["paths"]):
                if best is not None and i >= best[0]:
                    break
                if i >= SOON and now - w["since"] < SETTLE:
                    left = SETTLE - (now - w["since"])
                    wait = left if wait is None else min(wait, left)
                    break
                if not isinstance(p, str):
                    key, look = p
                    if key not in self.known:
                        try:
                            self.known[key] = look()
                        except Exception:
                            self.known[key] = None
                    p = self.known[key]
                if not p or p in w["skip"]:
                    continue
                with self.lock:
                    held = p in self.items
                if not held:
                    best = (i, p, w)
                    break
        return best, wait

    def _run(self):
        while True:
            self.wake.clear()
            best, wait = self._next()
            if best is None:
                self.wake.wait(wait)
                continue
            i, path, w = best
            if not self._load(path, i):
                w["skip"].add(path)
                with self.lock:         # it may have moved: look it up afresh next time
                    self.known = {k: v for k, v in self.known.items() if v != path}

    def _load(self, path: str, rank: int = 0) -> bool:
        """Read one file, making room by dropping what's needed later or not at all.
        False when it doesn't fit without dropping something needed sooner."""
        try:
            st = os.stat(path)
            if st.st_size > self.limit // 2:
                return False   # a single enormous file: let it stream from disk
            with self.lock:
                if not self._room(st.st_size, rank, dry=True):
                    return False
            with open(path, "rb") as f:
                data = f.read()
            with self.lock:
                if path in self.items:
                    self._drop(path)
                if not self._room(len(data), rank):
                    return False
                self.items[path] = (st.st_mtime, data)
                self.size += len(data)
            log.debug("prefetched %s (%.1f MB)", path, len(data) / 1e6)
            return True
        except (OSError, MemoryError) as e:
            log.info("prefetch failed %s: %s", path, e)
            return False

    def _room(self, need: int, rank: int, dry=False) -> bool:
        """Free `need` bytes. Lock held. Oldest files nobody has queued go first,
        then the ones needed furthest in the future, never one needed sooner."""
        free = self.limit - self.size
        if free >= need:
            return True
        ranks = self._rank()
        gone = [p for p in self.items if p not in ranks]
        gone += sorted((p for p in self.items if ranks.get(p, -1) > rank), key=lambda p: -ranks[p])
        drop = []
        for p in gone:
            if free >= need:
                break
            free += len(self.items[p][1])
            drop.append(p)
        if free < need:
            return False
        if not dry:
            for p in drop:
                self._drop(p)
        return True

    def stats(self):
        with self.lock:
            return {"files": len(self.items), "mb": round(self.size / 1e6, 1),
                    "limit_mb": self.limit // (1024 * 1024)}


cache = FileCache(config.RAM_CACHE_MB)


cut_ahead = None     # set by the server: cuts upcoming CUE tracks out of their album file


def warm(zone, ahead: int = SOON - 1):
    """The zone's queue moved on: hold the current track and what follows."""
    if cut_ahead and zone.kind == "upnp":
        try:
            cut_ahead([zone.track_at(i) for i in range(zone.index, zone.index + 1 + ahead)])
        except RuntimeError:
            pass                    # not on the server's event loop
    if config.RAM_CACHE_MB <= 0:
        return
    library = zone.library

    def path_of(tid):
        def look():
            t = library.track(tid)
            return t["path"] if t and t.get("cue_end") is None else None   # not a whole album image for one track
        return tid, look
    playing = zone.state in ("playing", "buffering")
    upcoming = zone.queue[max(0, zone.index):][:MAX_AHEAD if playing else SOON]
    cache.want(zone.id, [path_of(tid) for tid in upcoming])
