"""Tonearm Agent endpoints (the Windows player) over WebSocket.

Protocol (JSON text frames + binary audio frames, strictly ordered):
  server -> agent
    {"type":"flush","session":N}                    drop all audio; new session
    {"type":"format","session":N,"seg":K,"fmt":{}}  following binary frames use fmt
    <binary>                                         raw interleaved samples
                                                     (kind 'dsd': one DSD byte per channel, MSB first)
    {"type":"eos","session":N}                       queue finished
    {"type":"pause"} / {"type":"resume"}
    {"type":"select_device","device":ID}
  agent -> server
    {"type":"hello","agent_id","name","devices":[...],"device":ID,"version"}
    {"type":"caps","device":ID,"rates":[Hz],"dsd_rates":[Hz]}   what the device accepts
    {"type":"status","session":N,"seg":K,"frames":F,"played":S,"buffered":B,"state":...}
    {"type":"error","message":...}

The server stays a few seconds ahead of playback, using the agent's played
seconds for flow control. Consecutive segments in the same format are played
back to back by the agent without reopening the device: that is the gapless
path. A format change (e.g. 44.1 -> 96 kHz, or PCM -> DoP) reopens the device,
as every bit-perfect player must.
"""
from __future__ import annotations

import asyncio
import json
import logging

from .. import dsp
from .. import eq as eqmod
from ..stream import Program
from .base import Zone

log = logging.getLogger("tonearm.agent")

AHEAD = 8.0   # seconds sent ahead of playback (plenty of LAN bandwidth)


