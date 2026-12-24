"""Comparing versions by ear, saved queues and repeat. Starts its own server and test player.

  python3 tests/compare_test.py
"""
import json, os, subprocess, sys, tempfile, time, urllib.error, urllib.request
import numpy as np
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tests"), str(ROOT)]
D = Path(tempfile.mkdtemp()); PORT = 8694; B = f"http://127.0.0.1:{PORT}"
os.environ["TONEARM_DATA"] = str(D / "unit")
import player_compare as pc
results = []
def check(name, ok, detail=""):
    results.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {detail}"), flush=True)

# "music": noise whose loudness keeps changing, the way the alignment needs
R = 44100; rng = np.random.default_rng(5); SECS = 70
env = np.interp(np.arange(SECS * R) / R, np.arange(0, SECS + 1, 0.4), 10 ** (rng.uniform(-22, 0, int(SECS / 0.4) + 3)[: len(np.arange(0, SECS + 1, 0.4))] / 20))
x = rng.normal(0, 0.09, SECS * R); x = np.convolve(x, np.ones(6) / 6, "same") * 2 * env
def write(path, y, rate, album, media, n=1, title="Song"):
    path.parent.mkdir(parents=True, exist_ok=True)
    s = np.repeat(np.clip(y, -1, 1)[:, None], 2, 1)
    subprocess.run([pc.FF, "-v", "error", "-y", "-f", "f64le", "-ar", str(rate), "-ac", "2", "-i", "-", "-sample_fmt", "s32", "-bits_per_raw_sample", "24",
                    "-metadata", f"title={title}", "-metadata", "artist=Q", "-metadata", f"album={album}", "-metadata", f"track={n}", "-metadata", f"media={media}", str(path)],
                   input=s.astype("<f8").tobytes(), check=True)
