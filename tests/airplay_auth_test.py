"""AirPlay passwords and pairing codes, with a stand-in device (no real AirPlay needed).

  TONEARM_DATA=/tmp/x python3 tests/airplay_auth_test.py
"""
import asyncio, json, os, sys, tempfile
os.environ.setdefault("TONEARM_DATA", tempfile.mkdtemp())
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from pyatv import conf as pconf, exceptions as ex
from pyatv.const import Protocol, PairingRequirement
import pyatv

from server import main, config
from server.zones import airplay

results = []
def check(name, ok, detail=""):
    results.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {detail}"))

dev = pconf.AppleTV("192.168.0.50", "Living Room")
raop = pconf.ManualService("AA:BB:CC", Protocol.RAOP, 7000, {}, requires_password=True,
                           pairing_requirement=PairingRequirement.Mandatory)
dev.add_service(raop)

seen = {}
class FakeAtv:
    class stream:
        @staticmethod
        async def stream_file(reader, **kw):
            sv = dev.get_service(Protocol.RAOP)
            seen["password"], seen["credentials"] = sv.password, sv.credentials
            if sv.password != "hunter2":
                raise ex.AuthenticationError("401 unauthorized")
            if not sv.credentials:
                raise ex.NoCredentialsError("pairing required")
    def close(self): pass

async def connect(conf):
    return FakeAtv()

z = airplay.AirPlayZone(dev, main.library, main.zones.notify, connect)
main.zones.add(z)
c = TestClient(main.app)
zid = z.id

async def play_once():
    z.queue = [1]
    z.track_at = lambda i: {"id": 1, "album": "A", "album_artist": "B", "path": "/nonexistent.flac"} if i == 0 else None
    r = asyncio.StreamReader(); r.feed_eof()
    await z._run(r)

asyncio.run(play_once())
check("A password-protected speaker asks for its password", z.needs == "password" and "password" in z.error, (z.needs, z.error))
check("... and the app is told to prompt", c.get("/api/zones").json() and z.to_dict()["airplay"]["prompt"] == "password", z.to_dict()["airplay"])

r = c.put(f"/api/zones/{zid}/airplay", json={"password": "hunter2"}).json()
check("Password saved", r["has_password"] and r["prompt"] is None, r)
check("... never sent back to the app", "hunter2" not in json.dumps(c.get("/api/zones").json()) and "hunter2" not in json.dumps(r))
stored = json.loads((config.DATA_DIR / "airplay.json").read_text())
check("... kept on the server, readable only by Tonearm", stored[dev.identifier]["password"] == "hunter2"
      and (os.name == "nt" or oct(os.stat(config.DATA_DIR / "airplay.json").st_mode & 0o777) == "0o600"), stored)

asyncio.run(play_once())
check("Next play sends the password", seen["password"] == "hunter2", seen)
check("A device that wants pairing asks for the code", z.needs == "pin", (z.needs, z.error))

class FakePairing:
    device_provides_pin = True
    def __init__(self): self.service = dev.get_service(Protocol.RAOP); self._pin = None; self.has_paired = False
    async def begin(self): seen["begun"] = True
    def pin(self, p): self._pin = p
    async def finish(self):
        if self._pin == 1234:
            self.has_paired = True; self.service.credentials = "creds-xyz"
    async def close(self): pass
async def fake_pair(conf, proto, loop, **kw):
    seen["pair_name"] = kw.get("name"); return FakePairing()
pyatv.pair = fake_pair

r = c.post(f"/api/zones/{zid}/airplay/pair", json={}).json()
check("Pairing asks the device to show a code", r.get("shows_code") and seen.get("begun"), r)
r = c.post(f"/api/zones/{zid}/airplay/pair", json={"pin": "9999"})
check("A wrong code is refused", r.status_code == 400, r.text)
c.post(f"/api/zones/{zid}/airplay/pair", json={})
r = c.post(f"/api/zones/{zid}/airplay/pair", json={"pin": "1234"})
check("The right code pairs", r.status_code == 200 and r.json()["paired"], r.text)

asyncio.run(play_once())
check("Next play uses the pairing (no code asked again)", z.needs is None and z.error is None and seen["credentials"] == "creds-xyz", (z.needs, z.error, seen))

# remembered across a restart
z2 = airplay.AirPlayZone(dev, main.library, main.zones.notify, connect)
check("Password and pairing survive a restart", z2.airplay_info()["has_password"] and z2.airplay_info()["paired"], z2.airplay_info())

r = c.put(f"/api/zones/{zid}/airplay", json={"forget_pairing": True, "password": None}).json()
check("Forget pairing and remove password", not r["paired"] and not r["has_password"], r)

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
