"""Albums kept as one file with a CUE sheet. Starts its own server and test player.

  python3 tests/cue_test.py

The point throughout: tracks cut from the big file are exactly its samples, with
nothing lost or doubled where one ends and the next begins.
"""
import json, os, struct, subprocess, sys, tempfile, time, urllib.request
import numpy as np
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tests"), str(ROOT)]
D = Path(tempfile.mkdtemp()); PORT = 8695; B = f"http://127.0.0.1:{PORT}"
os.environ["TONEARM_DATA"] = str(D / "unit")
import player_compare as pc
from server import cue
results = []
def check(name, ok, detail=""):
    results.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {detail}"), flush=True)
rng = np.random.default_rng(3)

def image(path, rate, bits, secs, extra=()):
    """Noise: any misplaced sample shows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(rate * secs) + 123
    x = (rng.integers(-2**15 // 4, 2**15 // 4, (n, 2)).astype("<i2") if bits == 16
         else (rng.integers(-2**21, 2**21, (n, 2)).astype("<i4") << 8))
    subprocess.run([pc.FF, "-v", "error", "-y", "-f", "s16le" if bits == 16 else "s32le", "-ar", str(rate), "-ac", "2", "-i", "-",
                    *(["-bits_per_raw_sample", "24"] if bits == 24 and path.suffix == ".flac" else []),
                    *(["-c:a", "pcm_s24le"] if bits == 24 and path.suffix == ".wav" else []), *extra, str(path)], input=x.tobytes(), check=True)
    return x
def sheet(file, title, tracks, performer="The Band", rem="REM DATE 1977\nREM GENRE Jazz\n", enc="utf-8"):
    t = f'{rem}PERFORMER "{performer}"\nTITLE "{title}"\nFILE "{file}" WAVE\n'
    for i, (name, at) in enumerate(tracks, 1):
        t += f'  TRACK {i:02d} AUDIO\n    TITLE "{name}"\n' + (f"    INDEX 00 {at[0]}\n" if at[0] else "") + f"    INDEX 01 {at[1]}\n"
    return t.encode(enc)
L = D / "lib"
T3 = [("Första", ("", "00:00:00")), ("Second", ("00:04:50", "00:05:17")), ("Third", ("", "00:09:74"))]
a16 = image(L / "One/One.flac", 44100, 16, 15)
(L / "One/One.cue").write_bytes(sheet("One.wav", "Side One", T3, enc="cp1252"))             # names a .wav that became .flac
a96 = image(L / "Hi/album.wav", 96000, 24, 12)
(L / "Hi/list.cue").write_bytes(sheet("album.wav", "Hi Album", T3))
image(L / "Box/Box CD1.flac", 44100, 16, 12); image(L / "Box/Box CD2.flac", 44100, 16, 12)
for d in (1, 2): (L / f"Box/Box CD{d}.cue").write_bytes(sheet(f"Box CD{d}.flac", f"Box (CD{d})", T3))
image(L / "Tagged/image.flac", 48000, 16, 12, ["-metadata", "cuesheet=" + sheet("image.flac", "Tagged Album", T3).decode()])
for n in (1, 2): image(L / f"Files/0{n}.flac", 44100, 16, 3, ["-metadata", "album=Files", "-metadata", f"title=F{n}", "-metadata", f"track={n}"])
(L / "Files/Files.cue").write_text('TITLE "Files"\nFILE "01.flac" WAVE\n TRACK 01 AUDIO\n  INDEX 01 00:00:00\nFILE "02.flac" WAVE\n TRACK 02 AUDIO\n  INDEX 01 00:00:00\n')
image(L / "Wrong/w.flac", 44100, 16, 5); (L / "Wrong/w.cue").write_bytes(sheet("w.flac", "Too long", [("a", ("", "00:00:00")), ("b", ("", "59:00:00"))]))
image(L / "Up/up.flac", 44100, 16, 12); (L / "Up/up.cue").write_bytes(sheet("up.flac", "Up", T3))

ja = cue.parse(cue._text('TITLE "東京の夜"\nFILE "a.wav" WAVE\n TRACK 01 AUDIO\n INDEX 01 00:00:00'.encode("cp932")))
check("Japanese (Shift-JIS) sheets are read", ja["title"] == "東京の夜", ja["title"])

env = {k: v for k, v in os.environ.items() if k.lower() not in ("https_proxy", "http_proxy", "all_proxy")}
env.update(TONEARM_MUSIC=str(L), TONEARM_DATA=str(D / "data"), TONEARM_PORT=str(PORT), HOME=str(D), APPDATA=str(D),
           TONEARM_TEST_SINK=str(D / "sink"), TONEARM_TEST_RATES="44100,48000,96000", TONEARM_TEST_DSD_RATES="2822400")
server = subprocess.Popen([sys.executable, "-m", "server.main"], cwd=ROOT, env=env, stdout=open(D / "server.log", "w"), stderr=subprocess.STDOUT)
raw = lambda p, h={}: urllib.request.urlopen(urllib.request.Request(B + p, headers=h), timeout=60)
get = lambda p: json.load(raw(p))
def send(p, body, m="POST"):
    return json.load(urllib.request.urlopen(urllib.request.Request(B + p, json.dumps(body).encode(), {"content-type": "application/json"}, method=m), timeout=20))
def wait(f, secs=30):
    t = time.time()
    while time.time() - t < secs:
        try:
            r = f()
            if r: return r
        except OSError: pass
        time.sleep(0.3)
def scan():
    before = get("/api/progress"); send("/api/scan", {}); time.sleep(2); wait(lambda: not get("/api/progress").get("scan", {}).get("running"), 30)
def decode(b, bits, args=()):
    r = subprocess.run([pc.FF, "-v", "error", "-i", "-", *args, "-f", "s16le" if bits == 16 else "s32le", "-c:a", "pcm_s16le" if bits == 16 else "pcm_s32le", "-"], input=b, capture_output=True)
    return np.frombuffer(r.stdout, "<i2" if bits == 16 else "<i4").reshape(-1, 2)
player = None
try:
    wait(lambda: len(get("/api/albums")) >= 7)
    A = {a["title"]: a for a in get("/api/albums")}
    tracks = lambda title: get(f"/api/album/{A[title]['id']}")["tracks"]
    t = tracks("Side One")
    check("One file + cue becomes an album of tracks", [x["title"] for x in t] == ["Första", "Second", "Third"] and [x["track_no"] for x in t] == [1, 2, 3], [x["title"] for x in t])
    check("Artist, year and genre come from the sheet", A["Side One"]["album_artist"] == "The Band" and A["Side One"]["year"] == 1977, A["Side One"])
    check("Durations are each track's own", abs(t[1]["duration"] - (9 + 74 / 75 - 5 - 17 / 75)) < 0.001, t[1]["duration"])
    check("Two disc images are discs 1 and 2 of one album", "Box" in A and [(x["disc_no"], x["track_no"]) for x in tracks("Box")] == [(d, n) for d in (1, 2) for n in (1, 2, 3)], list(A))
    check("A sheet in the file's CUESHEET tag works", "Tagged Album" in A and len(tracks("Tagged Album")) == 3, list(A))
    check("An album already in separate files is left alone", len(tracks("Files")) == 2 and tracks("Files")[0]["title"] == "F1")
    check("A sheet that doesn't fit its file is ignored", "Too long" not in A and "Wrong" in A, list(A))

    for title, x, bits in (("Side One", a16, 16), ("Hi Album", a96, 24)):
        files = [raw(f"/media/{q['id']}.flac").read() for q in tracks(title)]
        y = np.concatenate([decode(f, bits) for f in files])
        check(f"{title}: the tracks, joined, are the original file sample for sample ({bits} bit)", y.shape == x.shape and np.array_equal(y, x), (y.shape, x.shape))
    r = raw(f"/media/{t[0]['id']}.flac", {"Range": "bytes=100-199"})
    check("Cut tracks support seeking (byte ranges)", r.status == 206 and len(r.read()) == 100)

    player = subprocess.Popen([sys.executable, "agent/tonearm_agent.py", "--null", "--server", f"127.0.0.1:{PORT}"], cwd=ROOT, env=env, stdout=open(D / "player.log", "w"), stderr=subprocess.STDOUT)
    z = wait(lambda: next((z for z in get("/api/zones") if z["kind"] == "agent" and z["details"].get("rates")), None)); zid = z["id"]
    zone = lambda: next(z for z in get("/api/zones") if z["id"] == zid)
    def played(body, dtype):
        open(D / "sink", "wb").close(); send(f"/api/zones/{zid}/play", body); time.sleep(3)
        ok = wait(lambda: (zone().get("signal_path") or {}).get("verified"), 8)
        wait(lambda: zone()["state"] == "stopped", 40)
        y = np.fromfile(D / "sink", dtype); y = y[: len(y) // 2 * 2].reshape(-1, 2); nz = np.flatnonzero(y.any(axis=1))
        return y[nz[0]:nz[-1] + 1], ok
    y, ok = played({"album_id": A["Side One"]["id"]}, "<i2")
    check("Played gapless through the player: exactly the original file, and verified", np.array_equal(y, a16) and ok, (y.shape, a16.shape, ok))
    q = tracks("Hi Album")[1]
    y, ok = played({"track_ids": [q["id"]]}, "<i4")
    s, e = (5 * 75 + 17) * 1280, (9 * 75 + 74) * 1280
    check("One track of a 24/96 image: only its own samples", np.array_equal(y, a96[s:e]), (y.shape, e - s))

    # upsampled for a network renderer: length from the cue, audio from the right place
    from server import dsp
    if dsp.engine_path():
        u = tracks("Up")[1]; b = raw(f"/up/{u['id']}.dff").read()
        n = struct.unpack(">Q", b[b.index(b"DSD ", 100) + 4:][:8])[0] if b.count(b"DSD ") > 1 else 0
        want = round(u["duration"] * 44100) * 11289600 // (44100 * 8) * 2
        check("Upsampled for a renderer: the file is as long as the track", abs(len(b) - want) < 400, (len(b), want))

    a = wait(lambda: (lambda x: x if x and x["dr"] is not None else None)(tracks("Side One")[1]), 90)
    check("Each track gets its own analysis", a, tracks("Side One")[1])

    ids = [x["id"] for x in tracks("Side One")]; (scan())
    check("A second scan keeps the tracks as they are", [x["id"] for x in tracks("Side One")] == ids)
    (L / "One/One.cue").write_bytes(sheet("One.wav", "Side One", [T3[0], ("Renamed", ("", "00:06:00"))]))
    scan(); A = {a["title"]: a for a in get("/api/albums")}
    t = tracks("Side One")
    y = np.concatenate([decode(raw(f"/media/{q['id']}.flac").read(), 16) for q in t])
    check("Editing the sheet updates the tracks, and what's played", [x["title"] for x in t] == ["Första", "Renamed"] and np.array_equal(y, a16) and len(decode(raw(f"/media/{t[0]['id']}.flac").read(), 16)) == 6 * 44100, [x["title"] for x in t])
    (L / "One/One.cue").unlink(); scan(); al = get("/api/albums")
    check("Removing the sheet gives back the single file", "Side One" not in {a["title"] for a in al} and next(a for a in al if a["title"] == "One")["track_count"] == 1, [a["title"] for a in al])
except Exception as ex:
    import traceback; traceback.print_exc(); check("ran to the end", False, ex)
finally:
    for p in (player, server):
        if p: p.kill()
print(f"\n{sum(results)}/{len(results)} passed; logs in {D}")
if not all(results): print(open(D / "server.log").read()[-2500:])
sys.exit(0 if all(results) else 1)
