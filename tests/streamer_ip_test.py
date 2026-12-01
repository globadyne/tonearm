"""Adding a streamer by IP address (no discovery), against tests/fake_eversolo.py.

  FAKE_START_OFF=1 python3 tests/fake_eversolo.py 8790 &       (direct searches answered on 41900)
  TONEARM_DISCOVERY=0 TONEARM_SSDP_PORT=41900 TONEARM_WOL_PORTS=40009 python3 -m server.main &
  python3 tests/streamer_ip_test.py
"""
import json, sys, time, urllib.request

B = "http://127.0.0.1:8686"
results = []


def call(path, body=None, method=None):
    req = urllib.request.Request(B + path, data=json.dumps(body).encode() if body is not None else None,
                                 method=method or ("POST" if body is not None else "GET"), headers={"content-type": "application/json"})
    try:
        return json.load(urllib.request.urlopen(req, timeout=150))
    except urllib.error.HTTPError as e:
        return {"error": e.code, "detail": json.loads(e.read()).get("detail")}


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {detail}"))


check("No streamers without discovery", not [z for z in call("/api/zones") if z["kind"] == "upnp"])
r = call("/api/streamers", {"ip": "not an ip"})
check("A bad IP is refused with a reason", r.get("error") == 400 and "IP address" in r["detail"], r)
r = call("/api/streamers", {"ip": "127.0.0.1", "mac": "12:34"})
check("A bad MAC is refused with a reason", r.get("error") == 400 and "MAC" in r["detail"], r)
r = call("/api/streamers", {"ip": "127.0.0.1"})
check("Switched off and no MAC: not found yet, but kept to look for", not r["found"] and any(x["manual"] for x in r["streamers"]), r)
t0 = time.time()
r = call("/api/streamers", {"ip": "127.0.0.1", "mac": "a8:b1:c2:d3:e4:f5"})
check(f"With the MAC: woken and added ({time.time() - t0:.0f} s)", r.get("found") and r.get("name", "").startswith("Eversolo"), r)
z = next(z for z in call("/api/zones") if z["kind"] == "upnp")
check("It's a zone that can be turned on later", z["power"]["can_on"], z["power"])
lst = call("/api/streamers")
check("Listed with its IP and MAC", lst and lst[0]["ip"] == "127.0.0.1" and lst[0]["mac"] == "a8:b1:c2:d3:e4:f5" and lst[0]["manual"], lst)
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
