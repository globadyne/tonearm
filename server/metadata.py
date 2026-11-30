"""Online metadata: MusicBrainz, Discogs, Cover Art Archive and AcoustID.

Lookups run only when a curator asks ("Find release"), one album at a time.
Results are *suggestions*: the curator picks a release, reviews each field and
applies what they want into Tonearm's provenance record. Music files are never
written to. Everything works offline; these services only add to it.

Service etiquette is built in: MusicBrainz gets at most one request a second
with an identifying User-Agent, Discogs stays under its per-minute limit, and
responses are cached so re-opening a lookup costs nothing.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import time
import unicodedata
from pathlib import Path

import aiohttp

from . import config

log = logging.getLogger("tonearm.metadata")

MB_URL = os.environ.get("TONEARM_MB_URL", "https://musicbrainz.org/ws/2")
CAA_URL = os.environ.get("TONEARM_CAA_URL", "https://coverartarchive.org")
DISCOGS_URL = os.environ.get("TONEARM_DISCOGS_URL", "https://api.discogs.com")
ACOUSTID_URL = os.environ.get("TONEARM_ACOUSTID_URL", "https://api.acoustid.org/v2")
FETCHED_ART = config.DATA_DIR / "fetched_art"


# ---------------------------------------------------------------- settings
class Settings:
    """Tokens and contact details, kept in the data folder (not in tonearm.conf,
    so they can be set from the web app). Environment variables win."""
    KEYS = {"discogs_token": "TONEARM_DISCOGS_TOKEN", "acoustid_key": "TONEARM_ACOUSTID_KEY",
            "contact": "TONEARM_CONTACT"}

    def __init__(self, path: Path = config.SETTINGS_PATH):
        self.path = path

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except Exception:
            return {}

    def get(self, key: str) -> str:
        return os.environ.get(self.KEYS[key]) or self._load().get(key) or ""

    def public(self) -> dict:
        """For the web app: which keys are set, never the secrets themselves."""
        d = {k: bool(self.get(k)) for k in ("discogs_token", "acoustid_key")}
        d["contact"] = self.get("contact")
        d["fingerprinting"] = fingerprint_tool() is not None
        return d

    def update(self, data: dict):
        cur = self._load()
        for k in self.KEYS:
            if k in data:
                v = (data[k] or "").strip()
                if v:
                    cur[k] = v
                else:
                    cur.pop(k, None)
        self.path.write_text(json.dumps(cur, indent=1))
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass


settings = Settings()


# ---------------------------------------------------------------- http
class _Limiter:
    def __init__(self, min_interval: float):
        self.min_interval = min_interval
        self.last = 0.0
        self.lock = asyncio.Lock()

    async def wait(self):
        async with self.lock:
            delay = self.last + self.min_interval - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self.last = time.monotonic()


_limits = {"mb": _Limiter(1.05), "caa": _Limiter(0.3), "discogs": _Limiter(1.1), "acoustid": _Limiter(0.34)}
_cache: dict[str, tuple[float, object]] = {}
CACHE_TTL = 24 * 3600
_session: aiohttp.ClientSession | None = None


class LookupError_(Exception):
    pass


def _ua() -> str:
    contact = settings.get("contact") or "self-hosted; contact not set"
    return f"Tonearm/1.0 ( {contact} )"


async def _get(service: str, url: str, params: dict | None = None, headers: dict | None = None,
               data: dict | None = None, raw: bool = False):
    global _session
    key = f"{url}?{json.dumps(params, sort_keys=True)}{json.dumps(data, sort_keys=True) if data else ''}"
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL and not raw:
        return hit[1]
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
    h = {"User-Agent": _ua(), "Accept": "application/json"}
    h.update(headers or {})
    for attempt in range(3):
        await _limits[service].wait()
        try:
            method = _session.post if data is not None else _session.get
            async with method(url, params=params, headers=h, data=data) as r:
                if r.status in (429, 503) and attempt < 2:      # rate limited: back off and retry
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                if r.status == 404:
                    return None
                if r.status == 401:
                    raise LookupError_(f"{service}: the token or key was rejected")
                if r.status >= 400:
                    raise LookupError_(f"{service} returned HTTP {r.status}")
                body = await r.read() if raw else await r.json(content_type=None)
        except aiohttp.ClientError as e:
            if attempt < 2:
                await asyncio.sleep(1)
                continue
            raise LookupError_(f"couldn't reach {service}: {e}")
        if not raw:
            _cache[key] = (time.time(), body)
        return body
    raise LookupError_(f"{service} is busy; try again in a minute")


# ---------------------------------------------------------------- helpers
def _norm(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", s)


def _secs(d) -> float | None:
    """'3:52' or '1:02:03' -> seconds."""
    if not d:
        return None
    try:
        parts = [float(p) for p in str(d).strip().split(":")]
    except ValueError:
        return None
    s = 0.0
    for p in parts:
        s = s * 60 + p
    return s


FORMAT_MEDIA = [  # source-medium names Tonearm uses, from release format names
    (r"reel|open reel|tape.*ips", "Reel-to-reel"),
    (r"cassette", "Cassette"), (r"\bdat\b", "DAT"), (r"minidisc", "MiniDisc"),
    (r"shellac|78 ?rpm", "Shellac"), (r"vinyl|\blp\b|7\"|10\"|12\"", "Vinyl"),
    (r"sacd|hybrid", "SACD"), (r"dvd-?a", "DVD-Audio"), (r"blu-?ray", "Blu-ray"),
    (r"\bcd\b|cdr|shm-cd|blu-spec|hdcd|xrcd", "CD"), (r"file|digital|flac|dsd|wav", "Digital"),
]


def media_from_formats(names: list[str]) -> str | None:
    text = " ".join(names).lower()
    for rx, m in FORMAT_MEDIA:
        if re.search(rx, text):
            return m
    return None


# ---------------------------------------------------------------- MusicBrainz
def _mb_candidate(r: dict) -> dict:
    li = (r.get("label-info") or [{}])[0] or {}
    media = r.get("media") or []
    fmt = ", ".join(sorted({m.get("format") or "" for m in media} - {""}))
    return {
        "source": "musicbrainz", "id": r["id"],
        "title": r.get("title"),
        "artist": "".join(a.get("name", "") + a.get("joinphrase", "") for a in r.get("artist-credit") or []),
        "year": (r.get("date") or "")[:4] or None, "country": r.get("country"),
        "label": (li.get("label") or {}).get("name"), "catno": li.get("catalog-number"),
        "barcode": r.get("barcode") or None, "format": fmt or None,
        "tracks": r.get("track-count") or sum(m.get("track-count", 0) for m in media) or None,
        "url": f"https://musicbrainz.org/release/{r['id']}",
        "group": (r.get("release-group") or {}).get("id"), "thumb": None,
    }


async def mb_search(q: dict) -> list[dict]:
    parts = []
    if q.get("barcode"):
        parts.append(f'barcode:{q["barcode"]}')
    elif q.get("catno"):
        parts.append(f'catno:"{q["catno"]}"')
    else:
        if q.get("title"):
            parts.append(f'release:"{q["title"]}"')
        if q.get("artist"):
            parts.append(f'artist:"{q["artist"]}"')
    if not parts:
        return []
    data = await _get("mb", f"{MB_URL}/release", {"query": " AND ".join(parts), "fmt": "json", "limit": 15})
    return [_mb_candidate(r) for r in (data or {}).get("releases", [])]


async def mb_release(rid: str) -> dict | None:
    r = await _get("mb", f"{MB_URL}/release/{rid}",
                   {"inc": "labels+recordings+media+artist-credits+release-groups+artist-rels", "fmt": "json"})
    if not r:
        return None
    c = _mb_candidate(r)
    credits = [{"role": rel.get("type", "").replace("-", " ").title(), "name": (rel.get("artist") or {}).get("name"),
                "tracks": ""} for rel in r.get("relations") or [] if rel.get("artist")]
    tracklist = []
    for m in r.get("media") or []:
        for t in m.get("tracks") or []:
            ms = t.get("length") or (t.get("recording") or {}).get("length")
            tracklist.append({"position": f"{m.get('position', 1)}-{t.get('number') or t.get('position')}",
                              "title": t.get("title"), "duration": round(ms / 1000, 1) if ms else None})
    out = dict(c, labels=[{"name": (li.get("label") or {}).get("name"), "catno": li.get("catalog-number")}
                          for li in r.get("label-info") or []],
               released=r.get("date"), formats=[m.get("format") for m in r.get("media") or [] if m.get("format")],
               matrix=[], companies=[], credits=credits, notes=r.get("annotation") or None,
               tracklist=tracklist, release_group=(r.get("release-group") or {}).get("id"),
               first_release=(r.get("release-group") or {}).get("first-release-date"), images=[])
    if (r.get("cover-art-archive") or {}).get("count"):
        caa = await _get("caa", f"{CAA_URL}/release/{rid}")
        for img in (caa or {}).get("images", []):
            th = img.get("thumbnails") or {}
            out["images"].append({"type": ", ".join(img.get("types") or []) or "Image",
                                  "url": th.get("1200") or img.get("image"), "full": img.get("image"),
                                  "thumb": th.get("250") or th.get("small") or img.get("image")})
    return out


# ---------------------------------------------------------------- Discogs
def _discogs_headers() -> dict:
    tok = settings.get("discogs_token")
    return {"Authorization": f"Discogs token={tok}"} if tok else {}


def _dg_candidate(r: dict) -> dict:
    artist, _, title = (r.get("title") or "").partition(" - ")
    labels = r.get("label") or []
    return {
        "source": "discogs", "id": str(r["id"]), "title": title or r.get("title"), "artist": artist if title else None,
        "year": r.get("year") or None, "country": r.get("country"), "label": labels[0] if labels else None,
        "catno": r.get("catno") or None, "barcode": (r.get("barcode") or [None])[0],
        "format": ", ".join(r.get("format") or []) or None, "tracks": None,
        "url": "https://www.discogs.com" + r["uri"] if str(r.get("uri", "")).startswith("/") else r.get("uri"),
        "group": f"dm:{r['master_id']}" if r.get("master_id") else None, "thumb": r.get("thumb"),
    }


async def discogs_search(q: dict) -> list[dict]:
    if not settings.get("discogs_token"):
        raise LookupError_("Discogs search needs a personal access token (Settings → Metadata sources)")
    params = {"type": "release", "per_page": 15}
    if q.get("barcode"):
        params["barcode"] = q["barcode"]
    elif q.get("catno"):
        params["catno"] = q["catno"]
    else:
        if q.get("title"):
            params["release_title"] = q["title"]
        if q.get("artist"):
            params["artist"] = q["artist"]
    if len(params) == 2:
        return []
    data = await _get("discogs", f"{DISCOGS_URL}/database/search", params, _discogs_headers())
    return [_dg_candidate(r) for r in (data or {}).get("results", []) if r.get("type", "release") == "release"]


async def discogs_release(rid: str) -> dict | None:
    r = await _get("discogs", f"{DISCOGS_URL}/releases/{rid}", None, _discogs_headers())
    if not r:
        return None
    fmts = []
    for f in r.get("formats") or []:
        desc = ", ".join(f.get("descriptions") or [])
        fmts.append(" ".join(x for x in (f.get("qty") and f["qty"] != "1" and f"{f['qty']}×", f.get("name"),
                                         f"({desc})" if desc else "", f.get("text") or "") if x))
    labels = [{"name": l.get("name"), "catno": l.get("catno")} for l in r.get("labels") or []]
    ident = r.get("identifiers") or []
    return {
        "source": "discogs", "id": str(r["id"]), "title": (r.get("title") or "").strip(),
        "artist": "".join((a.get("anv") or a.get("name", "")) + (f" {a['join']} " if a.get("join") else "")
                          for a in r.get("artists") or []).strip(),
        "year": str(r["year"]) if r.get("year") else None, "released": r.get("released"),
        "country": r.get("country"), "label": labels[0]["name"] if labels else None,
        "catno": labels[0]["catno"] if labels else None,
        "barcode": next((i.get("value") for i in ident if i.get("type") == "Barcode"), None),
        "format": "; ".join(fmts), "formats": [f.get("name") for f in r.get("formats") or []] +
        [d for f in r.get("formats") or [] for d in f.get("descriptions") or []],
        "labels": labels,
        "matrix": [(f"{i['description']}: " if i.get("description") else "") + i.get("value", "")
                   for i in ident if i.get("type") == "Matrix / Runout"],
        "companies": [{"role": c.get("entity_type_name"), "name": c.get("name")} for c in r.get("companies") or []],
        "credits": [{"role": a.get("role"), "name": a.get("name"), "tracks": a.get("tracks") or ""}
                    for a in r.get("extraartists") or []],
        "notes": (r.get("notes") or "").strip() or None,
        "tracklist": [{"position": t.get("position"), "title": (t.get("title") or "").strip(),
                       "duration": _secs(t.get("duration"))} for t in r.get("tracklist") or []
                      if t.get("type_", "track") == "track"],
        "url": r.get("uri") or f"https://www.discogs.com/release/{r['id']}",
        "group": f"dm:{r['master_id']}" if r.get("master_id") else None,
        "release_group": None, "master_id": r.get("master_id"),
        "images": [{"type": "Front" if i.get("type") == "primary" else "Other", "url": i.get("uri"),
                    "full": i.get("uri"), "thumb": i.get("uri150") or i.get("uri"),
                    "w": i.get("width"), "h": i.get("height")} for i in r.get("images") or []],
        "tracks": len([t for t in r.get("tracklist") or [] if t.get("type_", "track") == "track"]),
    }


# ---------------------------------------------------------------- AcoustID
def fingerprint_tool() -> str | None:
    """'ffmpeg' when ffmpeg was built with Chromaprint, else an fpcalc binary, else None."""
    try:
        out = subprocess.run([config.FFMPEG, "-hide_banner", "-muxers"], capture_output=True, text=True, timeout=10)
        if re.search(r"\bchromaprint\b", out.stdout):
            return "ffmpeg"
    except Exception:
        pass
    import shutil
    fp = os.environ.get("TONEARM_FPCALC") or shutil.which("fpcalc")
    return fp


def fingerprint(path: str, skip: float = 0.0) -> tuple[int, str]:
    """(duration in seconds, compressed base64 Chromaprint fingerprint), as AcoustID expects."""
    tool = fingerprint_tool()
    if not tool:
        raise LookupError_("audio fingerprinting needs Chromaprint (install fpcalc, or an ffmpeg built with it)")
    if tool == "ffmpeg":
        from mutagen import File as MF
        f = MF(path)
        length = int(round(getattr(f.info, "length", 0))) if f else 0
        seek = ["-ss", f"{skip:.2f}"] if skip > 2 else []   # skip tape leader / long silence
        proc = subprocess.run([config.FFMPEG, "-nostdin", "-v", "error", *seek, "-i", path, "-t", "120", "-ac", "2",
                               "-ar", "44100", "-f", "chromaprint", "-fp_format", "base64", "-"],
                              capture_output=True, timeout=300)
        if proc.returncode != 0:
            raise LookupError_("fingerprinting failed: " + proc.stderr.decode(errors="ignore")[-200:])
        return length, proc.stdout.decode().strip()
    proc = subprocess.run([tool, "-json", path], capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise LookupError_("fpcalc failed: " + proc.stderr[-200:])
    d = json.loads(proc.stdout)
    return int(round(d["duration"])), d["fingerprint"]


async def acoustid_identify(paths: list[str], skips: list[float] | None = None) -> list[dict]:
    """Identify a release from the audio of up to 3 tracks. Returns MusicBrainz
    release candidates, best first, with how many of the tracks matched each."""
    key = settings.get("acoustid_key")
    if not key:
        raise LookupError_("identifying by audio needs a free AcoustID application key (Settings → Metadata sources)")
    votes: dict[str, dict] = {}
    skips = skips or [0.0] * len(paths)
    for p, sk in list(zip(paths, skips))[:3]:
        dur, fp = await asyncio.to_thread(fingerprint, p, sk)
        data = await _get("acoustid", f"{ACOUSTID_URL}/lookup", data={
            "client": key, "duration": str(dur), "fingerprint": fp, "meta": "recordings releases releasegroups"})
        if not data or data.get("status") != "ok":
            continue
        for res in data.get("results", []):
            score = float(res.get("score") or 0)
            for rec in res.get("recordings") or []:
                rels = list(rec.get("releases") or [])
                for rg in rec.get("releasegroups") or []:
                    for rel in rg.get("releases") or []:
                        rels.append(dict(rel, _rg=rg.get("id")))
                for rel in rels:
                    v = votes.setdefault(rel["id"], {"score": 0.0, "hits": 0, "rel": rel})
                    v["score"] += score
                    v["hits"] += 1
    out = []
    for rid, v in sorted(votes.items(), key=lambda kv: -kv[1]["score"]):
        rel = v["rel"]
        date = rel.get("date") or {}
        out.append({"source": "musicbrainz", "id": rid, "title": rel.get("title"), "artist": None,
                    "year": str(date.get("year")) if date.get("year") else None, "country": rel.get("country"),
                    "label": None, "catno": None, "barcode": None, "format": None,
                    "tracks": rel.get("track_count"), "url": f"https://musicbrainz.org/release/{rid}",
                    "group": rel.get("_rg"), "thumb": None, "audio_matches": v["hits"],
                    "score": round(min(100, 60 + 40 * v["score"] / max(1, len(paths))))})
    return out[:15]


# ---------------------------------------------------------------- matching & suggestions
def score_candidate(c: dict, album: dict) -> int:
    """0-100: how well a release fits what's in the files and provenance."""
    s = 40
    if c.get("catno") and album.get("catalog") and _norm(c["catno"]) == _norm(album["catalog"]):
        s += 30
    if c.get("barcode") and album.get("barcode") and _norm(c["barcode"]) == _norm(album["barcode"]):
        s += 30
    if c.get("tracks") and album.get("track_count") and c["tracks"] == album["track_count"]:
        s += 8
    if c.get("year") and album.get("year") and str(c["year"])[:4] == str(album["year"]):
        s += 8
    m = media_from_formats([c.get("format") or ""])
    src = (album.get("source_media") or "").split(" → ")[-1]
    if m and src:
        s += 10 if m == src else -10
    if _norm(c.get("title")) and _norm(c.get("title")) == _norm(album.get("work_title") or album.get("title")):
        s += 6
    return max(0, min(100, s))


