"""Tonearm Agent: bit-perfect endpoint for Windows (also runs on macOS/Linux).

Plays what Tonearm Core streams to it through the DAC's ASIO driver, or WASAPI
in exclusive mode; both bypass the Windows mixer: no resampling, no volume, no
effects. DSD arrives as DoP and reaches the DAC untouched, so a DoP-capable DAC
plays it natively.

    tonearm_agent.exe --server 192.168.1.20:8686 --device "Holo"
    tonearm_agent.exe --list            (show output devices)

Gapless: consecutive tracks in the same format are played from one open
device stream with no gap. A format change reopens the device.
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import logging
import os
import platform
import socket
import sys
import threading
import time
import uuid
import zlib
from pathlib import Path

import numpy as np

# Windows: load the ASIO-capable PortAudio build so DAC makers' ASIO drivers are
# offered next to WASAPI. Must be set before sounddevice is imported. Set
# TONEARM_NO_ASIO=1 to skip it if a misbehaving ASIO driver causes trouble.
if platform.system() == "Windows" and not os.environ.get("TONEARM_NO_ASIO"):
    os.environ.setdefault("SD_ENABLE_ASIO", "1")

log = logging.getLogger("tonearm-agent")
VERSION = "1.0"

DOP_SILENCE = 0x69
WIDTH = {"s16le": 2, "s32le": 4, "u8": 1}            # bytes per sample on the wire
DEV_WIDTH = {"int16": 2, "int24": 3, "int32": 4, "dsd8": 1}


def config_path() -> Path:
    base = Path(os.environ.get("APPDATA") or Path.home() / ".config") / "TonearmAgent"
    base.mkdir(parents=True, exist_ok=True)
    return base / "agent.json"


def load_config() -> dict:
    try:
        return json.loads(config_path().read_text())
    except Exception:
        return {}


def save_config(cfg: dict):
    config_path().write_text(json.dumps(cfg, indent=2))


# ---------------------------------------------------------------- output backends
PROBE_RATES = (44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000, 705600, 768000)


class Output:
    """Opens a device for one exact format; pulls audio from a Player."""

    def supported_rates(self) -> list[int] | None:
        return None

    def supported_dsd_rates(self) -> list[int] | None:
        """DSD rates (Hz) the device plays natively; None if it has no DSD mode."""
        return None

    def open(self, fmt: dict, pull):
        raise NotImplementedError

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


class AudioThread:
    """One thread owns the sound system. PortAudio is initialised on it, and every
    device list, open, start, stop and close runs on it. ASIO drivers (and COM,
    which WASAPI uses) only load from the thread that initialised them; opening a
    device from another thread fails with 'Failed to load ASIO driver'."""

    def __init__(self):
        import queue
        self.q = queue.Queue()
        self.thread = threading.Thread(target=self._run, daemon=True, name="audio")
        self.thread.start()

    def _run(self):
        if platform.system() == "Windows":
            try:   # make this thread's COM apartment explicit before PortAudio loads drivers
                import ctypes
                ctypes.windll.ole32.CoInitializeEx(None, 0x2)   # COINIT_APARTMENTTHREADED
            except Exception:
                pass
        import queue as _q
        pump = None
        if platform.system() == "Windows":
            try:
                from asio_dsd import pump_messages as pump
            except Exception:
                pump = None
        while True:
            try:
                fn, box, done = self.q.get(timeout=0.01 if pump else None)
            except _q.Empty:
                pump()          # ASIO drivers on this thread may need their window messages
                continue
            try:
                box["result"] = fn()
            except BaseException as e:      # handed back to the caller
                box["error"] = e
            done.set()

    def call(self, fn):
        if threading.current_thread() is self.thread:
            return fn()
        box, done = {}, threading.Event()
        self.q.put((fn, box, done))
        done.wait()
        if "error" in box:
            raise box["error"]
        return box.get("result")


_audio: AudioThread | None = None


def audio() -> AudioThread:
    global _audio
    if _audio is None:
        _audio = AudioThread()
    return _audio


def _sd():
    import sounddevice   # first import (and PortAudio initialisation) happens on the audio thread
    return sounddevice


class SoundDeviceOutput(Output):
    def __init__(self, device):
        self.sd = audio().call(_sd)
        self.device = device
        self.stream = None
        self.dtype = None
        self.dsd = None            # AsioDsdOutput while playing native DSD
        self._dsd_rates = "unknown"

    @staticmethod
    def list_devices():
        def work():
            sd = _sd()
            apis = sd.query_hostapis()
            out = []
            for i, d in enumerate(sd.query_devices()):
                if d["max_output_channels"] <= 0:
                    continue
                api = apis[d["hostapi"]]["name"]
                if platform.system() == "Windows" and "WASAPI" not in api and "ASIO" not in api:
                    continue
                label = "ASIO" if "ASIO" in api else ("WASAPI exclusive" if "WASAPI" in api else api)
                out.append({"id": str(i), "name": f"{d['name']} ({label})", "api": api,
                            "channels": d["max_output_channels"],
                            "default_rate": d["default_samplerate"]})
            # ASIO first: a DAC's own driver is the most direct path when it has one
            out.sort(key=lambda d: (0 if "ASIO" in d["api"] else 1, d["name"].lower()))
            return out
        return audio().call(work)

    @staticmethod
    def default_device():
        """Windows' default playback device, as its WASAPI entry (what the user hears today)."""
        def work():
            sd = _sd()
            for api in sd.query_hostapis():
                if "WASAPI" in api["name"] and api.get("default_output_device", -1) >= 0:
                    return str(api["default_output_device"])
            try:
                return str(sd.default.device[1])
            except Exception:
                return None
        return audio().call(work)

    def _extra(self):
        info = self.sd.query_devices(int(self.device))
        api = self.sd.query_hostapis(info["hostapi"])["name"]
        if "WASAPI" in api:
            return self.sd.WasapiSettings(exclusive=True)
        if "Core Audio" in api:
            # set the DAC to the track's own rate and refuse any conversion: bit-perfect on a Mac
            return self.sd.CoreAudioSettings(change_device_parameters=True, fail_if_conversion_required=True)
        return None   # ASIO is exclusive by design; PortAudio pads 16/24-bit into the driver's 32-bit format losslessly

    def supported_rates(self) -> list[int] | None:
        """Ask the driver which sample rates it accepts for 2-channel 32-bit output
        (exclusive mode for WASAPI). Tonearm converts only when a file needs a rate
        that isn't listed."""
        def work():
            ok = []
            for r in PROBE_RATES:
                try:
                    self.sd.check_output_settings(device=int(self.device), channels=2, dtype="int32",
                                                  samplerate=r, extra_settings=self._extra())
                    ok.append(r)
                except Exception:
                    pass
            return ok or None
        try:
            return audio().call(work)
        except Exception:
            return None

    def _asio_clsid(self):
        """The ASIO driver behind this device, if it is an ASIO device."""
        if platform.system() != "Windows" or os.environ.get("TONEARM_NO_NATIVE_DSD"):
            return None
        if hasattr(self, "_clsid"):
            return self._clsid
        self._clsid = self._find_clsid()
        return self._clsid

    def _find_clsid(self):
        try:
            info = self.sd.query_devices(int(self.device))
            if "ASIO" not in self.sd.query_hostapis(info["hostapi"])["name"]:
                return None
            import asio_dsd
            return asio_dsd.find_driver(info["name"])
        except Exception as e:
            log.info("no native DSD: %s", e)
            return None

    def supported_dsd_rates(self) -> list[int] | None:
        """Switch the ASIO driver into DSD mode briefly and ask which DSD rates it takes."""
        if self._dsd_rates != "unknown":
            return self._dsd_rates

        def work():
            clsid = self._asio_clsid()
            if not clsid:
                return None
            import asio_dsd
            rates = asio_dsd.probe_dsd_rates(clsid)
            log.info("native DSD rates: %s", ", ".join(f"DSD{r // 44100}" for r in rates) or "none")
            return rates or None
        try:
            self._dsd_rates = audio().call(work)
        except Exception as e:
            log.warning("native DSD probe failed: %s", e)
            self._dsd_rates = None
        return self._dsd_rates

    def open(self, fmt: dict, pull):
        return audio().call(lambda: self._open(fmt, pull))

    def _open(self, fmt: dict, pull):
        """Try container formats that carry the samples unchanged."""
        self._close()
        rate, ch = fmt["rate"], fmt["channels"]
        if fmt["kind"] == "dsd":
            clsid = self._asio_clsid()
            if not clsid:
                raise RuntimeError("native DSD needs the DAC's ASIO driver")
            import asio_dsd
            # PortAudio keeps per-driver ASIO state; shut it down while Tonearm
            # drives the ASIO driver directly, so the two never meet
            self._portaudio(False)
            self.dsd = asio_dsd.AsioDsdOutput(clsid)
            self.dtype = self.dsd.open(fmt, pull)
            return self.dtype
        self._portaudio(True)
        if fmt["sample_fmt"] == "s16le" and fmt["kind"] == "pcm":
            candidates = ["int16", "int32", "int24"]
        else:
            candidates = ["int32", "int24"]
        last = None
        for dtype in candidates:
            try:
                self.stream = self.sd.RawOutputStream(
                    samplerate=rate, channels=ch, dtype=dtype, device=int(self.device),
                    extra_settings=self._extra(), latency="high",
                    callback=lambda out, frames, t, status: pull(out, frames))
                self.dtype = dtype
                log.info("device open: %s Hz, %s ch, %s", rate, ch, dtype)
                return dtype
            except Exception as e:
                last = e
        raise RuntimeError(f"device refused {rate} Hz / {ch} ch: {last}")

    def _portaudio(self, on: bool):
        """Switch PortAudio off for native DSD and back on for PCM (audio thread)."""
        if on == getattr(self, "_pa_on", True):
            return
        try:
            if on:
                self.sd._initialize()
                log.info("PCM: PortAudio restarted after native DSD")
            else:
                self.sd._terminate()
                log.info("native DSD: PortAudio paused")
            self._pa_on = on
        except Exception as e:
            log.warning("PortAudio %s failed: %s", "restart" if on else "pause", e)

    def start(self):
        audio().call(lambda: self.dsd.start() if self.dsd else (self.stream and self.stream.start()))

    def stop(self):
        audio().call(lambda: self.dsd.stop() if self.dsd else (self.stream and self.stream.stop()))

    def close(self):
        audio().call(self._close)

    def _close(self):
        if self.dsd:
            self.dsd.close()
            self.dsd = None
            self._portaudio(True)       # PortAudio is only paused while native DSD is open
        if self.stream:
            try:
                self.stream.close()
            except Exception:
                pass
            self.stream = None


