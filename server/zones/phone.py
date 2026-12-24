"""A phone running the Tonearm app, used as a player (headphones, Bluetooth, speaker).

The phone plays with its own audio player (ExoPlayer on Android, AVQueuePlayer
on iOS), so the server hands it the queue as a list of file URLs and sends
commands; the phone reports what it's doing. Its native player pre-loads the
next track, which is what keeps playback gapless, and the lock screen and
headset buttons work because the audio belongs to the phone.

Protocol over /ws/phone (JSON):
  phone -> server  {"type":"hello","device_id","name","platform"}
                   {"type":"status","state","index","position"}
  server -> phone  {"type":"load","tracks":[...],"index","position","play"}
                   {"type":"queue","tracks":[...],"index"}   upcoming tracks changed
                   {"type":"pause"} {"type":"resume"} {"type":"stop"}
                   {"type":"seek","position"} {"type":"skip","index","position"}

What a phone gets: original FLAC, WAV, MP3 or AAC files as they are (iPhones
also take ALAC). Anything else (DSD, DST, AIFF, WavPack, APE, ALAC on Android)
is converted to FLAC by /phone/{id}.flac, cached so seeking works.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from .. import cue
from .base import Zone

log = logging.getLogger("tonearm.phone")

NATIVE = {".flac", ".mp3", ".wav", ".m4a", ".aac", ".mp4"}


def phone_delivery(track: dict, platform: str) -> tuple[str, bool]:
    """(url path, converted?) for a track on a phone."""
    ext = cue.ext(track)
    alac_on_android = ext in (".m4a", ".mp4") and track.get("codec") == "ALAC" and platform == "android"
    if ext in NATIVE and not alac_on_android and not track.get("is_dsd") and (track.get("sample_rate") or 0) <= 192000:
        return f"/media/{track['id']}{ext}", False
    return f"/phone/{track['id']}.flac", True


class PhoneZone(Zone):
    kind = "phone"
    native_dsd = False

    def __init__(self, device_id: str, name: str, platform: str, ws, library, notify):
        super().__init__("phone:" + device_id, name, library, notify)
        self.ws = ws
        self.platform = platform
        self.volume = -1            # the phone's own volume buttons
        self.details = {"platform": platform}
        self._send_lock = asyncio.Lock()
        self._sent_queue: list[int] = []
        self._warm = None           # callback to pre-convert upcoming tracks (set by the server)

    async def _send(self, obj):
        async with self._send_lock:
            try:
                await self.ws.send_text(json.dumps(obj))
            except Exception as e:
                log.info("%s: send failed: %s", self.name, e)

    def _item(self, t: dict) -> dict:
        url, converted = phone_delivery(t, self.platform)
        return {"id": t["id"], "url": url, "title": t.get("title") or "", "artist": t.get("artist") or "",
                "album": t.get("album") or "", "album_id": t.get("album_id"),
                "duration": t.get("duration") or 0, "format": t.get("format"), "converted": converted}

    def _items(self) -> list[dict]:
        out = []
        for i in range(len(self.queue)):
            t = self.track_at(i)
            if t:
                out.append(self._item(t))
        return out

    def _signal(self, t: dict | None):
        if not t:
            self.signal_path = None
            return
        url, converted = phone_delivery(t, self.platform)
        src = f"{t.get('format') or ''} · {Path(t['path']).suffix[1:].upper()}"
        steps = []
        if converted:
            steps.append("Converted to FLAC for the phone" + (" (DSD → PCM)" if t.get("is_dsd") else ""))
        elif cue.is_cue(t):
            steps.append("Track cut out of the album file (CUE), samples unchanged")
        else:
            steps.append("Original file, unchanged")
        steps.append("Decoded by the phone, mixed to its output rate")
        self.signal_path = {"source": src, "steps": steps,
                            "output": f"{self.name} · headphones or Bluetooth", "quality": "converted" if converted else "lossless"}

    def _warm_from(self, i: int):
        if self._warm:
            self._warm([t for t in (self.track_at(j) for j in range(i, i + 3)) if t], self.platform)

    async def start(self, index: int, position: float):
        if not self.queue:
            return
        self.index = max(0, min(index, len(self.queue) - 1))
        self.state = "buffering"
        self.error = None
        self.set_position(position, playing=False)
        self._sent_queue = list(self.queue)
        self._signal(self.track_at(self.index))
        self._warm_from(self.index)
        await self._send({"type": "load", "tracks": self._items(), "index": self.index,
                          "position": position, "play": True})
        self.notify()

    async def queue_changed(self):
        if self._sent_queue != self.queue and self.state != "stopped":
            self._sent_queue = list(self.queue)
            self._warm_from(self.index + 1)
            await self._send({"type": "queue", "tracks": self._items(), "index": self.index})

    async def pause(self):
        await self._send({"type": "pause"})
        self.state = "paused"
        self.set_position(self.current_position(), playing=False)
        self.notify()

    async def resume(self):
        await self._send({"type": "resume"})
        self.state = "playing"
        self.set_position(self.position, playing=True)
        self.notify()

    async def stop(self):
        await self._send({"type": "stop"})
        self.state = "stopped"
        self.set_position(0, playing=False)
        self.notify()

    async def seek(self, position: float):
        await self._send({"type": "seek", "position": position})
        self.set_position(position)
        self.notify()

    async def _skip(self, i: int):
        if self._sent_queue != self.queue or self.state == "stopped":
            await self.start(i, 0)
            return
        self.index = i
        self._signal(self.track_at(i))
        self._warm_from(i)
        await self._send({"type": "skip", "index": i, "position": 0})
        self.set_position(0)
        self.notify()

    async def next(self):
        if self.index + 1 < len(self.queue):
            await self._skip(self.index + 1)

    async def previous(self):
        if self.current_position() > 3 or self.index == 0:
            await self.seek(0)
        else:
            await self._skip(self.index - 1)

    async def jump(self, qi: int):
        if 0 <= qi < len(self.queue):
            await self._skip(qi)

    async def on_message(self, m: dict):
        if m.get("type") != "status":
            return
        prev = (self.index, self.state)
        idx = m.get("index")
        if isinstance(idx, int) and 0 <= idx < len(self.queue) and idx != self.index:
            self.index = idx
            self._signal(self.track_at(idx))
            self._warm_from(idx + 1)
        st = m.get("state")
        if st in ("playing", "paused", "stopped", "buffering"):
            if st == "stopped" and self.state == "buffering":
                st = "buffering"        # the phone is still loading the first track
            self.state = st
        if m.get("error"):
            self.error = m["error"]
        pos = m.get("position")
        if isinstance(pos, (int, float)):
            self.set_position(float(pos), playing=self.state == "playing")
        if (self.index, self.state) != prev:
            self.notify()

    async def close(self):
        self.online = False
