"""Music library: scanning, versions, provenance, artwork, browsing and search.

Identity model (built for curators):
  * track    - one audio file
  * album    - one *version* (a release/rip). Built from tags, not folders:
               pieces scattered across folders merge when they fit together,
               while two complete rips of the same title stay separate.
  * work     - the record itself; all versions of it. Grouped by MusicBrainz
               release-group id when tagged, otherwise by artist + title with
               edition noise ("Remastered 2011", "[24-96]", "SACD") stripped.
Curator data (notes, lineage, preferred version) lives in its own table and is
never written to the music files.
"""
from __future__ import annotations

import functools
import hashlib
import io
import logging
import os
import re
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path

import mutagen
import numpy as np
from PIL import Image

# Artwork comes from the user's own folders, and archival scans can be huge
# (600 dpi sleeve scans exceed 100 megapixels). Allow up to 400 MP instead of
# Pillow's default ~89 MP, which warns and then refuses at twice that.
Image.MAX_IMAGE_PIXELS = 400_000_000


def open_scaled(data: bytes, max_side: int) -> "Image.Image":
    """Open an image for resizing. JPEGs are decoded at a reduced scale directly
    (much faster and lighter on memory for huge scans)."""
    img = Image.open(io.BytesIO(data))
    if img.format == "JPEG":
        img.draft("RGB", (max_side, max_side))
    return img.convert("RGB")

from . import config, cue

