"""UPnP/DLNA renderers (e.g. Eversolo DMP-A8).

The renderer pulls the original file over HTTP and decodes it itself, so the
bits that reach it are exactly the bits on disk, DSF/DFF included. Gapless
playback uses SetNextAVTransportURI: the next track is handed to the renderer
while the current one plays, and the renderer switches with no gap.

Formats the renderer does not advertise are transcoded to FLAC at their native
rate and depth (lossless; PCM content stays bit-identical). DSD to a renderer
without DSD support becomes FLAC 24/176.4 or 24/352.8, flagged as converted.
"""
from __future__ import annotations

import asyncio
import os
import html
import logging
import socket
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

import aiohttp

from .. import cue
from .base import Zone

log = logging.getLogger("tonearm.upnp")

SSDP_ADDR = ("239.255.255.250", 1900)
RENDERER_ST = "urn:schemas-upnp-org:device:MediaRenderer:1"
AVT = "urn:schemas-upnp-org:service:AVTransport:1"
RC = "urn:schemas-upnp-org:service:RenderingControl:1"
CM = "urn:schemas-upnp-org:service:ConnectionManager:1"

MIME = {
    ".flac": ["audio/flac", "audio/x-flac"],
    ".dsf": ["audio/x-dsf", "audio/dsf", "audio/x-dsd", "audio/dsd"],
    ".dff": ["audio/x-dff", "audio/dff", "audio/x-dsd", "audio/dsd"],
    ".wav": ["audio/wav", "audio/x-wav", "audio/wave"],
    ".aif": ["audio/aiff", "audio/x-aiff"], ".aiff": ["audio/aiff", "audio/x-aiff"],
    ".m4a": ["audio/mp4", "audio/x-m4a", "audio/m4a"], ".alac": ["audio/mp4", "audio/x-m4a"],
    ".mp3": ["audio/mpeg", "audio/mp3"], ".ogg": ["audio/ogg"], ".opus": ["audio/ogg"],
    ".wv": ["audio/x-wavpack"], ".ape": ["audio/x-ape", "audio/ape"],
}
DLNA_FLAGS = "DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000"

_NS = {"d": "urn:schemas-upnp-org:device-1-0"}


def _hms(sec: float) -> str:
    sec = max(0, int(sec))
    return f"{sec // 3600}:{sec % 3600 // 60:02}:{sec % 60:02}"


def _sec(hms: str | None) -> float:
    if not hms or hms in ("NOT_IMPLEMENTED", ""):
        return 0.0
    try:
        parts = [float(p) for p in hms.split(":")]
        while len(parts) < 3:
            parts.insert(0, 0)
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    except ValueError:
        return 0.0


class SoapError(Exception):
    def __init__(self, code, desc):
        super().__init__(f"UPnP error {code}: {desc}")
        self.code = code


