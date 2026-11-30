"""EQ and room correction, end to end: a Tonearm player (test output) and a DLNA
renderer (tests/fake_eversolo.py).

Library: tests make it themselves (see make_library); run the server on it:

  python3 tests/eq_test.py --make-library /tmp/eqlib
  python3 tests/fake_eversolo.py 8790 &
  TONEARM_MUSIC=/tmp/eqlib TONEARM_RENDERERS=http://127.0.0.1:8790/desc.xml python3 -m server.main &
  TONEARM_TEST_SINK=/tmp/sink.raw TONEARM_TEST_RATES=44100,96000 python3 agent/tonearm_agent.py --null --server 127.0.0.1:8686 --name "Test PC" &
  python3 tests/eq_test.py --sink /tmp/sink.raw

The music: 100 Hz + 1 kHz tones split across two tracks mid-waveform (a gapless
album). EQ: -6 dB peak at 1 kHz. Checks that 1 kHz drops by 6 dB and 100 Hz
doesn't move, on both zones, gapless joins stay seamless, files the renderer
gets are exact, and the editor's endpoints work.
"""
import argparse, json, os, struct, subprocess, sys, tempfile, time, urllib.request
import numpy as np

B = "http://127.0.0.1:8686"
results = []
try:
    import imageio_ffmpeg
    FF = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    FF = "ffmpeg"
RATE = 44100
SPLIT = 2 * RATE + 17         # samples in track 1
TOTAL = 5 * RATE


def tone(n0, n):
    t = (np.arange(n) + n0) / RATE
    return 0.25 * np.sin(2 * np.pi * 100 * t) + 0.25 * np.sin(2 * np.pi * 1000 * t)


def make_library(d):
    os.makedirs(f"{d}/EQ Test", exist_ok=True)
    for i, (a, b) in enumerate([(0, SPLIT), (SPLIT, TOTAL)], 1):
        x = tone(a, b - a)
        st = np.stack([x, x], 1)
        pcm = (st * (2 ** 23 - 1)).astype("<i4")
        raw = b"".join(int(v).to_bytes(4, "little", signed=True)[:3] for v in pcm.ravel())
        subprocess.run([FF, "-v", "error", "-y", "-f", "s24le", "-ar", str(RATE), "-ac", "2", "-i", "-",
                        "-c:a", "flac", "-sample_fmt", "s32", "-metadata", f"title=Part {i}", "-metadata", "artist=EQ Band",
                        "-metadata", "album=EQ Test", "-metadata", f"track={i}", f"{d}/EQ Test/0{i}.flac"], input=raw, check=True)
    print("library in", d)


def get(url, headers=None, raw=False):
    r = urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=120)
    return (r, r.read()) if raw else json.load(r)


