# PyInstaller spec: builds dist/Tonearm/ (Tonearm.exe and its files), no console.
# Run from this folder:  pyinstaller tonearm.spec
import os
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
datas = [(os.path.join(ROOT, "server", "static"), "server/static"),
         (os.path.join(ROOT, "dsp", "bin", "tonearm-dsp-windows-x64.exe"), "dsp/bin")]
binaries = []
# every module of the server, listed from the files (it's imported lazily in places)
server_mods = []
for dirpath, _, files in os.walk(os.path.join(ROOT, "server")):
    for f in files:
        if f.endswith(".py"):
            rel = os.path.relpath(os.path.join(dirpath, f), ROOT)[:-3].replace(os.sep, ".")
            server_mods.append(rel[:-9] if rel.endswith(".__init__") else rel)
hidden = server_mods + collect_submodules("uvicorn") + collect_submodules("websockets") + ["tonearm_agent", "asio_dsd"]
hidden += ["pystray._win32"]
for pkg in ("imageio_ffmpeg", "sounddevice", "_sounddevice_data", "pyatv", "zeroconf",
            "webview", "clr_loader", "pythonnet"):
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
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Tonearm", console=False,
          icon=os.path.join(SPECPATH, "tonearm.ico"))
coll = COLLECT(exe, a.binaries, a.datas, name="Tonearm")
