"""AirPlay endpoints (Apple TV, HomePod, AirPlay speakers) via pyatv.

AirPlay carries at most 16-bit/44.1 kHz, so every track is converted to that
(DSD included) and the signal path says so. To stay gapless, the whole queue
is sent as ONE continuous WAV stream: tracks are joined sample-to-sample on
our side, and the Apple TV never sees a track boundary.

Passwords and pairing: a speaker set to "Require password" gets its password
from DATA_DIR/airplay.json (entered once in Settings, kept on the server, never
sent back to the app). An Apple TV or HomePod that shows a code on screen is
paired once (Tonearm asks for the code) and the pairing is kept there too.

Limits worth knowing: the Apple TV's on-screen metadata is set once per
stream (we show the album), and pause/seek restart the stream (~1-2 s).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import struct
import threading
import time

from ..stream import Program
from .base import Zone

log = logging.getLogger("tonearm.airplay")

LATENCY = 2.0          # seconds between feeding audio and hearing it (AirPlay buffer)
AHEAD = 6.0            # how far ahead of playback we decode
BYTES_PER_SEC = 44100 * 4


# ---------------- saved passwords and pairings ----------------
_lock = threading.Lock()


def _auth_path():
    from .. import config
    return config.DATA_DIR / "airplay.json"


def load_auth(identifier: str) -> dict:
    with _lock:
        try:
            return json.loads(_auth_path().read_text()).get(identifier, {})
        except Exception:
            return {}


def save_auth(identifier: str, **fields):
    """Set (or, with None, remove) password / credentials for one device."""
    with _lock:
        p = _auth_path()
        try:
            data = json.loads(p.read_text())
        except Exception:
            data = {}
        cur = data.get(identifier, {})
        for k, v in fields.items():
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v
        if cur:
            data[identifier] = cur
        else:
            data.pop(identifier, None)
        p.write_text(json.dumps(data, indent=1))
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass


def _auth_problem(e: Exception) -> str | None:
    """'password' or 'pin' if a stream failed for want of one."""
    try:
        from pyatv import exceptions as ex
        if isinstance(e, (ex.NoCredentialsError, ex.InvalidCredentialsError)):
            return "pin"
        if isinstance(e, ex.AuthenticationError):
            return "password"
    except ImportError:
        pass
    t = str(e).lower()
    if "credential" in t or "pair" in t or "470" in t:
        return "pin"
    if "password" in t or "401" in t or "403" in t or "auth" in t:
        return "password"
    return None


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
        self.needs = None          # "password" | "pin" after a refused stream
        self._pairing = None       # pyatv pairing handler while a code is being entered
        self._apply_auth()

    # ----- passwords and pairing -----
    def _services(self):
        from pyatv.const import Protocol
        return [sv for sv in (self.conf.get_service(Protocol.RAOP), self.conf.get_service(Protocol.AirPlay)) if sv]

    def _apply_auth(self):
        a = load_auth(self.conf.identifier)
        try:
            from pyatv.const import Protocol
            for sv in self._services():
                sv.password = a.get("password")
                sv.credentials = a.get("credentials", {}).get(sv.protocol.name)
        except ImportError:
            pass

    def airplay_info(self) -> dict:
        a = load_auth(self.conf.identifier)
        need_pw, pairing = False, "NotNeeded"
        try:
            for sv in self._services():
                need_pw = need_pw or bool(sv.requires_password)
                if sv.pairing.name in ("Mandatory", "Optional") and pairing != "Mandatory":
                    pairing = sv.pairing.name
        except Exception:
            pass
        return {"needs_password": need_pw, "has_password": bool(a.get("password")),
                "pairing": pairing, "paired": bool(a.get("credentials")),
                "pairing_in_progress": self._pairing is not None, "prompt": self.needs}

    def to_dict(self) -> dict:
        d = super().to_dict()
        d["airplay"] = self.airplay_info()
        return d

    async def set_password(self, password: str | None):
        save_auth(self.conf.identifier, password=(password or None))
        self._apply_auth()
        if self.needs == "password":
            self.needs, self.error = None, None
        await self._teardown()          # next play connects with it
        self.notify()

    async def forget_pairing(self):
        save_auth(self.conf.identifier, credentials=None)
        self._apply_auth()
        await self._teardown()
        self.notify()

    def _pair_protocol(self):
        from pyatv.const import Protocol
        for sv in self._services():
            if sv.pairing.name in ("Mandatory", "Optional"):
                return sv.protocol
        return Protocol.RAOP

    async def pair_begin(self) -> dict:
        """Ask the device to show a code (Apple TV, HomePod, 'Require code' speakers)."""
        import pyatv
        await self._teardown()
        if self._pairing:
            try:
                await self._pairing.close()
            except Exception:
                pass
        proto = self._pair_protocol()
        self._pairing = await pyatv.pair(self.conf, proto, asyncio.get_running_loop(), name="Tonearm")
        self._pairing_proto = proto
        await self._pairing.begin()
        self.notify()
        return {"shows_code": bool(self._pairing.device_provides_pin)}

    async def pair_finish(self, pin: str) -> bool:
        h = self._pairing
        if h is None:
            raise RuntimeError("Start pairing first; the code shown on the device is only good for that attempt.")
        try:
            h.pin(int(str(pin).strip()))
            await h.finish()
            ok = bool(h.has_paired)
            if ok:
                a = load_auth(self.conf.identifier).get("credentials", {})
                a[self._pairing_proto.name] = h.service.credentials
                save_auth(self.conf.identifier, credentials=a)
                self._apply_auth()
                if self.needs == "pin":
                    self.needs, self.error = None, None
            return ok
        finally:
            self._pairing = None
            try:
                await h.close()
            except Exception:
                pass
            self.notify()

    async def pair_cancel(self):
        h, self._pairing = self._pairing, None
        if h:
            try:
                await h.close()
            except Exception:
                pass
        self.notify()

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
        self.needs = None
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
            self.needs = _auth_problem(e)
            if self.needs == "password":
                self.error = (f"{self.name} asked for its AirPlay password" +
                              (" and the saved one was refused." if load_auth(self.conf.identifier).get("password") else "."))
            elif self.needs == "pin":
                self.error = f"{self.name} needs to be paired: enter the code it shows."
            else:
                self.error = str(e)
            if self.needs and self.atv is not None:
                try:
                    self.atv.close()
                except Exception:
                    pass
                self.atv = None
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