log = logging.getLogger("tonearm.library")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    mtime REAL, size INTEGER,
    title TEXT, artist TEXT, album_artist TEXT, album TEXT, album_id TEXT,
    track_no INTEGER, disc_no INTEGER, year INTEGER, original_year INTEGER,
    genre TEXT, composer TEXT,
    label TEXT, catalog TEXT, barcode TEXT, media TEXT, country TEXT,
    edition TEXT, mb_album_id TEXT, mb_rg_id TEXT,
    duration REAL,
    codec TEXT, sample_rate INTEGER, bit_depth INTEGER, channels INTEGER,
    is_dsd INTEGER DEFAULT 0, bitrate INTEGER, md5 TEXT,
    mastered_by TEXT, chunk TEXT,
    cue_start INTEGER, cue_end INTEGER, cue_sig TEXT    -- a track inside a bigger file, in samples (server/cue.py)
);
CREATE INDEX IF NOT EXISTS tracks_album ON tracks(album_id);
CREATE TABLE IF NOT EXISTS albums (
    id TEXT PRIMARY KEY, work_id TEXT,
    title TEXT, album_artist TEXT, year INTEGER, original_year INTEGER,
    genre TEXT, label TEXT, catalog TEXT, barcode TEXT, media TEXT,
    country TEXT, edition TEXT, mb_album_id TEXT, folder TEXT, folders TEXT,
    has_art INTEGER DEFAULT 0, art_key TEXT, added REAL, best_format TEXT,
    track_count INTEGER, duration REAL, dr INTEGER,
    source_media TEXT, mastered_by TEXT, sidecars INTEGER DEFAULT 0, art_v INTEGER DEFAULT 0,
    artist_key TEXT                 -- album artist with spelling differences removed (& / and / The)
);
CREATE TABLE IF NOT EXISTS art (
    album_id TEXT PRIMARY KEY,
    chosen TEXT,                    -- source picked by the user, NULL = automatic
    source TEXT, sig TEXT, version INTEGER,
    fsig TEXT, sidecars INTEGER     -- folder mtimes when last listed; cached sidecar count
);
CREATE INDEX IF NOT EXISTS albums_work ON albums(work_id);
CREATE TABLE IF NOT EXISTS analysis (
    track_id INTEGER PRIMARY KEY, mtime REAL,
    peaks BLOB, dr INTEGER, peak_db REAL, rms_db REAL,
    env BLOB,                       -- loudness envelope (analysis.ENV_RATE per second) for alignment
    lead_in REAL, tail REAL,        -- seconds of near-silence before/after the music
    tune_cents REAL, tune_conf REAL -- offset from A=440 and how confident that is
);
CREATE TABLE IF NOT EXISTS plays (
    track_id INTEGER, album_id TEXT, zone TEXT, at REAL
);
CREATE INDEX IF NOT EXISTS plays_at ON plays(at);
CREATE TABLE IF NOT EXISTS curation (
    album_id TEXT PRIMARY KEY,
    data TEXT,                      -- JSON provenance record, see CURATION_FIELDS
    preferred INTEGER DEFAULT 0, rating INTEGER, updated REAL
);
"""

SCHEMA_VERSION = 3
COVER_NAMES = ["cover", "folder", "front", "album", "albumart"]
DISC_DIR = re.compile(r"^(cd|disc|disk|side|lp|sacd)[\s_-]*\w{0,3}$", re.I)

# Words that mark an edition/version rather than the work's title
_EDITION_WORDS = (
    r"remaster(ed)?|re-?master|deluxe|expanded|anniversary|edition|reissue|"
    r"mono|stereo|mix|sacd|sa-cd|dsd\d*|hdcd|shm|blu-?spec|mfsl|mofi|"
    r"original master|half[- ]speed|vinyl|lp|rip|cd|hi-?res|24[ -/]?bit|"
    r"\d{2,3}[ -/]\d{2,3}(\.\d)?|\d{2}bit|khz|flac|japan(ese)?|import|bonus|"
    r"special|collector'?s|limited|legacy|super|definitive|complete|"
    r"mm ?\d\d|music matters|tone ?poet|classic vinyl|rvg|analogue productions|"
    r"xrcd\d*|uhqcd|k2(hd)?|esoteric|audiophile|\d\d ?rpm"
)
_BRACKETED = re.compile(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]")
# Short all-caps codes in brackets are how collectors have long marked variants:
# (MM33), [DCC], (OJC), (UHQR), (AP 45), (2xHD), [JP], (MFSL UDCD 550)
_VARIANT_CODE = re.compile(r"(?=[^a-z]*[A-Z0-9])[A-Z0-9][A-Z0-9 .+&/#_\-]{0,17}|\d+x[A-Za-z]{2,4}")
_ROMAN = re.compile(r"[IVXLC]+")
_EDITION_RE = re.compile(_EDITION_WORDS, re.I)


@functools.lru_cache(maxsize=500_000)
def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    s = s.lower().replace("&", " and ").replace("+", " and ")
    s = re.sub(r"^the\s+", "", s)
    return re.sub(r"[^a-z0-9]+", "", s)


@functools.lru_cache(maxsize=500_000)
def split_edition(title: str) -> tuple[str, str | None]:
    """'Kind of Blue (2008 Remaster) [24-96]' -> ('Kind of Blue', '2008 Remaster · 24-96')."""
    editions = []

    def repl(m):
        inner = m.group(1).strip()
        if _EDITION_RE.search(inner) or re.fullmatch(r"\d{4}", inner) or \
                (_VARIANT_CODE.fullmatch(inner) and not _ROMAN.fullmatch(inner)):
            editions.append(inner)
            return ""
        return m.group(0)

    base = _BRACKETED.sub(repl, title or "")
    # trailing " - 2011 Remaster" style
    m = re.search(r"\s+[-–]\s+([^-–]+)$", base)
    if m and _EDITION_RE.search(m.group(1)):
        editions.append(m.group(1).strip())
        base = base[: m.start()]
    base = re.sub(r"\s{2,}", " ", base).strip(" -–")
    return (base or title), (", ".join(editions) or None)


_TAKE = re.compile(r"\b(alt(ernate)?|take|version|mono|stereo|live|edit|mix|demo|instrumental|bonus)\b", re.I)


def work_title(versions: list[dict]) -> str:
    """The name to show for a work whose versions are titled differently. A
    self-titled reissue ('Art Blakey and the Jazz Messengers') loses to the name
    the album is known by ('Moanin''); otherwise the most common title wins."""
    from collections import Counter
    titles = [(split_edition(v["title"])[0], v.get("album_artist") or "") for v in versions]
    named = [t for t, a in titles if _norm(t) != _norm(a)] or [t for t, _ in titles]
    return Counter(named).most_common(1)[0][0] if named else ""


@functools.lru_cache(maxsize=500_000)
def _song_key(title: str) -> str | None:
    """A track title for tracklist matching. Remaster notes are dropped; alternate
    takes and other distinct recordings are kept apart from the master take."""
    base, ed = split_edition(title or "")
    if ed and _TAKE.search(ed):
        return None          # 'Moanin' (Alternate Take)': a bonus, not part of the tracklist
    return _norm(base) or None


# ---------------- provenance detection ----------------
SOURCE_MEDIA = ["CD", "SACD", "DVD-Audio", "Blu-ray", "Vinyl", "Shellac", "Cassette",
                "Reel-to-reel", "DAT", "MiniDisc", "Digital"]
_MEDIA_PATTERNS = [
    ("Reel-to-reel", r"\b(reel[- ]?to[- ]?reel|r2r|rtr|open[- ]reel|reel|\d+(\.\d+)? ?ips|master ?tape)\b"),
    ("Shellac", r"\b(shellac|78 ?rpm)\b"),
    ("Vinyl", r"\b(vinyl|lp|needle ?drop|needledrop|12\"|7\"|45 ?rpm|33 ?(1/3)? ?rpm|turntable|pressing)\b"),
    ("Cassette", r"\b(cassette|mc|tape|chrome|type ?ii|nakamichi)\b"),
    ("SACD", r"\b(sacd|sa-cd|super audio)\b"),
    ("DVD-Audio", r"\b(dvd-?a|dvd-?audio)\b"),
    ("Blu-ray", r"\b(blu-?ray|bd-?a|pure audio)\b"),
    ("DAT", r"\b(dat)\b"),
    ("MiniDisc", r"\b(minidisc|mini-disc|md)\b"),
    ("CD", r"\b(cd|cds|compact disc|redbook|red book|eac|xld|cdda)\b"),
    ("Digital", r"\b(web|digital media|download|qobuz|tidal|hdtracks|bandcamp|itunes|7digital|prestomusic|nativedsd)\b"),
]
_MEDIA_RES = [(m, re.compile(p, re.I)) for m, p in _MEDIA_PATTERNS]
SIDECAR_EXTS = {".txt", ".nfo", ".log", ".md", ".cue", ".accurip", ".ffp", ".md5", ".sfv", ".json"}
RIP_LOG_SIGS = ("Exact Audio Copy", "X Lossless Decoder", "dBpoweramp", "CUERipper",
                "whipper", "EZ CD Audio Converter", "morituri")


# Labels whose releases are, by definition, transfers from a particular medium.
# Their name in the label/publisher tag or folder implies the source.
TRANSFER_LABELS = [
    (re.compile(r"\bHDTT\b|high definition tape transfers", re.I), "Reel-to-reel"),
    (re.compile(r"\btape project\b", re.I), "Reel-to-reel"),
]


# Audiophile reissue series: (pattern, name shown as the edition, medium it implies).
# A rip of a Music Matters 33 is a vinyl rip, whatever the files are.
REISSUE_SERIES = [
    (re.compile(r"\bmm ?33\b|music matters\D{0,8}33", re.I), "Music Matters 33", "Vinyl"),
    (re.compile(r"\bmm ?45\b|music matters\D{0,8}45", re.I), "Music Matters 45", "Vinyl"),
    (re.compile(r"\bmusic matters\b", re.I), "Music Matters", "Vinyl"),
    (re.compile(r"\btone ?poet\b", re.I), "Tone Poet", "Vinyl"),
    (re.compile(r"\bclassic vinyl\b|blue note 80\b", re.I), "Blue Note Classic Vinyl", "Vinyl"),
    (re.compile(r"\bap ?45\b|analogue productions\D{0,6}45", re.I), "Analogue Productions 45", "Vinyl"),
    (re.compile(r"\banalogue productions\b", re.I), "Analogue Productions", None),
    (re.compile(r"\bmfsl\b|\bmofi\b|mobile fidelity", re.I), "Mobile Fidelity", None),
    (re.compile(r"\brvg\b|rudy van gelder", re.I), "RVG Edition", None),
    (re.compile(r"\bxrcd\d*\b", re.I), "XRCD", "CD"),
    (re.compile(r"\besoteric\b", re.I), "Esoteric", "SACD"),
    (re.compile(r"\buhqr\b", re.I), "UHQR", "Vinyl"),
    (re.compile(r"\bdcc\b|dcc compact classics", re.I), "DCC Compact Classics", None),
    (re.compile(r"\bojc\b|original jazz classics", re.I), "Original Jazz Classics", None),
    (re.compile(r"\baudio fidelity\b", re.I), "Audio Fidelity", None),
    (re.compile(r"\bspeakers corner\b", re.I), "Speakers Corner", "Vinyl"),
    (re.compile(r"\bpure pleasure\b", re.I), "Pure Pleasure", "Vinyl"),
    (re.compile(r"\bacoustic sounds\b", re.I), "Acoustic Sounds Series", "Vinyl"),
    (re.compile(r"\b(org|original recordings group)\b", re.I), "Original Recordings Group", "Vinyl"),
    (re.compile(r"\bimpex\b", re.I), "Impex", None),
    (re.compile(r"\b2xhd\b", re.I), "2xHD", None),
]


def reissue_series(texts: list[str]) -> tuple[str, str | None] | None:
    for rx, name, medium in REISSUE_SERIES:
        if any(rx.search(t or "") for t in texts):
            return name, medium
    return None


def label_media(texts: list[str]) -> str | None:
    for rx, medium in TRANSFER_LABELS:
        if any(rx.search(t or "") for t in texts):
            return medium
    return None


def detect_media(texts: list[str]) -> list[str]:
    """Media mentioned across tags/folder names, in order of first mention.

    Order of mention is kept because lineage is usually written outward,
    e.g. 'Vinyl rip transferred from cassette' or 'LP > Tape > 24-96'.
    """
    found: list[tuple[int, int, str]] = []
    for ti, text in enumerate(texts):
        if not text:
            continue
        for m, rx in _MEDIA_RES:
            hit = rx.search(text)
            if hit:
                found.append((ti, hit.start(), m))
    out: list[str] = []
    for _, _, m in sorted(found):
        if m not in out:
            out.append(m)
    # 'tape' alongside reel-to-reel means the reel, not a cassette
    if "Reel-to-reel" in out and "Cassette" in out:
        out.remove("Cassette")
    # Copy media are later generations than the source they were dubbed from:
    # 'cassette dub of LP' is Vinyl -> Cassette. Stable sort keeps mention order otherwise.
    copies = {"Cassette", "DAT", "MiniDisc"}
    out.sort(key=lambda m: m in copies)
    return out


def read_sidecars(folders: list[str], limit: int = 120_000) -> list[dict]:
    out = []
    for folder in folders:
        try:
            entries = sorted(Path(folder).iterdir())
        except OSError:
            continue
        for p in entries:
            if p.suffix.lower() not in SIDECAR_EXTS or not p.is_file():
                continue
            try:
                raw = p.read_bytes()[:limit]
            except OSError:
                continue
            text = None
            for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
                try:
                    text = raw.decode(enc)
                    if enc == "utf-16" and not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                        raise UnicodeError
                    break
                except UnicodeError:
                    continue
            kind = "rip log" if p.suffix.lower() == ".log" and text and any(
                s in text for s in RIP_LOG_SIGS) else {
                ".cue": "cue sheet", ".ffp": "FLAC fingerprints", ".md5": "checksums",
                ".sfv": "checksums", ".accurip": "AccurateRip"}.get(p.suffix.lower(), "notes")
            out.append({"name": p.name, "folder": folder, "kind": kind,
                        "size": p.stat().st_size, "text": text})
    return out


CURATION_FIELDS = {
    # what the files were made from, and how
    "source_media": None,       # one of SOURCE_MEDIA (the medium played back for this transfer)
    "lineage": [],              # ordered generations: [{"medium","equipment","notes"}]
    "mastering": {"engineer": None, "year": None, "notes": None},
    "pressing": {"label": None, "catalog": None, "country": None, "year": None,
                 "matrix": None, "plant": None, "notes": None},
    "transfer": {"by": None, "date": None, "playback": None, "adc": None,
                 "software": None, "processing": None, "untouched": None},
    "notes": None,
    "reference": None,          # URL of the seller/label page, discogs entry, forum thread...
    "links": {},                # matched releases: musicbrainz_release(_group), discogs_release, discogs_master
}


def _merge(base, data):
    if isinstance(base, dict) and isinstance(data, dict):
        return {k: _merge(base.get(k), data[k]) if k in data else base.get(k)
                for k in set(base) | set(data)}
    return data if data is not None else base


def work_key(album_artist: str, album: str, mb_rg_id: str | None) -> str:
    if mb_rg_id:
        return "mb:" + mb_rg_id
    base, _ = split_edition(album)
    return hashlib.sha1(f"{_norm(album_artist)}|{_norm(base)}".encode()).hexdigest()[:16]


@functools.lru_cache(maxsize=400_000)
def _folder_str(path: str) -> str:
    """album_folder() for a path string, without pathlib (the rebuild asks once per track)."""
    folder = os.path.dirname(path)
    if DISC_DIR.match(os.path.basename(folder)):
        return os.path.dirname(folder)
    return folder


def album_folder(path: Path) -> Path:
    """The folder that identifies a release; disc subfolders roll up to the parent."""
    folder = path.parent
    if DISC_DIR.match(folder.name):
        return folder.parent
    return folder


def album_key(folder: Path, album_artist: str, album: str) -> str:
    raw = f"{folder}\x1f{(album_artist or '').lower()}\x1f{(album or '').lower()}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


# ---------------- tag reading ----------------
def _first(tags, *keys):
    if not tags:
        return None
    for k in keys:
        try:
            v = tags.get(k)
        except Exception:
            v = None
        if v is None:
            continue
        if hasattr(v, "text"):
            v = v.text
        if isinstance(v, (list, tuple)):
            v = v[0] if v else None
        if isinstance(v, tuple):
            v = v[0]
        if isinstance(v, bytes):
            v = v.decode("utf-8", "ignore")
        if v is None:
            continue
        s = str(v).strip()
        if s:
            return s
    return None


def _txxx(tags, name):
    """ID3 TXXX / MP4 freeform lookup for tags the easy interfaces miss."""
    if tags is None:
        return None
    try:
        if hasattr(tags, "getall"):
            for fr in tags.getall("TXXX"):
                if fr.desc.lower() == name.lower():
                    return str(fr.text[0])
        for k in list(getattr(tags, "keys", lambda: [])()):
            if k.lower().endswith(name.lower()):
                return _first(tags, k)
    except Exception:
        pass
    return None


def _int(v):
    if v is None:
        return None
    head = str(v).split("/")[0].strip()
    digits = "".join(ch for ch in head if ch.isdigit())
    return int(digits) if digits else None


def _year(v):
    if not v:
        return None
    digits = "".join(ch for ch in str(v)[:10] if ch.isdigit())
    return int(digits[:4]) if len(digits) >= 4 else None


def read_tags(path: Path) -> dict:
    f = mutagen.File(path)
    if f is None:
        raise ValueError("unsupported file")
    try:
        easy = mutagen.File(path, easy=True)
    except Exception:
        easy = None
    et = easy.tags if easy is not None and easy.tags else None
    raw = f.tags
    tags = et or raw
    info = f.info
    ext = path.suffix.lower()

    def g(*keys):
        return _first(et, *keys) or _first(raw, *keys)

    is_dsd = ext in config.DSD_EXTS
    codec = {
        ".flac": "FLAC", ".wav": "WAV", ".aif": "AIFF", ".aiff": "AIFF",
        ".mp3": "MP3", ".ogg": "Vorbis", ".opus": "Opus", ".wv": "WavPack",
        ".ape": "APE", ".dsf": "DSD", ".dff": "DSD",
    }.get(ext)
    if ext in (".m4a", ".alac"):
        c = (getattr(info, "codec", "") or "").lower()
        codec = "ALAC" if "alac" in c else "AAC"
    if ext == ".dff" and str(getattr(info, "compression", "DSD")).strip().upper() == "DST":
        codec = "DST"

    md5 = None
    if ext == ".flac":
        sig = getattr(info, "md5_signature", 0)
        md5 = f"{sig:032x}" if sig else None

    title = g("title", "TIT2", "©nam") or path.stem
    artist = g("artist", "TPE1", "©ART") or "Unknown Artist"
    album_artist = g("albumartist", "album artist", "TPE2", "aART") or artist
    album = g("album", "TALB", "©alb") or album_folder(path).name
    sr = getattr(info, "sample_rate", None)
    # Some taggers write 'Trio_64' for 'Trio 64'; show underscore-only names with spaces.
    def unscore(v):
        return v.replace("_", " ").strip() if v and "_" in v and " " not in v else v
    title, artist, album_artist, album = map(unscore, (title, artist, album_artist, album))

    return {
        "title": title, "artist": artist, "album_artist": album_artist, "album": album,
        "track_no": _int(g("tracknumber", "TRCK", "trkn")),
        "disc_no": _int(g("discnumber", "TPOS", "disk")) or 1,
        "year": _year(g("date", "TDRC", "©day", "year")),
        "original_year": _year(g("originaldate", "originalyear", "TDOR", "TORY")
                               or _txxx(raw, "originalyear")),
        "genre": g("genre", "TCON", "©gen"),
        "composer": g("composer", "TCOM", "©wrt"),
        "label": g("organization", "label", "publisher", "TPUB") or _txxx(raw, "LABEL"),
        "catalog": g("catalognumber", "catalog #", "labelno") or _txxx(raw, "CATALOGNUMBER"),
        "barcode": g("barcode", "upc", "ean") or _txxx(raw, "BARCODE"),
        "media": g("media", "TMED") or _txxx(raw, "MEDIA"),
        "country": g("releasecountry") or _txxx(raw, "MusicBrainz Album Release Country"),
        "edition": g("version", "edition", "releasecomment", "albumversion")
                   or _txxx(raw, "VERSION") or _txxx(raw, "EDITION"),
        "mb_album_id": g("musicbrainz_albumid") or _txxx(raw, "MusicBrainz Album Id"),
        "mb_rg_id": g("musicbrainz_releasegroupid") or _txxx(raw, "MusicBrainz Release Group Id"),
        "duration": float(getattr(info, "length", 0) or 0),
        "codec": codec,
        "sample_rate": int(sr) if sr else None,
        "bit_depth": 1 if is_dsd else (getattr(info, "bits_per_sample", None) or None),
        "channels": getattr(info, "channels", None),
        "is_dsd": 1 if is_dsd else 0,
        "bitrate": getattr(info, "bitrate", None),
        "md5": md5,
        "mastered_by": g("mastering", "masteredby", "mastered by", "masteringengineer",
                         "mastering engineer") or _txxx(raw, "MASTERING")
                       or _txxx(raw, "MASTERED BY") or _txxx(raw, "MASTERINGENGINEER"),
        "_mutagen": f, "_cuesheet": _first(raw, "cuesheet", "Cuesheet", "CUESHEET"),
    }


def _embedded_art(f) -> bytes | None:
    try:
        pics = getattr(f, "pictures", None)
        if pics:
            front = [p for p in pics if p.type == 3] or pics
            return front[0].data
        tags = f.tags
        if tags is None:
            return None
        if hasattr(tags, "getall"):
            apics = tags.getall("APIC")
            if apics:
                front = [a for a in apics if a.type == 3] or apics
                return front[0].data
        covr = tags.get("covr") if hasattr(tags, "get") else None
        if covr:
            return bytes(covr[0])
        v = tags.get("metadata_block_picture") if hasattr(tags, "get") else None
        if v:
            import base64
            from mutagen.flac import Picture
            return Picture(base64.b64decode(v[0])).data
    except Exception:
        log.debug("art read failed", exc_info=True)
    return None


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
_NOT_FRONT = re.compile(r"back|rear|disc|disk|\bcd\d*\b|inlay|inside|inner|booklet|tray|label|matrix|"
                        r"runout|spine|sleeve-?b|side ?b|page|insert", re.I)


def list_art_files(folders: list[str], max_depth: int = 2) -> list[dict]:
    """Every image in an album's folders and their subfolders (Scans/, Artwork/…)."""
    out, seen = [], set()
    for folder in folders:
        base = Path(folder)
        for dirpath, dirs, files in os.walk(base):
            depth = len(Path(dirpath).relative_to(base).parts)
            if depth >= max_depth:
                dirs[:] = []
            for name in sorted(files):
                p = Path(dirpath) / name
                if p.suffix.lower() not in IMAGE_EXTS or name.startswith("._") or str(p) in seen:
                    continue
                seen.add(str(p))
                try:
                    st = p.stat()
                    with Image.open(p) as im:   # reads the header only
                        w, h = im.size
                except Exception:
                    continue
                out.append({"source": f"file:{p}", "name": str(p.relative_to(base)),
                            "depth": depth, "bytes": st.st_size, "w": w, "h": h,
                            "sig": f"{st.st_mtime}:{st.st_size}"})
    return out


def default_art(files: list[dict]) -> dict | None:
    """Pick the likely front cover, preferring local files over embedded art.

    folder/cover/front by exact name first, then names mentioning front/cover
    (e.g. 'Front with hype sticker.jpg'), then the largest near-square image
    that isn't obviously a back cover, disc or booklet page.
    """
    if not files:
        return None
    for name in ("folder", "cover", "front"):
        for f in files:
            if f["depth"] == 0 and Path(f["name"]).stem.lower() == name:
                return f
    named = [f for f in files if re.search(r"front|cover|albumart", Path(f["name"]).stem, re.I)
             and not _NOT_FRONT.search(Path(f["name"]).stem)]
    if named:
        return min(named, key=lambda f: (f["depth"], -f["w"] * f["h"]))
    square = [f for f in files if not _NOT_FRONT.search(f["name"]) and f["h"]
              and 0.85 <= f["w"] / f["h"] <= 1.18]
    if square:
        return min(square, key=lambda f: (f["depth"], -f["w"] * f["h"]))
    top = [f for f in files if f["depth"] == 0 and not _NOT_FRONT.search(f["name"])]
    return max(top, key=lambda f: f["w"] * f["h"]) if top else None


def art_bytes(source: str) -> bytes | None:
    kind, _, path = source.partition(":")
    try:
        if kind == "file":
            return Path(path).read_bytes()
        if kind == "embedded":
            f = mutagen.File(path)
            return _embedded_art(f) if f is not None else None
    except Exception:
        log.debug("art read failed for %s", source, exc_info=True)
    return None


def save_art(album_id: str, data: bytes) -> bool:
    try:
        img = open_scaled(data, 1200)
        big = img.copy()
        big.thumbnail((1200, 1200))
        big.save(config.ART_DIR / f"{album_id}.jpg", "JPEG", quality=90)
        img.thumbnail((360, 360))
        img.save(config.ART_DIR / f"{album_id}_s.jpg", "JPEG", quality=85)
        return True
    except Exception:
        log.debug("art save failed for %s", album_id, exc_info=True)
        return False


LOSSY = ("MP3", "AAC", "Vorbis", "Opus")


def format_label(row) -> str:
    if not row:
        return ""
    if row["is_dsd"]:
        mult = round((row["sample_rate"] or 2822400) / 44100)
        return f"{'DST' if row['codec'] == 'DST' else 'DSD'}{mult}"
    rate = row["sample_rate"]
    rate_s = f"{rate / 1000:g}" if rate else "?"
    if row["codec"] in LOSSY:
        br = row["bitrate"]
        return f"{row['codec']} {br // 1000 if br else '?'}k"
    return f"{row['codec']} {row['bit_depth'] or 16}/{rate_s}"


def _format_rank(row) -> float:
    if row["is_dsd"]:
        return 1e9 + (row["sample_rate"] or 0)
    if row["codec"] in LOSSY:
        return row["bitrate"] or 0
    return 1e6 * (row["bit_depth"] or 16) + (row["sample_rate"] or 0)


def _mode(values):
    vals = [v for v in values if v not in (None, "")]
    return max(set(vals), key=vals.count) if vals else None


class Library:
    def __init__(self, db_path: Path = config.DB_PATH):
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute(f"PRAGMA cache_size=-{config.DB_CACHE_MB * 1024}")   # KiB
        self.db.execute(f"PRAGMA mmap_size={config.DB_CACHE_MB * 4 * 1024 * 1024}")
        self.db.execute("PRAGMA temp_store=MEMORY")
        self.db.executescript(SCHEMA)
        self._migrate()
        self.lock = threading.RLock()
        self._cmp_cache: dict = {}
        self._built = False         # rebuild_albums has run in this process
        self.scan_state = {"running": False, "scanned": 0, "added": 0,
                           "removed": 0, "errors": 0, "last": None}

    def _migrate(self):
        """Add columns introduced by newer versions to an existing database."""
        for stmt in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", SCHEMA, re.S):
            table, body = stmt
            have = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
            body = re.sub(r"--[^\n]*", "", body)
            for col_def in re.split(r",\s*(?![^()]*\))", body):
                col_def = col_def.strip()
                if not col_def:
                    continue
                name = col_def.split()[0]
                if name not in have and "PRIMARY KEY" not in col_def:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {col_def}")
        # tag reading improved -> re-read every file on the next scan
        self.needs_full_scan = self.db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION
        self.db.commit()

    # ---------- scanning ----------
    def scan(self, full: bool = False) -> dict:
        """Walk the music folders and (re)index new or changed files.

        Tag reading runs on a thread pool so several reads are queued on the
        drives at once; database writes stay on this thread, batched. A music
        folder that is missing (unmounted drive, offline share) is left alone:
        its tracks are NOT removed, so a disconnected disk never erases albums
        or the provenance attached to them.
        """
        from concurrent.futures import ThreadPoolExecutor
        st = self.scan_state
        if st["running"]:
            return st
        st.update(running=True, scanned=0, added=0, removed=0, errors=0, pending=0,
                  phase="finding", started=time.time(), read_started=None,
                  expected=self.db.execute("SELECT COUNT(*) FROM tracks").fetchone()[0])
        full = full or self.needs_full_scan
        try:
            with self.lock:
                known, keys = {}, {}        # audio file -> its state; -> its rows (several with a cue sheet)
                for r in self.db.execute("SELECT path, mtime, size, cue_sig FROM tracks"):
                    f = cue.real_path(r["path"]) if r["cue_sig"] else r["path"]
                    known[f] = r["cue_sig"] or (r["mtime"], r["size"])
                    keys.setdefault(f, []).append(r["path"])
            seen: set[str] = set()
            offline: list[str] = []
            todo: list[tuple] = []
            for root in config.MUSIC_DIRS:
                if not root.exists() or not any(True for _ in os.scandir(root)):
                    log.warning("music folder missing or empty, keeping its tracks: %s", root)
                    offline.append(str(root))
                    continue
                for dirpath, _dirs, files in os.walk(root, followlinks=True):
                    folder = Path(dirpath)
                    sheets = cue.folder_sheets(dirpath, files)
                    for name in files:
                        if name.startswith("._") or os.path.splitext(name)[1].lower() not in config.AUDIO_EXTS:
                            continue
                        p = folder / name
                        sp = str(p)
                        seen.update(keys.get(sp, ()))
                        st["scanned"] += 1
                        try:
                            stat = p.stat()
                        except OSError:
                            continue
                        sheet = sheets.get(name)
                        was = known.get(sp)
                        base = f"{stat.st_mtime}|{stat.st_size}|"
                        same = was in (base + sheet[2], base + sheet[2] + "|unused") if sheet else \
                            was in ((stat.st_mtime, stat.st_size), base + "embedded")
                        if full or not same:
                            todo.append((p, stat, sheet))
            st["pending"] = len(todo)
            st["phase"], st["read_started"] = "reading", time.time()

            def read(item):
                p, stat, sheet = item
                try:
                    t = read_tags(p)
                    t.pop("_mutagen", None)
                    inside = t.pop("_cuesheet", None)
                    sig = f"{stat.st_mtime}|{stat.st_size}|"
                    if sheet:
                        rows, sig = cue.split(p, t, sheet[0], sheet[1]), sig + sheet[2]
                    else:
                        rows, sig = cue.split(p, t, cue.parse(inside)) if inside else [], sig + "embedded"
                    if rows:
                        return p, stat, [(k, dict(r, cue_sig=sig)) for k, r in rows], None
                    # a sheet that doesn't fit is remembered, so it isn't tried at every scan
                    return p, stat, [(str(p), dict(t, cue_start=None, cue_end=None,
                                                   cue_sig=sig + "|unused" if sheet else None))], None
                except Exception as e:
                    return p, stat, None, e

            # keep folder order so each drive reads roughly sequentially
            todo.sort(key=lambda x: str(x[0]))
            batch = 0
            with ThreadPoolExecutor(max_workers=config.SCAN_WORKERS) as pool:
                for p, stat, t, err in pool.map(read, todo, chunksize=8):
                    if err is not None:
                        st["errors"] += 1
                        log.info("skip %s: %s", p, err)
                        continue
                    seen.difference_update(keys.get(str(p), ()))
                    for k, row in t:
                        self._store_track(p, stat, row, k)
                        seen.add(k)
                    st["added"] += 1
                    batch += 1
                    if batch >= 500:
                        with self.lock:
                            self.db.commit()
                        batch = 0
            st["phase"] = "organising"
            gone = [p for ks in keys.values() for p in ks if p not in seen
                    and not any(p.startswith(o.rstrip(os.sep) + os.sep) for o in offline)]
            with self.lock:
                for i in range(0, len(gone), 500):
                    chunk = gone[i:i + 500]
                    self.db.execute(f"DELETE FROM tracks WHERE path IN ({','.join('?' * len(chunk))})", chunk)
                st["removed"] = len(gone)
                if gone or st["added"] or st["errors"] or self.needs_full_scan or not self._built:
                    self.rebuild_albums()       # nothing changed: the albums are as they were
                if self.needs_full_scan and not offline:
                    self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                    self.needs_full_scan = False
                self.db.commit()
            st["offline"] = offline
        finally:
            st["running"] = False
            st["phase"] = None
            st["last"] = time.time()
        log.info("scan done: %s", {k: v for k, v in st.items() if k != "offline"})
        return st

    def _store_track(self, p: Path, stat, t: dict, key: str | None = None):
        folder = album_folder(p)
        # A "chunk" is the part of an album found in one folder. Albums are
        # assembled from chunks in rebuild_albums(); album_id is provisional here.
        aid = album_key(folder, t["album_artist"], t["album"])
        mtime = stat.st_mtime
        if t.get("cue_end") is not None:
            # an edited cue sheet changes the track too: its waveform has to be made again
            mtime += (t["cue_start"] * 31 + t["cue_end"]) % 1_000_000 / 1e6
        t.update(path=key or str(p), mtime=mtime, size=stat.st_size, album_id=aid, chunk=aid)
        cols = ",".join(t.keys())
        with self.lock:
            self.db.execute(
                f"INSERT INTO tracks ({cols}) VALUES ({','.join('?' * len(t))}) "
                f"ON CONFLICT(path) DO UPDATE SET {','.join(f'{k}=excluded.{k}' for k in t)}",
                list(t.values()))

    def rebuild_albums(self):
        """Assemble albums (versions) from per-folder chunks, then group into works.

        Chunks with the same album identity merge into one album when they fit
        together: no duplicate disc/track positions, same audio format, and no
        conflicting catalog number, year, label or MusicBrainz release id. So a
        box set scattered across folders becomes one album, while two complete
        rips of the same title stay separate versions.
        """
        db = self.db
        self._built = True
        with self.lock:
            prev = {r["id"]: r["added"] for r in db.execute("SELECT id, added FROM albums")}
            rows = db.execute("SELECT t.*, a.dr adr FROM tracks t "
                              "LEFT JOIN analysis a ON a.track_id=t.id").fetchall()
            chunks: dict[str, list] = {}
            for r in rows:
                chunks.setdefault(r["chunk"] or r["album_id"], []).append(r)

            def sig(ts):
                fmt = _mode([format_label(t) for t in ts])
                return {
                    "mb": _mode([t["mb_album_id"] for t in ts]),
                    "catalog": _norm(_mode([t["catalog"] for t in ts]) or "") or None,
                    "year": _mode([t["year"] for t in ts]),
                    "label": _norm(_mode([t["label"] for t in ts]) or "") or None,
                    "fmt": fmt,
                    "pos": {(t["disc_no"] or 1, t["track_no"]) for t in ts if t["track_no"]},
                }

            def compatible(a, b):
                if a["mb"] and b["mb"]:
                    return a["mb"] == b["mb"]  # decisive either way
                for k in ("catalog", "year", "label"):
                    if a[k] and b[k] and a[k] != b[k]:
                        return False
                if a["fmt"] != b["fmt"]:
                    return False
                return not (a["pos"] & b["pos"])

            # bucket chunks by album identity, ignoring folders
            buckets: dict[str, list[str]] = {}
            for ck, ts in chunks.items():
                f = ts[0]
                mb = _mode([t["mb_album_id"] for t in ts])
                ident = "mb:" + mb if mb else f"{_norm(f['album_artist'])}|{_norm(f['album'])}"
                buckets.setdefault(ident, []).append(ck)

            albums: list[list[str]] = []
            for cks in buckets.values():
                # biggest chunks first so they anchor albums
                cks.sort(key=lambda c: (-len(chunks[c]), c))
                groups: list[tuple[list[str], dict]] = []
                for ck in cks:
                    s = sig(chunks[ck])
                    for members, gs in groups:
                        if compatible(gs, s):
                            members.append(ck)
                            gs["pos"] |= s["pos"]
                            for k in ("mb", "catalog", "year", "label"):
                                gs[k] = gs[k] or s[k]
                            break
                    else:
                        groups.append(([ck], s))
                albums.extend(m for m, _ in groups)

            db.execute("DELETE FROM albums")
            now = time.time()
            for members in albums:
                # stable id: the lexicographically first chunk, so curation survives rescans
                aid = min(members)
                ts = [t for ck in members for t in chunks[ck]]
                db.executemany("UPDATE tracks SET album_id=? WHERE id=?", [(aid, t["id"]) for t in ts])
                first = min(ts, key=lambda t: ((t["disc_no"] or 1), (t["track_no"] or 999)))
                best = max(ts, key=_format_rank)
                mb_rg = _mode([t["mb_rg_id"] for t in ts])
                _, title_edition = split_edition(first["album"])
                folders = sorted({_folder_str(t["path"]) for t in ts})
                art_v = self._resolve_art(aid, folders, ts)
                art_key = aid if art_v else None
                drs = [t["adr"] for t in ts if t["adr"] is not None]
                rel = []
                for fo in folders:
                    for root in config.MUSIC_DIRS:
                        try:
                            rel.append(str(Path(fo).relative_to(root)))
                            break
                        except ValueError:
                            continue
                    else:
                        rel.append(Path(fo).name)
                media_tag = _mode([t["media"] for t in ts])
                edition = _mode([t["edition"] for t in ts]) or title_edition
                label = _mode([t["label"] for t in ts])
                media = detect_media([media_tag or "", edition or "", first["album"], *rel])
                implied = label_media([label or "", edition or "", *rel])
                series = reissue_series([edition or "", first["album"], label or "", *rel])
                if series:
                    # 'MM33' -> 'Music Matters 33', unless the tags already name it in full
                    if not edition or series[0].lower() not in edition.lower():
                        edition = series[0] if not edition or re.fullmatch(r"[\w ]{1,6}", edition) else f"{series[0]}, {edition}"
                    implied = implied or series[1]
                if implied and implied not in media:
                    media.insert(0, implied)
                n_side = self._sidecar_count(aid, folders)
                db.execute(
                    """INSERT INTO albums (id, work_id, title, album_artist, year, original_year, genre,
                       label, catalog, barcode, media, country, edition, mb_album_id, folder, folders,
                       has_art, art_key, added, best_format, track_count, duration, dr,
                       source_media, mastered_by, sidecars, art_v)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (aid, work_key(first["album_artist"], first["album"], mb_rg),
                     first["album"], first["album_artist"],
                     _mode([t["year"] for t in ts]), _mode([t["original_year"] for t in ts]),
                     _mode([t["genre"] for t in ts]), _mode([t["label"] for t in ts]),
                     _mode([t["catalog"] for t in ts]), _mode([t["barcode"] for t in ts]),
                     media_tag, _mode([t["country"] for t in ts]), edition,
                     _mode([t["mb_album_id"] for t in ts]), folders[0], "\n".join(folders),
                     1 if art_key else 0, art_key, prev.get(aid, now), format_label(best),
                     len(ts), sum(t["duration"] or 0 for t in ts),
                     round(sum(drs) / len(drs)) if drs else None,
                     " → ".join(media) if media else None,
                     _mode([t["mastered_by"] for t in ts]), n_side, art_v or 0))
            # one artist across spellings: 'Art Blakey & The Jazz Messengers' = '... And The ...'
            db.executemany("UPDATE albums SET artist_key=? WHERE id=?",
                           [(_norm(r["album_artist"]) or "unknown", r["id"])
                            for r in db.execute("SELECT id, album_artist FROM albums").fetchall()])
            self._apply_release_links()
            self._merge_works()
            db.commit()

    def _apply_release_links(self):
        """A release matched online (Find release) groups the version like a tag would:
        a MusicBrainz release group, else a Discogs master, becomes its work id."""
        import json as _json
        for row in self.db.execute("SELECT c.album_id, c.data, a.work_id FROM curation c JOIN albums a ON a.id=c.album_id"):
            links = (_json.loads(row["data"] or "{}").get("links") or {})
            wid = None
            if links.get("musicbrainz_release_group"):
                wid = "mb:" + links["musicbrainz_release_group"]
            elif links.get("discogs_master") and not row["work_id"].startswith("mb:"):
                wid = f"dm:{links['discogs_master']}"
            if wid and wid != row["work_id"]:
                self.db.execute("UPDATE albums SET work_id=? WHERE id=?", (wid, row["album_id"]))

    _ARTIST_STOP = {"the", "and", "with", "feat", "featuring", "trio", "quartet", "quintet", "band",
                    "orchestra", "ensemble", "group", "his", "her", "various", "artists", "unknown"}

    def _merge_works(self):
        """Join versions credited, titled or tagged differently into one work.

        Two albums are the same work when they share a distinctive artist name
        ('Bill Evans Trio' / 'Evans - Peacock - Motian') and either
          - the same title once edition text is stripped, or
          - essentially the same tracklist, which catches retitled reissues:
            Blue Note 4003 'Art Blakey and the Jazz Messengers' is the album
            everyone calls 'Moanin''.
        An untagged copy may join a MusicBrainz release group, but two different
        release groups (or Discogs masters) are never merged.
        """
        rows = self.db.execute("SELECT id, work_id, title, album_artist FROM albums").fetchall()
        if len(rows) < 2:
            return
        tokens = {r["id"]: {w for w in re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKD", r["album_artist"] or "").lower())
                            if len(w) >= 4 and w not in self._ARTIST_STOP} for r in rows}
        parent = {r["work_id"]: r["work_id"] for r in rows}
        ids = {r["work_id"]: ({r["work_id"]} if r["work_id"][:3] in ("mb:", "dm:") else set()) for r in rows}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b):
            if not tokens[a["id"]] & tokens[b["id"]]:
                return
            ra, rb = find(a["work_id"]), find(b["work_id"])
            both = ids[ra] | ids[rb]
            if ra == rb or any(len([i for i in both if i.startswith(ns)]) > 1 for ns in ("mb:", "dm:")):
                return
            rank = lambda x: (0 if x.startswith("mb:") else 1 if x.startswith("dm:") else 2, x)
            keep, drop = (ra, rb) if rank(ra) <= rank(rb) else (rb, ra)   # keep the MusicBrainz id
            parent[drop] = keep
            ids[keep] |= ids[drop]

        # 1. same title
        by_title: dict[str, list] = {}
        for r in rows:
            by_title.setdefault(_norm(split_edition(r["title"])[0]), []).append(r)
        for group in by_title.values():
            for i, a in enumerate(group):
                for b in group[i + 1:]:
                    union(a, b)

        # 2. same tracklist, compared within each distinctive artist name
        songs: dict[str, set] = {}
        for t in self.db.execute("SELECT album_id, title FROM tracks WHERE album_id IS NOT NULL"):
            k = _song_key(t["title"])
            if k:
                songs.setdefault(t["album_id"], set()).add(k)
        # candidate pairs share a song title; count how many (rare titles only:
        # 'Intro' or 'Untitled' on hundreds of albums says nothing)
        by_id = {r["id"]: r for r in rows}
        by_song: dict[str, list] = {}
        for aid, ks in songs.items():
            if len(ks) >= 3 and aid in by_id:
                for k in ks:
                    by_song.setdefault(k, []).append(aid)
        common: dict[tuple, int] = {}
        for aids in by_song.values():
            if 1 < len(aids) <= 60:
                for i, x in enumerate(aids):
                    for y in aids[i + 1:]:
                        key = (x, y) if x < y else (y, x)
                        common[key] = common.get(key, 0) + 1
        for (x, y), n in common.items():
            nx, ny = len(songs[x]), len(songs[y])
            # most of the shorter list, and at least half of the longer (bonus tracks allowed)
            if n >= 3 and n >= 0.8 * min(nx, ny) and n >= 0.5 * max(nx, ny):
                union(by_id[x], by_id[y])

        for r in rows:
            root = find(r["work_id"])
            if root != r["work_id"]:
                self.db.execute("UPDATE albums SET work_id=? WHERE id=?", (root, r["id"]))

    # ---------- cover art ----------
    _subdirs: dict = {}     # folder -> (its mtime, art subfolders that exist): saves stats on slow shares

    @classmethod
    def _folder_sig(cls, folders: list[str]) -> str:
        """Cheap change detector: a folder's mtime changes when files are added,
        removed or renamed in it. One stat per folder (plus its Scans/Artwork/
        Covers subfolders, only where they exist) instead of listing it; on a
        network share or Unraid's array every avoided stat counts."""
        parts = []
        for f in folders:
            try:
                m = os.stat(f).st_mtime_ns
            except OSError:
                continue
            parts.append(f"{f}:{m}")
            known = cls._subdirs.get(f)
            if known is None or known[0] != m:
                # the folder changed (or first look): find which art subfolders exist
                subs = [os.path.join(f, d) for d in ("Scans", "Artwork", "Covers") if os.path.isdir(os.path.join(f, d))]
                cls._subdirs[f] = known = (m, subs)
            for d in known[1]:
                try:
                    parts.append(f"{d}:{os.stat(d).st_mtime_ns}")
                except OSError:
                    pass
        return "|".join(parts)

    def _sidecar_count(self, album_id: str, folders: list[str]) -> int:
        row = self.db.execute("SELECT fsig, sidecars FROM art WHERE album_id=?", (album_id,)).fetchone()
        if row and row["fsig"] == self._folder_sig(folders) and row["sidecars"] is not None:
            return row["sidecars"]
        n = sum(1 for fo in folders for p in (Path(fo).iterdir() if Path(fo).is_dir() else [])
                if p.suffix.lower() in SIDECAR_EXTS)
        self.db.execute("UPDATE art SET sidecars=? WHERE album_id=?", (n, album_id))
        return n

    def _resolve_art(self, album_id: str, folders: list[str], tracks) -> int | None:
        """Make sure the cached cover matches the chosen/default source. Returns a version."""
        row = self.db.execute("SELECT * FROM art WHERE album_id=?", (album_id,)).fetchone()
        chosen = row["chosen"] if row else None
        fsig = self._folder_sig(folders + [str(config.DATA_DIR / "fetched_art" / album_id)])
        # Nothing changed in the album's folders since we last looked: reuse.
        if row and row["fsig"] == fsig and row["source"] and (
                row["version"] == 0 or (config.ART_DIR / f"{album_id}.jpg").exists()) and (
                chosen is None or chosen == row["source"]):
            if not row["source"].startswith("embedded:") or str(row["sig"]) == str(
                    min(tracks, key=lambda t: ((t["disc_no"] or 1), (t["track_no"] or 999)))["mtime"]) \
                    or row["source"] == chosen:
                return row["version"] or None
        files = list_art_files(folders)
        by_src = {f["source"]: f for f in files + self._fetched_art(album_id)}
        first = min(tracks, key=lambda t: ((t["disc_no"] or 1), (t["track_no"] or 999)))
        emb_src = f"embedded:{cue.real_path(first['path'])}"
        source = sig = None
        if chosen and chosen.startswith("file:") and chosen in by_src:
            source, sig = chosen, by_src[chosen]["sig"]
        elif chosen and chosen.startswith("embedded:") and Path(chosen[9:]).exists():
            source, sig = chosen, str(Path(chosen[9:]).stat().st_mtime)
        if source is None:
            d = default_art(files)
            if d:
                source, sig = d["source"], d["sig"]
            else:
                source, sig = emb_src, str(first["mtime"])
        cache = config.ART_DIR / f"{album_id}.jpg"
        if row and row["source"] == source and row["sig"] == sig and (cache.exists() or row["version"] == 0):
            return row["version"] or None
        data = art_bytes(source)
        version = int(time.time() * 1000) % 2_000_000_000 if data and save_art(album_id, data) else 0
        if not version and cache.exists():
            cache.unlink(missing_ok=True)
            (config.ART_DIR / f"{album_id}_s.jpg").unlink(missing_ok=True)
        self.db.execute("""INSERT INTO art (album_id, chosen, source, sig, version, fsig) VALUES (?,?,?,?,?,?)
            ON CONFLICT(album_id) DO UPDATE SET source=excluded.source, sig=excluded.sig,
            version=excluded.version, fsig=excluded.fsig, sidecars=NULL""",
                        (album_id, chosen, source, sig, version, fsig))
        return version or None

    @staticmethod
    def _fetched_art(album_id: str) -> list[dict]:
        """Covers downloaded from MusicBrainz/Discogs, kept in Tonearm's data folder."""
        d = config.DATA_DIR / "fetched_art" / album_id
        if not d.is_dir():
            return []
        out = list_art_files([str(d)], max_depth=1)
        for f in out:
            f["depth"] = -2
            f["name"] = "Downloaded: " + f["name"].rsplit(".", 1)[0][3:]
        return out

    def art_options(self, album_id: str) -> dict:
        a = self._q("SELECT folders FROM albums WHERE id=?", (album_id,))
        if not a:
            raise KeyError(album_id)
        folders = a[0]["folders"].split("\n")
        files = list_art_files(folders)
        tracks = self._q("SELECT path, disc_no, track_no FROM tracks WHERE album_id=? ORDER BY disc_no, track_no", (album_id,))
        row = self._q("SELECT chosen, source FROM art WHERE album_id=?", (album_id,))
        default = default_art(files)
        options = [dict(f, default=bool(default and f["source"] == default["source"])) for f in files]
        options += [dict(f, default=False) for f in self._fetched_art(album_id)]
        # embedded pictures: one option per distinct image across the album's tracks
        seen = set()
        for t in tracks[:40]:
            data = art_bytes(f"embedded:{t['path']}")
            if not data:
                continue
            h = hashlib.sha1(data).hexdigest()
            if h in seen:
                continue
            seen.add(h)
            try:
                w, hgt = Image.open(io.BytesIO(data)).size
            except Exception:
                continue
            options.append({"source": f"embedded:{t['path']}", "name": f"Embedded in {Path(t['path']).name}",
                            "depth": -1, "bytes": len(data), "w": w, "h": hgt,
                            "default": not default and len(seen) == 1})
        return {"options": options, "chosen": row[0]["chosen"] if row else None,
                "current": row[0]["source"] if row else None}

    def choose_art(self, album_id: str, source: str | None) -> int | None:
        """Pin a cover (source from art_options), or None to go back to automatic."""
        a = self._q("SELECT folders FROM albums WHERE id=?", (album_id,))
        if not a:
            raise KeyError(album_id)
        if source is not None:
            valid = {o["source"] for o in self.art_options(album_id)["options"]}
            if source not in valid:
                raise ValueError("not an image belonging to this album")
        with self.lock:
            self.db.execute("""INSERT INTO art (album_id, chosen) VALUES (?,?)
                ON CONFLICT(album_id) DO UPDATE SET chosen=excluded.chosen""", (album_id, source))
            ts = self.db.execute("SELECT * FROM tracks WHERE album_id=?", (album_id,)).fetchall()
            v = self._resolve_art(album_id, a[0]["folders"].split("\n"), ts)
            self.db.execute("UPDATE albums SET has_art=?, art_key=?, art_v=? WHERE id=?",
                            (1 if v else 0, album_id if v else None, v or 0, album_id))
            self.db.commit()
        return v

    # ---------- queries ----------
    def _q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args)]

    def _album_rows(self, where="", args=(), order="album_artist COLLATE NOCASE", limit=1_000_000):
        return self._q(f"""SELECT a.*, (SELECT COUNT(*) FROM albums b WHERE b.work_id=a.work_id) versions,
            c.preferred FROM albums a LEFT JOIN curation c ON c.album_id=a.id
            {where} ORDER BY {order} LIMIT ?""", (*args, limit))

    def stats(self):
        with self.lock:
            r = dict(self.db.execute("""SELECT COUNT(*) tracks, COUNT(DISTINCT album_id) albums,
                SUM(is_dsd) dsd_tracks, SUM(duration) seconds, SUM(size) bytes FROM tracks""").fetchone())
            r["works"] = self.db.execute("SELECT COUNT(DISTINCT work_id) FROM albums").fetchone()[0]
            r["multi_version_works"] = self.db.execute(
                "SELECT COUNT(*) FROM (SELECT work_id FROM albums GROUP BY work_id HAVING COUNT(*)>1)").fetchone()[0]
            r["artists"] = self.db.execute("SELECT COUNT(DISTINCT album_artist) FROM albums").fetchone()[0]
            r["analysed"] = self.db.execute("SELECT COUNT(*) FROM analysis").fetchone()[0]
        return r

    def albums(self, sort="artist", artist=None, fmt=None, group_versions=False):
        order = {
            "artist": "a.album_artist COLLATE NOCASE, COALESCE(a.original_year, a.year), a.title COLLATE NOCASE",
            "title": "a.title COLLATE NOCASE",
            "year": "COALESCE(a.original_year, a.year) DESC",
            "added": "a.added DESC",
        }.get(sort, "a.album_artist COLLATE NOCASE")
        where, args = [], []
        if artist:
            where.append("(a.artist_key = ? OR a.album_artist = ?)")
            args.append(artist)
            args.append(artist)
        if fmt == "dsd":
            where.append("a.best_format LIKE 'DS%'")
        elif fmt == "hires":
            where.append("(a.best_format LIKE 'DS%' OR (a.best_format LIKE '%/%' "
                         "AND a.best_format NOT LIKE '% 16/44.1' AND a.best_format NOT LIKE '% 16/48'))")
        elif fmt == "multi":
            where.append("(SELECT COUNT(*) FROM albums b WHERE b.work_id=a.work_id) > 1")
        w = ("WHERE " + " AND ".join(where)) if where else ""
        rows = self._album_rows(w, args, order)
        if group_versions:
            # one card per work: preferred version, else best format
            by_work: dict[str, dict] = {}
            for r in rows:
                cur = by_work.get(r["work_id"])
                if cur is None or (r["preferred"] and not cur["preferred"]):
                    by_work[r["work_id"]] = r
            keep = set(id(v) for v in by_work.values())
            rows = [r for r in rows if id(r) in keep]
        return rows

    # ---------- listening history ----------
    def record_play(self, track: dict, zone: str):
        with self.lock:
            self.db.execute("INSERT INTO plays(track_id, album_id, zone, at) VALUES (?,?,?,?)",
                            (track["id"], track.get("album_id"), zone, time.time()))
            self.db.commit()

    def recently_played(self, limit: int = 18):
        """Albums by when you last listened, most recent first."""
        ids = [r[0] for r in self.db.execute(
            "SELECT album_id FROM plays WHERE album_id IS NOT NULL GROUP BY album_id "
            "ORDER BY MAX(at) DESC LIMIT ?", (limit,))]
        if not ids:
            return []
        rows = {r["id"]: r for r in self._album_rows(f"WHERE a.id IN ({','.join('?' * len(ids))})", ids)}
        return [rows[i] for i in ids if i in rows]

    def week_summary(self) -> dict:
        """Counts for the home page synopsis: what arrived and what was played lately."""
        week = time.time() - 7 * 86400
        with self.lock:
            added = self.db.execute("SELECT COUNT(*) FROM albums WHERE added >= ?", (week,)).fetchone()[0]
            new_versions = self.db.execute(
                "SELECT COUNT(*) FROM albums a WHERE a.added >= ? AND "
                "(SELECT COUNT(*) FROM albums b WHERE b.work_id = a.work_id AND b.id != a.id) > 0", (week,)).fetchone()[0]
            plays = self.db.execute("SELECT COUNT(*) FROM plays WHERE at >= ?", (week,)).fetchone()[0]
            hours = self.db.execute("SELECT COALESCE(SUM(t.duration),0) FROM plays p JOIN tracks t ON t.id = p.track_id "
                                    "WHERE p.at >= ?", (week,)).fetchone()[0] / 3600
        return {"added": added, "new_versions": new_versions, "plays": plays, "hours": round(hours, 1)}

    def new_versions(self, limit: int = 12):
        """Recently added albums that are another version of something you already had."""
        return self._album_rows("WHERE (SELECT COUNT(*) FROM albums b WHERE b.work_id = a.work_id AND b.id != a.id) > 0",
                                [], "a.added DESC", limit=limit)

    def recently_added(self, limit: int = 18):
        return self._album_rows("", [], "a.added DESC", limit=limit)

    def album(self, album_id):
        a = self._album_rows("WHERE a.id=?", (album_id,))
        if not a:
            return None
        out = a[0]
        out["tracks"] = self._tracks_where("album_id=?", (album_id,))
        out["curation"] = self.curation(out["id"])
        out["work_title"] = split_edition(out["title"])[0]
        out["siblings"] = self._version_rows("WHERE a.work_id=?", (out["work_id"],)) if out["versions"] > 1 else []
        return out

    # what the library page needs of each version, with the curator's own entries
    # taking the place of what tags and folder names say
    def _version_rows(self, where="", args=()):
        cur = "CASE WHEN c.data IS NULL THEN NULL ELSE NULLIF(json_extract(c.data, '$.{}'), '') END"
        rows = self._q(f"""SELECT a.id, a.work_id, a.title, a.album_artist, a.artist_key, a.year, a.original_year,
            a.edition, a.best_format, a.source_media, a.dr, a.added, a.has_art, a.art_v,
            COALESCE({cur.format('pressing.label')}, a.label) label,
            COALESCE({cur.format('pressing.catalog')}, a.catalog) catalog,
            COALESCE({cur.format('pressing.year')}, a.year) vyear,
            {cur.format('source_media')} medium, COALESCE(c.preferred, 0) preferred
            FROM albums a LEFT JOIN curation c ON c.album_id=a.id {where}
            ORDER BY COALESCE(a.year, 9999), a.best_format, a.id""", args)
        for r in rows:
            detected = r.pop("source_media")
            r["medium"] = r["medium"] or (detected.split(" → ")[-1] if detected else None)
            try:
                r["vyear"] = int(str(r["vyear"])[:4]) if r["vyear"] else None
            except ValueError:
                pass
        return rows

    def works(self) -> list[dict]:
        """Every work once, with its versions: the whole library page in one go."""
        by: dict[str, dict] = {}
        for v in self._version_rows():
            w = by.setdefault(v.pop("work_id"), {"versions": []})
            w["versions"].append(v)
        out = []
        for wid, w in by.items():
            vs = w["versions"]
            lead = next((v for v in vs if v["preferred"]), None) or vs[0]
            out.append({"id": wid, "title": work_title(vs), "artist": lead["album_artist"], "key": lead["artist_key"],
                        "year": min((v["original_year"] or v["year"] for v in vs if v["original_year"] or v["year"]), default=None),
                        "added": max(v["added"] or 0 for v in vs),
                        "versions": [{k: x for k, x in v.items() if x not in (None, "", 0)
                                      and k not in ("album_artist", "artist_key", "original_year", "added", "year")}
                                     for v in vs]})
        out.sort(key=lambda w: ((w["artist"] or "").lower(), w["year"] or 9999, w["title"].lower()))
        return out

    def _tracks_where(self, where, args, limit: int | None = None):
        order = "t.album_artist COLLATE NOCASE, t.album, t.disc_no, t.track_no" if limit else \
            "t.disc_no, t.track_no, t.path"
        rows = self._q(f"""SELECT t.*, an.dr, an.peak_db, an.lead_in, an.tail, an.tune_cents, an.tune_conf FROM tracks t
            LEFT JOIN analysis an ON an.track_id=t.id WHERE {where}
            ORDER BY {order}{f' LIMIT {int(limit)}' if limit else ''}""", args)
        for t in rows:
            t["format"] = format_label(t)
            if t["cue_end"] is not None:
                t["path"] = cue.real_path(t["path"])
        return rows

    def versions(self, work_id, reference: str | None = None):
        """All versions of a work, a track matrix aligning songs across them, and
        how each version compares in time with the reference version: relative
        speed, pitch, lead-in, tuning. The reference is the one asked for, else
        the preferred version, else the earliest."""
        from .compare import align
        vers = self._album_rows("WHERE a.work_id=?", (work_id,),
                                "COALESCE(a.year, 9999), a.best_format")
        if not vers:
            return None
        ref = next((v for v in vers if v["id"] == reference), None) or \
            next((v for v in vers if v["preferred"]), None) or vers[0]
        matrix: dict[str, dict] = {}
        order: list[str] = []
        for v in vers:
            v["curation"] = self.curation(v["id"])
            v["tracks"] = self._tracks_where("album_id=?", (v["id"],))
            for t in v["tracks"]:
                key = _norm(split_edition(t["title"])[0]) or f"#{t['disc_no']}-{t['track_no']}"
                if key not in matrix:
                    matrix[key] = {"title": split_edition(t["title"])[0], "cells": {}}
                    order.append(key)
                matrix[key]["cells"].setdefault(v["id"], {
                    "track_id": t["id"], "duration": t["duration"], "dr": t["dr"],
                    "peak_db": t["peak_db"], "format": t["format"],
                    "lead_in": t["lead_in"], "tail": t["tail"],
                    "music": round(t["duration"] - (t["lead_in"] or 0) - (t["tail"] or 0), 1)
                             if t["lead_in"] is not None else None,
                    "pos": f"{t['disc_no']}-{t['track_no']}" if t["track_no"] else None})
        # align every song against the reference version
        for key in order:
            cells = matrix[key]["cells"]
            rc = cells.get(ref["id"])
            if not rc:
                continue
            for vid, c in cells.items():
                if vid == ref["id"]:
                    continue
                ck = (rc["track_id"], c["track_id"])
                if ck not in self._cmp_cache:
                    ea, eb = self.envelope(rc["track_id"]), self.envelope(c["track_id"])
                    self._cmp_cache[ck] = align(ea, rc["lead_in"] or 0, eb, c["lead_in"] or 0) \
                        if ea and eb else None
                c["cmp"] = self._cmp_cache[ck]
        # per-version summary: the median across its comparable songs
        for v in vers:
            v["is_reference"] = v["id"] == ref["id"]
            cmps = [matrix[k]["cells"][v["id"]].get("cmp") for k in order if v["id"] in matrix[k]["cells"]]
            good = [c for c in cmps if c and c.get("comparable") and not c.get("uncertain")]
            tunes = [t["tune_cents"] for t in v["tracks"] if t["tune_cents"] is not None and (t["tune_conf"] or 0) >= 0.4]
            leads = [t["lead_in"] for t in v["tracks"] if t["lead_in"] is not None]
            v["compare"] = {
                "speed_pct": round(float(np.median([c["speed_pct"] for c in good])), 3) if good else None,
                "cents": round(float(np.median([c["cents"] for c in good])), 1) if good else None,
                "songs": len(good), "of": len(cmps),
                "tuning_cents": round(float(np.median(tunes)), 1) if tunes else None,
                "a4_hz": round(440 * 2 ** (float(np.median(tunes)) / 1200), 1) if tunes else None,
                "lead_in": round(float(np.median(leads)), 1) if leads else None,
            }
        return {
            "work_id": work_id,
            "title": work_title(vers),
            "album_artist": vers[0]["album_artist"],
            "reference": ref["id"],
            "versions": vers,
            "matrix": [matrix[k] for k in order],
        }

    def lineup(self, a: dict, b: dict) -> dict | None:
        """How track b lines up in time with track a (server/compare.py), or None."""
        from .compare import align
        ck = (a["id"], b["id"])
        if ck not in self._cmp_cache:
            ea, eb = self.envelope(a["id"]), self.envelope(b["id"])
            self._cmp_cache[ck] = align(ea, a["lead_in"] or 0, eb, b["lead_in"] or 0) if ea and eb else None
        return self._cmp_cache[ck]

    # the spelling most of an artist's albums use, shown as the artist's name
    _ARTIST_NAME = """(SELECT a2.album_artist FROM albums a2 WHERE a2.artist_key=a.artist_key
        GROUP BY a2.album_artist ORDER BY COUNT(*) DESC, LENGTH(a2.album_artist) DESC, a2.album_artist LIMIT 1)"""

    def artists(self):
        """One entry per artist (spellings joined), named by its most used spelling.
        One pass over the albums: per-artist subqueries took seconds on big libraries."""
        with self.lock:
            rows = self.db.execute("SELECT id, artist_key, album_artist, work_id, has_art FROM albums").fetchall()
        acc: dict = {}
        for r in rows:
            a = acc.setdefault(r["artist_key"], {"works": set(), "albums": 0, "names": {}, "art": None})
            a["works"].add(r["work_id"])
            a["albums"] += 1
            n = r["album_artist"]
            a["names"][n] = a["names"].get(n, 0) + 1
            if a["art"] is None and r["has_art"]:
                a["art"] = r["id"]
        out = []
        for key, a in acc.items():
            # most used spelling; ties go to the longer, then alphabetical (as before)
            name = min(a["names"].items(), key=lambda kv: (-kv[1], -len(kv[0] or ""), kv[0] or ""))[0]
            out.append({"key": key, "name": name, "works": len(a["works"]), "albums": a["albums"],
                        "spellings": len(a["names"]), "art": a["art"]})
        return sorted(out, key=lambda r: (r["name"] or "").lower())

    def artist_name(self, key: str) -> str | None:
        r = self._q(f"SELECT {self._ARTIST_NAME} name FROM albums a WHERE a.artist_key=? LIMIT 1", (key,))
        return r[0]["name"] if r else None

    def track(self, track_id):
        r = self._tracks_where("t.id=?", (track_id,))
        return r[0] if r else None

    def tracks(self, ids):
        if not ids:
            return []
        rows = {r["id"]: r for r in self._tracks_where(
            f"t.id IN ({','.join('?' * len(ids))})", list(ids))}
        return [rows[i] for i in ids if i in rows]

    def album_track_ids(self, album_id):
        return [t["id"] for t in self._tracks_where("album_id=?", (album_id,))]

    def search(self, q, limit=30):
        """Search titles plus everything a curator records.

        Albums match on title, artist, label, catalog, barcode, edition, source
        medium, mastering engineer (from tags) and any provenance text entered
        in Tonearm (matrix, equipment, mastering notes...). Every word must match.
        """
        words = [w for w in q.split() if w][:6]
        if not words:
            return {"artists": [], "albums": [], "tracks": []}
        album_cols = ("a.title", "a.album_artist", "a.label", "a.catalog", "a.barcode", "a.edition",
                      "a.source_media", "a.mastered_by", "a.media", "a.country", "CAST(a.year AS TEXT)",
                      "c.data")
        where, args = [], []
        for w in words:
            where.append("(" + " OR ".join(f"{c} LIKE ?" for c in album_cols) + ")")
            args += [f"%{w}%"] * len(album_cols)
        albums = self._album_rows("WHERE " + " AND ".join(where), args,
                                  "a.album_artist COLLATE NOCASE, a.year", limit)
        for al in albums:
            al["match"] = self._match_reason(al, words)
        track_cols = ("t.title", "t.artist", "t.composer", "t.mastered_by")
        twhere, targs = [], []
        for w in words:
            twhere.append("(" + " OR ".join(f"{c} LIKE ?" for c in track_cols) + ")")
            targs += [f"%{w}%"] * len(track_cols)
        like = f"%{q}%"
        return {
            "artists": self._q(f"""SELECT a.artist_key key, {self._ARTIST_NAME} name, COUNT(DISTINCT a.work_id) works
                FROM albums a WHERE a.artist_key IN (SELECT artist_key FROM albums WHERE album_artist LIKE ?)
                GROUP BY a.artist_key LIMIT ?""", (like, limit)),
            "albums": albums,
            "tracks": self._tracks_where(" AND ".join(twhere), targs, limit),
        }

    def _match_reason(self, al, words):
        """Which non-obvious field matched, so results can say why they appear."""
        import json
        fields = {"Label": al.get("label"), "Catalog": al.get("catalog"), "Barcode": al.get("barcode"),
                  "Edition": al.get("edition"), "Source": al.get("source_media"),
                  "Mastered by": al.get("mastered_by")}
        row = self._q("SELECT data FROM curation WHERE album_id=?", (al["id"],))
        if row and row[0]["data"]:
            d = json.loads(row[0]["data"])
            for grp, label in (("mastering", "Mastering"), ("pressing", "Pressing"), ("transfer", "Transfer")):
                names = {"engineer": "engineer", "notes": "notes", "matrix": "matrix", "plant": "plant",
                         "playback": "playback", "adc": "ADC", "software": "software",
                         "processing": "processing", "by": "by", "label": "label", "catalog": "catalog"}
                for k, v in (d.get(grp) or {}).items():
                    if isinstance(v, str) and k in names:
                        fields[f"{label} {names[k]}"] = v
            for st in d.get("lineage") or []:
                if st.get("equipment"):
                    fields["Lineage"] = (fields.get("Lineage") or "") + " " + st["equipment"]
            if d.get("notes"):
                fields["Notes"] = d["notes"]
            if d.get("reference"):
                fields["Reference"] = d["reference"]
        title_hit = all(w.lower() in f"{al['title']} {al['album_artist']}".lower() for w in words)
        if title_hit:
            return None
        for k, v in fields.items():
            if v and any(w.lower() in str(v).lower() for w in words):
                return f"{k}: {str(v).strip()[:60]}"
        return None

    # ---------- curation ----------
    def curation(self, album_id):
        """Provenance record: curator edits layered over what tags/folders imply."""
        import copy, json
        a = self._q("SELECT * FROM albums WHERE id=?", (album_id,))
        rec = copy.deepcopy(CURATION_FIELDS)
        if a:
            a = a[0]
            detected = (a["source_media"] or "").split(" → ") if a["source_media"] else []
            rec["source_media"] = detected[-1] if detected else None
            rec["lineage"] = [{"medium": m, "equipment": None, "notes": None} for m in detected]
            rec["mastering"]["engineer"] = a["mastered_by"]
            rec["pressing"].update(label=a["label"], catalog=a["catalog"],
                                   country=a["country"], year=a["year"])
        row = self._q("SELECT * FROM curation WHERE album_id=?", (album_id,))
        edited = json.loads(row[0]["data"] or "{}") if row else {}
        rec = _merge(rec, edited)
        rec["detected_media"] = (a["source_media"] if a else None)
        rec["edited"] = bool(row)
        rec["preferred"] = row[0]["preferred"] if row else 0
        rec["rating"] = row[0]["rating"] if row else None
        rec["updated"] = row[0]["updated"] if row else None
        return rec

    def set_curation(self, album_id, data: dict):
        import json
        a = self._q("SELECT work_id FROM albums WHERE id=?", (album_id,))
        if not a:
            raise KeyError(album_id)
        work = a[0]["work_id"]
        row = self._q("SELECT * FROM curation WHERE album_id=?", (album_id,))
        stored = json.loads(row[0]["data"] or "{}") if row else {}
        preferred = row[0]["preferred"] if row else 0
        rating = row[0]["rating"] if row else None
        for k, v in data.items():
            if k == "preferred":
                preferred = int(bool(v))
            elif k == "rating":
                rating = v
            elif k in CURATION_FIELDS:
                stored[k] = _merge(stored.get(k), v) if isinstance(v, dict) else v
        with self.lock:
            if preferred:
                self.db.execute("""UPDATE curation SET preferred=0 WHERE album_id IN
                    (SELECT id FROM albums WHERE work_id=? AND id<>?)""", (work, album_id))
            self.db.execute("""INSERT INTO curation (album_id, data, preferred, rating, updated)
                VALUES (?,?,?,?,?) ON CONFLICT(album_id) DO UPDATE SET data=excluded.data,
                preferred=excluded.preferred, rating=excluded.rating, updated=excluded.updated""",
                (album_id, json.dumps(stored), preferred, rating, time.time()))
            self.db.commit()
        return self.curation(album_id)

    def sidecars(self, album_id):
        a = self._q("SELECT folders FROM albums WHERE id=?", (album_id,))
        return read_sidecars(a[0]["folders"].split("\n")) if a else []

    # ---------- analysis storage ----------
    def pending_analysis(self, limit=50):
        rows = self._q("""SELECT t.id, t.path, t.mtime, t.is_dsd, t.codec, t.sample_rate, t.cue_start, t.cue_end
            FROM tracks t LEFT JOIN analysis a ON a.track_id=t.id
            WHERE a.track_id IS NULL OR a.mtime <> t.mtime OR a.env IS NULL LIMIT ?""", (limit,))
        for t in rows:
            if t["cue_end"] is not None:
                t["path"] = cue.real_path(t["path"])
        return rows

    def analysis_counts(self) -> tuple[int, int]:
        """(tracks still to analyse, all tracks)."""
        with self.lock:
            total = self.db.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
            todo = self.db.execute("""SELECT COUNT(*) FROM tracks t LEFT JOIN analysis a ON a.track_id=t.id
                WHERE a.track_id IS NULL OR a.mtime <> t.mtime OR a.env IS NULL""").fetchone()[0]
        return todo, total

    def store_analysis(self, track_id, mtime, res: dict):
        with self.lock:
            self.db.execute("""INSERT OR REPLACE INTO analysis
                (track_id, mtime, peaks, dr, peak_db, rms_db, env, lead_in, tail, tune_cents, tune_conf)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (track_id, mtime, res.get("peaks", b""), res.get("dr"), res.get("peak_db"), res.get("rms_db"),
                 res.get("env", b""),   # empty, not NULL, on failure: don't retry forever
                 res.get("lead_in"), res.get("tail"), res.get("tune_cents"), res.get("tune_conf")))
            self.db.commit()
        self._cmp_cache.clear()

    def envelope(self, track_id) -> bytes | None:
        with self.lock:
            r = self.db.execute("SELECT env FROM analysis WHERE track_id=?", (track_id,)).fetchone()
        return r[0] if r and r[0] else None

    def peaks(self, track_id) -> bytes | None:
        with self.lock:
            r = self.db.execute("SELECT peaks FROM analysis WHERE track_id=?", (track_id,)).fetchone()
        return r[0] if r else None