class NullOutput(Output):
    """Real-time paced sink, for testing without a DAC."""

    def __init__(self):
        self.thread = None
        self.running = False
        self.closed = True
        self.dtype = "int32"

    @staticmethod
    def list_devices():
        return [{"id": "null", "name": "Null output (test)", "api": "null", "channels": 8}]

    def supported_rates(self):
        test = os.environ.get("TONEARM_TEST_RATES")   # e.g. "44100,96000,352800" to simulate a DAC
        return [int(x) for x in test.split(",")] if test else None

    def supported_dsd_rates(self):
        test = os.environ.get("TONEARM_TEST_DSD_RATES")   # e.g. "2822400,11289600,22579200"
        return [int(x) for x in test.split(",")] if test else None

    def open(self, fmt, pull):
        self.close()
        self.fmt, self.pull = fmt, pull
        if fmt["kind"] == "dsd":
            self.dtype = "dsd8"
        else:
            self.dtype = "int16" if fmt["sample_fmt"] == "s16le" and fmt["kind"] == "pcm" else "int32"
        self.closed = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return self.dtype

    def _run(self):
        period = 1024
        width = DEV_WIDTH[self.dtype]
        if self.dtype == "dsd8":
            period = 8192
        buf = bytearray(period * self.fmt["channels"] * width)
        sink = os.environ.get("TONEARM_TEST_SINK")      # test: record what the "DAC" received
        self.sink = open(sink, "ab") if sink else None
        t_next = time.monotonic()
        while not self.closed:
            if self.running:
                self.pull(memoryview(buf), period)
                if self.sink is not None:
                    self.sink.write(buf)
                    self.sink.flush()
                t_next += period / self.fmt["rate"]
                time.sleep(max(0, t_next - time.monotonic()))
            else:
                time.sleep(0.01)
                t_next = time.monotonic()

    def start(self):
        self.running = True

    def stop(self):
        self.running = False

    def close(self):
        self.closed = True
        self.running = False
        if self.thread:
            self.thread.join(timeout=1)
            self.thread = None


