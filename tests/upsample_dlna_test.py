"""Upsampling to DSD for a network renderer, end to end, against tests/fake_eversolo.py.

Library: a two-track 'Gapless' album cut mid-waveform (tests/fixtures or any
album whose tracks join without a gap), plus the engine in dsp/bin.

  python3 tests/fake_eversolo.py 8790 &
  TONEARM_RENDERERS=http://127.0.0.1:8790/desc.xml python3 -m server.main &
  python3 tests/upsample_dlna_test.py

Checks the DFF the renderer gets: the header, exact Content-Length, byte ranges,
that it decodes back to the original music, and that two tracks played one after
the other join as cleanly as the middle of a track (gapless).
"""
import json, struct, subprocess, sys, tempfile, time, urllib.request

import numpy as np

B = "http://127.0.0.1:8686"
R = "http://127.0.0.1:8790"
results = []
try:
    import imageio_ffmpeg
    FF = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    FF = "ffmpeg"


def get(url, headers=None, raw=False):
    r = urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=120)
    return (r, r.read()) if raw else json.load(r)


def send(path, body, method="POST"):
    req = urllib.request.Request(B + path, data=json.dumps(body).encode(), method=method,
                                 headers={"content-type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=30))


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {detail}"))


def parse_dff(b):
    assert b[:4] == b"FRM8" and b[12:16] == b"DSD "
    form = struct.unpack(">Q", b[4:12])[0]
    i, info = 16, {"form": form}
    while i < len(b):
        cid, n = b[i:i + 4], struct.unpack(">Q", b[i + 4:i + 12])[0]
        if cid == b"PROP":
            j = i + 16
            while j < i + 12 + n:
                sid, m = b[j:j + 4], struct.unpack(">Q", b[j + 4:j + 12])[0]
                if sid == b"FS  ":
                    info["fs"] = struct.unpack(">I", b[j + 12:j + 16])[0]
                if sid == b"CHNL":
                    info["ch"] = struct.unpack(">H", b[j + 12:j + 14])[0]
                if sid == b"CMPR":
                    info["cmpr"] = b[j + 12:j + 16]
                j += 12 + m + (m % 2)
        if cid == b"DSD ":
            info["data_at"], info["data_len"] = i + 12, n
            return info
        i += 12 + n + (n % 2)
    return info


def decode(dff_bytes, rate):
    with tempfile.NamedTemporaryFile(suffix=".dff") as f:
        f.write(dff_bytes)
        f.flush()
        p = subprocess.run([FF, "-v", "error", "-i", f.name, "-ar", str(rate), "-f", "f64le", "-"], capture_output=True)
    if not p.stdout:
        raise SystemExit("ffmpeg couldn't decode the DFF: " + p.stderr.decode()[-300:])
    return np.frombuffer(p.stdout, "<f8").reshape(-1, 2)


def source(path, rate):
    p = subprocess.run([FF, "-v", "error", "-i", path, "-ar", str(rate), "-f", "f64le", "-"], capture_output=True)
    return np.frombuffer(p.stdout, "<f8").reshape(-1, 2)


for _ in range(30):
    zs = [z for z in get(B + "/api/zones") if z["kind"] == "upnp"]
    if zs:
        break
    time.sleep(1)
Z = zs[0]["id"]
check("Renderer with DSD found", zs[0]["native_dsd"], zs[0])

alb = next(a for a in get(B + "/api/albums") if a["title"] == "Gapless")
tracks = get(B + f"/api/album/{alb['id']}")["tracks"]
rate = tracks[0]["sample_rate"]

s = send(f"/api/zones/{Z}/dsp", {"enabled": True, "gain_db": 0, "dsd": "DSD256", "modulator": "sdm7"}, "PUT")
check("Upsampling on for the renderer", s["enabled"] and s["dsd"] == "DSD256", s)

send(f"/api/zones/{Z}/play", {"album_id": alb["id"]})
time.sleep(3)
z = next(z for z in get(B + "/api/zones") if z["id"] == Z)
check("Signal path says upsampled", (z.get("signal_path") or {}).get("quality") == "upsampled", z.get("signal_path"))
lg = get(R + "/log")
check("Renderer was given the DFF stream", any(e[0] == "set" and ".dff?" in e[1] for e in lg.get("log", []) if len(e) > 1), str(lg)[:300])
check("Renderer accepted it (no error)", not z.get("error"), z.get("error"))
send(f"/api/zones/{Z}/control", {"action": "stop"})
time.sleep(1)

# ---- the files themselves ----
full = []
for qi, t in enumerate(tracks):
    url = f"{B}/up/{t['id']}.dff?z={Z}&q={qi}"
    r, _ = get(url, raw=True) if False else (urllib.request.urlopen(urllib.request.Request(url, method="HEAD")), b"")
    size = int(r.headers["Content-Length"])
    r, b = get(url, raw=True)
    full.append(b)
    info = parse_dff(b)
    check(f"Track {qi + 1}: exact length {size} (HEAD = GET = header)", len(b) == size and info["form"] + 12 == size, (len(b), size, info))
    check(f"Track {qi + 1}: DFF says DSD256, 2 ch, uncompressed",
          info.get("fs") == 11289600 and info.get("ch") == 2 and info.get("cmpr") == b"DSD ", info)
    frames = round(t["duration"] * rate)
    check(f"Track {qi + 1}: data length matches the source samples", abs(info["data_len"] / 2 - frames * 32) <= 32 * rate * 0.001, (info["data_len"], frames))

# decode both, joined, against the source joined
orig = np.concatenate([source(t["path"], 88200) for t in tracks])
got = np.concatenate([decode(b, 88200) for b in full])
n = min(len(orig), len(got))
# the decoder and engine both delay a little; find it
seg = slice(44100, 44100 + 8192)
best = min(range(-200, 200), key=lambda d: np.sum((got[seg.start + d:seg.stop + d, 0] - orig[seg, 0]) ** 2))
g = got[max(0, best):n + min(0, best)] if best >= 0 else np.vstack([np.zeros((-best, 2)), got])[:n]
o = orig[:len(g)]
scale = np.dot(g[seg, 0], o[seg, 0]) / np.dot(o[seg, 0], o[seg, 0])
err = g / scale - o
# Waveform match within 5%: the minimum-phase filter and ffmpeg's simple DSD decoder shift phase a little.
# SACD convention: full-scale PCM is 50% modulation, which ffmpeg's DSD decoder reads back as -6 dB
check("Upsampled audio decodes back to the music (level per the SACD convention)", abs(scale - 0.5) < 0.02 and np.sqrt(np.mean(err[seg] ** 2)) < 0.05 * np.sqrt(np.mean(o[seg] ** 2)) + 1e-4,
      (best, scale, np.sqrt(np.mean(err[seg] ** 2)) / np.sqrt(np.mean(o[seg] ** 2))))
join = len(source(tracks[0]["path"], 88200))
w = 2048
e_join = np.sqrt(np.mean(err[join - w:join + w] ** 2))
e_mid = np.sqrt(np.mean(err[join // 2 - w:join // 2 + w] ** 2))
check("Gapless: the join is as clean as mid-track", e_join < max(2 * e_mid, 1e-4), (e_join, e_mid))

# ---- seeking: a byte range from the middle decodes to the right music ----
b0 = full[0]
info = parse_dff(b0)
mid = info["data_at"] + (info["data_len"] // 2) // 2 * 2
url = f"{B}/up/{tracks[0]['id']}.dff?z={Z}&q=0"
r, part = get(url, headers={"Range": f"bytes={mid}-"}, raw=True)
check("Range request answered 206 with the right length", r.status == 206 and len(part) == len(b0) - mid, (r.status, len(part), len(b0) - mid))
hdr = b0[:info["data_at"]]
hdr = hdr[:4] + struct.pack(">Q", len(hdr) - 12 + len(part)) + hdr[12:-8] + struct.pack(">Q", len(part))
dec = decode(hdr + part, 88200)
at = (mid - info["data_at"]) // 2 * 8 * 88200 // 11289600
o2 = orig[at + 8192: at + 16384]
d2 = dec[8192 + best: 16384 + best] / scale
check("Seeking: the range decodes to the same music", np.sqrt(np.mean((d2 - o2) ** 2)) < 0.02 * np.sqrt(np.mean(o2 ** 2)) + 1e-4,
      np.sqrt(np.mean((d2 - o2) ** 2)))

# ---- chained ranges, the way many renderers read: one continuous stream ----
r, again = get(url, raw=True)
check("Same file twice is identical (deterministic)", again == b0, len(again))
chunks, pos, step = [], 0, 1 << 20
t0 = time.time()
while pos < len(b0):
    r, part = get(url, headers={"Range": f"bytes={pos}-{min(pos + step, len(b0)) - 1}"}, raw=True)
    chunks.append(part)
    pos += len(part)
check("1 MB ranges read one after another join into the same file", b"".join(chunks) == b0,
      (len(b"".join(chunks)), len(b0)))

send(f"/api/zones/{Z}/dsp", {"enabled": False}, "PUT")
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
