# PyInstaller spec for the desktop app. Run from this folder: pyinstaller tonearm.spec
#   Windows: dist/Tonearm/ (Tonearm.exe and its files), packaged by installer.iss
#   macOS:   dist/Tonearm.app (menu-bar app; its windows get a Dock icon)
import os
import platform
import sys
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
MAC = sys.platform == "darwin"
ARCH = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
engine = f"tonearm-dsp-macos-{ARCH}" if MAC else "tonearm-dsp-windows-x64.exe"

datas = [(os.path.join(ROOT, "server", "static"), "server/static")]
VERSION = os.environ.get("TONEARM_VERSION", "1.0.0")
with open(os.path.join(ROOT, "desktop", "build_version.txt"), "w") as _f:
    _f.write(VERSION)
datas.append((os.path.join(ROOT, "desktop", "build_version.txt"), "."))
binaries = [(os.path.join(ROOT, "dsp", "bin", engine), "dsp/bin")]   # a binary: kept executable, and signed on a Mac
_rust_player = os.path.join(ROOT, "player", "bin", "tonearm-player-windows-x64.exe")
if not MAC and os.path.exists(_rust_player):
    binaries.append((_rust_player, "player/bin"))      # the Rust player, chosen in the tray menu
# every module of the server, listed from the files (it's imported lazily in places)
server_mods = []
for dirpath, _, files in os.walk(os.path.join(ROOT, "server")):
    for f in files:
        if f.endswith(".py"):
            rel = os.path.relpath(os.path.join(dirpath, f), ROOT)[:-3].replace(os.sep, ".")
            server_mods.append(rel[:-9] if rel.endswith(".__init__") else rel)
hidden = server_mods + collect_submodules("uvicorn") + collect_submodules("websockets") + ["tonearm_agent", "asio_dsd"]
hidden += ["pystray._darwin", "AppKit", "Foundation"] if MAC else ["pystray._win32"]
pkgs = ["imageio_ffmpeg", "sounddevice", "_sounddevice_data", "pyatv", "zeroconf", "webview"]
pkgs += [] if MAC else ["clr_loader", "pythonnet"]
for pkg in pkgs:
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hidden += h

a = Analysis(
    [os.path.join(SPECPATH, "tonearm_app.py")],
    pathex=[ROOT, os.path.join(ROOT, "agent")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    excludes=["tkinter", "matplotlib", "IPython", "pytest"],
)
pyz = PYZ(a.pure)
icon = os.path.join(SPECPATH, "tonearm.icns" if MAC else "tonearm.ico")
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Tonearm", console=False, icon=icon,
          argv_emulation=False, target_arch=None)
coll = COLLECT(exe, a.binaries, a.datas, name="Tonearm")
if MAC:
    app = BUNDLE(
        coll, name="Tonearm.app", icon=icon, bundle_identifier="com.globadyne.tonearm.desktop",
        info_plist={
            "CFBundleName": "Tonearm",
            "CFBundleDisplayName": "Tonearm",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "LSUIElement": True,                         # lives in the menu bar
            "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
            "NSLocalNetworkUsageDescription": "Tonearm finds your Tonearm server and network players on your local network.",
            "NSBonjourServices": ["_tonearm._tcp", "_airplay._tcp", "_raop._tcp"],
            "NSAppTransportSecurity": {"NSAllowsArbitraryLoads": True},
        },
    )
