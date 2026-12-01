"""Turning a network streamer on and off, against tests/fake_eversolo.py.

  python3 tests/fake_eversolo.py 8790 &           (FAKE_WOL_PORT=40009, control API on 9529)
  TONEARM_WOL_PORTS=40009 TONEARM_RENDERERS=http://127.0.0.1:8790/desc.xml python3 -m server.main &
  python3 tests/power_test.py [--after-restart]

Checks: the MAC is learned while it's on; Tonearm turns it off (Eversolo API) and
on (Wake-on-LAN); pressing play on a switched-off streamer wakes it and plays;
after a server restart, a streamer that's off is still listed and can be woken.
"""
import json, sys, time, urllib.request

B = "http://127.0.0.1:8686"
F = "http://127.0.0.1:8790"
results = []


def get(url):
    return json.load(urllib.request.urlopen(url, timeout=30))


def send(path, body):
    req = urllib.request.Request(B + path, data=json.dumps(body).encode(), method="POST", headers={"content-type": "application/json"})
    try:
        return json.load(urllib.request.urlopen(req, timeout=30))
    except urllib.error.HTTPError as e:
        return {"error": e.code, "detail": e.read().decode()}


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {detail}"))


def zone():
    return next((z for z in get(B + "/api/zones") if z["kind"] == "upnp"), None)


def wait(cond, secs, step=0.5):
    t0 = time.time()
    while time.time() - t0 < secs:
        z = zone()
        if z and cond(z):
            return z, time.time() - t0
        time.sleep(step)
    return zone(), None


after_restart = "--after-restart" in sys.argv
if after_restart:
    z, _ = wait(lambda z: True, 20)
    check("After a restart, the switched-off streamer is still listed", z is not None and not z["online"], z)
    check("... and can be turned on", z and z["power"]["can_on"], z and z["power"])
else:
    z, t = wait(lambda z: z["online"] and z["power"]["can_on"], 30)
    check("MAC learned while it's on (from the Eversolo's API)", t is not None, z and z.get("power"))
    check("Offered: turn off (it's an Eversolo)", z and z["power"]["can_off"], z and z["power"])

    r = send(f"/api/zones/{z['id']}/power", {"action": "off"})
    z, t = wait(lambda z: not z["online"], 20)
    check("Turned off from Tonearm", t is not None and get(F + "/log")["power"]["offs"] == 1, (r, z and z["power"]))
    check("Shown as off, with Turn on available", z["power"]["state"] == "off" and z["power"]["can_on"] and not z.get("error"), z["power"])

    send(f"/api/zones/{z['id']}/power", {"action": "on"})
    z1 = zone()
    z, t = wait(lambda z: z["online"] and z["power"]["state"] == "on", 40)
    check(f"Turned on with Wake-on-LAN ({t:.0f} s)" if t else "Turned on with Wake-on-LAN",
          t is not None and get(F + "/log")["power"]["wakes"] >= 1, (z1 and z1["power"], z and z["power"]))
    check("While waking, the zone said so", z1["power"]["state"] in ("waking", "on"), z1["power"])

    send(f"/api/zones/{z['id']}/power", {"action": "off"})
    wait(lambda z: not z["online"], 20)

# play on a switched-off streamer: wakes it, then plays
alb = get(B + "/api/albums")[0]
wakes0 = get(F + "/log")["power"]["wakes"]
r = send(f"/api/zones/{zone()['id']}/play", {"album_id": alb["id"]})
check("Play on a switched-off streamer answers at once, 'waking'", r.get("power", {}).get("state") == "waking", r)
z, t = wait(lambda z: z["online"] and z["state"] == "playing", 60)
check(f"... then it wakes and plays ({t:.0f} s)" if t else "... then it wakes and plays",
      t is not None and get(F + "/log")["power"]["wakes"] > wakes0, z and (z["state"], z["power"], z.get("error")))
send(f"/api/zones/{zone()['id']}/control", {"action": "stop"})

if not after_restart:
    # Eversolo screen: on with the music (and at each track), off a while after it stops
    zid = zone()["id"]
    req = urllib.request.Request(B + f"/api/zones/{zid}/eversolo", data=json.dumps({"screen_follow": True, "screen_off_delay": 2}).encode(),
                                 method="PUT", headers={"content-type": "application/json"})
    json.load(urllib.request.urlopen(req))
    keys = lambda: [e[1] for e in get(F + "/log")["log"] if e and e[0] == "key"]
    k0 = len(keys())
    send(f"/api/zones/{zid}/play", {"album_id": alb["id"]})
    wait(lambda z: z["state"] == "playing", 15)
    time.sleep(2)
    on = keys()[k0:]
    check("Screen turned on when music started", "Key.Screen.ON" in on, on)
    send(f"/api/zones/{zid}/control", {"action": "next"})
    time.sleep(3)
    check("... and the ON is re-sent at the next track (keeps its screensaver away)", keys()[k0:].count("Key.Screen.ON") >= 2, keys()[k0:])
    send(f"/api/zones/{zid}/control", {"action": "pause"})
    time.sleep(1)
    check("Screen stays on right after pausing", "Key.Screen.OFF" not in keys()[k0:], keys()[k0:])
    time.sleep(4)
    check("Screen off after the set delay", keys()[k0:][-1] == "Key.Screen.OFF", keys()[k0:])
    send(f"/api/zones/{zid}/control", {"action": "stop"})

if after_restart:
    # forgetting needs it off
    zid = zone()["id"]
    r = send(f"/api/zones/{zid}/power", {"action": "forget"})
    check("Forgetting is refused while it's on", r.get("error") == 400, r)

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
