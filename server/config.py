"""Runtime configuration.

Settings come from (highest priority first): environment variables, then a
`tonearm.conf` file (KEY=VALUE lines) in the Tonearm folder, then per-OS
defaults. Runs the same on Windows, macOS, Linux and Docker.
"""
import os
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
IN_DOCKER = Path("/.dockerenv").exists() or os.environ.get("TONEARM_DOCKER") == "1"


CONF_PATH = Path(os.environ.get("TONEARM_CONF", APP_ROOT / "tonearm.conf"))
_ENV_AT_START = set(os.environ)     # to tell real environment variables from tonearm.conf values


def _load_conf():
    conf = CONF_PATH
    if not conf.exists():
        return
    for line in conf.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip().strip('"').strip("'")
        if v:
            os.environ.setdefault(k.strip(), v)


_load_conf()


def _default_data() -> Path:
    if IN_DOCKER:
        return Path("/data")
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "Tonearm"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Tonearm"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "tonearm"


def _default_music() -> str:
    return "/music" if IN_DOCKER else str(Path.home() / "Music")


def _paths(value: str) -> list[Path]:
    # Several folders: ';' on Windows, ':' elsewhere (os.pathsep). '|' works everywhere.
    parts = value.split("|") if "|" in value else value.split(os.pathsep)
    return [Path(p.strip()).expanduser() for p in parts if p.strip()]


MUSIC_DIRS: list[Path] = _paths(os.environ.get("TONEARM_MUSIC", _default_music()))
# where the music folders came from: "env" (e.g. Docker, not editable in the app),
# "conf" (tonearm.conf, editable in the app) or "default" (not chosen yet)
MUSIC_SOURCE = "env" if "TONEARM_MUSIC" in _ENV_AT_START else ("conf" if os.environ.get("TONEARM_MUSIC") else "default")


def write_conf_value(key: str, value: str):
    """Set KEY=value in tonearm.conf, creating it from the example if needed,
    replacing an existing (or commented-out) line and keeping everything else."""
    if CONF_PATH.exists():
        lines = CONF_PATH.read_text(encoding="utf-8").splitlines()
    elif (APP_ROOT / "tonearm.conf.example").exists():
        lines = (APP_ROOT / "tonearm.conf.example").read_text(encoding="utf-8").splitlines()
    else:
        lines = []
    out, done = [], False
    for line in lines:
        bare = line.lstrip("# ").strip()
        if not done and bare.split("=", 1)[0].strip() == key and "=" in bare:
            out.append(f"{key}={value}")
            done = True
        else:
            out.append(line)
    if not done:
        out.append(f"{key}={value}")
    CONF_PATH.write_text("\n".join(out) + "\n", encoding="utf-8")


def set_music_dirs(dirs: list[str]):
    """Change the music folders from the app: takes effect now and is saved."""
    global MUSIC_DIRS, MUSIC_SOURCE
    if MUSIC_SOURCE == "env":
        raise PermissionError("music folders are set by the TONEARM_MUSIC environment variable")
    MUSIC_DIRS = [Path(d) for d in dirs]
    write_conf_value("TONEARM_MUSIC", "|".join(str(p) for p in MUSIC_DIRS))
    os.environ["TONEARM_MUSIC"] = "|".join(str(p) for p in MUSIC_DIRS)
    MUSIC_SOURCE = "conf"
DATA_DIR = Path(os.environ.get("TONEARM_DATA", str(_default_data()))).expanduser()
HTTP_PORT = int(os.environ.get("TONEARM_PORT", "8686"))
# Address endpoints use to reach this server. Auto-detected if empty.
ADVERTISE_HOST = os.environ.get("TONEARM_HOST", "")
# Seconds between automatic rescans (0 = only on demand / startup).
RESCAN_INTERVAL = int(os.environ.get("TONEARM_RESCAN", "3600"))
# DLNA renderer description URLs to add even if SSDP discovery can't see them,
# e.g. "http://192.168.1.50:49152/description.xml" (comma-separated)
RENDERERS = [u.strip() for u in os.environ.get("TONEARM_RENDERERS", "").split(",") if u.strip()]

# Performance. Anything unset (or "auto") is sized from this computer's cores and
# free memory; a number is used as given.
def _env_number(name: str, auto: int) -> int:
    v = os.environ.get(name, "").strip().lower()
    return auto if v in ("", "auto") else int(v)


def cores() -> int:
    """Cores this process may use (Docker's CPU pinning counts)."""
    try:
        return len(os.sched_getaffinity(0)) or 1
    except (AttributeError, OSError):
        return os.cpu_count() or 4


