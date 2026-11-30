"""Tonearm for Windows: one program with a tray icon, no console windows.

Tonearm.exe            the tray app. Starts the server and this PC's player in
                       the background, opens the Tonearm window, and offers
                       Open / Open in browser / Start with Windows / Logs / Restart / Quit.
Tonearm.exe --window   the Tonearm window: the app in its own desktop window
                       (Microsoft Edge WebView2, built into Windows 10 and 11)
Tonearm.exe --server   the library server (what `python -m server.main` runs)
Tonearm.exe --player   the player for this PC's DAC (agent/tonearm_agent.py)

Logs: %LOCALAPPDATA%\\Tonearm\\logs. Library data: %LOCALAPPDATA%\\Tonearm.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

APP = "Tonearm"
FROZEN = getattr(sys, "frozen", False)
HERE = Path(sys._MEIPASS) if FROZEN else Path(__file__).resolve().parent.parent   # type: ignore[attr-defined]
DATA = Path(os.environ.get("LOCALAPPDATA", Path.home())) / APP
LOGS = DATA / "logs"
PORT = int(os.environ.get("TONEARM_PORT", "8686"))
URL = f"http://localhost:{PORT}"
NO_WINDOW = 0x08000000   # CREATE_NO_WINDOW
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _log_to(name: str):
    LOGS.mkdir(parents=True, exist_ok=True)
    f = open(LOGS / f"{name}.log", "a", buffering=1, encoding="utf-8", errors="replace")
    sys.stdout = sys.stderr = f
    print(f"\n----- {time.strftime('%Y-%m-%d %H:%M:%S')} {name} starting -----")


def _hide_child_consoles():
    """The background processes have no console, so every program they start
    (ffmpeg, the upsampler) would get a console window of its own. Start them
    all without one. asyncio's subprocesses go through subprocess.Popen too."""
    if os.name != "nt":
        return
    orig = subprocess.Popen.__init__

    def init(self, *args, **kwargs):
        kwargs["creationflags"] = (kwargs.get("creationflags") or 0) | NO_WINDOW
        orig(self, *args, **kwargs)
    subprocess.Popen.__init__ = init


def run_server():
    _log_to("server")
    _hide_child_consoles()
    sys.path.insert(0, str(HERE))
    from server import main as server_main
    server_main.main()


def run_player(extra: list[str]):
    _log_to("player")
    _hide_child_consoles()
    sys.path.insert(0, str(HERE / "agent"))
    import tonearm_agent
    sys.argv = ["tonearm_agent", "--server", f"127.0.0.1:{PORT}", "--follow-server", *extra]
    tonearm_agent.main()


def run_window():
    """Tonearm in its own window instead of a browser tab."""
    _log_to("window")
    import webview
    DATA.mkdir(parents=True, exist_ok=True)
    win = webview.create_window("Tonearm", URL, width=1320, height=860, min_size=(900, 600),
                                background_color="#1c1713", text_select=True)
    # a persistent profile keeps your theme and zone choice between launches
    webview.start(private_mode=False, storage_path=str(DATA / "window"))


def focus_window() -> bool:
    """Bring an open Tonearm window to the front. True if there was one."""
    if os.name != "nt":
        return False
    import ctypes
    user32 = ctypes.windll.user32
    hwnd = user32.FindWindowW(None, "Tonearm")
    if not hwnd:
        return False
    user32.ShowWindow(hwnd, 9)            # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
    return True


