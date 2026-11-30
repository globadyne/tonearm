"""AirPlay endpoints (Apple TV, HomePod, AirPlay speakers) via pyatv.

AirPlay carries at most 16-bit/44.1 kHz, so every track is converted to that
(DSD included) and the signal path says so. To stay gapless, the whole queue
is sent as ONE continuous WAV stream: tracks are joined sample-to-sample on
our side, and the Apple TV never sees a track boundary.

Limits worth knowing: the Apple TV's on-screen metadata is set once per
stream (we show the album), and pause/seek restart the stream (~1-2 s).
"""
from __future__ import annotations

import asyncio
import logging
import struct
import time

from ..stream import Program
from .base import Zone

log = logging.getLogger("tonearm.airplay")

LATENCY = 2.0          # seconds between feeding audio and hearing it (AirPlay buffer)
AHEAD = 6.0            # how far ahead of playback we decode
BYTES_PER_SEC = 44100 * 4


def wav_header() -> bytes:
    size = 0x7FFFFFF0
    return (b"RIFF" + struct.pack("<I", size + 36) + b"WAVE" +
            b"fmt " + struct.pack("<IHHIIHH", 16, 1, 2, 44100, BYTES_PER_SEC, 4, 16) +
            b"data" + struct.pack("<I", size))


class AirPlayZone(Zone):
    kind = "airplay"
    native_dsd = False

    def __init__(self, conf, library, notify, loop_factory):
        super().__init__("airplay:" + conf.identifier, conf.name, library, notify)
        self.conf = conf
        self._connect = loop_factory
        self.atv = None
        self._session: asyncio.Task | None = None
        self._feeder: asyncio.Task | None = None
        self._ticker: asyncio.Task | None = None
        self._timeline: list[tuple[float, int, float, dict]] = []   # (stream_t, qi, track_pos, sp)
        self._t0: float | None = None
        self._fed = 0.0
        self.volume = 50   # AirPlay can't report volume until connected; assume mid
        self.details = {"model": str(getattr(conf.device_info, "model_str", "") or ""),
                        "max": "16/44.1"}

    async def _ensure(self):
        if self.atv is None:
            self.atv = await self._connect(self.conf)
        return self.atv

    async def _teardown(self):
        for t in (self._feeder, self._ticker, self._session):
            if t and not t.done():
                t.cancel()
        for t in (self._feeder, self._ticker, self._session):
            if t:
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass
        self._feeder = self._ticker = self._session = None
        if self.atv is not None:
            try:
                self.atv.close()
            except Exception:
                pass
            self.atv = None

    async def start(self, index: int, position: float):
        await self._teardown()
        if not self.track_at(index):
            return
        self.index = index
        self.state = "buffering"
        self.error = None
        self.set_position(position, playing=False)
        self.notify()

        reader = asyncio.StreamReader(limit=2 ** 22)
        reader.feed_data(wav_header())
        self._timeline = []
        self._fed = 0.0
        self._t0 = None
        program = Program(self.track_at, "airplay", index, position)
        self._feeder = asyncio.create_task(self._feed(program, reader))
        self._session = asyncio.create_task(self._run(reader))
        self._ticker = asyncio.create_task(self._tick())

    async def _feed(self, program: Program, reader: asyncio.StreamReader):
        try:
            async for seg in program.segments():
                self._timeline.append((self._fed, seg.index, seg.start, seg.path.to_dict()))
                async for chunk in seg.chunks:
                    reader.feed_data(chunk)
                    self._fed += len(chunk) / BYTES_PER_SEC
                    # throttle: stay at most AHEAD seconds in front of playback
                    while self._t0 is None and self._fed > AHEAD:
                        await asyncio.sleep(0.05)
                    while self._t0 is not None and self._fed - (time.monotonic() - self._t0) > AHEAD:
                        await asyncio.sleep(0.1)
            self._timeline.append((self._fed, -1, 0.0, {}))   # end marker
        finally:
            reader.feed_eof()

    async def _run(self, reader):
        from pyatv.interface import MediaMetadata
        try:
            atv = await self._ensure()
            first = self.track_at(self.index) or {}
            art = None
            if first.get("album_id"):
                art = self.library_art(first["album_id"])
            meta = MediaMetadata(title=first.get("album"), artist=first.get("album_artist"),
                                 album=first.get("album"), artwork=art)
            self._t0 = time.monotonic() + LATENCY
            await atv.stream.stream_file(reader, metadata=meta, override_missing_metadata=True)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("%s: stream failed: %s", self.name, e)
            self.error = str(e)
        finally:
            if self.state != "paused":
                self.state = "stopped"
            self.notify()

    def library_art(self, album_id):
        from .. import config
        row = self.library.album(album_id)
        key = row.get("art_key") if row else None
        p = config.ART_DIR / f"{key}.jpg" if key else None
        return p.read_bytes() if p and p.exists() else None

    async def _tick(self):
        """Map elapsed stream time to queue index + track position."""
        last_index = None
        while True:
            await asyncio.sleep(0.5)
            if self._t0 is None or not self._timeline:
                continue
            st = time.monotonic() - self._t0
            if st < 0:
                continue
            entry = None
            for e in self._timeline:
                if e[0] <= st:
                    entry = e
                else:
                    break
            if entry is None:
                continue
            seg_t, qi, track_pos, sp = entry
            if qi == -1:
                self.state = "stopped"
                self.set_position(0, playing=False)
                self.notify()
                return
            self.index = qi
            self.signal_path = sp
            self.state = "playing"
            self.set_position(track_pos + (st - seg_t), playing=True)
            if qi != last_index:
                last_index = qi
                self.notify()

    async def pause(self):
        pos = self.current_position()
        self.state = "paused"
        await self._teardown()
        self.set_position(pos, playing=False)
        self.notify()

    async def resume(self):
        await self.start(self.index, self.position)

    async def stop(self):
        await self._teardown()
        self.state = "stopped"
        self.set_position(0, playing=False)
        self.notify()

    async def set_volume(self, volume: int):
        atv = await self._ensure()
        await atv.audio.set_volume(float(volume))
        self.volume = int(volume)
        self.notify()

    async def set_mute(self, muted: bool):
        atv = await self._ensure()
        if muted:
            self._unmute_to = self.volume if self.volume else 50
            await atv.audio.set_volume(0.0)
        else:
            await atv.audio.set_volume(float(getattr(self, "_unmute_to", 50)))
        self.muted = bool(muted)
        self.notify()

    async def queue_changed(self):
        # Already-decoded audio is ahead of playback; edits after the current
        # track take effect because Program reads the queue lazily.
        pass


class AirPlayDiscovery:
    def __init__(self, manager, library):
        self.manager = manager
        self.library = library
        self.known: set[str] = set()

    async def _connect(self, conf):
        import pyatv
        return await pyatv.connect(conf, asyncio.get_running_loop())

    async def run(self):
        try:
            import pyatv
            from pyatv.const import Protocol
        except ImportError:
            log.warning("pyatv not installed; AirPlay disabled")
            return
        while True:
            try:
                confs = await pyatv.scan(asyncio.get_running_loop(), timeout=5)
                for conf in confs:
                    if conf.identifier in self.known:
                        continue
                    if not conf.get_service(Protocol.RAOP):
                        continue
                    self.known.add(conf.identifier)
                    self.manager.add(AirPlayZone(conf, self.library, self.manager.notify, self._connect))
                    log.info("AirPlay device found: %s", conf.name)
            except Exception:
                log.exception("AirPlay discovery failed")
            await asyncio.sleep(120)