def free_memory_mb() -> int | None:
    """Memory that can be used without pushing anything else out, in MB, within
    the container's own limit when it has one. None if it can't be told."""
    free = None
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable:"):
                free = int(line.split()[1]) // 1024
    except OSError:
        pass
    for limit, used in (("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
                        ("/sys/fs/cgroup/memory/memory.limit_in_bytes", "/sys/fs/cgroup/memory/memory.usage_in_bytes")):
        try:
            cap, now = Path(limit).read_text().strip(), int(Path(used).read_text())
            if cap != "max" and int(cap) < 1 << 60:
                left = max(0, int(cap) - now) >> 20
                free = left if free is None else min(free, left)
        except (OSError, ValueError):
            pass
    if free is None and sys.platform == "win32":
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + \
                       [(n, ctypes.c_ulonglong) for n in ("total", "free", "tp", "fp", "tv", "fv", "xv")]
        st = Status()
        st.length = ctypes.sizeof(st)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            free = st.free >> 20
    return free


def auto_ram_cache_mb(free: int | None) -> int:
    """A quarter of the free memory, at most 32 GB: about 30 albums of 24/96.
    2 GB when the free memory can't be told."""
    return 2048 if free is None else max(256, min(32768, free // 4))


# Tags read in parallel (more suits SSD/RAID, fewer a single hard drive), background
# waveform/DR jobs, and SQLite's page cache in MB.
SCAN_WORKERS = _env_number("TONEARM_SCAN_WORKERS", max(4, min(12, cores())))
ANALYSIS_WORKERS = _env_number("TONEARM_ANALYSIS_WORKERS", max(min(2, cores()), min(8, cores() // 2)))
DB_CACHE_MB = _env_number("TONEARM_DB_CACHE_MB", 512)
# Memory for the queue: tracks are read ahead of time, so a drive that is busy or
# asleep never delays one (0 = off)
RAM_CACHE_MB = _env_number("TONEARM_RAM_CACHE_MB", auto_ram_cache_mb(free_memory_mb()))


def _find_ffmpeg() -> str:
    """TONEARM_FFMPEG, else ffmpeg on PATH, else the copy bundled by imageio-ffmpeg."""
    if os.environ.get("TONEARM_FFMPEG"):
        return os.environ["TONEARM_FFMPEG"]
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


FFMPEG = _find_ffmpeg()


@lru_cache(maxsize=1)
def has_soxr() -> bool:
    try:
        out = subprocess.run([FFMPEG, "-hide_banner", "-buildconf"], capture_output=True, text=True, timeout=10)
        return "libsoxr" in out.stdout
    except Exception:
        return False


def resample_filter(rate: int, dither: bool = False) -> str:
    """Highest-quality resampler this ffmpeg build offers (SoX if present)."""
    if has_soxr():
        f = f"aresample={rate}:resampler=soxr:precision=28"
    else:
        f = f"aresample={rate}:filter_size=256:phase_shift=14:cutoff=0.97:linear_interp=1"
    return f + (":dither_method=triangular" if dither else "")


@lru_cache(maxsize=1)
def has_limiter() -> bool:
    try:
        return "latency" in subprocess.run([FFMPEG, "-v", "error", "-h", "filter=alimiter"],
                                           capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return False


def convert_filter(rate: int, dither: bool = False) -> str:
    """Resample without clipping. Resampling uncovers peaks between the samples that go
    over full scale; ffmpeg would cut them off flat. This works in 64-bit float and turns
    the level down only around such a peak. Everything below full scale passes unchanged."""
    if not has_limiter():
        return resample_filter(rate, dither)
    f = (resample_filter(rate) + ":osf=dbl,alimiter=limit=0.989:level=false:attack=2:release=50:latency=1")
    return f + (f",aresample={rate}:osf=s16:dither_method=triangular" if dither else "")


def resampler_name() -> str:
    return "SoX VHQ" if has_soxr() else "swr, long filter"


DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "library.db"
ART_DIR = DATA_DIR / "art"
ART_DIR.mkdir(parents=True, exist_ok=True)
SETTINGS_PATH = DATA_DIR / "settings.json"

AUDIO_EXTS = {
    ".flac", ".wav", ".aif", ".aiff", ".alac", ".m4a", ".mp3", ".ogg",
    ".opus", ".wv", ".ape", ".dsf", ".dff",
}
DSD_EXTS = {".dsf", ".dff"}