# ---------------- tray ----------------
class Tray:
    def __init__(self):
        self.procs: dict[str, subprocess.Popen] = {}
        self.quitting = False
        self.icon = None

    def _cmd(self, mode: str) -> list[str]:
        if FROZEN:
            return [sys.executable, mode]
        return [sys.executable, str(Path(__file__).resolve()), mode]

    def start(self, which: str):
        p = self.procs.get(which)
        if p and p.poll() is None:
            return
        self.procs[which] = subprocess.Popen(self._cmd(f"--{which}"), cwd=str(HERE),
                                             creationflags=NO_WINDOW if os.name == "nt" else 0)

    def stop_all(self, keep_window=False):
        procs = [p for k, p in self.procs.items() if not (keep_window and k == "window")]
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()

    def watchdog(self):
        """Keep both running; restart either if it stops unexpectedly."""
        fails: dict[str, list[float]] = {}
        while not self.quitting:
            for which in ("server", "player"):
                p = self.procs.get(which)
                if p and p.poll() is not None and not self.quitting:
                    now = time.time()
                    recent = [t for t in fails.get(which, []) if now - t < 60] + [now]
                    fails[which] = recent
                    if len(recent) <= 3:
                        time.sleep(2)
                        self.start(which)
                    elif len(recent) == 4:
                        self.notify(f"Tonearm's {which} keeps stopping. Open the logs from the tray menu to see why.")
            time.sleep(1)

    def ready(self, timeout=60) -> bool:
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                with urllib.request.urlopen(URL + "/api/info", timeout=2) as r:
                    if json.load(r).get("tonearm"):
                        return True
            except Exception:
                time.sleep(0.5)
        return False

    def notify(self, msg: str):
        try:
            self.icon.notify(msg, APP)
        except Exception:
            pass

    # --- start with Windows (per user, no admin) ---
    @staticmethod
    def autostart_on() -> bool:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, APP)
                return True
        except OSError:
            return False

    @staticmethod
    def set_autostart(on: bool):
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                cmd = f'"{sys.executable}" --background' if FROZEN else f'"{sys.executable}" "{Path(__file__).resolve()}" --background'
                winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(k, APP)
                except OSError:
                    pass

    def run(self, open_browser: bool):
        import pystray
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((2, 2, 62, 62), fill=(42, 35, 29, 255))
        d.ellipse((24, 24, 40, 40), fill=(240, 181, 74, 255))
        d.line((44, 8, 54, 28), fill=(237, 228, 214, 255), width=4)   # the tonearm

        def open_app(icon=None, item=None):
            if focus_window():
                return
            p = self.procs.get("window")
            if p and p.poll() is None:
                return
            self.procs["window"] = subprocess.Popen(self._cmd("--window"), cwd=str(HERE),
                                                    creationflags=NO_WINDOW if os.name == "nt" else 0)
            # no WebView2 on this PC (very old Windows 10): fall back to the browser
            def check(p=self.procs["window"]):
                time.sleep(4)
                if p.poll() not in (None, 0):
                    webbrowser.open(URL)
            threading.Thread(target=check, daemon=True).start()

        def open_browser(icon=None, item=None):
            webbrowser.open(URL)

        def toggle_autostart(icon, item):
            self.set_autostart(not self.autostart_on())

        def logs(icon, item):
            os.startfile(LOGS) if os.name == "nt" else webbrowser.open(LOGS.as_uri())

        def restart(icon, item):
            self.stop_all(keep_window=True)
            self.start("server")
            self.start("player")
            self.notify("Tonearm restarted")

        def quit_(icon, item):
            self.quitting = True
            self.stop_all()
            icon.stop()

        menu = pystray.Menu(
            pystray.MenuItem("Open Tonearm", open_app, default=True),
            pystray.MenuItem("Open in browser", open_browser),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Start with Windows", toggle_autostart, checked=lambda item: self.autostart_on()),
            pystray.MenuItem("Show logs", logs),
            pystray.MenuItem("Restart", restart),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit Tonearm", quit_),
        )
        self.icon = pystray.Icon(APP, img, APP, menu)

        def boot(icon):
            icon.visible = True
            self.start("server")
            self.start("player")
            threading.Thread(target=self.watchdog, daemon=True).start()
            if self.ready() and open_browser:
                open_app()

        self.icon.run(setup=boot)


def already_running() -> bool:
    try:
        with urllib.request.urlopen(URL + "/api/info", timeout=1.5) as r:
            return bool(json.load(r).get("tonearm"))
    except Exception:
        return False


def main():
    args = sys.argv[1:]
    if args[:1] == ["--server"]:
        return run_server()
    if args[:1] == ["--player"]:
        return run_player(args[1:])
    if args[:1] == ["--window"]:
        return run_window()
    if args[:1] == ["--check-window"]:
        import webview                      # packaging check used by the build
        from webview.platforms import edgechromium   # noqa: F401
        return
    if already_running():
        # a second double-click just brings up the window
        if not focus_window():
            subprocess.Popen(Tray()._cmd("--window"), creationflags=NO_WINDOW if os.name == "nt" else 0)
        return
    Tray().run(open_browser="--background" not in args)


if __name__ == "__main__":
    main()
