"""Volume in dB and safety limits, against tests/fake_eversolo.py (start it with FAKE_DB=1 for --db)."""
import json, sys, time, urllib.request
B, R = "http://127.0.0.1:8686", "http://127.0.0.1:8790"
DB = "--db" in sys.argv
res = []
def get(u): return json.load(urllib.request.urlopen(u, timeout=10))
def send(method, path, body):
    req = urllib.request.Request(B + path, data=json.dumps(body).encode(), method=method, headers={"content-type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=15))
def check(name, ok, detail=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {detail}"))
def zone(): return [z for z in get(B + "/api/zones") if z["kind"] == "upnp"][0]
for _ in range(20):
    if [z for z in get(B + "/api/zones") if z["kind"] == "upnp" and z.get("vol")]: break
    time.sleep(1)
Z = zone()["id"]
send("PUT", f"/api/zones/{Z}/volume", {"display": "db" if not DB else "auto", "db_min": -99.5, "db_max": 0, "db_step": 0.5,
                                       "limit": None, "max_raise": None, "start_max": None, "enforce": True})
time.sleep(1.5)
v = zone()["vol"]
check("Volume shown in dB", v and v["unit"] == "dB", v)
check("Native dB used when offered" if DB else "Calibrated dB on a 0-100 renderer", v["mode"] == ("native_db" if DB else "calibrated"), v["mode"])
send("POST", f"/api/zones/{Z}/control", {"action": "volume_display", "value": -30.3}); time.sleep(1)
v = zone()["vol"]
# a 0-100 renderer has only 100 positions, so calibrated dB is good to about one position (~1 dB here)
tol = 0.01 if DB else 1.0
check("Set -30 dB, on a 0.5 dB step", abs(v["value"] - -30.3) <= 0.25 + tol and (v["value"] * 2) == int(v["value"] * 2), v["value"])
# safety limit
send("PUT", f"/api/zones/{Z}/volume", {"limit": -20, "max_raise": 6, "start_max": -35, "enforce": True}); time.sleep(0.5)
before = zone()["vol"]["value"]
send("POST", f"/api/zones/{Z}/control", {"action": "volume_display", "value": 0}); time.sleep(1)
z = zone()
check("A jump is limited to +6 dB", z["vol"]["value"] <= before + 6 + tol and z["vol"]["value"] >= before + 6 - 0.5 - tol, (before, z["vol"]["value"], z["vol_note"]))
send("POST", f"/api/zones/{Z}/control", {"action": "volume_display", "value": 0}); time.sleep(1)
z = zone()
check("Never above the limit (-20 dB)", z["vol"]["value"] <= -20, z["vol"]["value"])
check("Says why", bool(z["vol_note"]), z["vol_note"])
send("POST", f"/api/zones/{Z}/control", {"action": "volume", "value": 100}); time.sleep(1)
check("Old 0-100 requests obey the limit too", zone()["vol"]["value"] <= -20, zone()["vol"]["value"])
# device knob turned up past the limit
urllib.request.urlopen(R + "/knob?v=95").read()
ok = False
for _ in range(12):
    time.sleep(1)
    if get(R + "/log")["vol"] <= 81 and zone()["vol"]["value"] <= -20:
        ok = True; break
check("Knob turned up on the device: pulled back to the limit", ok, (get(R + "/log")["vol"], zone()["vol"]))
# start volume
albums = get(B + "/api/albums")
send("POST", f"/api/zones/{Z}/play", {"album_id": albums[0]["id"]}); time.sleep(1.5)
check("Playback starts no louder than -35 dB", zone()["vol"]["value"] <= -35, zone()["vol"]["value"])
b = zone()["vol"]["value"]
send("POST", f"/api/zones/{Z}/control", {"action": "volume_step", "value": 1}); time.sleep(1)
check("+1 = one step up", 0 < zone()["vol"]["value"] - b <= 0.5 + tol, (b, zone()["vol"]["value"]))
send("PUT", f"/api/zones/{Z}/volume", {"limit": None, "max_raise": None, "start_max": None})
print(f"\n{sum(res)}/{len(res)} passed"); sys.exit(0 if all(res) else 1)
