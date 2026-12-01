"""Tonearm for Windows and macOS: one program with a tray / menu-bar icon and
no console windows.

Tonearm.exe            the tray app. Starts this PC's player (and the library
                       server, unless another computer on the network runs it),
                       opens the Tonearm window, and offers Open / Library server /
                       Open in browser / Start with Windows / Logs / Restart / Quit.
Tonearm.exe --window   the Tonearm window: the app in its own desktop window
                       (Microsoft Edge WebView2, built into Windows 10 and 11)
Tonearm.exe --server   the library server (what `python -m server.main` runs)
Tonearm.exe --player   the player for this PC's DAC (agent/tonearm_agent.py)
Tonearm.exe --choose-server   the window for picking which library server to use

On a Mac the same modes run inside Tonearm.app.
Logs: %LOCALAPPDATA%\\Tonearm\\logs (Windows), ~/Library/Logs/Tonearm (Mac).
Library data: %LOCALAPPDATA%\\Tonearm, ~/Library/Application Support/Tonearm.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
# Tonearm only talks to servers on the home network: ignore any web proxy set on this computer
urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))
import webbrowser
from pathlib import Path

APP = "Tonearm"
FROZEN = getattr(sys, "frozen", False)
HERE = Path(sys._MEIPASS) if FROZEN else Path(__file__).resolve().parent.parent   # type: ignore[attr-defined]
MAC = sys.platform == "darwin"
if MAC:
    DATA = Path.home() / "Library" / "Application Support" / APP
    LOGS = Path.home() / "Library" / "Logs" / APP
else:
    DATA = Path(os.environ.get("LOCALAPPDATA", Path.home())) / APP
    LOGS = DATA / "logs"
PORT = int(os.environ.get("TONEARM_PORT", "8686"))
URL = f"http://localhost:{PORT}"
NO_WINDOW = 0x08000000   # CREATE_NO_WINDOW
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
LAUNCH_AGENT = Path.home() / "Library" / "LaunchAgents" / "com.globadyne.tonearm.plist"
CFG = DATA / "app.json"
DISCOVERY_PORT = 8687


# ---------------- which library server ----------------
def load_cfg() -> dict:
    try:
        return json.loads(CFG.read_text())
    except Exception:
        return {}


def save_cfg(cfg: dict):
    DATA.mkdir(parents=True, exist_ok=True)
    CFG.write_text(json.dumps(cfg, indent=1))


def server_url(cfg: dict | None = None) -> str:
    """'local' (this PC runs the library) or another computer's address."""
    s = (cfg if cfg is not None else load_cfg()).get("server", "local")
    return URL if s == "local" else s


