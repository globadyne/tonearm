"""End-to-end DLNA test against tests/fake_eversolo.py.

  python3 tests/fake_eversolo.py 8790 &
  TONEARM_RENDERERS=http://127.0.0.1:8790/desc.xml python3 -m server.main &
  python3 tests/dlna_test.py
"""
import hashlib, json, sys, time, urllib.request
from pathlib import Path

B = "http://127.0.0.1:8686"
R = "http://127.0.0.1:8790"
results = []


def get(url):
    return json.load(urllib.request.urlopen(url, timeout=10))


def post(path, body):
    req = urllib.request.Request(B + path, data=json.dumps(body).encode(), headers={"content-type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=15))


def check(name, ok, detail=""):
    ok = bool(ok)
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {detail}"))


def zone():
    return [z for z in get(B + "/api/zones") if z["kind"] == "upnp"][0]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


for _ in range(30):
    zs = [z for z in get(B + "/api/zones") if z["kind"] == "upnp"]
    if zs:
        break
    time.sleep(1)
check("Renderer found", bool(zs))
Z = zs[0]["id"]
NO_DSD = "--no-dsd" in sys.argv     # renderer started with FAKE_NO_DSD=1
check("DSD support read from protocolInfo", zs[0].get("native_dsd") is (not NO_DSD), zs[0])

albums = get(B + "/api/albums")
flac = next(a for a in albums if a["best_format"].startswith("FLAC") and a["track_count"] >= 4)
dsd = next((a for a in albums if a["best_format"].startswith("DSD")), None)
alb = get(B + f"/api/album/{flac['id']}")
paths = {t["id"]: t["path"] for t in alb["tracks"]}

# ---- gapless album ----
post(f"/api/zones/{Z}/play", {"album_id": flac["id"]})
time.sleep(1.5)
z = zone()
check("Zone playing", z["state"] == "playing", z["state"])
time.sleep(3 * 3 + 2)       # three track changes on the renderer
lg = get(R + "/log")
gap = [e for e in lg["log"] if e[0] == "gapless"]
check("Gapless switches via SetNextAVTransportURI", len(gap) >= 3, lg["log"][-8:])
z = zone()
check("Server follows the renderer's track", z["index"] >= 3, z["index"])
files = lg["files"]
bad = []
for uri, f in files.items():
    tid = int(uri.split("/media/")[1].split(".")[0].split("?")[0]) if "/media/" in uri else None
    if tid in paths and f["sha256"] != sha(paths[tid]):
        bad.append(uri)
check("Every file arrived byte-identical", files and not bad, bad)
check("FLAC served as audio/flac", all(f["type"] in ("audio/flac", "audio/x-flac") for u, f in files.items() if ".flac" in u), {f["type"] for f in files.values()})

# ---- transport controls ----
post(f"/api/zones/{Z}/control", {"action": "pause"}); time.sleep(0.8)
check("Pause reaches the renderer", get(R + "/log")["state"] == "PAUSED_PLAYBACK")
post(f"/api/zones/{Z}/control", {"action": "toggle"}); time.sleep(0.8)
check("Resume reaches the renderer", get(R + "/log")["state"] == "PLAYING")
post(f"/api/zones/{Z}/control", {"action": "seek", "value": 2}); time.sleep(0.8)
check("Seek sent as REL_TIME", any(e[0] == "seek" for e in get(R + "/log")["log"]))
i0 = zone()["index"]
post(f"/api/zones/{Z}/control", {"action": "next"}); time.sleep(1.2)
check("Next moves on", zone()["index"] == i0 + 1, (i0, zone()["index"]))

# ---- volume ----
post(f"/api/zones/{Z}/control", {"action": "volume", "value": 23}); time.sleep(0.8)
check("Volume set on the Eversolo", get(R + "/log")["vol"] == 23)
urllib.request.urlopen(R + "/knob?v=55").read()
ok = False
for _ in range(12):
    time.sleep(1)
    if zone()["volume"] == 55:
        ok = True
        break
check("Turning the Eversolo's knob shows in Tonearm", ok, zone()["volume"])
post(f"/api/zones/{Z}/control", {"action": "mute", "value": True}); time.sleep(0.8)
check("Mute", get(R + "/log")["log"][-1][:2] == ["mute", "1"] or any(e[0] == "mute" and e[1] in ("1", "true") for e in get(R + "/log")["log"]))
post(f"/api/zones/{Z}/control", {"action": "mute", "value": False})


# ---- DSD, native ----
if dsd:
    dal = get(B + f"/api/album/{dsd['id']}")
    post(f"/api/zones/{Z}/play", {"album_id": dsd["id"]})
    time.sleep(6)
    lg = get(R + "/log")
    t = dal["tracks"][0]
    sp = zone()["signal_path"] or {}
    if NO_DSD:
        f = next((f for u, f in lg["files"].items() if f"{t['id']}" in u.split("/")[-1] and "/media/" not in u), None)
        check("DSD converted for a renderer without DSD", f and f["bytes"] > 100000 and f["type"] in ("audio/flac", "audio/x-flac", "audio/wav", "audio/L16"), f)
        check("Signal path says converted", sp.get("quality") in ("converted", "lossless") and sp.get("steps"), sp)
    else:
        f = next((f for u, f in lg["files"].items() if f"/media/{t['id']}" in u), None)
        check("DSD file sent natively, byte-identical", f and f["sha256"] == sha(t["path"]), f)
        check("DSD content type", f and f["type"] in ("audio/x-dsf", "audio/dsf", "audio/x-dff", "audio/dff"), f and f["type"])
        check("Signal path says bit-perfect", sp.get("quality") == "bit-perfect", sp)
    if dsd.get("has_art"):
        art = lg["art"]
        check("Album art pushed to the display (JPEG)", art and art["status"] == 200 and art["type"] == "image/jpeg" and art["bytes"] > 1000, art)

# ---- end of queue ----
post(f"/api/zones/{Z}/play", {"album_id": flac["id"], "index": len(alb["tracks"]) - 1})
time.sleep(3 + 3)
check("Stops at the end of the queue", zone()["state"] == "stopped" and get(R + "/log")["state"] == "STOPPED", (zone()["state"], get(R + "/log")["state"]))

probs = get(R + "/log")["problems"]
check("Renderer saw no protocol problems", not probs, probs[:5])
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
