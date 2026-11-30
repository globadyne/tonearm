"""Native DSD playback through an ASIO driver (Windows, 64-bit).

PortAudio, which handles PCM, has no DSD mode, so this talks to the ASIO
driver directly, as Roon and foobar2000's ASIO proxies do:

  1. find the driver's CLSID under HKLM\\SOFTWARE\\ASIO and create the COM object
  2. switch it to DSD with ASIOFuture(kAsioSetIoFormat, kASIODSDFormat)
  3. set the DSD rate (2.8224 MHz for DSD64 ... 22.5792 MHz for DSD512)
  4. create one buffer per output channel and fill them in bufferSwitch

DSD bits are copied unchanged; only the byte bit order is adapted to what the
driver asks for (MSB-first or LSB-first). Buffer sizes are in samples (bits),
so a buffer holds bufferSize / 8 bytes per channel.

The driver calls bufferSwitch from its own thread. Everything else (create,
init, start, stop, release) must run on the thread that created the driver,
which the player's audio thread guarantees.
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
from ctypes import POINTER, Structure, byref, c_char, c_double, c_long, c_void_p

import numpy as np

log = logging.getLogger("tonearm-agent.asio")

# --- constants from the ASIO SDK -------------------------------------------
ASE_OK = 0
ASE_SUCCESS = 0x3F4847A0           # returned by ASIOFuture on success
ASIOTrue = 1
kAsioSelectorSupported = 1
kAsioEngineVersion = 2
kAsioResetRequest = 3
kAsioBufferSizeChange = 4
kAsioResyncRequest = 5
kAsioLatenciesChanged = 6
kAsioSupportsTimeInfo = 7
kAsioSetIoFormat = 0x23111961
kAsioGetIoFormat = 0x23111983
kAsioCanDoIoFormat = 0x23112004
kASIOPCMFormat = 0
kASIODSDFormat = 1
ASIOSTDSDInt8LSB1 = 32             # 8 DSD samples per byte, first sample in the LSB
ASIOSTDSDInt8MSB1 = 33             # 8 DSD samples per byte, first sample in the MSB
ASIOSTDSDInt8NER8 = 40             # 1 sample per byte (not supported here)

DSD_RATES = (2822400, 5644800, 11289600, 22579200)   # DSD64, 128, 256, 512

# IASIO vtable slots (after IUnknown's QueryInterface, AddRef, Release)
V_RELEASE, V_INIT, V_START, V_STOP = 2, 3, 7, 8
V_GETCHANNELS, V_GETBUFFERSIZE, V_CANSAMPLERATE, V_SETSAMPLERATE = 9, 11, 12, 14
V_GETCHANNELINFO, V_CREATEBUFFERS, V_DISPOSEBUFFERS, V_FUTURE, V_OUTPUTREADY = 18, 19, 20, 22, 23

_REV = np.array([int(f"{i:08b}"[::-1], 2) for i in range(256)], dtype=np.uint8)

# On 64-bit Windows there is one calling convention; elsewhere (tests) use C.
FUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)


class ASIOBufferInfo(Structure):
    _fields_ = [("isInput", c_long), ("channelNum", c_long), ("buffers", c_void_p * 2)]


class ASIOChannelInfo(Structure):
    _fields_ = [("channel", c_long), ("isInput", c_long), ("isActive", c_long),
                ("channelGroup", c_long), ("type", c_long), ("name", c_char * 32)]


class ASIOIoFormat(Structure):
    _fields_ = [("FormatType", c_long), ("future", c_char * (512 - 4))]


BufferSwitch = FUNCTYPE(None, c_long, c_long)
SampleRateDidChange = FUNCTYPE(None, c_double)
AsioMessage = FUNCTYPE(c_long, c_long, c_long, c_void_p, POINTER(c_double))
BufferSwitchTimeInfo = FUNCTYPE(c_void_p, c_void_p, c_long, c_long)


class ASIOCallbacks(Structure):
    _fields_ = [("bufferSwitch", BufferSwitch), ("sampleRateDidChange", SampleRateDidChange),
                ("asioMessage", AsioMessage), ("bufferSwitchTimeInfo", BufferSwitchTimeInfo)]


class AsioError(RuntimeError):
    pass


# --- driver discovery & creation (Windows) ---------------------------------
def list_drivers() -> dict[str, str]:
    """ASIO driver name -> CLSID, from the registry."""
    if sys.platform != "win32":
        return {}
    import winreg
    out = {}
    for view in (winreg.KEY_WOW64_64KEY, 0):
        try:
            root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\ASIO", 0, winreg.KEY_READ | view)
        except OSError:
            continue
        i = 0
        while True:
            try:
                name = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(root, name) as k:
                    out.setdefault(name, winreg.QueryValueEx(k, "CLSID")[0])
            except OSError:
                pass
    return out


def find_driver(name: str) -> str | None:
    """CLSID for a device name as PortAudio shows it (exact, then loose match)."""
    drivers = list_drivers()
    if name in drivers:
        return drivers[name]
    low = name.lower()
    for n, clsid in drivers.items():
        if n.lower() in low or low in n.lower():
            return clsid
    return None


class _GUID(Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8)]


def create_driver(clsid: str) -> int:
    """Instantiate the ASIO driver COM object; returns the interface pointer.
    ASIO drivers use their CLSID as the interface id too."""
    ole32 = ctypes.windll.ole32
    guid = _GUID()
    if ole32.CLSIDFromString(ctypes.c_wchar_p(clsid), byref(guid)) != 0:
        raise AsioError(f"bad driver CLSID {clsid}")
    ptr = c_void_p()
    hr = ole32.CoCreateInstance(byref(guid), None, 1, byref(guid), byref(ptr))   # CLSCTX_INPROC_SERVER
    if hr != 0 or not ptr.value:
        raise AsioError(f"Failed to load ASIO driver (0x{hr & 0xffffffff:08x})")
    return ptr.value


# --- driver wrapper ----------------------------------------------------------
class Driver:
    """Thin typed access to an IASIO object."""

    def __init__(self, ptr: int):
        self.ptr = ptr
        self.vtbl = ctypes.cast(c_void_p(ptr), POINTER(POINTER(c_void_p)))[0]

    def _m(self, slot, restype, *argtypes):
        return FUNCTYPE(restype, c_void_p, *argtypes)(self.vtbl[slot])

    def init(self, hwnd=None):
        return self._m(V_INIT, c_long, c_void_p)(self.ptr, hwnd)

    def start(self):
        return self._m(V_START, c_long)(self.ptr)

    def stop(self):
        return self._m(V_STOP, c_long)(self.ptr)

    def release(self):
        return self._m(V_RELEASE, ctypes.c_ulong)(self.ptr)

    def channels(self) -> tuple[int, int]:
        i, o = c_long(), c_long()
        self._m(V_GETCHANNELS, c_long, POINTER(c_long), POINTER(c_long))(self.ptr, byref(i), byref(o))
        return i.value, o.value

    def buffer_sizes(self) -> tuple[int, int, int, int]:
        a, b, c, d = c_long(), c_long(), c_long(), c_long()
        self._m(V_GETBUFFERSIZE, c_long, *[POINTER(c_long)] * 4)(self.ptr, byref(a), byref(b), byref(c), byref(d))
        return a.value, b.value, c.value, d.value

    def can_rate(self, rate: float) -> bool:
        return self._m(V_CANSAMPLERATE, c_long, c_double)(self.ptr, rate) == ASE_OK

    def set_rate(self, rate: float) -> int:
        return self._m(V_SETSAMPLERATE, c_long, c_double)(self.ptr, rate)

    def channel_info(self, ch: int, is_input=False) -> ASIOChannelInfo:
        info = ASIOChannelInfo(channel=ch, isInput=1 if is_input else 0)
        self._m(V_GETCHANNELINFO, c_long, POINTER(ASIOChannelInfo))(self.ptr, byref(info))
        return info

    def create_buffers(self, infos, n, size, callbacks) -> int:
        return self._m(V_CREATEBUFFERS, c_long, c_void_p, c_long, c_long, POINTER(ASIOCallbacks))(
            self.ptr, ctypes.cast(infos, c_void_p), n, size, byref(callbacks))

    def dispose_buffers(self):
        return self._m(V_DISPOSEBUFFERS, c_long)(self.ptr)

    def future(self, selector: int, opt) -> int:
        return self._m(V_FUTURE, c_long, c_long, c_void_p)(self.ptr, selector, opt)

    def output_ready(self) -> int:
        return self._m(V_OUTPUTREADY, c_long)(self.ptr)

    def set_dsd(self, on: bool) -> bool:
        fmt = ASIOIoFormat(FormatType=kASIODSDFormat if on else kASIOPCMFormat)
        if on and self.future(kAsioCanDoIoFormat, ctypes.cast(byref(fmt), c_void_p)) != ASE_SUCCESS:
            return False
        return self.future(kAsioSetIoFormat, ctypes.cast(byref(fmt), c_void_p)) == ASE_SUCCESS


class _MSG(Structure):
    _fields_ = [("hwnd", c_void_p), ("message", ctypes.c_uint), ("wParam", ctypes.c_size_t),
                ("lParam", ctypes.c_ssize_t), ("time", ctypes.c_ulong), ("pt", ctypes.c_long * 2),
                ("lPrivate", ctypes.c_ulong)]


def pump_messages():
    """Deliver pending window messages on this thread. ASIO drivers are COM objects
    living on the thread that created them; some rely on that thread's messages
    (timers, hidden windows) to run their streaming."""
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    msg = _MSG()
    while user32.PeekMessageW(byref(msg), None, 0, 0, 1):      # PM_REMOVE
        user32.TranslateMessage(byref(msg))
        user32.DispatchMessageW(byref(msg))


def _hwnd():
    try:
        return ctypes.windll.user32.GetDesktopWindow()
    except Exception:
        return None


def probe_dsd_rates(clsid: str, factory=create_driver) -> list[int]:
    """Native DSD rates the driver accepts (empty if it has no DSD mode)."""
    drv = Driver(factory(clsid))
    try:
        if drv.init(_hwnd()) != ASIOTrue:
            return []
        if not drv.set_dsd(True):
            return []
        rates = [r for r in DSD_RATES if drv.can_rate(float(r))]
        drv.set_dsd(False)
        return rates
    finally:
        drv.release()


# --- playback ----------------------------------------------------------------
class AsioDsdOutput:
    """Plays interleaved MSB-first DSD bytes (1 byte per channel per frame)."""

    def __init__(self, clsid: str, factory=create_driver):
        self.clsid = clsid
        self.factory = factory
        self.drv: Driver | None = None
        self.running = False
        self.reset_needed = False
        self.callbacks = 0

    def open(self, fmt: dict, pull) -> str:
        """fmt: kind 'dsd', rate = bytes per second per channel (DSD rate / 8)."""
        self.close()
        dsd_rate = fmt["rate"] * 8
        ch = fmt["channels"]
        self.pull = pull
        drv = Driver(self.factory(self.clsid))
        self.drv = drv
        try:
            if drv.init(_hwnd()) != ASIOTrue:
                raise AsioError("the ASIO driver failed to initialise")
            if not drv.set_dsd(True):
                raise AsioError("this ASIO driver has no native DSD mode")
            if drv.set_rate(float(dsd_rate)) != ASE_OK:
                raise AsioError(f"the driver refused native DSD at {dsd_rate / 1e6:g} MHz")
            n_in, n_out = drv.channels()
            if n_out < ch:
                raise AsioError(f"the driver has {n_out} output channels, {ch} needed")
            stype = drv.channel_info(0).type
            if stype not in (ASIOSTDSDInt8MSB1, ASIOSTDSDInt8LSB1):
                raise AsioError(f"unsupported DSD sample type {stype}")
            self.lsb_first = stype == ASIOSTDSDInt8LSB1
            mn, mx, pref, gran = drv.buffer_sizes()
            # The driver's preferred size is what it's tuned for (and what Roon uses).
            # Only if that is very short (< 8 ms) go larger, so Python keeps up.
            size = pref
            if size < dsd_rate * 0.008:
                size = int(dsd_rate * 0.012)
                if gran == -1:                      # sizes must be powers of two
                    p2 = 1
                    while p2 < size:
                        p2 <<= 1
                    size = p2
                elif gran > 0:
                    size -= (size - mn) % gran
                size = max(mn, min(mx, size))
            size -= size % 8
            self.samples = size
            self.nbytes = size // 8                 # bytes per channel per half-buffer
            self.channels = ch
            infos = (ASIOBufferInfo * ch)()
            for c in range(ch):
                infos[c].isInput, infos[c].channelNum = 0, c
            self.infos = infos
            self.cb = ASIOCallbacks(BufferSwitch(self._switch), SampleRateDidChange(lambda r: None),
                                    AsioMessage(self._message), BufferSwitchTimeInfo(self._switch_ti))
            if drv.create_buffers(infos, ch, size, self.cb) != ASE_OK:
                raise AsioError("the driver couldn't create DSD buffers")
            self.tmp = bytearray(self.nbytes * ch)
            self.has_output_ready = drv.output_ready() == ASE_OK
            log.info("native DSD open: %.4f MHz, %d ch, buffer %d samples (driver min %d, max %d, preferred %d, "
                     "granularity %d), sample type %d (%s-first), outputReady %s",
                     dsd_rate / 1e6, ch, size, mn, mx, pref, gran, stype, "LSB" if self.lsb_first else "MSB",
                     "yes" if self.has_output_ready else "no")
            # prefill both halves so playback starts cleanly
            self._fill(0)
            self._fill(1)
        except Exception:
            self.close()
            raise
        return "dsd8"

    def _fill(self, index: int):
        mv = memoryview(self.tmp)
        self.pull(mv, self.nbytes)
        a = np.frombuffer(self.tmp, dtype=np.uint8).reshape(self.nbytes, self.channels)
        if self.lsb_first:
            a = _REV[a]
        for c in range(self.channels):
            col = np.ascontiguousarray(a[:, c])
            ctypes.memmove(self.infos[c].buffers[index], col.ctypes.data, self.nbytes)

    def _switch(self, index, direct):
        drv = self.drv
        if drv is None:
            return
        self.callbacks += 1
        if self.callbacks == 1:
            log.info("native DSD: driver asked for the first buffer")
        try:
            self._fill(index)
            if self.has_output_ready:
                drv.output_ready()
        except Exception:
            log.exception("DSD buffer fill failed")

    def _switch_ti(self, params, index, direct):
        self._switch(index, direct)
        return params

    def _message(self, selector, value, message, opt):
        if selector == kAsioSelectorSupported:
            return 1 if value in (kAsioEngineVersion, kAsioResetRequest, kAsioResyncRequest,
                                  kAsioLatenciesChanged) else 0
        if selector == kAsioEngineVersion:
            return 2
        if selector == kAsioResetRequest:
            self.reset_needed = True
            return 1
        if selector in (kAsioResyncRequest, kAsioLatenciesChanged):
            return 1
        return 0

    def start(self):
        if not self.drv or self.running:
            return
        log.info("native DSD: starting the driver")
        err = self.drv.start()
        log.info("native DSD: ASIOStart returned %s", err)
        if err != ASE_OK:
            raise AsioError(f"the ASIO driver wouldn't start native DSD (ASIOStart error {err})")
        self.running = True
        # make sure audio really flows: the driver must start asking for buffers
        import time
        t0 = time.monotonic()
        while self.callbacks == 0 and time.monotonic() - t0 < 2.5:
            pump_messages()
            time.sleep(0.01)
        if self.callbacks == 0:
            raise AsioError("the ASIO driver switched to DSD but never asked for audio (no buffer callbacks)")
        log.info("native DSD running")

    def stop(self):
        if self.drv and self.running:
            self.drv.stop()
            self.running = False

    def close(self):
        drv = self.drv
        if not drv:
            return
        try:
            self.stop()
            self.drv = None                  # late callbacks become no-ops
            drv.dispose_buffers()
            drv.set_dsd(False)               # leave the driver in PCM mode for other apps
            drv.set_rate(44100.0)            # some drivers only leave DSD mode on a PCM rate change
        except Exception:
            pass
        try:
            drv.release()
        except Exception:
            pass
        self.drv = None
