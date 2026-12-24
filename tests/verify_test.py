"""Verified bit-perfect, whole-track loading and carrying on after a dropped connection.

  python3 tests/verify_test.py [python|rust]

Starts its own server and player (null output), with a small TCP relay between them so
the "network" can be frozen or cut. The player needs building first for rust
(cd player && cargo build --release).
"""
import json, os, socket, subprocess, sys, tempfile, threading, time, urllib.request
import numpy as np
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
which = sys.argv[1] if len(sys.argv) > 1 else "python"
D = Path(tempfile.mkdtemp())
PORT, RELAY = 8696, 8697
B = f"http://127.0.0.1:{PORT}"
sys.path.insert(0, str(ROOT / "tests"))
import player_compare as pc

results = []
def check(name, ok, detail=""):
    results.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {detail}"), flush=True)

def flac(name, n, secs, rate=44100, fmt="s16", album="Verify"):
    p = D / "lib" / album / f"{name}.flac"; p.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([pc.FF, "-v", "error", "-y", "-f", "lavfi", "-i", f"anoisesrc=r={rate}:d={secs}:a=0.3:seed={n}", "-ac", "2",
                    "-c:a", "flac", "-sample_fmt", fmt, "-metadata", f"title={name}", "-metadata", f"track={n}",
                    "-metadata", f"album={album}", "-metadata", "artist=T", str(p)], check=True)
    return p
flac("one", 1, 6); flac("two", 2, 6)
flac("hires", 1, 6, 96000, "s32", "Hires")
flac("long", 1, 40, album="Long"); flac("after", 2, 5, album="Long")
bad = flac("damaged", 1, 5, album="Damaged")
b = bytearray(bad.read_bytes()); b[26 + 3] ^= 0xFF; bad.write_bytes(b)      # flip a byte of the stored MD5
(D / "lib/DSD").mkdir(); pc.dsf(str(D / "lib/DSD/01.dsf"), 2822400, 5)


class Relay:
    """Player <-> server, with a switch."""
    def __init__(self):
        self.frozen, self.conns, self.up = False, [], True
        s = socket.create_server(("127.0.0.1", RELAY)); threading.Thread(target=self.accept, args=(s,), daemon=True).start()
    def accept(self, s):
        while True:
            a, _ = s.accept()
            if not self.up: a.close(); continue
            try: c = socket.create_connection(("127.0.0.1", PORT))
            except OSError: a.close(); continue
            self.conns += [a, c]
            for x, y in ((a, c), (c, a)): threading.Thread(target=self.pump, args=(x, y), daemon=True).start()
    def pump(self, x, y):
        try:
            while d := x.recv(65536):
                while self.frozen: time.sleep(0.02)
                y.sendall(d)
        except OSError: pass
        for s in (x, y):
            try: s.shutdown(socket.SHUT_RDWR)
            except OSError: pass
    def cut(self):
        self.up = False
        for c in self.conns:
            try: c.shutdown(socket.SHUT_RDWR)
            except OSError: pass
        self.conns = []

env = {k: v for k, v in os.environ.items() if k.lower() not in ("https_proxy", "http_proxy", "all_proxy")}
env.update(TONEARM_MUSIC=str(D / "lib"), TONEARM_DATA=str(D / "data"), TONEARM_PORT=str(PORT), HOME=str(D), APPDATA=str(D),
           TONEARM_TEST_SINK=str(D / "sink"), TONEARM_TEST_RATES="44100,96000", TONEARM_TEST_DSD_RATES="2822400,5644800")
server = subprocess.Popen([sys.executable, "-m", "server.main"], cwd=ROOT, env=env, stdout=open(D / "server.log", "w"), stderr=subprocess.STDOUT)
get = lambda p: json.load(urllib.request.urlopen(B + p, timeout=10))
def send(p, body, m="POST"):
    return json.load(urllib.request.urlopen(urllib.request.Request(B + p, json.dumps(body).encode(), {"content-type": "application/json"}, method=m), timeout=20))
