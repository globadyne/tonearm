"""RAM cache for upcoming tracks.

Music lives on hard drives, which can be seeking for another job or spun down.
When a track starts, the next ones in the queue are read into memory in the
background, so the renderer (or decoder) gets them instantly at the gapless
transition. Bytes are cached verbatim: serving from RAM is still bit-identical.
"""
from __future__ import annotations

import logging
import os
import threading
from collections import OrderedDict

from . import config

log = logging.getLogger("tonearm.prefetch")


class FileCache:
    def __init__(self, limit_mb: int):
        self.limit = limit_mb * 1024 * 1024
        self.items: OrderedDict[str, tuple[float, bytes]] = OrderedDict()   # path -> (mtime, data)
        self.size = 0
        self.lock = threading.Lock()
        self.loading: set[str] = set()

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

    def _load(self, path: str):
        try:
            st = os.stat(path)
            if st.st_size > self.limit // 2:
                return   # a single enormous file: let it stream from disk
            with open(path, "rb") as f:
                data = f.read()
            with self.lock:
                if path in self.items:
                    self._drop(path)
                while self.items and self.size + len(data) > self.limit:
                    self._drop(next(iter(self.items)))
                self.items[path] = (st.st_mtime, data)
                self.size += len(data)
            log.debug("prefetched %s (%.1f MB)", path, len(data) / 1e6)
        except OSError as e:
            log.info("prefetch failed %s: %s", path, e)
        finally:
            with self.lock:
                self.loading.discard(path)

    def prefetch(self, paths: list[str]):
        """Load files in the background, in order."""
        todo = []
        with self.lock:
            for p in paths:
                if p and p not in self.items and p not in self.loading:
                    self.loading.add(p)
                    todo.append(p)
        if todo:
            threading.Thread(target=lambda: [self._load(p) for p in todo], daemon=True,
                             name="prefetch").start()

    def stats(self):
        with self.lock:
            return {"files": len(self.items), "mb": round(self.size / 1e6, 1),
                    "limit_mb": self.limit // (1024 * 1024)}


cache = FileCache(config.RAM_CACHE_MB)


cut_ahead = None     # set by the server: cuts upcoming CUE tracks out of their album file


def warm(zone, ahead: int = 2):
    """Prefetch the current and next `ahead` tracks of a zone's queue."""
    if cut_ahead and zone.kind == "upnp":
        try:
            cut_ahead([zone.track_at(i) for i in range(zone.index, zone.index + 1 + ahead)])
        except RuntimeError:
            pass                    # not on the server's event loop
    if config.RAM_CACHE_MB <= 0:
        return
    paths = []
    for i in range(zone.index, min(zone.index + 1 + ahead, len(zone.queue))):
        t = zone.track_at(i)
        if t and t.get("cue_end") is None:      # not a whole album image for one track
            paths.append(t["path"])
    cache.prefetch(paths)
