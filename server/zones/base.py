"""Zone: a playback endpoint with its own queue and transport state."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

log = logging.getLogger("tonearm.zone")


class Zone:
    kind = "base"
    native_dsd = False

    def __init__(self, zone_id: str, name: str, library, notify: Callable[["Zone"], None]):
        self.id = zone_id
        self.name = name
        self.library = library
        self._notify = notify
        self.queue: list[int] = []
        self.index = 0
        self.base: list[int] = []         # the queue as put together by the listener; repeat adds it again
        self.repeat = False
        self.restored = False             # set once the saved queue has been looked up (zones/saved.py)
        self.state = "stopped"          # stopped | playing | paused | buffering
        self.position = 0.0
        self._pos_anchor: tuple[float, float] | None = None  # (wall time, position) while playing
        self.volume: int | None = None     # 0-100; None = unknown; -1 = fixed (no control)
        self.muted = False
        self.signal_path: dict | None = None
        self.online = True
        self.error: str | None = None
        self.details: dict = {}
        self._native_db: tuple[float, float] | None = None   # device takes SetVolumeDB in this range
        self.volume_db: float | None = None
        self.vol_note: str | None = None                       # e.g. "Capped at the safety limit"

    # ----- helpers -----
    def notify(self):
        self._notify(self)

    def track_at(self, i: int) -> dict | None:
        if 0 <= i < len(self.queue):
            return self.library.track(self.queue[i])
        return None

    def set_position(self, pos: float, playing: bool | None = None):
        self.position = max(0.0, pos)
        playing = self.state == "playing" if playing is None else playing
        self._pos_anchor = (time.monotonic(), self.position) if playing else None

    def current_position(self) -> float:
        if self._pos_anchor and self.state == "playing":
            t0, p0 = self._pos_anchor
            return p0 + (time.monotonic() - t0)
        return self.position

    # ----- volume in the device's own terms, with safety limits -----
    def vol_scale(self):
        from .. import volume
        return volume.Scale(volume.settings(self.id), self._native_db)

    def vol_display(self, sc=None) -> float | None:
        if self.volume is None or self.volume < 0:
            return None
        sc = sc or self.vol_scale()
        if sc.mode == "native_db":
            return self.volume_db
        return sc.from_number(self.volume)

    async def _apply_display(self, x: float, sc):
        """Set the device to display value x (subclasses that take dB override this)."""
        await self.set_volume(sc.to_number(x))

    async def set_volume_display(self, x: float):
        from .. import volume
        if self.volume is None or self.volume < 0:
            return
        sc = self.vol_scale()
        x, note = volume.apply_limits(sc.s, self.vol_display(sc), float(x))
        x = sc.snap(x)
        if sc.s["limit"] is not None and x > sc.s["limit"]:      # snapping must not cross the limit
            x = sc.snap(sc.s["limit"] - sc.step / 2)
        await self._apply_display(x, sc)
        self.vol_note = note
        self.notify()

    async def enforce_volume_limit(self) -> bool:
        """The device was turned up past the limit by hand: turn it back down."""
        if self.volume is None or self.volume < 0:
            return False
        sc = self.vol_scale()
        cur = self.vol_display(sc)
        if sc.s["enforce"] and sc.s["limit"] is not None and cur is not None and cur > sc.s["limit"] + 1e-6:
            await self._apply_display(sc.s["limit"], sc)
            self.vol_note = "Turned back down to the safety limit"
            self.notify()
            return True
        return False

    async def guard_start_volume(self):
        """Playback is starting: never louder than the zone's start limit."""
        if self.volume is None or self.volume < 0:
            return
        sc = self.vol_scale()
        cur = self.vol_display(sc)
        lim = sc.s["start_max"]
        if lim is not None and cur is not None and cur > lim:
            await self._apply_display(lim, sc)
            self.vol_note = "Lowered to the start volume limit"

    def to_dict(self) -> dict:
        cur = self.track_at(self.index)
        return {
            "id": self.id, "name": self.name, "kind": self.kind,
            "native_dsd": self.native_dsd, "online": self.online,
            "state": self.state, "position": round(self.current_position(), 2),
            "index": self.index, "queue": self.queue, "repeat": self.repeat, "volume": self.volume, "muted": self.muted,
            "now_playing": cur, "signal_path": self.signal_path,
            "error": self.error, "details": self.details,
            "vol": self._vol_dict(), "vol_note": self.vol_note,
        }

    def _vol_dict(self):
        if self.volume is None or self.volume < 0:
            return None
        try:
            sc = self.vol_scale()
            return sc.describe(self.vol_display(sc))
        except Exception:
            return None

    # ----- queue operations (shared) -----
    async def play_tracks(self, track_ids: list[int], start_index: int = 0, start_pos: float = 0.0):
        self.queue, self.base = list(track_ids), list(track_ids)
        self.index = max(0, min(start_index, len(self.queue) - 1))
        await self.start(self.index, start_pos)

    # Repeat adds the same tracks to the end of the queue again, in good time before it runs
    # out. So every kind of endpoint plays on without a gap, as with any other next track.
    def _keep_repeating(self) -> bool:
        if not self.repeat or not self.base or not self.queue or len(self.queue) - self.index > 3:
            return False
        while len(self.queue) - self.index <= 3:
            self.queue.extend(self.base)
        return True

    async def set_repeat(self, on: bool):
        self.repeat = bool(on)
        if not self.repeat and len(self.queue) > len(self.base) > 0:
            end = -(-(self.index + 1) // len(self.base)) * len(self.base)     # finish this round
            del self.queue[end:]
        else:
            self._keep_repeating()
        await self.queue_changed()
        self.notify()

    def _edited(self):
        """The listener changed the queue: that's what repeats from now on."""
        if not self.repeat or len(self.queue) <= len(self.base):
            self.base = list(self.queue)

    async def enqueue(self, track_ids: list[int], next_up: bool = False):
        if next_up and self.queue:
            at = self.index + 1
            self.queue[at:at] = track_ids
        else:
            self.queue.extend(track_ids)
        if self.repeat and len(self.queue) - len(track_ids) > len(self.base):
            self.base += track_ids          # already into the repeats: part of the next round
        else:
            self.base = list(self.queue)
        await self.queue_changed()
        if self.state == "stopped" and len(self.queue) == len(track_ids):
            await self.start(0, 0)
        self.notify()

    async def remove(self, qi: int):
        if not (0 <= qi < len(self.queue)) or qi == self.index:
            return
        gone = self.queue[qi]
        del self.queue[qi]
        if self.repeat and gone in self.base and len(self.base) > 1:
            self.base.remove(gone)
        else:
            self._edited()
        if qi < self.index:
            self.index -= 1
        await self.queue_changed()
        self.notify()

    async def move(self, src: int, dst: int):
        if not (0 <= src < len(self.queue)) or not (0 <= dst < len(self.queue)):
            return
        tid = self.queue.pop(src)
        self.queue.insert(dst, tid)
        if src == self.index:
            self.index = dst
        elif src < self.index <= dst:
            self.index -= 1
        elif dst <= self.index < src:
            self.index += 1
        self._edited()
        await self.queue_changed()
        self.notify()

    async def clear(self):
        await self.stop()
        self.queue, self.index, self.base = [], 0, []
        self.notify()

    async def next(self):
        if self.index + 1 < len(self.queue):
            await self.start(self.index + 1, 0)

    async def previous(self):
        if self.current_position() > 3 or self.index == 0:
            await self.seek(0)
        else:
            await self.start(self.index - 1, 0)

    async def jump(self, qi: int):
        if 0 <= qi < len(self.queue):
            await self.start(qi, 0)

    async def toggle(self):
        if self.state == "playing":
            await self.pause()
        elif self.state == "paused":
            await self.resume()
        elif self.queue:
            await self.start(self.index, self.position)

    # ----- implemented by endpoint types -----
    async def start(self, index: int, position: float):
        raise NotImplementedError

    async def pause(self):
        raise NotImplementedError

    async def resume(self):
        raise NotImplementedError

    async def stop(self):
        raise NotImplementedError

    async def seek(self, position: float):
        await self.start(self.index, position)

    async def set_volume(self, volume: int):
        pass

    async def set_mute(self, muted: bool):
        pass

    async def queue_changed(self):
        """Called after queue edits; endpoints that pre-load the next track refresh it."""

    async def close(self):
        await self.stop()


class ZoneManager:
    def __init__(self, library):
        self.library = library
        self.zones: dict[str, Zone] = {}
        self.listeners: set[asyncio.Queue] = set()
        self.discovery_tasks: list[asyncio.Task] = []
        self._warmed: dict[str, tuple] = {}
        self._ram: dict[str, tuple] = {}
        self.on_track_change = None

    def notify(self, zone: Zone):
        from . import saved
        if zone._keep_repeating():
            try:
                asyncio.get_running_loop().create_task(zone.queue_changed())
            except RuntimeError:
                pass
        saved.note(zone)
        key = (zone.index, tuple(zone.queue[zone.index:zone.index + 3]))
        if self._warmed.get(zone.id) != key and zone.queue:
            self._warmed[zone.id] = key
            if self.on_track_change:
                self.on_track_change(zone)
        # the whole rest of the queue is read into memory, so any change to it counts
        ram = (zone.index, zone.state in ("playing", "buffering"), hash(tuple(zone.queue[max(0, zone.index):])))
        if self._ram.get(zone.id) != ram and zone.queue:
            self._ram[zone.id] = ram
            from ..prefetch import warm
            warm(zone)
        msg = {"type": "zone", "zone": zone.to_dict()}
        for q in list(self.listeners):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass

    def broadcast(self, msg: dict):
        for q in list(self.listeners):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass

    def add(self, zone: Zone):
        from . import saved
        try:
            saved.restore(zone)
        except Exception:
            log.exception("couldn't restore the queue of %s", zone.name)
        self.zones[zone.id] = zone
        self.broadcast({"type": "zones", "zones": self.summary()})

    def remove(self, zone_id: str):
        self.zones.pop(zone_id, None)
        self.broadcast({"type": "zones", "zones": self.summary()})

    def summary(self):
        return [z.to_dict() for z in self.zones.values()]

    def get(self, zone_id: str) -> Zone:
        z = self.zones.get(zone_id)
        if not z:
            raise KeyError(zone_id)
        return z
