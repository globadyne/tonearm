"""Measure tonearm-dsp: feed a test tone, analyse the DSD it produces.

Reports, relative to the tone:
  noise   20 Hz-20 kHz (unweighted), and 20-50 / 50-100 kHz bands
  THD     harmonics 2-9
  speed   x real time on this machine
  resets  modulator overloads (must be 0)
"""
import json, subprocess, sys, time
from pathlib import Path
import numpy as np

BIN = Path(__file__).resolve().parents[1] / "target" / "release" / "tonearm-dsp"
DSD = {"DSD64": 2822400, "DSD128": 5644800, "DSD256": 11289600, "DSD512": 22579200}


def run(in_rate, dsd, filt, mod, level_db=-6.0, freq=997.0, secs=1.5, ch=2, gain_db=0.0):
    n = int(in_rate * secs)
    t = np.arange(n) / in_rate
    x = 10 ** (level_db / 20) * np.sin(2 * np.pi * freq * t)
    pcm = np.repeat(x[:, None], ch, axis=1).astype("<f8").tobytes()
    t0 = time.time()
    p = subprocess.run([str(BIN), "--in-rate", str(in_rate), "--channels", str(ch), "--dsd", dsd,
                        "--filter", filt, "--modulator", mod, "--gain-db", str(gain_db)],
                       input=pcm, capture_output=True)
    dt = time.time() - t0
    if p.returncode:
        raise RuntimeError(p.stderr.decode())
    out = np.frombuffer(p.stdout, np.uint8).reshape(-1, ch)
    bits = np.unpackbits(out[:, 0])          # MSB first = earliest
    y = bits.astype(np.float64) * 2 - 1
    resets = 0
    for line in p.stderr.decode().splitlines():
        if "overloaded" in line:
            resets = int(line.split("overloaded")[1].split()[0])
    return y, dt, len(p.stdout) // ch, resets, p.stderr.decode()


def analyse(y, fs, freq, secs_skip=0.25):
    y = y[int(fs * secs_skip):]
    n = 1 << int(np.floor(np.log2(len(y))))
    y = y[:n]
    w = np.blackman(n) ** 2                 # very low sidelobes for a deep noise floor
    Y = np.fft.rfft(y * w)
    P = np.abs(Y) ** 2 / np.sum(w ** 2) * 2 / n      # power per bin (one-sided)
    f = np.fft.rfftfreq(n, 1 / fs)
    df = f[1]
    k0 = int(round(freq / df))
    span = 40                                # bins either side belong to the tone (window main lobe)
    tone = P[k0 - span:k0 + span + 1].sum()
    mask = np.ones_like(P, bool)
    harm = 0.0
    for h in range(1, 10):
        k = int(round(h * freq / df))
        if k + span < len(P):
            if h > 1:
                harm += P[k - span:k + span + 1].sum()
            mask[max(0, k - span):k + span + 1] = False
    band = lambda lo, hi: P[(f >= lo) & (f < hi) & mask].sum() * (((f >= lo) & (f < hi)).sum() / max(1, ((f >= lo) & (f < hi) & mask).sum()))
    db = lambda p: 10 * np.log10(max(p, 1e-300) / tone)
    return {"noise_20k": db(band(20, 20000)), "noise_20_50k": db(band(20000, 50000)),
            "noise_50_100k": db(band(50000, 100000)), "thd": db(harm), "tone_dbfs": 10 * np.log10(tone / 0.5 ** 2 * 2)}


if __name__ == "__main__":
    combos = json.loads(sys.argv[1]) if len(sys.argv) > 1 else [
        [44100, "DSD64", "poly-sinc-mp", "sdm5"], [44100, "DSD64", "poly-sinc-mp", "sdm7"],
        [44100, "DSD256", "poly-sinc-mp", "sdm7"], [96000, "DSD256", "poly-sinc-lp", "sdm7w"],
    ]
    for in_rate, dsd, filt, mod in combos:
        y, dt, nbytes, resets, err = run(in_rate, dsd, filt, mod)
        r = analyse(y, DSD[dsd], 997.0)
        secs = nbytes * 8 / DSD[dsd]
        print(f"{in_rate/1000:g}k -> {dsd:6} {filt:18} {mod:5} | tone {r['tone_dbfs']:6.1f} dB(SACD) "
              f"noise 20k {r['noise_20k']:7.1f}  20-50k {r['noise_20_50k']:7.1f}  50-100k {r['noise_50_100k']:7.1f}  "
              f"THD {r['thd']:7.1f} dB | {secs/dt:5.2f}x real time | resets {resets} | {secs:.3f}s out")