L = D / "lib"
write(L / "cd/1.flac", np.concatenate([np.zeros(R // 2), x]), R, "Album", "CD")
t = np.arange(int(len(x) / 1.01)) * 1.01                                              # 1% fast, 6 dB quieter, 2 s of lead-in
write(L / "lp/1.flac", np.concatenate([np.zeros(2 * R), np.interp(t, np.arange(len(x)), x) * 0.5]), R, "Album (Vinyl)", "Vinyl")
for i in (1, 2, 3, 4): write(L / f"short/{i}.flac", x[i * R: (i + 3) * R], R, "Short", "CD", i, f"S{i}")

env_ = {k: v for k, v in os.environ.items() if k.lower() not in ("https_proxy", "http_proxy", "all_proxy")}
env_.update(TONEARM_MUSIC=str(L), TONEARM_DATA=str(D / "data"), TONEARM_PORT=str(PORT), HOME=str(D), APPDATA=str(D),
            TONEARM_TEST_SINK=str(D / "sink"), TONEARM_TEST_RATES="44100,96000", TONEARM_DISCOVERY="0")
get = lambda p: json.load(urllib.request.urlopen(B + p, timeout=20))
def send(p, body):
    return json.load(urllib.request.urlopen(urllib.request.Request(B + p, json.dumps(body).encode(), {"content-type": "application/json"}), timeout=60))
def wait(f, secs=30):
    t = time.time()
    while time.time() - t < secs:
        try:
            r = f()
            if r: return r
        except OSError: pass
        time.sleep(0.2)
def serve(): return subprocess.Popen([sys.executable, "-m", "server.main"], cwd=ROOT, env=env_, stdout=open(D / "server.log", "a"), stderr=subprocess.STDOUT)
server = serve(); player = None
try:
    wait(lambda: len(get("/api/albums")) >= 3)
    A = {a["title"]: a for a in get("/api/albums")}
    tr = lambda title: get(f"/api/album/{A[title]['id']}")["tracks"]
    wait(lambda: all(q["dr"] is not None for q in tr("Album") + tr("Album (Vinyl)")), 60)
    cmd = ["player/target/release/tonearm-player"] if "rust" in sys.argv else [sys.executable, "agent/tonearm_agent.py"]
    def play_client(): return subprocess.Popen(cmd + ["--null", "--server", f"127.0.0.1:{PORT}"], cwd=ROOT, env=env_, stdout=open(D / "player.log", "a"), stderr=subprocess.STDOUT)
    player = play_client()
    zid = wait(lambda: next((z for z in get("/api/zones") if z["kind"] == "agent" and z["details"].get("rates")), None))["id"]
    zone = lambda: next(z for z in get("/api/zones") if z["id"] == zid)
    cmp_ = lambda **b: send(f"/api/zones/{zid}/compare", b)["compare"]
    cd, lp = tr("Album")[0]["id"], tr("Album (Vinyl)")[0]["id"]

    open(D / "sink", "wb").close(); t0 = time.time()
    cmp_(op="start", track_ids=[cd, lp], song="Song")
    c = wait(lambda: zone()["compare"]["ready"] and zone()["state"] == "playing" and zone()["compare"])
    check(f"Comparison ready ({time.time() - t0:.1f} s), playing the reference", c and c["current"] == 0, zone()["error"])
    v = c["versions"]
    check("Loudness measured; the louder version is turned down to the quieter one", abs((v[0]["lufs"] - v[1]["lufs"]) - 6) < 0.3 and abs(v[0]["gain_db"] + 6) < 0.3 and v[1]["gain_db"] == 0, v)
    check("The versions are lined up by their music", v[1]["lined_up"], v[1])
    time.sleep(4); cmp_(op="select", i=1); time.sleep(4); cmp_(op="select", i=0); time.sleep(3)
    p1 = zone()["position"]; check("Position follows the reference's time", abs(p1 - (time.time() - 0)) >= 0 and 9 < p1 < 15, p1)
    y = np.fromfile(D / "sink", "<i4").reshape(-1, 2)[:, 0] / 2**31
    y = y[np.flatnonzero(np.abs(y) > 1e-5)[0]:]
    # find each second of what was played in the reference: which version, where, how loud
    rms = lambda s: np.sqrt(np.mean(s ** 2))
    lv = 20 * np.log10(np.array([rms(y[k * R: (k + 1) * R]) for k in range(1, 10)]))
    def at(seg):                               # sample offset of seg in x, by correlation
        n = 1 << 23; f = np.fft.irfft(np.fft.rfft(x, n) * np.conj(np.fft.rfft(seg, n)), n); k = int(np.argmax(f)); return k, f[k] / (rms(seg) * rms(x[k:k + len(seg)]) * len(seg) + 1e-12)
    a, b2 = at(y[R: R + 20000]), at(y[10 * R: 10 * R + 20000])
    check("Back on the reference, the music carried on as if it had never been switched", a[1] > 0.98 and b2[1] > 0.98 and abs((b2[0] - a[0]) - 9 * R) < 0.06 * R, (a, b2, (b2[0] - a[0]) / R))
    want = 20 * np.log10(np.array([rms(x[a[0] + (k - 1) * R: a[0] + k * R]) for k in range(1, 10)])) + v[0]["gain_db"]
    check("The level stays the same through the switches (within 1 dB)", np.max(np.abs(lv - want)) < 1.0, np.round(lv - want, 2))
    check("No gaps or clicks at the switches", np.max(np.abs(np.diff(y))) < 1.6 * np.max(np.abs(np.diff(x))) * 0.51 and zone()["signal_path"]["quality"] == "compare", (np.max(np.abs(np.diff(y))), np.max(np.abs(np.diff(x))) * .5))

    cmp_(op="loop", start=20, seconds=4); time.sleep(3)
    ps = [zone()["position"] for _ in range(24) if not time.sleep(0.25)]
    check("Looping stays inside the passage", min(ps) >= 19.7 and max(ps) <= 24.5 and max(ps) - min(ps) > 2.5, (min(ps), max(ps)))

    c = cmp_(op="blind", a=0, b=1)
    hidden = True; KEYS = {'id', 'song', 'ready', 'error', 'rate', 'match', 'loop', 'current', 'playing_x', 'versions', 'blind'}
    for r in range(8):
        c = cmp_(op="x"); hidden &= c["current"] is None and "right" not in c["blind"] and set(c) == KEYS and "answers" not in c["blind"]
        c = cmp_(op="answer", **{"is": "A"}); hidden &= "right" not in c["blind"]
    check("Blind: nothing sent to the app says what X is, or the score", hidden, c)
    c = cmp_(op="score"); bl = c["blind"]
    from math import comb
    check("The score, and how likely it is by guessing", bl["done"] and bl["right"] == sum(q["was"] == "A" for q in bl["answers"]) and abs(bl["chance"] - sum(comb(8, k) for k in range(bl["right"], 9)) / 256) < 1e-3, bl)
    try: send(f"/api/zones/{zid}/compare", {"op": "answer", "is": "A"}); late = False
    except urllib.error.HTTPError as e: late = e.code == 400
    check("No answers after the score", late)
    cmp_(op="close_blind"); cmp_(op="loop", start=None)
    pos = zone()["position"]; send(f"/api/zones/{zid}/compare", {"op": "end", "play": lp})
    z = wait(lambda: zone()["state"] == "playing" and zone())
    check("Finishing carries on with the chosen version, at its own place, bit-perfect", z and z["compare"] is None and z["now_playing"]["id"] == lp and z["signal_path"]["quality"] == "bit-perfect" and abs(z["position"] - (pos / 1.01 + 1.5)) < 2.5, z and (z["position"], pos))
    p0 = zone()["position"]; send(f"/api/zones/{zid}/switch", {"track_id": cd}); wait(lambda: zone()["state"] == "playing")
    check("Tapping another version also lands on the same moment", abs(zone()["position"] - (p0 - 2) * 1.01 - 0.5) < 1.5, (p0, zone()["position"]))

    # ---- repeat ----
    ids = [q["id"] for q in tr("Short")][:2]
    send(f"/api/zones/{zid}/play", {"track_ids": ids}); send(f"/api/zones/{zid}/control", {"action": "repeat", "value": True})
    open(D / "sink", "wb").close(); time.sleep(11)
    z = zone(); y = np.fromfile(D / "sink", "<i4").reshape(-1, 2)[:, 0]; y = y[np.flatnonzero(y)[0]:][: 9 * R]
    check("Repeat goes round again, without a gap", z["state"] == "playing" and z["index"] >= 3 and np.max(np.diff(np.flatnonzero(y))) < 60, (z["index"], z["state"]))
    z = send(f"/api/zones/{zid}/control", {"action": "repeat", "value": False})
    check("Switched off, it finishes this round", len(z["queue"]) == (z["index"] // 2 + 1) * 2, (z["index"], len(z["queue"])))

    # ---- the queue survives a restart ----
    full = [q["id"] for q in tr("Short")] + [cd]
    send(f"/api/zones/{zid}/play", {"track_ids": full, "index": 4, "position": 30}); wait(lambda: zone()["state"] == "playing"); time.sleep(3)
    send(f"/api/zones/{zid}/queue", {"op": "move", "from": 0, "to": 2}); z = zone()
    server.terminate(); server.wait(15); player.kill(); server = serve(); player = play_client()
    q = wait(lambda: next((q for q in get("/api/zones") if q["id"] == zid), None), 40)
    check("After a server restart the queue, track and place are back", q and q["queue"] == z["queue"] and q["index"] == 4 and abs(q["position"] - z["position"]) < 5, q and (q["queue"] == z["queue"], q["index"], q["position"], z["position"]))
    wait(lambda: zone()["details"].get("rates")); send(f"/api/zones/{zid}/control", {"action": "toggle"})
    q2 = wait(lambda: zone()["state"] == "playing" and zone()); check("... and play carries on from there", q2 and abs(q2["position"] - q["position"]) < 4, q2 and q2["position"])
except Exception as ex:
    import traceback; traceback.print_exc(); check("ran to the end", False, ex)
finally:
    for p in (player, server):
        if p: p.kill()
print(f"\n{sum(results)}/{len(results)} passed; logs in {D}")
if not all(results): print(open(D / "server.log").read()[-3000:])
sys.exit(0 if all(results) else 1)
