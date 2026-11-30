"""Version comparison: how two transfers of the same recording differ in time.

Given the loudness envelopes of the same song from two versions, find where
each moment of the music falls in both, at a dozen points across the track,
and fit a straight line through those points:

    time_in_B = slope * time_in_A + offset

  * slope != 1 means the versions run at different speeds (a tape played or
    mastered off-speed). Speed and pitch change together on analog transfers:
    1% faster is 17 cents sharp.
  * offset (with the lead-ins) shows how much silence or tape leader precedes
    the music.
  * Points that don't sit on the line mean a different edit, fade, splice or
    a speed that wanders (wow), so the result is marked as uncertain.

Works from the stored 20 Hz envelopes, so it needs no audio decoding and
costs microseconds per pair.
"""
from __future__ import annotations

import math

import numpy as np

from .analysis import ENV_RATE, unpack_env

WINDOW_S = 12          # length of each matched excerpt
SEARCH_S = 7           # how far either way to look for it (covers ~3% speed error)
STEP_S = 6             # sample a matching passage every 6 seconds


def _z(x: np.ndarray) -> np.ndarray:
    s = x.std()
    return (x - x.mean()) / s if s > 1e-9 else x * 0


def _best_match(a_seg: np.ndarray, b: np.ndarray, centre: int, search: int) -> tuple[float, float] | None:
    """Position in b (samples, sub-sample precise) best matching a_seg near centre."""
    w = len(a_seg)
    lo, hi = max(0, centre - search), min(len(b) - w, centre + search)
    if hi <= lo:
        return None
    a = _z(a_seg)
    scores = np.empty(hi - lo + 1)
    for k, pos in enumerate(range(lo, hi + 1)):
        scores[k] = float(np.dot(a, _z(b[pos:pos + w]))) / w
    k = int(np.argmax(scores))
    frac = 0.0
    if 0 < k < len(scores) - 1:
        y0, y1, y2 = scores[k - 1], scores[k], scores[k + 1]
        den = y0 - 2 * y1 + y2
        frac = 0.5 * (y0 - y2) / den if den else 0.0
    return lo + k + frac, float(scores[k])


def align(env_a: bytes, lead_a: float, env_b: bytes, lead_b: float) -> dict | None:
    """Compare version B against version A (the reference). None if not comparable."""
    a, b = unpack_env(env_a), unpack_env(env_b)
    r = ENV_RATE
    w, search = WINDOW_S * r, SEARCH_S * r
    if len(a) < (WINDOW_S * 3) * r or len(b) < (WINDOW_S * 3) * r:
        return None
    # coarse offset: line up the start of the music
    start_a, start_b = int(lead_a * r), int(lead_b * r)
    first = _best_match(a[start_a + 2 * r: start_a + 2 * r + w], b, start_b + 2 * r, search)
    if not first:
        return None
    offset0 = (first[0] - (start_a + 2 * r)) / r          # seconds: b time - a time
    music_end_a = len(a) - 1
    t_points = np.arange(start_a / r + 4, music_end_a / r - WINDOW_S - 4, STEP_S)
    pts, lags, weights = [], [], []
    line = (1.0, offset0)                 # b_time = s * a_time + c
    for t in t_points:
        ia = int(t * r)
        seg = a[ia: ia + w]
        if len(seg) < w:
            continue
        predicted = int(round((line[0] * t + line[1]) * r))
        m = _best_match(seg, b, predicted, search)
        if not m or m[1] < 0.35:
            continue
        pts.append(t)
        lags.append(m[0] / r)
        weights.append(m[1])
        if len(pts) >= 3:   # refine the line so later searches stay centred, even at 2-3% off-speed
            sl, ic = np.polyfit(pts, lags, 1)
            line = (float(sl), float(ic))
    if len(pts) < 5:
        return {"comparable": False, "reason": "too few matching passages (different edit or performance)"}
    pts, lags, weights = map(np.array, (pts, lags, weights))
    slope, intercept = np.polyfit(pts, lags, 1)
    resid = lags - (slope * pts + intercept)
    resid_ms = float(np.sqrt(np.mean(resid ** 2)) * 1000)
    speed = 1 / slope                      # >1: B plays faster than A
    # Tape speed often drifts as the reel winds: compare the two halves.
    half = pts < np.median(pts)
    drift = None
    if half.sum() >= 4 and (~half).sum() >= 4:
        s1 = np.polyfit(pts[half], lags[half], 1)[0]
        s2 = np.polyfit(pts[~half], lags[~half], 1)[0]
        drift = {"start_pct": round(float((1 / s1 - 1) * 100), 2), "end_pct": round(float((1 / s2 - 1) * 100), 2)}
    return {
        "comparable": True,
        "speed_pct": round(float((speed - 1) * 100), 3),
        "cents": round(1200 * math.log2(speed), 1),
        "offset_s": round(float(slope * (start_a / r) + intercept - start_b / r), 2),
        "lead_in_diff_s": round(lead_b - lead_a, 2),
        "residual_ms": round(resid_ms),
        "match": round(float(weights.mean()), 2),
        "points": int(len(pts)),
        "drift": drift,
        "drifts": bool(drift and abs(drift["start_pct"] - drift["end_pct"]) >= 0.3),
        # wobble or a different edit: the line doesn't explain the points well
        "uncertain": bool(resid_ms > 400 or weights.mean() < 0.55),
    }


def describe(c: dict | None) -> str:
    if not c:
        return ""
    if not c.get("comparable"):
        return "Not comparable"
    if c.get("uncertain"):
        return "Uncertain match (different edit?)"
    if abs(c["speed_pct"]) < 0.05 and not c.get("drifts"):
        return "Same speed"
    return f"{'+' if c['speed_pct'] > 0 else '−'}{abs(c['speed_pct']):.2f}% speed, {c['cents']:+.0f} cents"