class Renderer:
    def __init__(self, location: str, session: aiohttp.ClientSession):
        self.location = location
        self.session = session
        self.services: dict[str, str] = {}
        self.name = self.udn = self.manufacturer = self.model = ""
        self.sink_protocols: set[str] = set()
        self.xml = ""

    async def load(self, cached: dict | None = None):
        """Read the device description (from the renderer, or as remembered while it's off)."""
        if cached:
            text = cached["xml"]
        else:
            async with self.session.get(self.location, timeout=aiohttp.ClientTimeout(total=5)) as r:
                text = await r.text()
        self.xml = text
        root = ET.fromstring(text)
        dev = root.find("d:device", _NS)
        base = self.location
        url_base = root.findtext("d:URLBase", namespaces=_NS)
        if url_base:
            base = url_base
        self.name = dev.findtext("d:friendlyName", "", _NS)
        self.udn = dev.findtext("d:UDN", "", _NS)
        self.manufacturer = dev.findtext("d:manufacturer", "", _NS)
        self.model = dev.findtext("d:modelName", "", _NS)
        for svc in root.iter("{urn:schemas-upnp-org:device-1-0}service"):
            st = svc.findtext("d:serviceType", "", _NS)
            ctrl = svc.findtext("d:controlURL", "", _NS)
            for want in (AVT, RC, CM):
                if st.startswith(want[:-1]):
                    self.services[want] = urllib.parse.urljoin(base, ctrl)
        if AVT not in self.services:
            raise ValueError("no AVTransport")
        if cached:
            self.sink_protocols = set(cached.get("sink") or [])
            return
        try:
            res = await self.call(CM, "GetProtocolInfo", {})
            self.sink_protocols = {p.strip() for p in (res.get("Sink") or "").split(",") if p.strip()}
        except Exception:
            log.debug("GetProtocolInfo failed for %s", self.name, exc_info=True)

    def accepts(self, mimes: list[str]) -> str | None:
        """The first of the given MIME types the renderer advertises, if any."""
        if not self.sink_protocols:
            return None
        lowered = {p.split(":")[2].lower() for p in self.sink_protocols if p.count(":") >= 3}
        for m in mimes:
            if m in lowered:
                return m
        return None

    @property
    def dsd_capable(self) -> bool:
        return bool(self.accepts(MIME[".dsf"] + MIME[".dff"]))

    async def call(self, service: str, action: str, args: dict, instance=True) -> dict:
        url = self.services[service]
        body_args = ""
        if instance and service != CM:
            body_args += "<InstanceID>0</InstanceID>"
        for k, v in args.items():
            body_args += f"<{k}>{html.escape(str(v), quote=False)}</{k}>"
        envelope = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="{service}">{body_args}</u:{action}>'
            "</s:Body></s:Envelope>")
        headers = {"Content-Type": 'text/xml; charset="utf-8"',
                   "SOAPACTION": f'"{service}#{action}"'}
        async with self.session.post(url, data=envelope.encode(), headers=headers,
                                     timeout=aiohttp.ClientTimeout(total=6)) as r:
            text = await r.text()
            status = r.status
        root = ET.fromstring(text)
        if status >= 400:
            code = root.findtext(".//{urn:schemas-upnp-org:control-1-0}errorCode") or str(status)
            desc = root.findtext(".//{urn:schemas-upnp-org:control-1-0}errorDescription") or ""
            raise SoapError(code, desc)
        out = {}
        for el in root.iter():
            if el.tag.endswith("Response"):
                for child in el:
                    out[child.tag.split("}")[-1]] = child.text
        return out


async def ssdp_search(timeout: float = 3.0, host: str | None = None) -> set[str]:
    """M-SEARCH for media renderers; returns description URLs. With host, the
    search goes straight to that address (works across subnets and VLANs)."""
    loop = asyncio.get_running_loop()
    found: set[str] = set()

    class Proto(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            for line in data.decode(errors="ignore").split("\r\n"):
                if line.lower().startswith("location:"):
                    found.add(line.split(":", 1)[1].strip())

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    sock.bind(("", 0))
    transport, _ = await loop.create_datagram_endpoint(Proto, sock=sock)
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
           f"MX: 2\r\nST: {RENDERER_ST}\r\n\r\n").encode()
    try:
        for _ in range(2):
            transport.sendto(msg, (host, int(os.environ.get("TONEARM_SSDP_PORT", "1900"))) if host else SSDP_ADDR)
            await asyncio.sleep(timeout / 2)
    finally:
        transport.close()
    return found