# ---------------------------------------------------------------- player
MEMORY = 512 << 20      # audio the server may load ahead: a whole CD or hi-res track


class Player:
    """Buffers segments and feeds the output callback, tracking position exactly."""

    def __init__(self, output: Output):
        self.output = output
        self.lock = threading.Lock()
        self.items: collections.deque = collections.deque()   # (session, seg, fmt, bytes)
        self.session = 0
        self.cur_fmt = None          # format the device is open with
        self.dev_dtype = None
        self.playing_seg = None
        self.seg_frames = 0
        self.played = 0.0            # seconds played this session
        self.buffered = 0.0
        self.paused = False
        self.state = "idle"
        self.eos = False
        self.need_reopen = threading.Event()
        self.error = None
        self._dop_phase = 0
        self._partial = b""
        self.started = False
        self.idle_since = None
        self.failed: set = set()        # (session, seg) the device refused; their audio is skipped
        self._reset_check()

    # Checksums of what the driver was given, so Tonearm can prove nothing changed on the
    # way (server/verify.py): a running CRC-32 per segment, reported once a second and at its end.
    def _reset_check(self):
        self.crc = 0
        self.check = None            # [seg, frames, crc] at the last whole second
        self.done: collections.deque = collections.deque(maxlen=4)
        self.gaps = 0
        self._dry = False

    def _unconvert(self, conv: bytes, fmt) -> bytes:
        """Device samples back to the wire format: what was really handed over."""
        dt, src16 = self.dev_dtype, fmt["sample_fmt"] == "s16le"
        if dt == "dsd8" or (src16 and dt == "int16"):
            return conv
        if dt == "int24":
            b = np.zeros((len(conv) // 3, 4), np.uint8)
            b[:, 1:] = np.frombuffer(conv, np.uint8).reshape(-1, 3)
            v = b.reshape(-1).view("<i4")
        else:
            v = np.frombuffer(conv, "<i4")
        return (v >> 16).astype("<i2").tobytes() if src16 else v.tobytes()

    def _end_segment(self):
        if self.playing_seg:
            self.done.append([self.playing_seg, self.seg_frames, self.crc])
        self.crc, self.check = 0, None

    def _start(self):
        if not self.started and not self.paused:
            self.output.start()
            self.started = True

    def _stop(self):
        if self.started:
            self.output.stop()
            self.started = False

    def pause(self):
        self.paused = True
        self._stop()

    def resume(self):
        self.paused = False
        self._start()

    def close_device(self):
        self._stop()
        self.output.close()
        self.cur_fmt = self.dev_dtype = None

    # called from network thread
    def flush(self, session):
        with self.lock:
            self.session = session
            self.failed.clear()
            self.error = None
            self.items.clear()
            self.playing_seg = None
            self.seg_frames = 0
            self.played = self.buffered = 0.0
            self.eos = False
            self.state = "idle"
            self._partial = b""
            self._reset_check()
        self._stop()

    def add(self, session, seg, fmt, data):
        with self.lock:
            if session != self.session or (session, seg) in self.failed:
                return
            self.items.append((seg, fmt, data))
            self.buffered += len(data) / (fmt["rate"] * fmt["channels"] * WIDTH[fmt["sample_fmt"]])
        if self.cur_fmt is None or (not self._fmt_eq(self.cur_fmt, fmt) and self._draining_to(fmt)):
            self.need_reopen.set()

    def _draining_to(self, fmt):
        with self.lock:
            return bool(self.items) and self._fmt_eq(self.items[0][1], fmt)

    @staticmethod
    def _fmt_eq(a, b):
        return a and b and all(a[k] == b[k] for k in ("kind", "rate", "channels", "sample_fmt"))

    def end_of_stream(self, session):
        with self.lock:
            if session == self.session:
                self.eos = True

    # device thread
    def ensure_device(self):
        """Open/reopen the device when the next audio needs a different format."""
        with self.lock:
            nxt = self.items[0][1] if self.items else None
        if nxt is None:
            # release the DAC after 30 s with nothing to play
            if self.cur_fmt and self.state in ("ended", "idle"):
                self.idle_since = self.idle_since or time.monotonic()
                if time.monotonic() - self.idle_since > 30:
                    self.close_device()
            return
        self.idle_since = None
        if self._fmt_eq(nxt, self.cur_fmt) and self.dev_dtype:
            self._start()
            return
        self._stop()
        try:
            self.dev_dtype = self.output.open(nxt, self.pull)
            self.cur_fmt = nxt
            self.error = None
            self._dop_phase = 0
            self._start()
        except Exception as e:
            self.error = str(e)
            self.state = "format_error"
            with self.lock:   # drop the unplayable segment, and anything more that arrives for it
                seg = self.items[0][0] if self.items else None
                self.failed.add((self.session, seg))
                while self.items and self.items[0][0] == seg:
                    self.items.popleft()
            log.error("%s", e)

    def _convert(self, data: bytes, fmt) -> bytes:
        """Repack into the device container. Only zero-padding: samples unchanged."""
        src16 = fmt["sample_fmt"] == "s16le"
        dt = self.dev_dtype
        if dt == "dsd8" or (src16 and dt == "int16"):
            return data
        if src16:
            s = np.frombuffer(data, "<i2").astype("<i4") << 16
        else:
            s = np.frombuffer(data, "<i4")
        if dt == "int32":
            return s.astype("<i4").tobytes()
        # int24: top three bytes of the left-justified 32-bit sample
        return s.view(np.uint8).reshape(-1, 4)[:, 1:].tobytes()

    def _silence(self, nbytes: int) -> bytes:
        fmt = self.cur_fmt
        if fmt and fmt["kind"] == "dsd":
            return bytes([DOP_SILENCE]) * nbytes     # DSD idle pattern: silent, no clicks
        if fmt and fmt["kind"] == "dop":
            width = {"int32": 4, "int24": 3}.get(self.dev_dtype, 4)
            frames = nbytes // (width * fmt["channels"])
            m = np.where((np.arange(frames) + self._dop_phase) % 2 == 0, 0x05, 0xFA).astype(np.uint32)
            self._dop_phase = (self._dop_phase + frames) % 2
            s = ((m << 16) | (DOP_SILENCE << 8) | DOP_SILENCE) << 8
            s = np.repeat(s[:, None], fmt["channels"], axis=1).astype("<u4")
            b = s.tobytes() if width == 4 else s.view(np.uint8).reshape(-1, 4)[:, 1:].tobytes()
            return b[:nbytes].ljust(nbytes, b"\x00")
        return b"\x00" * nbytes

    def pull(self, out, frames):
        """Audio callback: fill `out` from the queue; never block."""
        need = len(out)
        written = 0
        fmt = self.cur_fmt
        with self.lock:
            out_width = DEV_WIDTH[self.dev_dtype or "int32"]
            frame_out = out_width * (fmt["channels"] if fmt else 2)
            while written < need and self.items:
                seg, ifmt, data = self.items[0]
                if not self._fmt_eq(ifmt, fmt):
                    break   # next segment needs a device reopen
                in_frame = ifmt["channels"] * WIDTH[ifmt["sample_fmt"]]
                if self.playing_seg != seg:
                    self._end_segment()
                    self.playing_seg, self.seg_frames = seg, 0
                take_frames = min((need - written) // frame_out, len(data) // in_frame,
                                  ifmt["rate"] - self.seg_frames % ifmt["rate"])     # stop at each whole second
                if take_frames <= 0:
                    break
                chunk = data[: take_frames * in_frame]
                rest = data[take_frames * in_frame:]
                conv = self._convert(chunk, ifmt)
                out[written: written + len(conv)] = conv
                self.crc = zlib.crc32(self._unconvert(bytes(out[written: written + len(conv)]), ifmt), self.crc)
                written += len(conv)
                self.seg_frames += take_frames
                if self.seg_frames % ifmt["rate"] == 0:
                    self.check = [seg, self.seg_frames, self.crc]
                secs = take_frames / ifmt["rate"]
                self.played += secs
                self.buffered = max(0.0, self.buffered - secs)
                if ifmt["kind"] == "dop":
                    self._dop_phase = (self._dop_phase + take_frames) % 2
                if rest:
                    self.items[0] = (seg, ifmt, rest)
                else:
                    self.items.popleft()
            if written < need:
                out[written:need] = self._silence(need - written)
                if not self.items:
                    if self.eos and self.state != "ended":
                        self._end_segment()
                    elif not self.eos and self.playing_seg and not self._dry:
                        self._dry = True
                        self.gaps += 1
                    self.state = "ended" if self.eos else ("buffering" if self.playing_seg else "idle")
                else:
                    self.need_reopen.set()
            else:
                self.state = "playing"
                self._dry = False

    def status(self):
        with self.lock:
            st = "paused" if self.paused and self.playing_seg else self.state
            if self.error and st != "playing":
                st = "format_error"
            return {"type": "status", "session": self.session, "seg": self.playing_seg,
                    "frames": self.seg_frames, "played": round(self.played, 3),
                    "buffered": round(self.buffered, 2), "state": st, "message": self.error,
                    "check": self.check, "done": list(self.done), "gaps": self.gaps}


# ---------------------------------------------------------------- network
DISCOVERY_PORT = 8687


def no_proxy(websockets) -> dict:
    """The server is on the home network: never route the player through a web
    proxy set on this computer (websockets 15+ follows the system's proxy
    settings, and a proxy turns a working LAN connection into 'HTTP 403')."""
    import inspect
    try:
        return {"proxy": None} if "proxy" in inspect.signature(websockets.connect.__init__).parameters else {}
    except (TypeError, ValueError):
        return {}


def discover_server(timeout: float = 1.5) -> str | None:
    """Find a Tonearm server: ask this computer first, then broadcast on the LAN."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.settimeout(timeout)
    try:
        for target in ("127.0.0.1", "255.255.255.255"):
            try:
                s.sendto(b"TONEARM?", (target, DISCOVERY_PORT))
            except OSError:
                continue
        while True:
            try:
                data, addr = s.recvfrom(2048)
            except socket.timeout:
                return None
            try:
                info = json.loads(data)
            except ValueError:
                continue
            if info.get("tonearm"):
                host = "127.0.0.1" if addr[0].startswith("127.") else addr[0]
                log.info("found Tonearm on %s (%s)", info.get("name"), host)
                return f"{host}:{info.get('port', 8686)}"
    finally:
        s.close()


def caps(player, device) -> dict:
    """What the chosen device accepts. DSD probing briefly switches the ASIO driver's
    mode, so it only runs while the device is closed; otherwise the last answer is reused."""
    out = player.output
    if player.cur_fmt is not None and getattr(out, "_caps", None):
        return out._caps            # playing (reconnected mid-track): don't disturb the driver
    known = getattr(out, "_dsd_rates", None)
    dsd_rates = out.supported_dsd_rates() if player.cur_fmt is None or known != "unknown" else None
    out._caps = {"type": "caps", "device": device, "rates": out.supported_rates(), "dsd_rates": dsd_rates}
    return out._caps


async def run(args):
    import websockets

    cfg = load_config()
    agent_id = cfg.get("agent_id") or uuid.uuid4().hex[:12]
    cfg["agent_id"] = agent_id
    if args.server:
        cfg["server"] = args.server
    backend = NullOutput if args.null else SoundDeviceOutput
    devices = backend.list_devices()
    device = args.device or cfg.get("device")
    # device numbers change when drivers are added (or ASIO is enabled): prefer the saved name
    if not args.device and cfg.get("device_name"):
        by_name = [d for d in devices if d["name"] == cfg["device_name"]]
        device = by_name[0]["id"] if by_name else None
    if device and not any(d["id"] == device for d in devices):
        match = [d for d in devices if device.lower() in d["name"].lower()]
        device = match[0]["id"] if match else None
    if not device:
        # nothing chosen yet: start on Windows' own default output; switch to the
        # DAC from the zone menu in the web app
        device = backend.default_device() if hasattr(backend, "default_device") else None
        if not device:
            prefer = [d for d in devices if "WASAPI" in d.get("api", "")] or devices
            device = prefer[0]["id"] if prefer else None
    cfg["device"] = device
    cfg["device_name"] = next((d["name"] for d in devices if d["id"] == device), None)
    save_config(cfg)
    name = args.name or cfg.get("name") or socket.gethostname()

    player = Player(NullOutput() if args.null else SoundDeviceOutput(device))
    stop = threading.Event()

    def device_loop():
        while not stop.is_set():
            player.need_reopen.wait(0.05)
            player.need_reopen.clear()
            try:
                player.ensure_device()
            except Exception:
                log.exception("device error")
    threading.Thread(target=device_loop, daemon=True).start()

    lost_since = None
    connected_once = False
    while True:
        if args.follow_server and connected_once and lost_since and time.monotonic() - lost_since > 15:
            log.info("Tonearm server stopped; exiting")
            return
        server = args.server or cfg.get("server") if not args.discover else None
        if not server:
            server = await asyncio.to_thread(discover_server)
            if not server:
                log.info("looking for a Tonearm server on the network...")
                await asyncio.sleep(3)
                continue
        url = f"ws://{server}/ws/agent"
        cfg["server"] = server
        try:
            async with websockets.connect(url, max_size=None, ping_interval=20, open_timeout=5, **no_proxy(websockets)) as ws:
                save_config(cfg)
                connected_once, lost_since = True, None
                log.info("connected to %s as '%s'", server, name)
                await ws.send(json.dumps({"type": "hello", "agent_id": agent_id, "name": name,
                                          "version": VERSION, "devices": devices, "device": device,
                                          "memory": MEMORY}))
                await ws.send(json.dumps(await asyncio.to_thread(caps, player, device)))
                cur = {"session": 0, "seg": None, "fmt": None}

                async def reporter():
                    while True:
                        await asyncio.sleep(0.25)
                        await ws.send(json.dumps(player.status()))

                rep = asyncio.create_task(reporter())
                try:
                    async for msg in ws:
                        if isinstance(msg, bytes):
                            if cur["fmt"] is not None:
                                player.add(cur["session"], cur["seg"], cur["fmt"], msg)
                            continue
                        m = json.loads(msg)
                        t = m.get("type")
                        if t == "flush":
                            cur.update(session=m["session"], seg=None, fmt=None)
                            player.flush(m["session"])
                        elif t == "format":
                            cur.update(session=m["session"], seg=m["seg"], fmt=m["fmt"])
                        elif t == "eos":
                            player.end_of_stream(m["session"])
                        elif t == "pause":
                            player.pause()
                        elif t == "resume":
                            player.resume()
                        elif t == "select_device":
                            device = m["device"]
                            cfg["device"] = device
                            cfg["device_name"] = next((d["name"] for d in devices if d["id"] == device), None)
                            save_config(cfg)
                            player.close_device()
                            player.output = NullOutput() if args.null else SoundDeviceOutput(device)
                            await ws.send(json.dumps({"type": "devices", "devices": devices, "device": device}))
                            await ws.send(json.dumps(await asyncio.to_thread(caps, player, device)))
                finally:
                    rep.cancel()
        except Exception as e:
            log.warning("can't reach Tonearm at %s (%s); retrying", server, e)
            lost_since = lost_since or time.monotonic()
            # not flushed: what's in memory plays on, and Tonearm picks up from there when it's back
            if not args.server:
                cfg.pop("server", None)   # look the server up again, it may have moved
            await asyncio.sleep(3)


def main():
    ap = argparse.ArgumentParser(description="Tonearm Agent - bit-perfect endpoint")
    ap.add_argument("--server", help="Tonearm Core address, HOST:PORT (found automatically if left out)")
    ap.add_argument("--discover", action="store_true", help="ignore the saved server and look it up on the network")
    ap.add_argument("--follow-server", action="store_true",
                    help="exit when the server goes away (used when started alongside it)")
    ap.add_argument("--device", help="output device id or part of its name")
    ap.add_argument("--name", help="zone name shown in Tonearm")
    ap.add_argument("--list", action="store_true", help="list output devices and exit")
    ap.add_argument("--null", action="store_true", help="test mode: no audio device")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    if args.list:
        for d in (NullOutput if args.null else SoundDeviceOutput).list_devices():
            print(f"  [{d['id']}] {d['name']}")
        return
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
