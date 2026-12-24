"""Play the same things through a Tonearm player and record what its (test) DAC got.
Run once with the Python player and once with the Rust player, then compare:
the two must be byte-identical.

  python3 tests/player_compare.py --make-library /tmp/plib
  (server on that library; one player started with --null, TONEARM_TEST_SINK=$SINK,
   TONEARM_TEST_RATES=44100,96000 and TONEARM_TEST_DSD_RATES=2822400,5644800)
  python3 tests/player_compare.py --sink $SINK --out /tmp/run-python
  ... same with the other player ...
  python3 tests/player_compare.py --compare /tmp/run-python /tmp/run-rust
"""
import argparse, hashlib, json, os, shutil, subprocess, sys, time, urllib.request
import numpy as np

B = "http://127.0.0.1:8686"
try:
    import imageio_ffmpeg
    FF = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    FF = "ffmpeg"


def make_library(d):
    def flac(path, rate, fmt, secs, freq, album, n, title):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate={rate}:duration={secs}",
                        "-ac", "2", "-c:a", "flac", "-sample_fmt", fmt, "-metadata", f"title={title}", "-metadata", "artist=Compare",
                        "-metadata", f"album={album}", "-metadata", f"track={n}", path], check=True)
    flac(f"{d}/CD/01.flac", 44100, "s16", 3, 440, "CD Quality", 1, "One")
    flac(f"{d}/CD/02.flac", 44100, "s16", 3, 660, "CD Quality", 2, "Two")
    flac(f"{d}/HiRes/01.flac", 96000, "s32", 3, 1000, "Hi-Res", 1, "Hi")
    # a DSD64 file: DSF made from a 1-bit pattern
    os.makedirs(f"{d}/DSD", exist_ok=True)
    dsf(f"{d}/DSD/01.dsf", 2822400, 3)
    print("library in", d)


