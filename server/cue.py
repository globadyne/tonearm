"""CUE sheets: an album kept as one big file plus a list of where its tracks start.

The library stores each track of such an album as its own row, with the real audio
file, and cue_start / cue_end in samples. Everything that opens audio goes through
source_args() / frames(), so a cue track behaves like a file of its own. Cue times are
in CD frames (1/75 s), a whole number of samples at every normal rate, and tracks of
one file join exactly: the end of one is the start of the next.

A sheet comes from a .cue file beside the audio, or from the CUESHEET tag inside it.
A .cue whose FILE entries hold one track each describes an album that's already in
separate files, and is ignored.
"""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

from . import config

SPLIT_EXTS = {".flac", ".wav", ".ape", ".wv", ".aif", ".aiff", ".m4a", ".alac", ".mp3"}
_KEY = re.compile(r"#cue\d{2,3}$")
_DISC = re.compile(r"[\s\-_,:(\[]*\b(?:cd|disc|disk)[\s_.\-]*0?(\d{1,2})\b(?:\s*of\s*\d+)?[)\]]?", re.I)


def key(audio: str, no: int) -> str:
    """The unique name of a cue track in the tracks table."""
    return f"{audio}#cue{no:02d}"


def real_path(path: str) -> str:
    return _KEY.sub("", path)


