"""Turning network renderers on and off.

On:  Wake-on-LAN, a "magic packet" (6 x 0xFF, then the MAC 16 times) sent as a
     broadcast. The renderer has to be set to wake from the network; the Eversolo
     does (its app wakes it the same way).
Off: the Eversolo's own control API (port 9529, as its app and the Home Assistant
     integration use): /ZidooMusicControl/v2/setPowerOption?tag=poweroff. Other
     renderers have no standard off command.

MAC addresses: the Eversolo reports its own (/ControlCenter/getModel, "net_mac");
for any other renderer it's read from this computer's ARP table while the
renderer is on. Tonearm remembers renderers it has seen (DATA_DIR/renderers.json)
so a switched-off one still shows as a zone that can be turned on.

Docker: broadcasts need host networking (the compose files use it).
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import socket
import subprocess
import threading
import urllib.parse

from .. import config

log = logging.getLogger("tonearm.power")

EVERSOLO_PORT = int(os.environ.get("TONEARM_EVERSOLO_PORT", "9529"))
WOL_PORTS = [int(p) for p in os.environ.get("TONEARM_WOL_PORTS", "9,7").split(",") if p.strip()]
_MAC = re.compile(r"^([0-9a-f]{2}[:-]){5}[0-9a-f]{2}$", re.I)
_PATH = config.DATA_DIR / "renderers.json"
_lock = threading.Lock()


def norm_mac(mac: str | None) -> str | None:
    if not mac:
        return None
    mac = mac.strip().lower().replace("-", ":")
    if re.fullmatch(r"[0-9a-f]{12}", mac):
        mac = ":".join(mac[i:i + 2] for i in range(0, 12, 2))
    if not _MAC.match(mac) or mac in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
        return None
    return mac


def host_of(location: str) -> str | None:
    try:
        return urllib.parse.urlparse(location).hostname
    except Exception:
        return None


# ---------------- remembered renderers ----------------

def load() -> dict:
    with _lock:
        try:
            return json.loads(_PATH.read_text())
        except Exception:
            return {}


def remember(udn: str, **fields):
    """Keep what's needed to show (and wake) a renderer while it's switched off."""
    if not udn:
        return
    with _lock:
        try:
            data = json.loads(_PATH.read_text())
        except Exception:
            data = {}
        cur = data.get(udn, {})
        cur.update({k: v for k, v in fields.items() if v is not None})
        data[udn] = cur
        _PATH.write_text(json.dumps(data, indent=1))


def forget(udn: str):
    with _lock:
        try:
            data = json.loads(_PATH.read_text())
        except Exception:
            return
        data.pop(udn, None)
        _PATH.write_text(json.dumps(data, indent=1))


# ---------------- MAC addresses ----------------

def arp_mac(ip: str) -> str | None:
    """This computer's ARP table entry for ip (the renderer must have been reachable)."""
    try:
        with open("/proc/net/arp") as f:                       # Linux, including Docker on Unraid
            for line in f.read().splitlines()[1:]:
                parts = line.split()
                if parts and parts[0] == ip and len(parts) >= 4:
                    return norm_mac(parts[3])
    except OSError:
        pass
    try:                                                         # Windows / macOS
        flags = 0x08000000 if os.name == "nt" else 0
        out = subprocess.run(["arp", "-a", ip] if os.name == "nt" else ["arp", "-n", ip],
                             capture_output=True, text=True, timeout=3, creationflags=flags).stdout
        m = re.search(r"(([0-9a-f]{1,2}[:-]){5}[0-9a-f]{1,2})", out, re.I)
        if m:
            return norm_mac(":".join(x.zfill(2) for x in re.split("[:-]", m.group(1))))
    except Exception:
        pass
    return None


# ---------------- Eversolo control API ----------------

def is_eversolo(manufacturer: str, model: str) -> bool:
    t = f"{manufacturer} {model}".lower()
    return "eversolo" in t or "zidoo" in t or bool(re.search(r"\bdmp-a\d", t))


async def eversolo_info(session, ip: str) -> dict | None:
    """{'net_mac', 'model', 'ableRemoteBoot', ...} from the Eversolo, or None."""
    import aiohttp
    try:
        async with session.get(f"http://{ip}:{EVERSOLO_PORT}/ControlCenter/getModel",
                               timeout=aiohttp.ClientTimeout(total=4)) as r:
            if r.status != 200:
                return None
            return json.loads(await r.text())
    except Exception:
        return None