class UpnpZone(Zone):
    kind = "upnp"

    def __init__(self, renderer: Renderer, library, notify, media_base: str):
        super().__init__("upnp:" + (renderer.udn or renderer.location), renderer.name, library, notify)
        self.r = renderer
        self.media_base = media_base   # e.g. http://192.168.1.10:8686
        self.native_dsd = renderer.dsd_capable
        self.gapless_supported: bool | None = None   # learned on first SetNext
        self._expected_next: str | None = None
        self._current_uri: str | None = None
        self._user_stopped = True
        self._poller: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._last_seen = time.monotonic()
        self._volume_busy = False
        self.details = {"manufacturer": renderer.manufacturer, "model": renderer.model,
                        "dsd": self.native_dsd, "gapless": None}
        # power: on with Wake-on-LAN (MAC learned while it's on), off via the Eversolo's own API
        from . import power
        saved = power.load().get(renderer.udn, {})
        self.mac: str | None = saved.get("mac")
        self.eversolo = power.is_eversolo(renderer.manufacturer, renderer.model)
        self.power_state: str | None = None      # None (follows online) | waking | turning_off
        self._screen_on: bool | None = None      # what the Eversolo's display was last told
        self._screen_track = None
        self._idle_since: float | None = None
        self._learned = False
        self.rediscover = None                   # set by discovery: look for the renderer now

    def to_dict(self) -> dict:
        d = super().to_dict()
        state = self.power_state or ("on" if self.online else "off")
        d["power"] = {"state": state, "can_on": bool(self.mac), "can_off": self.eversolo and self.online,
                      "eversolo": self.eversolo}
        return d

    @property
    def ip(self) -> str | None:
        from . import power
        return power.host_of(self.r.location)

    async def _learn(self):
        """While it's on: remember the renderer, and its MAC for waking it later."""
        from . import power
        self._learned = True
        mac = None
        if self.eversolo:
            info = await power.eversolo_info(self.r.session, self.ip)
            if info:
                mac = power.norm_mac(info.get("net_mac") or info.get("mac"))
        mac = mac or await asyncio.to_thread(power.arp_mac, self.ip or "")
        if mac and mac != self.mac:
            log.info("%s: MAC %s (for turning it on)", self.name, mac)
            self.mac = mac
            self.notify()
        power.remember(self.r.udn, location=self.r.location, xml=self.r.xml, sink=sorted(self.r.sink_protocols),
                       name=self.name, mac=self.mac, eversolo=self.eversolo)

    async def power_on(self, wait: float = 90.0) -> bool:
        """Wake the renderer and wait until it answers again."""
        from . import power
        if self.online and self.power_state is None:
            return True
        if not self.mac:
            raise RuntimeError(f"{self.name} can't be turned on from here yet: Tonearm learns how "
                               "the first time it sees it switched on")
        self.power_state = "waking"
        self.error = None
        self.notify()
        try:
            await power.wake(self.mac, self.ip)
            t0 = time.monotonic()
            while time.monotonic() - t0 < wait:
                if self.online and await self._answers():
                    log.info("%s is on (%.0f s)", self.name, time.monotonic() - t0)
                    return True
                if self.rediscover and int(time.monotonic() - t0) % 6 == 0:
                    asyncio.create_task(self.rediscover())        # its address may have changed
                if int(time.monotonic() - t0) % 15 == 14:
                    await power.wake(self.mac, self.ip)            # some need a second nudge
                await asyncio.sleep(1.0)
            self.error = f"{self.name} didn't come on. Is wake from network enabled on it?"
            return False
        finally:
            self.power_state = None
            self.notify()

    async def _follow_screen(self):
        """Eversolo display: on while music plays (re-sent at each new track, which
        resets its screensaver), off a while after it stops. Off unless chosen."""
        from . import power
        st = power.screen_settings(self.id)
        if not st["screen_follow"]:
            return
        if self.state == "playing":
            self._idle_since = None
            t = (self.index, self.queue[self.index] if 0 <= self.index < len(self.queue) else None)
            if self._screen_on is not True or t != self._screen_track:
                if await power.eversolo_screen(self.r.session, self.ip, True):
                    self._screen_on, self._screen_track = True, t
        else:
            if self._idle_since is None:
                self._idle_since = time.monotonic()
            if self._screen_on is not False and time.monotonic() - self._idle_since >= st["screen_off_delay"]:
                if await power.eversolo_screen(self.r.session, self.ip, False):
                    self._screen_on = False

    async def _answers(self) -> bool:
        try:
            await self.r.call(AVT, "GetTransportInfo", {})
            return True
        except Exception:
            return False

    async def power_off(self) -> bool:
        from . import power
        if not self.eversolo:
            raise RuntimeError(f"{self.name} has no network power-off; use its remote")
        try:
            await self.stop()
        except Exception:
            pass
        self.power_state = "turning_off"
        self.notify()
        ok = await power.eversolo_power_off(self.r.session, self.ip)
        if ok:
            await asyncio.sleep(3)
            self.online = False
        self.power_state = None
        self.notify()
        return ok

    # ----- URLs & metadata -----
    def _delivery(self, track: dict) -> tuple[str, str, bool]:
        """(url path, mime, transcoded?) for a track on this renderer."""
        ext = cue.ext(track)
        mimes = MIME.get(ext, ["application/octet-stream"])
        dst = track.get("codec") == "DST"
        mime = None if dst else self.r.accepts(mimes)
        if mime is None and not self.r.sink_protocols and ext in (".flac", ".wav", ".dsf", ".dff", ".mp3", ".m4a"):
            mime = mimes[0]  # renderer didn't list formats; trust common ones
        up = self._upsample_mime(track)
        if up:
            return f"/up/{track['id']}.dff", up, "upsampled"
        eqm = self._eq_mime(track)
        if eqm:
            return f"/up/{track['id']}.wav", eqm, "eq"
        if mime:
            return f"/media/{track['id']}{ext}", mime, False
        return f"/transcode/{track['id']}.flac", "audio/flac", True

    def _upsample_mime(self, track: dict) -> str | None:
        """The DFF mime type to use when this zone upsamples PCM to DSD, else None."""
        from .. import dsp, upstream
        s = dsp.settings(self.id)
        if not upstream.wanted(track, s) or not dsp.engine_path():
            return None
        mime = self.r.accepts(MIME[".dff"])
        if mime is None and not self.r.sink_protocols:
            mime = MIME[".dff"][0]
        return mime

    def _eq_mime(self, track: dict) -> str | None:
        """WAV mime when this zone's EQ applies to the track (PCM files; DSD plays untouched)."""
        from .. import dsp, upstream
        from .. import eq as eqmod
        if track.get("is_dsd") or not dsp.engine_path() or not eqmod.engine_config(self.id):
            return None
        if not 0 < (track.get("sample_rate") or 0) <= upstream.MAX_SOURCE_RATE:
            return None
        mime = self.r.accepts(MIME[".wav"])
        if mime is None and not self.r.sink_protocols:
            mime = MIME[".wav"][0]
        return mime

    def _uri(self, qi: int, track: dict) -> tuple[str, str, bool]:
        path, mime, tx = self._delivery(track)
        uri = f"{self.media_base}{path}?z={urllib.parse.quote(self.id)}&q={qi}"
        if tx == "upsampled":
            # a new URL when the settings change, so the renderer can't reuse an old stream
            from .. import dsp
            s = dsp.settings(self.id)
            uri += f"&v={s['dsd']}.{s['filter']}.{s['modulator']}.{s.get('gain_db', 0)}"
        if tx in ("upsampled", "eq"):
            from .. import eq as eqmod
            t = eqmod.tag(self.id)
            if t:
                uri += f"&eq={t}"
        return uri, mime, tx

    def _didl(self, track: dict, uri: str, mime: str) -> str:
        e = lambda s: html.escape(str(s or ""), quote=True)
        art = ""
        if track.get("album_id"):
            row = self.library._q("SELECT has_art, art_v FROM albums WHERE id=?", (track["album_id"],))
            if row and row[0]["has_art"]:
                # path ends in .jpg and changes when the cover is re-picked (no stale renderer cache)
                art = f"{self.media_base}/art/{track['album_id']}/{row[0]['art_v'] or 0}.jpg"
        attrs = f'protocolInfo="http-get:*:{mime}:{DLNA_FLAGS}" duration="{_hms(track.get("duration") or 0)}.000"'
        up = "/up/" in uri
        kind = "wav" if ".wav?" in uri else "dff"
        size = None if cue.is_cue(track) else track.get("size")
        if up:
            from .. import dsp, upstream
            s = dsp.settings(self.id)
            try:
                size = upstream.size_sync(track, s, kind)
            except Exception:
                size = None
        if size:
            attrs += f' size="{size}"'
        if up and kind == "dff":
            attrs += f' sampleFrequency="{dsp.DSD_RATES[s["dsd"]]}" bitsPerSample="1"'
        elif up:
            attrs += f' sampleFrequency="{track["sample_rate"]}" bitsPerSample="24"'
        else:
            if track.get("sample_rate"):
                attrs += f' sampleFrequency="{track["sample_rate"]}"'
            if track.get("bit_depth"):
                attrs += f' bitsPerSample="{track["bit_depth"]}"'
        if track.get("channels"):
            attrs += f' nrAudioChannels="{track["channels"]}"'
        return (
            '<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" '
            'xmlns:dlna="urn:schemas-dlna-org:metadata-1-0/">'
            f'<item id="{track["id"]}" parentID="0" restricted="1">'
            f'<dc:title>{e(track["title"])}</dc:title>'
            f'<dc:creator>{e(track["artist"])}</dc:creator>'
            f'<upnp:artist>{e(track["artist"])}</upnp:artist>'
            f'<upnp:album>{e(track["album"])}</upnp:album>'
            f'<upnp:originalTrackNumber>{track.get("track_no") or 0}</upnp:originalTrackNumber>'
            + (f'<upnp:albumArtist>{e(track.get("album_artist"))}</upnp:albumArtist>' if track.get("album_artist") else "")
            + (f'<dc:date>{track["year"]}-01-01</dc:date>' if track.get("year") else "")
            + (f'<upnp:genre>{e(track["genre"])}</upnp:genre>' if track.get("genre") else "")
            + (f'<upnp:albumArtURI dlna:profileID="JPEG_LRG">{e(art)}</upnp:albumArtURI>' if art else "")
            + '<upnp:class>object.item.audioItem.musicTrack</upnp:class>'
            f'<res {attrs}>{e(uri)}</res></item></DIDL-Lite>')

    def _signal(self, track: dict, transcoded) -> dict:
        label = track.get("format") or ""
        if transcoded == "upsampled":
            from .. import dsp
            s = dsp.settings(self.id)
            f, m = dsp.describe(s)
            src = f"{(track.get('sample_rate') or 0) / 1000:g} kHz"
            from .. import eq as eqmod
            es = eqmod.settings(self.id)
            eqs = [f"EQ: {eqmod.describe(es)}"] if eqmod.active(es) else []
            return {"source": label, "steps": eqs + [f"Upsampled {src} → {s['dsd']} by Tonearm ({f})",
                                                     f"Modulator: {m}", "Sent as DSD (DFF)"],
                    "output": f"{self.name} · native {s['dsd']}", "quality": "upsampled"}
        if transcoded == "eq":
            from .. import eq as eqmod
            return {"source": label, "steps": ["Decode to 64-bit float", f"EQ: {eqmod.describe(eqmod.settings(self.id))}",
                                               "TPDF dither to 24 bit", "Sent as WAV at the file's own rate"],
                    "output": f"{self.name} · PCM 24/{(track.get('sample_rate') or 0) / 1000:g}", "quality": "eq"}
        if not transcoded and cue.is_cue(track):
            return {"source": label, "steps": ["Track cut out of the album file (CUE), samples unchanged", "Sent as FLAC"],
                    "output": f"{self.name} · FLAC", "quality": "bit-perfect"}
        if not transcoded:
            return {"source": label, "steps": ["Original file streamed untouched"],
                    "output": f"{self.name} decodes natively", "quality": "bit-perfect"}
        if track["is_dsd"]:
            return {"source": label, "steps": ["DSD → PCM (renderer lacks DSD support)", "FLAC encode"],
                    "output": f"{self.name} · FLAC 24-bit", "quality": "converted"}
        return {"source": label, "steps": ["Repackaged as FLAC at native rate/depth (format not supported by renderer)"],
                "output": f"{self.name} · FLAC", "quality": "lossless"}

    # ----- transport -----
    async def start(self, index: int, position: float):
        track = self.track_at(index)
        if not track:
            return
        async with self._lock:
            self.index = index
            self._user_stopped = False
            uri, mime, tx = self._uri(index, track)
            try:
                try:
                    await self.r.call(AVT, "Stop", {})
                except Exception:
                    pass
                await self.r.call(AVT, "SetAVTransportURI",
                                  {"CurrentURI": uri, "CurrentURIMetaData": self._didl(track, uri, mime)})
                await self.r.call(AVT, "Play", {"Speed": "1"})
                self._current_uri = uri
                self.signal_path = self._signal(track, tx)
                self.state = "buffering"
                self.error = None
                if position > 1:
                    await self._wait_playing()
                    await self.r.call(AVT, "Seek", {"Unit": "REL_TIME", "Target": _hms(position)})
                self.set_position(position, playing=True)
                self.state = "playing"
                await self._set_next()
            except Exception as e:
                self.error = str(e)
                self.state = "stopped"
                log.warning("%s: start failed: %s", self.name, e)
        self._ensure_poller()
        self.notify()

    async def _wait_playing(self, timeout=5.0):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            info = await self.r.call(AVT, "GetTransportInfo", {})
            if info.get("CurrentTransportState") == "PLAYING":
                return
            await asyncio.sleep(0.25)

    async def _set_next(self):
        """Pre-load the following track for gapless switching."""
        self._expected_next = None
        nxt = self.track_at(self.index + 1)
        if not nxt or self.gapless_supported is False:
            return
        uri, mime, _ = self._uri(self.index + 1, nxt)
        try:
            await self.r.call(AVT, "SetNextAVTransportURI",
                              {"NextURI": uri, "NextURIMetaData": self._didl(nxt, uri, mime)})
            self._expected_next = uri
            if self.gapless_supported is None:
                self.gapless_supported = True
                self.details["gapless"] = True
        except SoapError as e:
            log.info("%s: no SetNextAVTransportURI (%s); gaps between tracks", self.name, e)
            self.gapless_supported = False
            self.details["gapless"] = False

    async def queue_changed(self):
        if self.state in ("playing", "paused"):
            await self._set_next()

    async def pause(self):
        await self.r.call(AVT, "Pause", {})
        self.set_position(self.current_position(), playing=False)
        self.state = "paused"
        self.notify()

    async def resume(self):
        await self.r.call(AVT, "Play", {"Speed": "1"})
        self.state = "playing"
        self.set_position(self.position, playing=True)
        self.notify()

    async def stop(self):
        self._user_stopped = True
        try:
            await self.r.call(AVT, "Stop", {})
        except Exception:
            pass
        self.state = "stopped"
        self.set_position(0, playing=False)
        self.notify()

    async def seek(self, position: float):
        if self.state in ("playing", "paused"):
            await self.r.call(AVT, "Seek", {"Unit": "REL_TIME", "Target": _hms(position)})
            self.set_position(position)
            self.notify()
        else:
            await self.start(self.index, position)

    async def set_volume(self, volume: int):
        if RC not in self.r.services:
            return
        self._volume_busy = True
        try:
            volume = max(0, min(100, int(volume)))
            await self.r.call(RC, "SetVolume", {"Channel": "Master", "DesiredVolume": volume})
            self.volume = volume
            if self.muted:
                await self.set_mute(False)
        finally:
            self._volume_busy = False
        self.notify()

    async def set_mute(self, muted: bool):
        if RC not in self.r.services:
            return
        await self.r.call(RC, "SetMute", {"Channel": "Master", "DesiredMute": "1" if muted else "0"})
        self.muted = bool(muted)
        self.notify()

    # ----- state polling -----
    def _ensure_poller(self):
        if not self._poller or self._poller.done():
            self._poller = asyncio.create_task(self._poll())

    async def _apply_display(self, x: float, sc):
        if sc.mode == "native_db" and RC in self.r.services:
            self._volume_busy = True
            try:
                await self.r.call(RC, "SetVolumeDB", {"Channel": "Master", "DesiredVolume": int(round(x * 256))})
                self.volume_db = x
                if self.muted:
                    await self.set_mute(False)
            finally:
                self._volume_busy = False
        else:
            await self.set_volume(sc.to_number(x))

    async def _probe_db(self):
        """Does the renderer take volume in dB? (GetVolumeDBRange, 1/256 dB units)."""
        self._db_probed = True
        try:
            r = await self.r.call(RC, "GetVolumeDBRange", {"Channel": "Master"})
            lo, hi = int(r.get("MinValue")) / 256, int(r.get("MaxValue")) / 256
            if hi > lo:
                self._native_db = (lo, hi)
                self.details["volume_db_range"] = [lo, hi]
        except Exception:
            self._native_db = None

    async def _sync_volume(self) -> bool:
        """Read volume/mute from the renderer, so changes made on the device show up here."""
        if RC not in self.r.services or self.volume == -1:
            return False
        if not getattr(self, "_db_probed", False):
            await self._probe_db()
        try:
            v = await self.r.call(RC, "GetVolume", {"Channel": "Master"})
            vol = int(v.get("CurrentVolume") or 0)
        except Exception:
            self.volume = -1   # fixed output / not supported
            return True
        db_changed = False
        if self._native_db:
            try:
                d = await self.r.call(RC, "GetVolumeDB", {"Channel": "Master"})
                db = int(d.get("CurrentVolume")) / 256
                db_changed = db != self.volume_db
                self.volume_db = db
            except Exception:
                pass
        muted = self.muted
        try:
            m = await self.r.call(RC, "GetMute", {"Channel": "Master"})
            muted = str(m.get("CurrentMute")) in ("1", "true", "True")
        except Exception:
            pass
        changed = (vol, muted) != (self.volume, self.muted) or db_changed
        self.volume, self.muted = vol, muted
        if changed and await self.enforce_volume_limit():
            return True
        return changed

    async def _poll(self):
        fails = 0
        tick = 0
        while True:
            await asyncio.sleep(1.0)
            tick += 1
            try:
                info = await self.r.call(AVT, "GetTransportInfo", {})
                pos = await self.r.call(AVT, "GetPositionInfo", {})
                if (self.volume is None or tick % 3 == 0) and not self._volume_busy:
                    if await self._sync_volume():
                        self.notify()
                fails = 0
                if not self.online:
                    self.online = True
                    self.error = None
                    self.notify()
                if not self._learned:
                    asyncio.create_task(self._learn())
            except Exception as e:
                fails += 1
                if fails >= 5 and self.online:
                    self.online = False
                    self.error = None if self.mac else f"renderer unreachable: {e}"
                    self.notify()
                if not self.online:
                    await asyncio.sleep(4.0)        # switched off: look less often
                continue
            await self._reconcile(info.get("CurrentTransportState"), pos)
            if self.eversolo:
                await self._follow_screen()

    async def _reconcile(self, tstate: str | None, pos: dict):
        changed = False
        uri = pos.get("TrackURI") or ""
        # Something else (e.g. the Eversolo's own app) took over the renderer
        if uri and not uri.startswith(self.media_base):
            if self.state != "stopped" or not self.details.get("external"):
                self.state = "stopped"
                self._expected_next = None
                self.details["external"] = True
                self.notify()
            return
        self.details["external"] = False
        if self._user_stopped and self.state == "stopped":
            return
        # Renderer advanced to the pre-loaded next track: gapless transition happened
        if self._expected_next and uri and uri == self._expected_next:
            self.index += 1
            self._current_uri = uri
            nxt = self.track_at(self.index)
            if nxt:
                _, _, tx = self._uri(self.index, nxt)
                self.signal_path = self._signal(nxt, tx)
            await self._set_next()
            changed = True
        elif uri and self.state == "stopped" and tstate == "PLAYING" and self.queue and not self._expected_next:
            # the server was restarted while this streamer played on: pick up where it is
            q = urllib.parse.parse_qs(urllib.parse.urlparse(uri).query).get("q", [""])[0]
            t = self.track_at(int(q)) if q.isdigit() else None
            if t and f"/{t['id']}." in uri:
                self.index, self._current_uri = int(q), uri
                self.signal_path = self._signal(t, self._uri(self.index, t)[2])
                await self._set_next()
                changed = True
        rel = _sec(pos.get("RelTime"))
        if tstate == "PLAYING":
            if self.state != "playing":
                self.state = "playing"
                changed = True
            if abs(rel - self.current_position()) > 1.5 or changed:
                changed = True
            self.set_position(rel, playing=True)
        elif tstate == "PAUSED_PLAYBACK":
            if self.state != "paused":
                self.state, changed = "paused", True
            self.set_position(rel, playing=False)
        elif tstate in ("STOPPED", "NO_MEDIA_PRESENT") and self.state in ("playing", "buffering"):
            if not self._user_stopped:
                # end of a track without a pre-loaded next: advance (with a gap) or finish
                if self.index + 1 < len(self.queue) and not self._expected_next:
                    await self.start(self.index + 1, 0)
                    return
                if self.index + 1 >= len(self.queue):
                    self.state = "stopped"
                    self.set_position(0, playing=False)
                    changed = True
        if changed:
            self.notify()