def _text(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    # Japanese rips are usually Shift-JIS; anything else old is Windows-1252
    try:
        t = data.decode("cp932")
        if re.search(r"[\u3040-\u30ff\u4e00-\u9fff]{2,}", t):
            return t
    except UnicodeDecodeError:
        pass
    return data.decode("cp1252", "replace")


def _value(rest: str) -> str:
    rest = rest.strip()
    m = re.match(r'"(.*)"', rest)
    return (m.group(1) if m else rest).strip()


def _time(s: str) -> int | None:
    m = re.fullmatch(r"(\d+):(\d{1,2}):(\d{1,2})", s.strip())
    return (int(m[1]) * 60 + int(m[2])) * 75 + int(m[3]) if m else None


def parse(text: str) -> dict:
    """{"title","performer","rem":{},"catalog","files":[{"name","tracks":[{"no","title","performer","start"}]}]}
    start is INDEX 01 in CD frames."""
    sheet = {"title": None, "performer": None, "rem": {}, "catalog": None, "files": []}
    f = t = None
    for line in text.splitlines():
        word, _, rest = line.strip().partition(" ")
        word = word.upper()
        if word == "FILE":
            m = re.match(r'\s*"(.*)"|\s*(.+?)(?:\s+\w+)?$', rest)
            f, t = {"name": (m[1] or m[2]).strip() if m else "", "tracks": []}, None
            sheet["files"].append(f)
        elif word == "TRACK" and f is not None:
            no, _, kind = rest.strip().partition(" ")
            t = {"no": int(no) if no.isdigit() else len(f["tracks"]) + 1, "title": None, "performer": None,
                 "songwriter": None, "start": None, "audio": kind.strip().upper() == "AUDIO"}
            f["tracks"].append(t)
        elif word == "INDEX" and t is not None:
            n, _, at = rest.strip().partition(" ")
            if n.isdigit() and int(n) == 1:
                t["start"] = _time(at)
        elif word in ("TITLE", "PERFORMER", "SONGWRITER"):
            (t if t is not None else sheet)[word.lower()] = _value(rest) or None
        elif word == "CATALOG":
            sheet["catalog"] = _value(rest)
        elif word == "REM":
            k, _, v = rest.strip().partition(" ")
            sheet["rem"].setdefault(k.upper(), _value(v))
    for f in sheet["files"]:
        f["tracks"] = [t for t in f["tracks"] if t["audio"] and t["start"] is not None]
    return sheet


@lru_cache(maxsize=20_000)
def _read(path: str, mtime: float, size: int) -> dict | None:
    try:
        return parse(_text(Path(path).read_bytes()))
    except Exception:
        return None


def folder_sheets(folder: str, files: list[str]) -> dict[str, tuple[dict, int, str]]:
    """{audio file name: (sheet, index of its FILE entry, signature)} for the album images in a folder."""
    cues = [n for n in files if n.lower().endswith(".cue") and not n.startswith("._")]
    if not cues:
        return {}
    audio = {n.lower(): n for n in files
             if os.path.splitext(n)[1].lower() in SPLIT_EXTS and not n.startswith("._")}
    stems: dict[str, list[str]] = {}
    for n in audio.values():
        stems.setdefault(os.path.splitext(n)[0].lower(), []).append(n)
    out: dict[str, tuple[dict, int, str]] = {}
    # a sheet named like its audio file wins over others for the same file
    for c in sorted(cues, key=lambda c: (os.path.splitext(c)[0].lower() not in stems, c.lower())):
        p = os.path.join(folder, c)
        try:
            st = os.stat(p)
        except OSError:
            continue
        if st.st_size > 1 << 20:
            continue
        sheet = _read(p, st.st_mtime, st.st_size)
        for i, f in enumerate(sheet["files"] if sheet else []):
            if len(f["tracks"]) < 2:
                continue
            name = re.split(r"[\\/]", f["name"])[-1].lower()
            # rippers often write "album.wav" and then encode it: match the name without its extension,
            # then the cue's own name, then the folder's only audio file
            hit = audio.get(name)
            for stem in (os.path.splitext(name)[0], name, os.path.splitext(c)[0].lower()):
                if hit is None and len(stems.get(stem, [])) == 1 and (stem != os.path.splitext(c)[0].lower() or len(sheet["files"]) == 1):
                    hit = stems[stem][0]
            if hit is None and len(audio) == 1 and len(sheet["files"]) == 1:
                hit = next(iter(audio.values()))
            if hit and hit not in out:
                out[hit] = (sheet, i, f"{c}|{st.st_mtime}|{st.st_size}")
    return out


def split(audio: Path, tags: dict, sheet: dict, file_index: int = 0) -> list[tuple[str, dict]]:
    """[(key, tags)] for the tracks of one audio file, or [] when the sheet doesn't fit it."""
    rate = tags.get("sample_rate")
    total = frames({"path": str(audio), "sample_rate": rate, "duration": tags.get("duration")}) if rate else 0
    if tags.get("is_dsd") or not total or file_index >= len(sheet["files"]):
        return []
    ts = sheet["files"][file_index]["tracks"]
    starts = [t["start"] * rate // 75 for t in ts]
    if len(ts) < 2 or starts != sorted(set(starts)) or starts[-1] >= total:
        return []
    rem = sheet["rem"]
    album = sheet["title"] or tags["album"]
    disc = None
    if rem.get("DISCNUMBER", "").split("/")[0].isdigit():
        disc = int(rem["DISCNUMBER"].split("/")[0])
    m = _DISC.search(album)
    if m and m.start() > 0:                       # "Album (CD 2)": same album, disc 2
        disc, album = disc or int(m[1]), (album[:m.start()] + album[m.end():]).strip() or album
    if disc is None:
        m = _DISC.search(audio.stem)
        disc = int(m[1]) if m else (file_index + 1 if sum(len(f["tracks"]) > 1 for f in sheet["files"]) > 1 else tags["disc_no"])
    artist = sheet["performer"] or tags["album_artist"]
    if artist == "Unknown Artist" and tags["artist"] != "Unknown Artist":
        artist = tags["artist"]
    year = re.search(r"\d{4}", rem.get("DATE", ""))
    out = []
    for n, t in enumerate(ts):
        end = starts[n + 1] if n + 1 < len(ts) else total
        out.append((key(str(audio), t["no"]), {
            **tags, "title": t["title"] or f"Track {t['no']}", "artist": t["performer"] or artist,
            "album_artist": artist, "album": album, "track_no": t["no"], "disc_no": disc,
            "year": int(year[0]) if year else tags["year"], "genre": rem.get("GENRE") or tags["genre"],
            "composer": t["songwriter"] or tags["composer"],
            "barcode": tags["barcode"] or (sheet["catalog"] if (sheet["catalog"] or "").strip("0") else None),
            "duration": (end - starts[n]) / rate, "cue_start": starts[n], "cue_end": end}))
    return out


# ---------------- opening a track's audio ----------------
def is_cue(track: dict) -> bool:
    return track.get("cue_end") is not None


def ext(track: dict) -> str:
    """The extension a track has when it's sent as a file (cue tracks are cut out as FLAC)."""
    return ".flac" if is_cue(track) else Path(track["path"]).suffix.lower()


def frames(track: dict) -> int:
    """The track's sample count (exact for FLAC and cue tracks, else from the stated length)."""
    if is_cue(track):
        return track["cue_end"] - track["cue_start"]
    import mutagen
    f = mutagen.File(track["path"])
    info = getattr(f, "info", None)
    if info is None:
        raise RuntimeError(f"can't read the length of {track['path']}")
    n = getattr(info, "total_samples", None)          # FLAC states it exactly
    if n and getattr(info, "sample_rate", track["sample_rate"]) == track["sample_rate"]:
        return int(n)
    return round(info.length * track["sample_rate"])


def source_args(track: dict, start: float = 0.0, duration: float | None = None) -> list[str]:
    """ffmpeg input arguments for a track, from `start` seconds into it. ffmpeg rounds the
    times to the nearest sample, so microseconds are exact enough at every rate."""
    if is_cue(track):
        rate = track["sample_rate"]
        left = (track["cue_end"] - track["cue_start"]) / rate - start
        duration = max(0.0, left if duration is None else min(left, duration))
        start += track["cue_start"] / rate
    args = ["-ss", f"{start:.6f}"] if start > 0 else []
    if duration is not None:
        args += ["-t", f"{duration:.6f}"]
    return args + ["-i", track["path"]]