async def search(album: dict, q: dict, sources: list[str]) -> dict:
    """Search the chosen services. Each failure is reported per source, not fatal."""
    results, errors = [], {}
    tasks = {}
    if "musicbrainz" in sources:
        tasks["musicbrainz"] = mb_search(q)
    if "discogs" in sources:
        tasks["discogs"] = discogs_search(q)
    fallback = {"title": q.get("title"), "artist": q.get("artist")}
    retry = {"musicbrainz": mb_search, "discogs": discogs_search}
    for name, coro in tasks.items():
        try:
            found = await coro
            # catalog numbers like HDTT4061 or a private barcode often aren't listed: try title + artist
            if not found and (q.get("catno") or q.get("barcode")) and fallback["title"]:
                found = await retry[name](fallback)
                for c in found:
                    c["by_title"] = True
            results += found
        except LookupError_ as e:
            errors[name] = str(e)
        except Exception as e:
            log.exception("%s search failed", name)
            errors[name] = f"{name} lookup failed: {e}"
    for c in results:
        c["score"] = score_candidate(c, album)
    results.sort(key=lambda c: -c["score"])
    return {"results": results, "errors": errors}


async def details(source: str, rid: str) -> dict | None:
    if source == "musicbrainz":
        return await mb_release(rid)
    if source == "discogs":
        return await discogs_release(rid)
    raise LookupError_(f"unknown source {source}")


