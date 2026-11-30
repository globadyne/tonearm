"""Noise-transfer-function design for Tonearm's DSD modulators.

Method (after Schreier, 'Understanding Delta-Sigma Data Converters'):
  - NTF zeros at the roots of the Legendre polynomial of the modulator's order,
    mapped onto the unit circle across the protected band. These minimise the
    integrated in-band noise for a given order.
  - Poles from a Butterworth high-pass of the same order whose cutoff is tuned so
    the NTF's peak out-of-band gain equals Hinf. Hinf trades noise suppression
    against stability: a 1-bit loop stays stable at higher input levels with
    smaller Hinf.
The NTF is monic (h[0] = 1) and returned as second-order sections, which keeps a
7th-order loop numerically well-behaved in float64.

Writes dsp/src/ntf.json, embedded into the engine at build time.
"""
import json
import sys
from pathlib import Path

import numpy as np
from scipy import signal

DSD_RATES = {"DSD64": 2822400, "DSD128": 5644800, "DSD256": 11289600, "DSD512": 22579200}


def ntf(order: int, fs: float, band: float, hinf: float):
    """Returns (zeros, poles) of a monic NTF. Everything stays in zero/pole form:
    expanding poles this close to z=1 into polynomials loses all precision."""
    x = np.polynomial.legendre.Legendre.basis(order).roots()
    zeros = np.exp(1j * np.pi * x * band / (fs / 2))

    def poles(wc):
        _, p, _ = signal.butter(order, wc, "highpass", output="zpk")
        return p

    def peak(wc):
        _, h = signal.freqz_zpk(zeros, poles(wc), 1.0, worN=1 << 14)
        return np.max(np.abs(h))

    # Too low a cutoff puts the poles on top of the zeros (huge gain near the band);
    # too high raises the out-of-band peak. The best NTF is the highest cutoff
    # whose peak still meets Hinf: find the feasible region, then bisect its top edge.
    grid = np.geomspace(band / fs * 0.5, 0.9, 400)
    ok = [w for w in grid if peak(w) <= hinf]
    if not ok:
        raise ValueError(f"no stable NTF for order {order}, band {band}, Hinf {hinf}")
    lo = max(ok)
    hi = grid[min(len(grid) - 1, list(grid).index(lo) + 1)]
    for _ in range(60):
        mid = np.sqrt(lo * hi)
        if peak(mid) > hinf:
            hi = mid
        else:
            lo = mid
    return zeros, poles(lo)


def inband_db(z, p, fs, band, n=1 << 18):
    """In-band noise of a 1-bit (+-1) quantiser shaped by the NTF, in dB re full
    scale of the +-1 output (white quantiser noise of power 1/3 assumed)."""
    w = np.linspace(0, band, 4096)
    _, h = signal.freqz_zpk(z, p, 1.0, worN=w, fs=fs)
    p_in = np.trapezoid(np.abs(h) ** 2, w) / (fs / 2) * (1 / 3)
    return 10 * np.log10(p_in)


def to_sos(z, p):
    sos = signal.zpk2sos(z, p, 1.0, pairing="nearest")
    out = []
    for s in sos:
        bb, aa = s[:3] / s[0], s[3:] / s[3]
        out.append([float(bb[1]), float(bb[2]), float(aa[1]), float(aa[2])])
    return out


DESIGNS = {
    # name: (order, hinf, band per DSD rate)
    "sdm5": (5, 1.5, {"DSD64": 22050, "DSD128": 30000, "DSD256": 40000, "DSD512": 50000}),
    "sdm7": (7, 1.4, {"DSD64": 22050, "DSD128": 30000, "DSD256": 40000, "DSD512": 50000}),
    "sdm7w": (7, 1.4, {"DSD64": 30000, "DSD128": 50000, "DSD256": 80000, "DSD512": 100000}),
}

if __name__ == "__main__":
    out = {}
    for name, (order, hinf, bands) in DESIGNS.items():
        out[name] = {}
        for dsd, fs in DSD_RATES.items():
            b, a = ntf(order, fs, bands[dsd], hinf)
            sos = to_sos(b, a)
            _, hh = signal.freqz_zpk(b, a, 1.0, worN=1 << 14)
            assert np.max(np.abs(hh)) <= hinf + 0.01, (name, dsd, np.max(np.abs(hh)))
            n20 = inband_db(b, a, fs, 20000)
            nb = inband_db(b, a, fs, bands[dsd])
            out[name][dsd] = {"order": order, "hinf": hinf, "band": bands[dsd], "sos": sos,
                              "noise_20k_db": round(n20, 1), "noise_band_db": round(nb, 1)}
            print(f"{name:6} {dsd:7} band {bands[dsd] / 1000:5.1f}k  noise 0-20k {n20:7.1f} dB  0-band {nb:7.1f} dB")
    Path(sys.argv[1] if len(sys.argv) > 1 else "ntf.json").write_text(json.dumps(out, indent=1))