def send(path, body, method="POST", raw=False):
    data = body if raw else json.dumps(body).encode()
    req = urllib.request.Request(B + path, data=data, method=method,
                                 headers={"content-type": "text/plain" if raw else "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=60))


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {detail}"))


def level(x, f, rate=RATE):
    """Amplitude of the f Hz component (least squares on sin/cos)."""
    t = np.arange(len(x)) / rate
    A = np.stack([np.sin(2 * np.pi * f * t), np.cos(2 * np.pi * f * t)], 1)
    c = np.linalg.lstsq(A, x, rcond=None)[0]
    return float(np.hypot(*c))


def db(a, b):
    return 20 * np.log10(a / b)


def decode(b, suffix):
    with tempfile.NamedTemporaryFile(suffix=suffix) as f:
        f.write(b)
        f.flush()
        p = subprocess.run([FF, "-v", "error", "-i", f.name, "-ar", str(RATE), "-f", "f64le", "-"], capture_output=True)
    return np.frombuffer(p.stdout, "<f8").reshape(-1, 2)


def main(sink):
    for _ in range(40):
        zs = get(B + "/api/zones")
        if any(z["kind"] == "agent" for z in zs) and any(z["kind"] == "upnp" for z in zs):
            break
        time.sleep(1)
    agent = next(z for z in zs if z["kind"] == "agent")["id"]
    upnp = next(z for z in zs if z["kind"] == "upnp")["id"]
    alb = next(a for a in get(B + "/api/albums") if a["title"] == "EQ Test")
    tracks = get(B + f"/api/album/{alb['id']}")["tracks"]

    # ---- editor endpoints ----
    imp = send("/api/eq/import", b"Preamp: -2.5 dB\nFilter 1: ON PK Fc 1000 Hz Gain -6.0 dB Q 2.00\n"
                                 b"Filter 2: ON LSC Fc 105 Hz Gain 3.0 dB Q 0.71\nFilter 3: OFF PK Fc 50 Hz Gain 1 dB Q 1\n", raw=True)
    check("Import REW / AutoEQ text: preamp and 3 filters (one off)",
          imp["preamp"] == -2.5 and len(imp["bands"]) == 3 and imp["bands"][1]["type"] == "lowshelf" and not imp["bands"][2]["on"], imp)
    r = send("/api/eq/response", {"bands": [{"type": "peak", "freq": 1000, "gain": 4, "q": 1}], "auto_headroom": True})
    check("Automatic headroom: +4 dB boost gives -4 dB preamp", abs(r["effective_preamp"] + 4) < 0.05, r["effective_preamp"])
    v = get(B + f"/api/zones/{agent}/eq")
    check("EQ is offered for a Tonearm player", v["supported"] and v["available"], v)
    phone_like = [z for z in zs if z["kind"] in ("airplay", "phone")]
    if phone_like:
        check("EQ isn't offered where Tonearm can't process audio", not get(B + f"/api/zones/{phone_like[0]['id']}/eq")["supported"])

    eq = {"enabled": True, "preamp": 0, "auto_headroom": False,
          "bands": [{"type": "peak", "freq": 1000, "gain": -6, "q": 2, "on": True}]}

    # ---- the Tonearm player: plays the album with EQ, recorded at the "DAC" ----
    open(sink, "wb").close()
    send(f"/api/zones/{agent}/eq", eq, "PUT")
    send(f"/api/zones/{agent}/play", {"album_id": alb["id"]})
    t0 = time.time()
    while time.time() - t0 < 25:
        z = next(z for z in get(B + "/api/zones") if z["id"] == agent)
        if z["state"] == "stopped" and time.time() - t0 > 6:
            break
        if z["state"] == "playing" and z.get("signal_path"):
            sp = z["signal_path"]
        time.sleep(0.5)
    check("Player signal path shows the EQ", sp.get("quality") == "eq" and any("EQ" in s for s in sp.get("steps", [])), sp)
    got = np.frombuffer(open(sink, "rb").read(), "<i4").reshape(-1, 2)[:, 0] / 2 ** 31
    nz = np.flatnonzero(np.abs(got) > 1e-4)
    got = got[nz[0]:nz[-1] + 1] if len(nz) else got
    check("Player got the whole album, sample-exact length", abs(len(got) - TOTAL) <= 2, (len(got), TOTAL))
    mid = got[RATE // 2: RATE // 2 + RATE]
    ref = tone(RATE // 2, RATE)
    d1k, d100 = db(level(mid, 1000), level(ref, 1000)), db(level(mid, 100), level(ref, 100))
    check(f"Player: 1 kHz at {d1k:.2f} dB, 100 Hz at {d100:.2f} dB", abs(d1k + 6) < 0.1 and abs(d100) < 0.1, (d1k, d100))
    # seamless join: the residual after fitting the two tones is as small at the join as mid-track
    def resid(seg, n0):
        t = (np.arange(len(seg)) + n0) / RATE
        A = np.stack([np.sin(2 * np.pi * 100 * t), np.cos(2 * np.pi * 100 * t), np.sin(2 * np.pi * 1000 * t), np.cos(2 * np.pi * 1000 * t)], 1)
        c = np.linalg.lstsq(A, seg, rcond=None)[0]
        return float(np.max(np.abs(seg - A @ c)))
    w = 2048
    rj, rm = resid(got[SPLIT - w:SPLIT + w], SPLIT - w), resid(got[RATE - w:RATE + w], RATE - w)
    check(f"Player: gapless join with EQ as clean as mid-track ({rj:.1e} vs {rm:.1e})", rj < max(4 * rm, 2e-6), (rj, rm))

    # ---- the network streamer: EQ'd PCM as WAV ----
    send(f"/api/zones/{upnp}/dsp", {"enabled": False}, "PUT")
    send(f"/api/zones/{upnp}/eq", eq, "PUT")
    send(f"/api/zones/{upnp}/play", {"album_id": alb["id"]})
    time.sleep(3)
    z = next(z for z in get(B + "/api/zones") if z["id"] == upnp)
    check("Streamer signal path shows the EQ", (z.get("signal_path") or {}).get("quality") == "eq", z.get("signal_path"))
    lg = get("http://127.0.0.1:8790/log")
    check("Streamer was given a WAV with the EQ", any(e[0] == "set" and ".wav?" in e[1] for e in lg.get("log", []) if len(e) > 1), str(lg)[:300])
    send(f"/api/zones/{upnp}/control", {"action": "stop"})
    full = []
    for qi, t in enumerate(tracks):
        url = f"{B}/up/{t['id']}.wav?z={upnp}&q={qi}"
        size = int(urllib.request.urlopen(urllib.request.Request(url, method="HEAD")).headers["Content-Length"])
        _, b = get(url, raw=True)
        n = struct.unpack("<I", b[40:44])[0]
        check(f"WAV {qi + 1}: exact size, 24-bit, frames = source", len(b) == size == 44 + n and b[34] == 24
              and n // 6 == (SPLIT if qi == 0 else TOTAL - SPLIT), (len(b), size, n))
        full.append(b)
    pcm = np.concatenate([decode(b, ".wav")[:, 0] for b in full])
    m2 = pcm[RATE // 2: RATE // 2 + RATE]
    d1k, d100 = db(level(m2, 1000), level(ref, 1000)), db(level(m2, 100), level(ref, 100))
    check(f"Streamer: 1 kHz at {d1k:.2f} dB, 100 Hz at {d100:.2f} dB", abs(d1k + 6) < 0.1 and abs(d100) < 0.1, (d1k, d100))
    rj, rm = resid(pcm[SPLIT - w:SPLIT + w], SPLIT - w), resid(pcm[RATE - w:RATE + w], RATE - w)
    check(f"Streamer: gapless join with EQ as clean as mid-track ({rj:.1e} vs {rm:.1e})", rj < max(4 * rm, 1e-5), (rj, rm))
    url = f"{B}/up/{tracks[1]['id']}.wav?z={upnp}&q=1"
    r, part = get(url, headers={"Range": "bytes=44-"}, raw=True)
    _, whole = get(url, raw=True)
    check("Byte ranges on the WAV give the same audio", r.status == 206 and part == whole[44:], (r.status, len(part), len(whole) - 44))

    # ---- EQ before upsampling: DSD to the streamer ----
    send(f"/api/zones/{upnp}/dsp", {"enabled": True, "dsd": "DSD128"}, "PUT")
    _, b_eq = get(f"{B}/up/{tracks[1]['id']}.dff?z={upnp}&q=1&x=1", raw=True)
    send(f"/api/zones/{upnp}/eq", {"enabled": False}, "PUT")
    _, b_flat = get(f"{B}/up/{tracks[1]['id']}.dff?z={upnp}&q=1&x=2", raw=True)
    a, f = decode(b_eq, ".dff")[:, 0], decode(b_flat, ".dff")[:, 0]
    seg = slice(RATE // 2, RATE // 2 + RATE)
    d = db(level(a[seg], 1000), level(f[seg], 1000))
    check(f"DSD: EQ applied before upsampling (1 kHz {d:.2f} dB vs without)", abs(d + 6) < 0.2, d)
    send(f"/api/zones/{upnp}/dsp", {"enabled": False}, "PUT")

    # ---- room correction filter upload ----
    ir = np.zeros(4096, "<f4"); ir[100] = 0.5
    body = ir.tobytes()
    fmt = struct.pack("<HHIIHH", 3, 1, 48000, 48000 * 4, 4, 32)
    wav = b"RIFF" + struct.pack("<I", 4 + 8 + 16 + 8 + len(body)) + b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(body)) + body
    req = urllib.request.Request(B + "/api/eq/filters?name=My%20Room.wav", data=wav, method="PUT")
    info = json.load(urllib.request.urlopen(req))
    check("Filter upload: taps, rate, delay read", info["taps"] == 4096 and info["rate"] == 48000 and abs(info["delay_ms"] - 100 / 48) < 0.1, info)
    v = send(f"/api/zones/{agent}/eq", {"enabled": True, "bands": [], "convolution": info["name"]}, "PUT")
    check("Filter -6 dB everywhere shows in the response", abs(v["response"]["db"][0][100] + 6.02) < 0.1, v["response"]["db"][0][100])
    try:
        urllib.request.urlopen(urllib.request.Request(B + "/api/eq/filters?name=x.wav", data=b"not a wav", method="PUT"))
        check("Bad filter file is refused", False)
    except urllib.error.HTTPError as e:
        check("Bad filter file is refused with a reason", e.code == 400 and b"usable" in e.read())
    send(f"/api/zones/{agent}/eq", {"enabled": False}, "PUT")
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--make-library")
    ap.add_argument("--sink")
    a = ap.parse_args()
    if a.make_library:
        make_library(a.make_library)
    else:
        main(a.sink)