async def eversolo_power_off(session, ip: str) -> bool:
    import aiohttp
    try:
        async with session.get(f"http://{ip}:{EVERSOLO_PORT}/ZidooMusicControl/v2/setPowerOption?tag=poweroff",
                               timeout=aiohttp.ClientTimeout(total=5)) as r:
            return r.status < 400
    except Exception:
        return False


# ---------------- Wake-on-LAN ----------------

def _broadcasts(ip: str | None) -> list[str]:
    out = ["255.255.255.255"]
    if ip:
        try:
            # the renderer's own subnet (assume /24, the home-network norm), and the renderer itself
            net = ipaddress.ip_network(f"{ip}/24", strict=False)
            out += [str(net.broadcast_address), ip]
        except ValueError:
            pass
    return out


def send_magic_packet(mac: str, ip: str | None = None, repeat: int = 3) -> int:
    """Send the wake packet a few times to every likely address. Returns packets sent."""
    mac = norm_mac(mac)
    if not mac:
        raise ValueError("no valid MAC address")
    payload = b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) * 16
    sent = 0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for _ in range(repeat):
            for addr in _broadcasts(ip):
                for port in WOL_PORTS:
                    try:
                        s.sendto(payload, (addr, port))
                        sent += 1
                    except OSError as e:
                        log.debug("wake packet to %s:%s failed: %s", addr, port, e)
    log.info("wake packet sent to %s (%d packets)", mac, sent)
    return sent


async def wake(mac: str, ip: str | None = None):
    for _ in range(2):          # twice, a second apart: some NICs miss the first right after sleeping
        await asyncio.to_thread(send_magic_packet, mac, ip)
        await asyncio.sleep(1.0)


# ---------------- streamers added by IP address ----------------
_MANUAL = config.DATA_DIR / "streamers.json"


def manual() -> dict:
    """{ip: {"mac": ...}} for streamers entered by hand."""
    with _lock:
        try:
            return json.loads(_MANUAL.read_text())
        except Exception:
            return {}


def set_manual(ip: str, mac: str | None = None, remove: bool = False):
    with _lock:
        try:
            data = json.loads(_MANUAL.read_text())
        except Exception:
            data = {}
        if remove:
            data.pop(ip, None)
        else:
            data[ip] = {**data.get(ip, {}), **({"mac": mac} if mac else {})}
        _MANUAL.write_text(json.dumps(data, indent=1))


def valid_ip(ip: str) -> bool:
    try:
        ipaddress.ip_address(ip)
        return True
    except ValueError:
        return False


# ---------------- Eversolo screen: on with the music, off after a pause ----------------
_SCREEN = config.DATA_DIR / "eversolo.json"
SCREEN_DEFAULTS = {"screen_follow": False, "screen_off_delay": 30}


def screen_settings(zone_id: str) -> dict:
    with _lock:
        try:
            return {**SCREEN_DEFAULTS, **json.loads(_SCREEN.read_text()).get(zone_id, {})}
        except Exception:
            return dict(SCREEN_DEFAULTS)


def save_screen_settings(zone_id: str, patch: dict) -> dict:
    clean = {}
    if "screen_follow" in patch:
        clean["screen_follow"] = bool(patch["screen_follow"])
    if "screen_off_delay" in patch:
        clean["screen_off_delay"] = max(0, min(3600, int(float(patch["screen_off_delay"] or 0))))
    with _lock:
        try:
            data = json.loads(_SCREEN.read_text())
        except Exception:
            data = {}
        data[zone_id] = {**SCREEN_DEFAULTS, **data.get(zone_id, {}), **clean}
        _SCREEN.write_text(json.dumps(data, indent=1))
        return data[zone_id]


async def eversolo_screen(session, ip: str, on: bool) -> bool:
    """The Eversolo's display on or off (the remote-control key its app sends)."""
    import aiohttp
    key = "Key.Screen.ON" if on else "Key.Screen.OFF"
    try:
        async with session.get(f"http://{ip}:{EVERSOLO_PORT}/ZidooControlCenter/RemoteControl/sendkey?key={key}",
                               timeout=aiohttp.ClientTimeout(total=4)) as r:
            return r.status < 400
    except Exception:
        return False