class AgentZone(Zone):
    kind = "agent"
    native_dsd = True   # native DSD over ASIO where the driver has it, otherwise DoP

    def __init__(self, agent_id: str, name: str, ws, library, notify):
        super().__init__("agent:" + agent_id, name, library, notify)
        self.ws = ws
        self.session = 0
        self._send_lock = asyncio.Lock()
        self._feeder: asyncio.Task | None = None
        self._segs: dict[int, dict] = {}     # seg -> {qi, start, rate, sp}
        self._sent = 0.0                     # seconds sent this session
        self._played = 0.0                   # seconds played this session (from agent)
        self._progress = asyncio.Event()
        self.volume = -1   # bit-perfect: volume belongs to the DAC/amplifier
        self.devices: list[dict] = []
        self.rates: set | None = None      # sample rates the chosen device accepts (from the player)
        self.dsd_rates: set | None = None  # DSD rates it plays natively (ASIO DSD mode)
        self._retried: set = set()
        self.device: str | None = None

    async def _send_json(self, obj):
        async with self._send_lock:
            await self.ws.send_text(json.dumps(obj))

    async def _send_bytes(self, data: bytes):
        async with self._send_lock:
            await self.ws.send_bytes(data)

    async def _cancel_feeder(self):
        if self._feeder and not self._feeder.done():
            self._feeder.cancel()
            try:
                await self._feeder
            except (asyncio.CancelledError, Exception):
                pass
        self._feeder = None

    async def start(self, index: int, position: float):
        await self._cancel_feeder()
        if not self.track_at(index):
            return
        self.session += 1
        self._segs = {}
        self._sent = self._played = 0.0
        self.index = index
        self.state = "buffering"
        self.error = None
        self.set_position(position, playing=False)
        await self._send_json({"type": "flush", "session": self.session})
        self._feeder = asyncio.create_task(self._feed(Program(self.track_at, "native", index, position,
                                                              rates=self.rates, dsd_rates=self.dsd_rates,
                                                              upsample=dsp.settings(self.id),
                                                              eq=eqmod.engine_config(self.id),
                                                              eq_label=eqmod.describe(eqmod.settings(self.id))),
                                                      self.session))
        asyncio.create_task(self._watchdog(self.session))
        self.notify()

    async def _watchdog(self, session: int):
        """If the player never reports playing, say so instead of spinning silently."""
        await asyncio.sleep(10)
        if self.session == session and self.state == "buffering" and not self.error:
            self.error = (f"{self.name} didn't start playing. Check the Tonearm player window on that PC "
                          f"and that no other app is using the {self.device_name() or 'audio device'}.")
            self.notify()

    async def _feed(self, program: Program, session: int):
        try:
            await self._feed_inner(program, session)
        finally:
            # stop decoders and the upsampler for this program right away
            # (a cancelled async generator isn't closed until garbage collection)
            await program.close()

    async def _feed_inner(self, program: Program, session: int):
        seg_no = 0
        try:
            async for seg in program.segments():
                seg_no += 1
                self._segs[seg_no] = {"qi": seg.index, "start": seg.start, "rate": seg.fmt.rate,
                                      "kind": seg.fmt.kind, "dsd_rate": seg.track.get("sample_rate"),
                                      "sp": seg.path.to_dict()}
                await self._send_json({"type": "format", "session": session, "seg": seg_no,
                                       "fmt": seg.fmt.to_dict(), "track_id": seg.track["id"]})
                bps = seg.fmt.rate * seg.fmt.frame_bytes
                async for chunk in seg.chunks:
                    await self._send_bytes(chunk)
                    self._sent += len(chunk) / bps
                    while self._sent - self._played > AHEAD and self.session == session:
                        self._progress.clear()
                        try:
                            await asyncio.wait_for(self._progress.wait(), 1.0)
                        except asyncio.TimeoutError:
                            pass
            await self._send_json({"type": "eos", "session": session})
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("%s: feed failed: %s", self.name, e)
            self.error = str(e)
            self.notify()

    async def on_message(self, msg: dict):
        t = msg.get("type")
        if t == "status":
            if msg.get("session") != self.session:
                return
            self._played = float(msg.get("played") or 0)
            self._progress.set()
            seg = self._segs.get(msg.get("seg"))
            state = msg.get("state")
            prev = (self.index, self.state)
            if seg:
                self.index = seg["qi"]
                self.signal_path = dict(seg["sp"], output=seg["sp"]["output"] + f" · {self.device_name()}")
                pos = seg["start"] + (msg.get("frames") or 0) / seg["rate"]
                if state == "playing":
                    self.state = "playing"
                    self.set_position(pos, playing=True)
                elif state == "paused":
                    self.state = "paused"
                    self.set_position(pos, playing=False)
            if state == "ended":
                self.state = "stopped"
                self.set_position(0, playing=False)
            if state == "format_error" and seg and not self.error and \
                    "Failed to load ASIO driver" not in (msg.get("message") or "") and \
                    (seg["qi"], seg["kind"], seg["rate"]) not in self._retried:
                # The device refused this format although it said it could take it (or never said):
                # drop it and replay this track from where it was, in the next best format
                # (native DSD -> DoP -> PCM).
                from ..stream import STANDARD_RATES
                self._retried.add((seg["qi"], seg["kind"], seg["rate"]))
                if seg["kind"] == "dsd":
                    log.warning("%s: native DSD refused (%s); falling back", self.name, msg.get("message"))
                    self.dsd_rates = (self.dsd_rates or set()) - {seg["dsd_rate"]} or None
                else:
                    self.rates = set(self.rates or STANDARD_RATES) - {seg["rate"]}
                asyncio.create_task(self.start(seg["qi"], seg["start"]))
                return
            if state == "format_error" and not self.error:
                fmt = seg["sp"]["output"] if seg else "this format"
                detail = msg.get("message") or ""
                dev = self.device_name() or "The output device"
                if "Failed to load ASIO driver" in detail or "busy" in detail.lower() or "in use" in detail.lower():
                    # the usual cause: another program (often a browser) has the DAC open
                    self.error = (f"{dev} is in use by another program, often a web browser. Close it, or set a "
                                  f"different Windows default playback device, then press play again.")
                else:
                    self.error = f"{dev} refused {fmt}. ({detail or 'no details'})"
                # stop sending audio the device can't play
                asyncio.create_task(self._cancel_feeder())
                self.state = "stopped"
            if (self.index, self.state) != prev or state in ("ended", "format_error"):
                self.notify()
        elif t == "caps":
            if msg.get("device") == self.device or self.device is None:
                self.rates = set(msg.get("rates") or []) or None
                self.dsd_rates = set(msg.get("dsd_rates") or []) or None
                self._retried.clear()
                self.details["rates"] = sorted(self.rates) if self.rates else None
                self.details["dsd_rates"] = sorted(self.dsd_rates) if self.dsd_rates else None
                self.notify()
        elif t == "devices":
            self.devices = msg.get("devices") or []
            self.device = msg.get("device")
            self.details = {"devices": self.devices, "device": self.device}
            self.notify()
        elif t == "error":
            self.error = msg.get("message")
            self.notify()

    def device_name(self) -> str:
        for d in self.devices:
            if d.get("id") == self.device:
                return d.get("name", "")
        return ""

    async def pause(self):
        await self._send_json({"type": "pause"})
        self.state = "paused"
        self.set_position(self.current_position(), playing=False)
        self.notify()

    async def resume(self):
        await self._send_json({"type": "resume"})
        self.state = "playing"
        self.set_position(self.position, playing=True)
        self.notify()

    async def stop(self):
        await self._cancel_feeder()
        self.session += 1
        try:
            await self._send_json({"type": "flush", "session": self.session})
        except Exception:
            pass
        self.state = "stopped"
        self.set_position(0, playing=False)
        self.notify()

    async def select_device(self, device: str):
        self.rates, self.dsd_rates, self.error = None, None, None      # new device: wait for its own capabilities
        await self._send_json({"type": "select_device", "device": device})
        if self.state in ("playing", "paused"):
            await self.start(self.index, self.current_position())

    async def close(self):
        await self._cancel_feeder()
        self.online = False
