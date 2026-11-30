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


def _load_conf():
    conf = Path(os.environ.get("TONEARM_CONF", APP_ROOT / "tonearm.conf"))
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
DATA_DIR = Path(os.environ.get("TONEARM_DATA", str(_default_data()))).expanduser()
HTTP_PORT = int(os.environ.get("TONEARM_PORT", "8686"))
# Address endpoints use to reach this server. Auto-detected if empty.
ADVERTISE_HOST = os.environ.get("TONEARM_HOST", "")
# Seconds between automatic rescans (0 = only on demand / startup).
RESCAN_INTERVAL = int(os.environ.get("TONEARM_RESCAN", "3600"))
# DLNA renderer description URLs to add even if SSDP discovery can't see them,
# e.g. "http://192.168.1.50:49152/description.xml" (comma-separated)
RENDERERS = [u.strip() for u in os.environ.get("TONEARM_RENDERERS", "").split(",") if u.strip()]

# Performance. Tag reads in parallel (raise for SSD/RAID, keep low for single HDDs),
# background waveform/DR workers, and SQLite page cache in MB.
_cpus = os.cpu_count() or 4
SCAN_WORKERS = int(os.environ.get("TONEARM_SCAN_WORKERS", "4"))
ANALYSIS_WORKERS = int(os.environ.get("TONEARM_ANALYSIS_WORKERS", str(min(2, _cpus))))
DB_CACHE_MB = int(os.environ.get("TONEARM_DB_CACHE_MB", "512"))
# RAM cache for upcoming tracks, so HDD seeks/spin-up never delay a transition (0 = off)
RAM_CACHE_MB = int(os.environ.get("TONEARM_RAM_CACHE_MB", "2048"))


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