def _my_addresses() -> set[str]:
    ips = {"127.0.0.1"}
    try:
        ips |= set(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return ips


def _bounded(fn, seconds: float, default):
    """fn() in a daemon thread, giving up after `seconds` (a stuck network call can't hang the app)."""
    out = {"v": default}

    def run():
        try:
            out["v"] = fn()
        except Exception as e:
            print("background call failed:", e)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(seconds)
    return out["v"]


def find_servers(timeout: float = 1.5) -> list[dict]:
    """Tonearm servers on other computers on the network (a NAS, Unraid, a Linux box…).

    Two ways at once, since either can be blocked: Bonjour (_tonearm._tcp, which
    macOS allows once Tonearm has Local Network permission) and a 'TONEARM?' UDP
    question, sent to the whole network and to this computer's own subnet (Macs
    with several network connections may not route the general broadcast)."""
    mine = _my_addresses()
    found: dict[str, dict] = {}

    def add(ip: str, port, name):
        if ip and ip not in mine:
            url = f"http://{ip}:{port or 8686}"
            found.setdefault(url, {"name": name or ip, "url": url})

    # Bonjour
    zc = None
    try:
        from zeroconf import ServiceBrowser, Zeroconf

        class _L:
            def add_service(self, z, t, n):
                info = z.get_service_info(t, n, timeout=1000)
                if info:
                    name = n.replace("._tonearm._tcp.local.", "").replace("Tonearm on ", "")
                    for a in info.parsed_addresses():
                        if ":" not in a:
                            add(a, info.port, name)

            def update_service(self, *a):
                pass

            def remove_service(self, *a):
                pass

        zc = Zeroconf()
        ServiceBrowser(zc, "_tonearm._tcp.local.", _L())
    except Exception as e:
        print("Bonjour search unavailable:", e)

    # UDP question
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.settimeout(0.3)
    targets = {"255.255.255.255"}
    for ip in mine:
        if not ip.startswith("127.") and ip.count(".") == 3:
            targets.add(".".join(ip.split(".")[:3]) + ".255")        # this subnet (/24, the home norm)
    try:
        t0 = time.time()
        for t in targets:
            try:
                s.sendto(b"TONEARM?", (t, DISCOVERY_PORT))
            except OSError as e:
                print(f"discovery to {t} failed: {e}")                # macOS: Local Network permission
        while time.time() - t0 < timeout:
            try:
                data, addr = s.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                info = json.loads(data)
            except ValueError:
                continue
            if info.get("tonearm"):
                add(addr[0], info.get("port"), info.get("name"))
    finally:
        s.close()
        if zc is not None:
            try:
                zc.close()
            except Exception:
                pass
    return list(found.values())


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


def app_version() -> str:
    for p in (HERE / "build_version.txt", Path(__file__).resolve().parent / "build_version.txt"):
        try:
            return p.read_text().strip()
        except OSError:
            pass
    return "dev"


def player_args(extra: list[str] | None = None) -> list[str]:
    url = server_url()
    if url == URL:
        # the server on this PC: quit together with it
        return ["--server", f"127.0.0.1:{PORT}", "--follow-server", *(extra or [])]
    # a server on another computer: keep reconnecting if it restarts
    return ["--server", url.split("://", 1)[1], *(extra or [])]


def rust_player() -> Path | None:
    """The Rust player (Windows), when it's bundled and chosen in the tray menu."""
    if os.name != "nt" or load_cfg().get("player_engine") != "rust":
        return None
    for p in (HERE / "player" / "bin" / "tonearm-player-windows-x64.exe",
              HERE / "player" / "target" / "release" / "tonearm-player.exe"):
        if p.exists():
            return p
    return None


def run_player(extra: list[str]):
    _log_to("player")
    _hide_child_consoles()
    sys.path.insert(0, str(HERE / "agent"))
    import tonearm_agent
    sys.argv = ["tonearm_agent", *player_args(extra)]
    tonearm_agent.main()


def run_window():
    """Tonearm in its own window instead of a browser tab."""
    _log_to("window")
    import webview
    DATA.mkdir(parents=True, exist_ok=True)
    _mac_dock_icon()
    class WindowApi:
        """Called from the page (Settings): the app's own settings."""
        # pywebview offers every public attribute to the page and walks into it, so the
        # window is kept private (a public one sends it into an endless loop)
        def __init__(self):
            self._win = None

        def app_info(self):
            cur = load_cfg().get("server", "local")
            return {"server": cur, "label": "This computer" if cur == "local" else cur.split("://", 1)[-1],
                    "version": app_version()}

        def choose_server(self):
            before = load_cfg().get("server", "local")
            mode = "--choose-server"
            cmd = [sys.executable, mode] if FROZEN else [sys.executable, str(Path(__file__).resolve()), mode]
            subprocess.run(cmd, cwd=str(HERE), creationflags=NO_WINDOW if os.name == "nt" else 0)
            after = load_cfg().get("server", "local")
            info = self.app_info()
            if after != before:
                # the page goes there itself (calling into the window from here can deadlock);
                # the menu-bar/tray app sees the change and restarts the player for the new server
                info["go"] = server_url()
            return info

    api = WindowApi()
    win = webview.create_window("Tonearm", server_url(), width=1320, height=860, min_size=(900, 600),
                                background_color="#1c1713", text_select=True, js_api=api)
    api._win = win
    # a persistent profile keeps your theme and zone choice between launches
    webview.start(private_mode=False, storage_path=str(DATA / "window"))
    sys.stdout.flush()
    os._exit(0)          # the window is closed: don't wait on stray threads (that hung on macOS)


def _mac_dock_icon():
    """The menu-bar app has no Dock icon (LSUIElement); its windows should."""
    if MAC:
        try:
            from AppKit import NSApplication
            NSApplication.sharedApplication().setActivationPolicy_(0)   # Regular
        except Exception:
            pass


CHOOSER_HTML = """<!doctype html><html><head><meta charset="utf-8"><style>
:root{color-scheme:dark} body{margin:0;background:#1c1713;color:#ede4d6;font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;padding:26px}
h1{font-size:24px;margin:0 0 6px} p{color:#a8998a;margin:0 0 16px}
.opt{display:flex;gap:12px;align-items:center;padding:12px 14px;border:1px solid #463a30;border-radius:14px;margin-bottom:8px;cursor:pointer;background:#2a231d}
.opt:hover{background:#352c25} .opt input{accent-color:#f0b54a}
.opt b{display:block} .opt small{color:#a8998a}
.row{display:flex;gap:8px;margin-top:4px} input[type=text]{flex:1;background:#2a231d;border:1px solid #463a30;border-radius:999px;color:#ede4d6;padding:9px 14px;font:inherit}
button{border-radius:999px;padding:9px 18px;font:inherit;border:1px solid #463a30;background:#2a231d;color:#ede4d6;cursor:pointer}
button.primary{background:#f0b54a;border-color:#f0b54a;color:#1c1713;font-weight:600}
.foot{display:flex;justify-content:flex-end;gap:8px;margin-top:18px} #msg{color:#d4877e;min-height:20px;font-size:14px}
</style></head><body>
<h1>Library server</h1>
<p>Tonearm plays through this computer either way. Choose where your library lives.</p>
<div id="list"></div>
<label class="opt"><input type="radio" name="s" value="manual"><span style="flex:1"><b>Another address</b>
<div class="row"><input type="text" id="addr" placeholder="192.168.1.20 or nas.local:8686"></div></span></label>
<div id="msg"></div>
<div class="foot"><button onclick="pywebview.api.cancel()">Cancel</button><button class="primary" onclick="save()">Use this server</button></div>
<script>
function esc(s){return String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
let current='local', found=[], forced=null;
function draw(searching){
  const opts=[{url:'local', name:'This computer', sub:'Tonearm hosts the library here'}].concat(
    found.map(f=>({url:f.url, name:f.name, sub:f.url.replace('http://','')})));
  if (current!=='local' && !found.some(f=>f.url===current)) opts.push({url:current, name:'Current server', sub:current.replace('http://','')});
  const chosen=document.querySelector('input[name=s]:checked')?.value;
  document.getElementById('list').innerHTML = opts.map(o=>`<label class="opt"><input type="radio" name="s" value="${esc(o.url)}" ${o.url===(chosen||current)?'checked':''}><span><b>${esc(o.name)}</b><small>${esc(o.sub)}</small></span></label>`).join('')
    + `<p style="margin:4px 2px 12px">${searching?'Looking for Tonearm servers on your network…':(found.length?'':'No other Tonearm server answered on this network. Enter its address below (for example 192.168.0.106).')}</p>`;
}
async function load(){
  draw(true);                                   // usable at once; the search fills in
  try { current = (await pywebview.api.current()) || 'local'; draw(true); } catch(e) {}
  try { found = (await pywebview.api.search()) || []; } catch(e) { found = []; }
  draw(false);
}
async function save(){
  const sel = document.querySelector('input[name=s]:checked'); if(!sel) return;
  let v = sel.value; if (v==='manual') v = document.getElementById('addr').value.trim();
  if (!v) { document.getElementById('msg').textContent = 'Enter the address of the server first.'; return; }
  document.getElementById('msg').textContent = 'Checking…';
  const r = await pywebview.api.choose(v, forced===v);
  if (r && r.ask) { forced = v; document.getElementById('msg').textContent = r.message + ' Press "Use this server" again to use it anyway.'; return; }
  document.getElementById('msg').textContent = r || '';
}
document.getElementById('addr').addEventListener('focus',()=>document.querySelector('input[value=manual]').checked=true);
window.addEventListener('pywebviewready', load);
draw(true);
</script></body></html>"""


def run_chooser():
    """A small window for picking the library server (this computer or another)."""
    _log_to("window")
    import webview
    _mac_dock_icon()

    class Api:
        # pywebview offers every public attribute to the page and walks into it, so the
        # window is kept private (a public one sends it into an endless loop)
        def __init__(self):
            self._win = None

        def current(self):
            return load_cfg().get("server", "local")

        def search(self):
            # always answers within a few seconds, whatever the network does
            return _bounded(lambda: find_servers(2.0), 5.0, [])

        def choose(self, value, anyway=False):
            print("chooser: use", value, "(anyway)" if anyway else "")
            if value != "local":
                v = value if value.startswith("http") else "http://" + value
                if not v.split("://", 1)[1].split("/")[0].count(":"):
                    v += ":8686"
                v = v.rstrip("/")

                def probe():
                    with urllib.request.urlopen(v + "/api/info", timeout=3) as r:
                        return bool(json.load(r).get("tonearm"))
                ok = _bounded(probe, 5.0, False)
                if not ok and not anyway:
                    print("chooser: no answer from", v)
                    return {"ask": True, "message": f"No Tonearm server answered at {v}."}
                value = v
            cfg = load_cfg()
            cfg["server"] = value
            save_cfg(cfg)
            self._close()
            return ""

        def cancel(self):
            self._close()

        def _close(self):
            # closing the window from inside the page's own call left pywebview waiting
            # for an answer that could never arrive, and the app hung on exit: close
            # it a moment later, from a thread of its own
            t = threading.Timer(0.2, self._win.destroy)
            t.daemon = True
            t.start()

    api = Api()
    api._win = webview.create_window("Tonearm: Library server", html=CHOOSER_HTML, js_api=api,
                                    width=520, height=560, resizable=False, background_color="#1c1713")
    webview.start()
    sys.stdout.flush()
    os._exit(0)          # never linger after the window is gone (stray threads)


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
        self.cfg = load_cfg()
        self.others: list[dict] = []          # servers seen on other computers

    @property
    def local(self) -> bool:
        return self.cfg.get("server", "local") == "local"

    def wanted(self) -> list[str]:
        return ["server", "player"] if self.local else ["player"]

    def _cmd(self, mode: str) -> list[str]:
        if FROZEN:
            return [sys.executable, mode]
        return [sys.executable, str(Path(__file__).resolve()), mode]

    def start(self, which: str):
        p = self.procs.get(which)
        if p and p.poll() is None:
            return
        rust = rust_player() if which == "player" else None
        if rust:
            # the Rust player: its own program, logging to the same place
            LOGS.mkdir(parents=True, exist_ok=True)
            log = open(LOGS / "player.log", "a", encoding="utf-8", errors="ignore")
            self.procs[which] = subprocess.Popen([str(rust), *player_args()], cwd=str(HERE), stdout=log, stderr=log,
                                                 creationflags=NO_WINDOW)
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
            # the server was changed from the window's Settings: follow it
            cur = load_cfg().get("server", "local")
            if cur != self.cfg.get("server", "local"):
                self.cfg = load_cfg()
                self.stop_all(keep_window=True)
                for w in self.wanted():
                    if w != "window":
                        self.start(w)
                self.notify("Using the library on " + ("this computer" if cur == "local" else cur.split("://", 1)[-1]))
            for which in self.wanted():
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
                with urllib.request.urlopen(server_url(self.cfg) + "/api/info", timeout=2) as r:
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
        if MAC:
            return LAUNCH_AGENT.exists()
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, APP)
                return True
        except OSError:
            return False

    @staticmethod
    def set_autostart(on: bool):
        if MAC:
            if on:
                exe = sys.executable if FROZEN else f"{sys.executable}"
                args = [exe, "--background"] if FROZEN else [exe, str(Path(__file__).resolve()), "--background"]
                LAUNCH_AGENT.parent.mkdir(parents=True, exist_ok=True)
                LAUNCH_AGENT.write_text(
                    '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                    '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>'
                    '<key>Label</key><string>com.globadyne.tonearm</string><key>ProgramArguments</key><array>'
                    + "".join(f"<string>{a}</string>" for a in args) +
                    '</array><key>RunAtLoad</key><true/></dict></plist>\n')
            else:
                LAUNCH_AGENT.unlink(missing_ok=True)
            return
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
                    webbrowser.open(server_url(self.cfg))
            threading.Thread(target=check, daemon=True).start()

        def open_browser(icon=None, item=None):
            webbrowser.open(server_url(self.cfg))

        def use_server(target: str):
            def go(icon, item):
                if self.cfg.get("server", "local") == target:
                    return
                self.cfg["server"] = target
                save_cfg(self.cfg)
                self.stop_all()                       # window included: it shows the other library
                for w in self.wanted():
                    self.start(w)
                name = "this PC" if target == "local" else next((o["name"] for o in self.others if o["url"] == target), target)
                self.notify(f"Using the library on {name}")
                if self.ready(30):
                    open_app()
            return go

        def choose_server(icon=None, item=None):
            before = self.cfg.get("server", "local")
            p = subprocess.Popen(self._cmd("--choose-server"), cwd=str(HERE),
                                 creationflags=NO_WINDOW if os.name == "nt" else 0)

            def wait():
                p.wait()
                self.cfg = load_cfg()
                if self.cfg.get("server", "local") != before:
                    target = self.cfg["server"]
                    self.cfg["server"] = before          # let use_server do the switch
                    use_server(target)(icon, item)
            threading.Thread(target=wait, daemon=True).start()

        def server_items():
            cur = self.cfg.get("server", "local")
            items = [pystray.MenuItem("This PC", use_server("local"), checked=lambda i: self.local, radio=True)]
            others = list(self.others)
            if not self.local and not any(o["url"] == cur for o in others):
                others.append({"name": cur.split("://", 1)[1], "url": cur})
            for o in others:
                items.append(pystray.MenuItem(f"{o['name']} ({o['url'].split('://', 1)[1]})", use_server(o["url"]),
                                              checked=lambda i, u=o["url"]: self.cfg.get("server") == u, radio=True))
            items.append(pystray.Menu.SEPARATOR)
            items.append(pystray.MenuItem("Choose or enter a server…", choose_server))
            return items

        def use_engine(engine: str):
            def go(icon, item):
                if self.cfg.get("player_engine", "python") == engine:
                    return
                self.cfg["player_engine"] = engine
                save_cfg(self.cfg)
                p = self.procs.pop("player", None)
                if p and p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        p.kill()
                if "player" in self.wanted():
                    self.start("player")
                self.notify("Using the new player (Rust)" if engine == "rust" else "Using the standard player")
            return go

        def engine_items():
            return [pystray.MenuItem("Standard", use_engine("python"), radio=True,
                                     checked=lambda i: self.cfg.get("player_engine", "python") != "rust"),
                    pystray.MenuItem("New, in Rust (beta)", use_engine("rust"), radio=True,
                                     checked=lambda i: self.cfg.get("player_engine") == "rust")]

        def toggle_autostart(icon, item):
            self.set_autostart(not self.autostart_on())

        def logs(icon, item):
            LOGS.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(LOGS)
            else:
                subprocess.Popen(["open", str(LOGS)])

        def restart(icon, item):
            self.stop_all(keep_window=True)
            for w in self.wanted():
                self.start(w)
            self.notify("Tonearm restarted")

        def quit_(icon, item):
            self.quitting = True
            self.stop_all()
            icon.stop()

        menu = pystray.Menu(
            pystray.MenuItem("Open Tonearm", open_app, default=True),
            pystray.MenuItem("Open in browser", open_browser),
            pystray.MenuItem("Library server", pystray.Menu(server_items)),
            pystray.MenuItem("Player for this PC", pystray.Menu(engine_items), visible=os.name == "nt"),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Open at login" if MAC else "Start with Windows", toggle_autostart, checked=lambda item: self.autostart_on()),
            pystray.MenuItem("Show logs", logs),
            pystray.MenuItem("Restart", restart),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit Tonearm", quit_),
        )
        self.icon = pystray.Icon(APP, img, APP, menu)

        def scout():
            # keep the list of other servers fresh for the menu
            while not self.quitting:
                self.others = _bounded(find_servers, 6.0, self.others)
                try:
                    self.icon.update_menu()
                except Exception:
                    pass
                time.sleep(60)

        def boot(icon):
            icon.visible = True
            if "server" not in self.cfg:
                # First run. A Tonearm server already on the network (a NAS, Unraid
                # or Linux box) is used automatically; this computer then only plays.
                # If none answers, ask rather than quietly hosting a second library.
                self.others = _bounded(lambda: find_servers(2.0), 6.0, [])
                if self.others:
                    self.cfg["server"] = self.others[0]["url"]
                    save_cfg(self.cfg)
                    self.notify(f"Using the Tonearm library on {self.others[0]['name']}. "
                                "Change it under Library server in the menu.")
                else:
                    subprocess.run(self._cmd("--choose-server"), cwd=str(HERE),
                                   creationflags=NO_WINDOW if os.name == "nt" else 0)
                    self.cfg = load_cfg()
                    if "server" not in self.cfg:
                        self.cfg["server"] = "local"
                        save_cfg(self.cfg)
            for w in self.wanted():
                self.start(w)
            threading.Thread(target=self.watchdog, daemon=True).start()
            threading.Thread(target=scout, daemon=True).start()
            if self.ready() and open_browser:
                open_app()

        self.icon.run(setup=boot)