player = None
try:
    for _ in range(80):
        try:
            if len(get("/api/albums")) >= 5: break
        except OSError: pass
        time.sleep(0.5)
    relay = Relay()
    cmd = {"python": [sys.executable, "agent/tonearm_agent.py"], "rust": ["player/target/release/tonearm-player"]}[which]
    player = subprocess.Popen(cmd + ["--null", "--server", f"127.0.0.1:{RELAY}"], cwd=ROOT, env=env, stdout=open(D / "player.log", "w"), stderr=subprocess.STDOUT)
    def zone(): return next((z for z in get("/api/zones") if z["kind"] == "agent"), None)
    def wait(cond, secs=15):
        t = time.time()
        while time.time() - t < secs:
            z = zone()
            if z and cond(z): return z
            time.sleep(0.15)
        return None
    zid = wait(lambda z: z["online"] and z["details"].get("rates"))["id"]
    albums = {a["title"]: a["id"] for a in get("/api/albums")}
    play = lambda a: (open(D / "sink", "wb").close(), send(f"/api/zones/{zid}/play", {"album_id": albums[a]}))
    ver = lambda z: (z.get("signal_path") or {}).get("verified")
    last = lambda z: (z["signal_path"]["steps"] or [""])[-1]

    play("Verify")
    z = wait(lambda z: ver(z) is not None)
    check("CD FLAC: verified while playing", z and ver(z) and "exact samples" in last(z), z and z["signal_path"])
    z = wait(lambda z: z["queue_index"] == 1 and ver(z) if "queue_index" in z else z["now_playing"]["title"] == "two" and ver(z))
    check("Next track (gapless) verified on its own, and against the FLAC's stored checksum", z and "stored in the FLAC" in last(z), z and z["signal_path"])
    wait(lambda z: z["state"] == "stopped", 20)
    play("Hires"); z = wait(lambda z: ver(z) is not None and "stored" in last(z))
    check("24/96 verified, including the FLAC's checksum", z and ver(z), zone()["signal_path"])
    play("DSD"); z = wait(lambda z: ver(z) is not None and "DSD" in z["signal_path"]["output"])
    check("Native DSD verified", z and ver(z), zone()["signal_path"])
    play("Damaged"); z = wait(lambda z: ver(z) is False)
    check("A FLAC whose audio doesn't match its checksum is reported", z and "damaged" in last(z), zone()["signal_path"])

    play("Long")
    z = wait(lambda z: any("Whole track loaded" in s for s in (z.get("signal_path") or {}).get("steps", [])))
    check(f"Whole 40 s track loaded early (at {z and z['position']:.0f} s)", z and z["position"] < 15, zone())
    relay.frozen = True; size = os.path.getsize(D / "sink"); time.sleep(12)
    grew = (os.path.getsize(D / "sink") - size) / 176400
    a = np.fromfile(D / "sink", "<i2").reshape(-1, 2)[:, 0]
    quiet = np.flatnonzero(np.abs(a[1000:]).reshape(-1)[: len(a) // 512 * 512 - 1024].reshape(-1, 512).max(axis=1) == 0) if len(a) > 4096 else []
    check(f"Network frozen for 12 s: the music went on ({grew:.0f} s), no silence", grew > 11 and len(quiet) == 0, (grew, len(quiet)))
    relay.frozen = False
    z = wait(lambda z: z["state"] == "playing" and ver(z)); check("... and is still verified, no dropouts", z and "dropout" not in last(z), zone()["signal_path"])

    relay.cut(); time.sleep(5)
    check("Connection cut: shown offline", not zone()["online"] or zone()["state"] == "stopped", zone()["state"])
    relay.up = True
    z = wait(lambda z: z["online"] and z["state"] == "playing", 15)
    check("Back again: still playing the same track, at the right place", z and z["now_playing"]["title"] == "long" and z["position"] > 20, z and (z["now_playing"]["title"], z["position"]))
    z = wait(lambda z: z["now_playing"] and z["now_playing"]["title"] == "after" and z["state"] == "playing" and ver(z), 30)
    check("... then on to the next track", z, (zone()["state"], zone()["error"]))
    z = wait(lambda z: z["state"] == "stopped", 20); check("... and stops at the end", z, zone()["state"])

    # queue edit while a track is fully loaded: the new next track must be the one played
    ids = {t["title"]: t["id"] for t in get(f"/api/album/{albums['Long']}")["tracks"]}
    one = get(f"/api/album/{albums['Verify']}")["tracks"][0]["id"]
    send(f"/api/zones/{zid}/play", {"track_ids": [one, ids["after"]]}); time.sleep(0.5)
except Exception as e:
    import traceback; traceback.print_exc(); check("ran to the end", False, e)
finally:
    for p in (player, server):
        if p: p.kill()
print(f"\n{sum(results)}/{len(results)} passed ({which}); logs in {D}")
sys.exit(0 if all(results) else 1)