def _role(credits, *needles) -> str | None:
    names = [c["name"] for c in credits if c.get("name") and any(n in (c.get("role") or "").lower() for n in needles)]
    return ", ".join(dict.fromkeys(names)) or None


COUNTRIES = {"JP": "Japan", "US": "US", "GB": "UK", "UK": "UK", "DE": "Germany", "FR": "France", "IT": "Italy",
             "NL": "Netherlands", "ES": "Spain", "CA": "Canada", "AU": "Australia", "SE": "Sweden", "XE": "Europe",
             "XW": "Worldwide", "DK": "Denmark", "NO": "Norway", "BR": "Brazil", "KR": "South Korea"}


def suggestions(rel: dict, cur: dict) -> list[dict]:
    """Field-by-field proposals for the provenance record, with current values."""
    companies = rel.get("companies") or []
    credits = rel.get("credits") or []

    def comp(*needles):
        names = [c["name"] for c in companies if any(n in (c.get("role") or "").lower() for n in needles)]
        return ", ".join(dict.fromkeys(names)) or None

    mastering_notes = "; ".join(x for x in (
        comp("mastered at") and f"Mastered at {comp('mastered at')}",
        comp("lacquer cut at") and f"Lacquer cut at {comp('lacquer cut at')}",
        _role(credits, "lacquer cut by") and f"Lacquer cut by {_role(credits, 'lacquer cut by')}",
        comp("remastered at") and f"Remastered at {comp('remastered at')}",
    ) if x) or None
    year = (rel.get("released") or rel.get("year") or "")[:4] or None
    proposed = [
        ("source_media", "Source medium", media_from_formats(rel.get("formats") or [rel.get("format") or ""])),
        ("pressing.label", "Label", rel.get("label")),
        ("pressing.catalog", "Catalog number", rel.get("catno")),
        ("pressing.country", "Country", COUNTRIES.get(rel.get("country") or "", rel.get("country"))),
        ("pressing.year", "Release year", year),
        ("pressing.matrix", "Matrix / runout", " / ".join(rel.get("matrix") or []) or None),
        ("pressing.plant", "Pressed / manufactured by", comp("pressed by", "manufactured by", "made by")),
        ("mastering.engineer", "Mastering engineer", _role(credits, "mastered by", "remastered by", "mastering")),
        ("mastering.notes", "Mastering notes", mastering_notes),
        ("notes", "Release notes", (rel.get("notes") or "")[:800] or None),
        ("reference", "Reference link", rel.get("url")),
    ]
    out = []
    for field, label, value in proposed:
        if not value:
            continue
        group, _, key = field.partition(".")
        current = (cur.get(group) or {}).get(key) if key else cur.get(group)
        cur_cmp = COUNTRIES.get(current, current) if field == "pressing.country" else current
        out.append({"field": field, "label": label, "suggested": str(value),
                    "current": current, "same": _norm(cur_cmp) == _norm(value)})
    return out