class UpnpDiscovery:
    def __init__(self, manager, library, media_base_fn):
        self.manager = manager
        self.library = library
        self.media_base_fn = media_base_fn
        self.session: aiohttp.ClientSession | None = None
        self.known: dict[str, UpnpZone] = {}
        self.static_only = False

    def _add(self, r: Renderer, online: bool = True):
        zone = UpnpZone(r, self.library, self.manager.notify, self.media_base_fn())
        zone.online = online
        zone.rediscover = self.search_once
        self.known[r.location] = zone
        self.manager.add(zone)
        zone._ensure_poller()
        return zone

    async def _restore(self):
        """Renderers seen before: shown (as off) even when they're switched off now."""
        from . import power
        for udn, saved in power.load().items():
            if not saved.get("xml") or any(z.r.udn == udn for z in self.known.values()):
                continue
            r = Renderer(saved["location"], self.session)
            try:
                await r.load(cached=saved)
            except Exception:
                continue
            zone = self._add(r, online=False)
            log.info("remembered renderer: %s (%s)", r.name, "can be turned on" if zone.mac else "off")

    async def search_once(self):
        """One discovery pass (also run while waking a renderer: it may come back at a new address)."""
        from .. import config
        if self._searching:
            return
        self._searching = True
        try:
            from . import power
            locations = set(config.RENDERERS)
            if not self.static_only:
                locations |= await ssdp_search()
            # streamers added by IP address (other subnets, or discovery blocked)
            for ip in power.manual():
                if not any(z.ip == ip and z.online for z in self.known.values()):
                    locations |= await ssdp_search(timeout=2.0, host=ip)
            for loc in locations:
                if loc in self.known:
                    continue
                r = Renderer(loc, self.session)
                try:
                    await r.load()
                except Exception as e:
                    log.debug("skip renderer %s: %s", loc, e)
                    continue
                same = next((z for z in self.known.values() if z.r.udn == r.udn), None)
                if same is not None:
                    if same.r.location != loc:
                        # the same renderer at a new address (it restarted): follow it
                        log.info("%s moved to %s", r.name, loc)
                        self.known.pop(same.r.location, None)
                        same.r = r
                        same.native_dsd = r.dsd_capable
                        same._learned = False
                        self.known[loc] = same
                    continue
                zone = self._add(r)
                log.info("renderer found: %s (%s %s) DSD=%s", r.name, r.manufacturer, r.model, zone.native_dsd)
        finally:
            self._searching = False

    async def run(self):
        self.session = aiohttp.ClientSession()
        self._searching = False
        try:
            await self._restore()
        except Exception:
            log.exception("couldn't restore remembered renderers")
        while True:
            try:
                await self.search_once()
            except Exception:
                log.exception("SSDP discovery failed")
            await asyncio.sleep(60)