_mutex = None


def already_running() -> bool:
    """One tray app per Windows user (a named mutex; works whichever server is used)."""
    global _mutex
    if os.name == "nt":
        import ctypes
        _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\TonearmTray")
        return ctypes.windll.kernel32.GetLastError() == 183      # ERROR_ALREADY_EXISTS
    import fcntl
    DATA.mkdir(parents=True, exist_ok=True)
    _mutex = open(DATA / ".tray.lock", "w")
    try:
        fcntl.flock(_mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except OSError:
        return True


def main():
    args = sys.argv[1:]
    if args[:1] == ["--server"]:
        return run_server()
    if args[:1] == ["--player"]:
        return run_player(args[1:])
    if args[:1] == ["--window"]:
        return run_window()
    if args[:1] == ["--choose-server"]:
        return run_chooser()
    if args[:1] == ["--check-window"]:
        import webview                      # packaging check used by the build
        if os.name == "nt":
            from webview.platforms import edgechromium   # noqa: F401
        else:
            from webview.platforms import cocoa          # noqa: F401
        return
    if already_running():
        # a second double-click just brings up the window
        if not focus_window():
            subprocess.Popen(Tray()._cmd("--window"), creationflags=NO_WINDOW if os.name == "nt" else 0)
        return
    Tray().run(open_browser="--background" not in args)


if __name__ == "__main__":
    main()