def timing_comparison(rel: dict, tracks: list[dict]) -> list[dict]:
    """Printed track timings next to the files' measured music length."""
    rows = []
    by_title = {_norm(t["title"]): t for t in tracks}
    for i, tl in enumerate(rel.get("tracklist") or []):
        t = by_title.get(_norm(tl["title"])) or (tracks[i] if i < len(tracks) and not by_title else None)
        music = None
        if t and t.get("lead_in") is not None:
            music = round(t["duration"] - (t.get("lead_in") or 0) - (t.get("tail") or 0), 1)
        rows.append({"position": tl.get("position"), "title": tl.get("title"), "printed": tl.get("duration"),
                     "file": round(t["duration"], 1) if t else None, "music": music,
                     "track_id": t["id"] if t else None})
    return rows


async def fetch_image(album_id: str, url: str, label: str) -> Path:
    """Download a cover image into Tonearm's data folder (never the music folder)."""
    data = await _get("discogs" if "discogs" in url else "caa", url, raw=True)
    if not data:
        raise LookupError_("image not found")
    d = FETCHED_ART / album_id
    d.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9 _-]+", "", label).strip() or "image"
    n = len(list(d.glob("*.jpg"))) + 1
    p = d / f"{n:02} {safe}.jpg"
    p.write_bytes(data)
    return p