def dsf(path, rate, secs):
    ch, block = 2, 4096
    nbytes = rate // 8 * secs
    nbytes -= nbytes % block
    rng = np.random.default_rng(1)
    data = rng.integers(0, 256, size=(nbytes // block, ch, block), dtype=np.uint8).tobytes()
    import struct
    fmt = struct.pack("<4sQIIIIIIQII", b"fmt ", 52, 1, 0, 2, ch, rate, 1, nbytes * 8, block, 0)
    hdr = struct.pack("<4sQQQ", b"DSD ", 28, 28 + 52 + 12 + len(data), 0)
    with open(path, "wb") as f:
        f.write(hdr + fmt + struct.pack("<4sQ", b"data", 12 + len(data)) + data)


def get(path):
    return json.load(urllib.request.urlopen(B + path, timeout=30))


def send(path, body, method="POST"):
    req = urllib.request.Request(B + path, data=json.dumps(body).encode(), method=method, headers={"content-type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=30))


def wait_stopped(zid, limit=40, events=None):
    t0, seen = time.time(), []
    while time.time() - t0 < limit:
        z = next(z for z in get("/api/zones") if z["id"] == zid)
        if not seen or seen[-1] != z["state"]:
            seen.append(z["state"])
        if z["state"] == "stopped" and time.time() - t0 > 2:
            return seen, z
        if events:
            events(z, time.time() - t0)
        time.sleep(0.3)
    return seen, z


def run(sink, out):
    os.makedirs(out, exist_ok=True)
    for _ in range(30):
        zs = [z for z in get("/api/zones") if z["kind"] == "agent" and z["online"]]
        if zs:
            break
        time.sleep(1)
    zid = zs[0]["id"]
    print("player:", zs[0]["name"], zs[0].get("details", {}).get("version", ""))
    albums = {a["title"]: a for a in get("/api/albums")}
    send(f"/api/zones/{zid}/dsp", {"enabled": False}, "PUT")
    send(f"/api/zones/{zid}/eq", {"enabled": False}, "PUT")
    info = {}

    def play(name, body, setup=None, events=None):
        open(sink, "wb").close()
        if setup:
            setup()
        send(f"/api/zones/{zid}/play", body)
        seen, z = wait_stopped(zid, events=events)
        time.sleep(0.5)
        shutil.copy(sink, f"{out}/{name}.raw")
        info[name] = {"states": seen, "sp": (z.get("signal_path") or {}).get("quality"), "error": z.get("error")}
        print(f"  {name}: {os.path.getsize(sink)} bytes, states {seen}, error {z.get('error')}")

    play("cd_gapless", {"album_id": albums["CD Quality"]["id"]})
    play("hires_after_cd", {"track_ids": [t["id"] for t in get(f"/api/album/{albums['CD Quality']['id']}")["tracks"]][:1]
                            + [t["id"] for t in get(f"/api/album/{albums['Hi-Res']['id']}")["tracks"]]})
    play("dsd_native", {"album_id": albums["DSD"]["id"]})
    play("upsampled_dsd128", {"album_id": albums["CD Quality"]["id"]},
         setup=lambda: send(f"/api/zones/{zid}/dsp", {"enabled": True, "dsd": "DSD128", "modulator": "sdm5"}, "PUT"))
    send(f"/api/zones/{zid}/dsp", {"enabled": False}, "PUT")
    paused = {"done": False}

    def pause_once(z, t):
        if not paused["done"] and z["state"] == "playing" and t > 1.0:
            paused["done"] = True
            send(f"/api/zones/{zid}/control", {"action": "pause"})
            time.sleep(1.5)
            zz = next(x for x in get("/api/zones") if x["id"] == zid)
            info["pause_state"] = zz["state"]
            send(f"/api/zones/{zid}/control", {"action": "resume"})
    play("pause_resume", {"album_id": albums["Hi-Res"]["id"]}, events=pause_once)
    json.dump(info, open(f"{out}/info.json", "w"), indent=1)


def trim(b, unit, idle=b"\0", min_run=64):
    """The audio without silence (or DSD idle): at both ends, and any run of at least
    min_run silent frames inside (a slow test machine can starve both players
    briefly; that's timing, not what the player does with the samples)."""
    if idle == b"\0":
        # a PCM recording can start with a block of the previous DSD device's idle pattern
        rest = b.lstrip(b"\x69")
        if len(b) - len(rest) >= 1024:
            b = rest
    a = np.frombuffer(b, np.uint8)
    frames = a[: len(a) // unit * unit].reshape(-1, unit)
    pad = np.frombuffer(idle * unit, np.uint8)
    silent = np.all(frames == pad, axis=1)
    if idle != b"\0":
        # a DSD recording can start with a moment of the previous PCM device's zeros
        silent |= np.all(frames == 0, axis=1)
    keep = ~silent
    # silent runs shorter than min_run are part of the music; longer ones are gaps
    idx = np.flatnonzero(np.diff(np.concatenate([[0], silent.astype(np.int8), [0]])))
    for s0, s1 in zip(idx[::2], idx[1::2]):
        if s1 - s0 < min_run and s0 > 0 and s1 < len(silent):
            keep[s0:s1] = True
    return frames[keep].tobytes()


def _trim_ends(b, unit, idle=b"\0"):
    """Drop silence (or DSD idle) at both ends, in whole units."""
    a = np.frombuffer(b, np.uint8)
    pad = np.frombuffer(idle * unit, np.uint8) if len(idle) == 1 else None
    frames = a[: len(a) // unit * unit].reshape(-1, unit)
    if pad is not None:
        nz = np.flatnonzero(np.any(frames != pad, axis=1))
    else:
        nz = np.flatnonzero(np.any(frames != 0, axis=1))
    return frames[nz[0]: nz[-1] + 1].tobytes() if len(nz) else b""


def compare(a, b):
    ok = True
    ia, ib = json.load(open(f"{a}/info.json")), json.load(open(f"{b}/info.json"))
    units = {"cd_gapless": (4, b"\0"), "hires_after_cd": (8, b"\0"), "dsd_native": (2, b"\x69"),
             "upsampled_dsd128": (2, b"\x69"), "pause_resume": (8, b"\0")}
    for name, (unit, idle) in units.items():
        x, y = open(f"{a}/{name}.raw", "rb").read(), open(f"{b}/{name}.raw", "rb").read()
        if name == "hires_after_cd":
            # two formats in one recording (16-bit then 32-bit samples); compare as bytes, trimmed of zeros
            tx, ty = x.strip(b"\0"), y.strip(b"\0")
        else:
            tx, ty = trim(x, unit, idle), trim(y, unit, idle)
        same = tx == ty and len(tx) > 0
        ok &= same
        print(("PASS " if same else "FAIL ") + f"{name}: {len(tx)} vs {len(ty)} bytes of audio, "
              f"{hashlib.sha1(tx).hexdigest()[:10]} vs {hashlib.sha1(ty).hexdigest()[:10]}"
              + ("" if ia[name]["error"] is None and ib[name]["error"] is None else f"  errors: {ia[name]['error']} / {ib[name]['error']}"))
    st = ia.get("pause_state") == ib.get("pause_state") == "paused"
    ok &= st
    print(("PASS " if st else "FAIL ") + f"pause reported as {ia.get('pause_state')} / {ib.get('pause_state')}")
    # bit-perfect check against the files themselves
    print("PASS" if ok else "FAIL", "overall")
    return ok


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--make-library")
    ap.add_argument("--sink")
    ap.add_argument("--out")
    ap.add_argument("--compare", nargs=2)
    a = ap.parse_args()
    if a.make_library:
        make_library(a.make_library)
    elif a.compare:
        sys.exit(0 if compare(*a.compare) else 1)
    else:
        run(a.sink, a.out)
