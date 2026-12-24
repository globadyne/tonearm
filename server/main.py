"""Tonearm Core: HTTP API, web app, media serving and zone control."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import mimetypes
import os
import re
import socket
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import analysis, config, cue, metadata, prefetch
from .library import SOURCE_MEDIA, Library
from .zones.agent import AgentZone
from .zones.airplay import AirPlayDiscovery
from .zones.base import ZoneManager
from .zones.upnp import DLNA_FLAGS, MIME, UpnpDiscovery

logging.basicConfig(level=os.environ.get("TONEARM_LOG", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("tonearm")

STATIC = Path(__file__).parent / "static"
library = Library()
analyzer = analysis.Analyzer(library)
zones = ZoneManager(library)
def _track_changed(z):
    analyzer.request(z.queue[z.index:z.index + 3])
    t = z.track_at(z.index)
    if t and z.state in ("playing", "buffering"):
        try:
            library.record_play(t, z.name)       # for Recently played
        except Exception as e:
            log.info("couldn't record play: %s", e)


zones.on_track_change = _track_changed


def _peaks_ready(track_id: int):
    """Tell web clients a waveform just became available (called from a worker thread)."""
    loop = getattr(app.state, "loop", None)
    if loop:
        loop.call_soon_threadsafe(zones.broadcast, {"type": "peaks", "track_id": track_id})


analyzer.on_done = _peaks_ready
verify_results: dict[int, dict] = {}


def lan_ip() -> str:
    if config.ADVERTISE_HOST:
        return config.ADVERTISE_HOST
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def media_base() -> str:
    return f"http://{lan_ip()}:{config.HTTP_PORT}"


def run_scan(full=False):
    def job():
        library.scan(full=full)
        zones.broadcast({"type": "library", "stats": library.stats()})
        analyzer.kick()
    threading.Thread(target=job, daemon=True, name="scan").start()


async def rescan_loop():
    while config.RESCAN_INTERVAL > 0:
        await asyncio.sleep(config.RESCAN_INTERVAL)
        run_scan()


DISCOVERY_PORT = 8687


class _DiscoveryResponder(asyncio.DatagramProtocol):
    """Answers 'TONEARM?' broadcasts so players on the network find this server
    without anyone typing an address."""

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        if data.strip() == b"TONEARM?":
            reply = json.dumps({"tonearm": 1, "port": config.HTTP_PORT, "name": socket.gethostname()}).encode()
            self.transport.sendto(reply, addr)


async def start_discovery_responder():
    loop = asyncio.get_running_loop()
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", DISCOVERY_PORT))
        transport, _ = await loop.create_datagram_endpoint(_DiscoveryResponder, sock=sock)
        return transport
    except OSError as e:
        log.info("player discovery responder unavailable (port %s): %s", DISCOVERY_PORT, e)
        return None


async def advertise_mdns():
    """Announce the server as _tonearm._tcp over Bonjour/mDNS, which is how the
    phone apps find it (phones can't rely on UDP broadcast)."""
    try:
        from zeroconf import ServiceInfo
        from zeroconf.asyncio import AsyncZeroconf
        ip = lan_ip()
        name = socket.gethostname().split(".")[0]
        info = ServiceInfo("_tonearm._tcp.local.", f"Tonearm on {name}._tonearm._tcp.local.",
                           addresses=[socket.inet_aton(ip)], port=config.HTTP_PORT,
                           properties={"name": name, "api": "1"}, server=f"{name}.local.")
        zc = AsyncZeroconf()
        await zc.async_register_service(info, allow_name_change=True)
        log.info("announced on the network as 'Tonearm on %s' (%s:%s)", name, ip, config.HTTP_PORT)
        return zc, info
    except Exception as e:
        log.info("mDNS announcement unavailable: %s", e)
        return None


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.loop = asyncio.get_running_loop()
    responder = await start_discovery_responder()
    mdns = await advertise_mdns() if os.environ.get("TONEARM_DISCOVERY", "1") != "0" else None
    analyzer.start()
    run_scan()
    tasks = [asyncio.create_task(rescan_loop())]
    discovery = os.environ.get("TONEARM_DISCOVERY", "1") != "0"
    if True:        # also without discovery: renderers listed by hand, or added by IP in Settings
        upnp = UpnpDiscovery(zones, library, media_base)
        upnp.static_only = not discovery
        zones.upnp = upnp
        tasks.append(asyncio.create_task(upnp.run()))
    if discovery:
        tasks.append(asyncio.create_task(AirPlayDiscovery(zones, library).run()))
    log.info("Tonearm Core on %s, music: %s", media_base(), ", ".join(map(str, config.MUSIC_DIRS)))
    if os.environ.get("TONEARM_OPEN_BROWSER") == "1":
        # launched by double-click: open the app once the server is accepting requests
        import webbrowser
        asyncio.get_running_loop().call_later(1.0, webbrowser.open, f"http://localhost:{config.HTTP_PORT}")
    yield
    if responder:
        responder.close()
    if mdns:
        try:
            await mdns[0].async_unregister_service(mdns[1])
            await mdns[0].async_close()
        except Exception:
            pass
    for t in tasks:
        t.cancel()
    from .zones import saved
    for z in list(zones.zones.values()):
        try:
            saved.note(z, now=True)        # before closing: that resets the position
            z.restored = False
            await z.close()
        except Exception:
            pass


app = FastAPI(title="Tonearm", lifespan=lifespan)


class SelectiveGZip:
    """Compress API and web-app responses (a 6,000-album list shrinks ~8x).
    Audio and artwork are never touched: /media must stay byte-exact with
    working Range requests for the renderers."""

    def __init__(self, app):
        from starlette.middleware.gzip import GZipMiddleware
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=1024)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and (scope["path"].startswith("/api/") or scope["path"].startswith("/static/")
                                        or scope["path"] == "/"):
            return await self.gzip(scope, receive, send)
        return await self.app(scope, receive, send)


app.add_middleware(SelectiveGZip)


# ---------------- library API ----------------
@app.get("/api/stats")
def stats():
    return {"library": library.stats(), "scan": library.scan_state, "analysis": analyzer.state,
            "progress": progress(), "ram_cache": prefetch.cache.stats(),
            "source_media": SOURCE_MEDIA}


_prog_cache: dict = {"t": 0.0, "v": None}


def progress() -> dict:
    """Scan and analysis progress: phase, percentage, counts, time left (when it can be told)."""
    now = time.time()
    st = library.scan_state
    scan = {"running": st["running"]}
    if st["running"]:
        phase = st.get("phase") or "finding"
        scan["phase"] = phase
        if phase == "finding":
            # walking the folders: compared with how many files the library had last time
            exp = st.get("expected") or 0
            scan.update(done=st["scanned"], total=exp or None,
                        percent=min(99, round(100 * st["scanned"] / exp)) if exp else None)
        elif phase == "reading":
            done = st["added"] + st["errors"]
            total = st.get("pending") or 0
            scan.update(done=done, total=total, percent=round(100 * done / total) if total else 100)
            el = now - (st.get("read_started") or now)
            if done > 20 and el > 3:
                scan["eta_s"] = round((total - done) * el / done)
        else:
            scan.update(percent=100)
    # analysis: counted from the database (cached briefly: it's a full count)
    if now - _prog_cache["t"] > 3 or _prog_cache["v"] is None:
        _prog_cache.update(t=now, v=library.analysis_counts())
    todo, total = _prog_cache["v"]
    an = {"running": analyzer.state["running"], "done": total - todo, "total": total, "to_go": todo,
          "percent": round(100 * (total - todo) / total, 1) if total else 100,
          "waiting_for_scan": bool(todo and st["running"]),
          "paused": todo > 0 and config.ANALYSIS_WORKERS <= 0}
    r = analyzer.rate()
    if r and todo:
        an["per_min"] = round(r * 60)
        an["eta_s"] = round(todo / r)
    return {"scan": scan, "analysis": an}


@app.get("/api/progress")
def get_progress():
    return progress()


@app.get("/api/info")
def info():
    """Identifies a Tonearm server to the phone apps."""
    return {"tonearm": 1, "api": 1, "name": socket.gethostname().split(".")[0],
            "library": library.stats()}


@app.post("/api/scan")
def scan(full: bool = False):
    run_scan(full)
    return {"started": True}


@app.get("/api/home")
def home():
    """The home page: what you've played, what's new, and the state of the library."""
    return {"played": library.recently_played(), "added": library.recently_added(),
            "new_versions": library.new_versions(), "week": library.week_summary(),
            "library": library.stats(), "scan": library.scan_state, "analysis": analyzer.state,
            "progress": progress()}


@app.get("/api/albums")
def albums(sort: str = "artist", artist: str | None = None, fmt: str | None = None, group: bool = False):
    return library.albums(sort=sort, artist=artist, fmt=fmt, group_versions=group)


_works: dict = {"rev": None, "body": b"", "etag": ""}
_works_lock = threading.Lock()


@app.get("/api/works")
def works(request: Request):
    """The whole library, one entry per work with its versions. Kept ready in
    memory and rebuilt only after something in the database changed."""
    with _works_lock:
        rev = library.db.total_changes
        if _works["rev"] != rev:
            body = json.dumps(library.works(), ensure_ascii=False, separators=(",", ":")).encode()
            _works.update(rev=rev, body=body, etag='"' + hashlib.sha1(body).hexdigest()[:16] + '"')
        body, etag = _works["body"], _works["etag"]
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if request.headers.get("if-none-match", "").removeprefix("W/") == etag:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


@app.get("/api/album/{album_id}")
def album(album_id: str):
    a = library.album(album_id)
    if not a:
        raise HTTPException(404)
    return a


@app.get("/api/album/{album_id}/sidecars")
def sidecars(album_id: str):
    return library.sidecars(album_id)


@app.put("/api/album/{album_id}/curation")
async def put_curation(album_id: str, request: Request):
    data = await request.json()
    try:
        rec = library.set_curation(album_id, data)
    except KeyError:
        raise HTTPException(404)
    return rec


@app.post("/api/album/{album_id}/verify")
async def verify(album_id: str):
    a = library.album(album_id)
    if not a:
        raise HTTPException(404)

    async def job():
        for t in a["tracks"]:
            verify_results[t["id"]] = {"status": "running"}
            zones.broadcast({"type": "verify", "track_id": t["id"], "result": verify_results[t["id"]]})
            res = await asyncio.to_thread(analysis.verify_track, t)
            verify_results[t["id"]] = res
            zones.broadcast({"type": "verify", "track_id": t["id"], "album_id": album_id, "result": res})
    asyncio.create_task(job())
    return {"started": True, "tracks": len(a["tracks"])}


@app.get("/api/album/{album_id}/verify")
def verify_status(album_id: str):
    a = library.album(album_id)
    if not a:
        raise HTTPException(404)
    return {t["id"]: verify_results.get(t["id"]) for t in a["tracks"]}


@app.get("/api/album/{album_id}/art-options")
def art_options(album_id: str):
    try:
        return library.art_options(album_id)
    except KeyError:
        raise HTTPException(404)


@app.get("/api/art-preview")
def art_preview(album_id: str, source: str, size: int = 300):
    """Thumbnail of a candidate image, only for images that belong to the album."""
    from io import BytesIO
    from PIL import Image
    from .library import art_bytes
    try:
        valid = {o["source"] for o in library.art_options(album_id)["options"]}
    except KeyError:
        raise HTTPException(404)
    if source not in valid:
        raise HTTPException(403)
    data = art_bytes(source)
    if not data:
        raise HTTPException(404)
    from .library import open_scaled
    img = open_scaled(data, min(size, 800))
    img.thumbnail((min(size, 800), min(size, 800)))
    out = BytesIO()
    img.save(out, "JPEG", quality=82)
    return Response(out.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})


@app.put("/api/album/{album_id}/art")
async def choose_art(album_id: str, request: Request):
    body = await request.json()
    try:
        v = library.choose_art(album_id, body.get("source"))
    except KeyError:
        raise HTTPException(404)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"art_v": v}


# ---------------- music folders (set up from the app) ----------------
HIDDEN_DIRS = {"$recycle.bin", "system volume information", "recovery", "config.msi", "windows", "program files",
               "program files (x86)", "programdata", "appdata", "proc", "sys", "dev", "run", "boot", "snap"}


def _roots() -> list[dict]:
    """Starting points for the folder browser: drives on Windows, / elsewhere, plus home and Music."""
    roots = []
    if sys.platform == "win32":
        import string
        for letter in string.ascii_uppercase:
            d = f"{letter}:\\"
            if os.path.exists(d):
                roots.append({"name": f"{letter}:", "path": d})
    else:
        roots.append({"name": "/", "path": "/"})
        for vol in ("/Volumes", "/mnt", "/media", "/music"):
            if os.path.isdir(vol):
                roots.append({"name": vol, "path": vol})
    home = Path.home()
    roots.append({"name": "Home", "path": str(home)})
    if (home / "Music").is_dir():
        roots.append({"name": "Music", "path": str(home / "Music")})
    return roots


@app.get("/api/fs")
def browse(path: str | None = None):
    """Folder names only (never file contents) for choosing music folders."""
    if not path:
        return {"path": None, "parent": None, "dirs": [], "roots": _roots(), "audio_files": 0}
    p = Path(path).expanduser()
    if not p.is_dir():
        raise HTTPException(404, "That folder doesn't exist or isn't reachable from the Tonearm server.")
    dirs, audio = [], 0
    try:
        with os.scandir(p) as it:
            for i, e in enumerate(it):
                if i > 5000:
                    break
                name = e.name
                try:
                    if e.is_dir(follow_symlinks=True):
                        if name.startswith(".") or name.lower() in HIDDEN_DIRS:
                            continue
                        dirs.append({"name": name, "path": str(p / name)})
                    elif os.path.splitext(name)[1].lower() in config.AUDIO_EXTS:
                        audio += 1
                except OSError:
                    continue
    except PermissionError:
        raise HTTPException(403, "Tonearm isn't allowed to read that folder.")
    dirs.sort(key=lambda d: d["name"].lower())
    parent = str(p.parent) if p.parent != p else None
    chain = list(reversed([p, *p.parents]))
    crumbs = [{"name": c.name or str(c), "path": str(c)} for c in chain]
    return {"path": str(p), "parent": parent, "dirs": dirs, "roots": _roots(), "audio_files": audio, "crumbs": crumbs}


@app.get("/api/music-folders")
def music_folders():
    st = library.stats()
    return {"folders": [{"path": str(d), "exists": d.is_dir()} for d in config.MUSIC_DIRS],
            "source": config.MUSIC_SOURCE, "editable": config.MUSIC_SOURCE != "env",
            "setup_needed": config.MUSIC_SOURCE == "default" and not st["tracks"],
            "data_dir": str(config.DATA_DIR)}


@app.put("/api/music-folders")
async def set_music_folders(request: Request):
    body = await request.json()
    folders = [f.strip() for f in body.get("folders") or [] if f and f.strip()]
    bad = [f for f in folders if not Path(f).expanduser().is_dir()]
    if bad:
        raise HTTPException(400, f"Not a folder Tonearm can reach: {bad[0]}")
    try:
        config.set_music_dirs([str(Path(f).expanduser()) for f in dict.fromkeys(folders)])
    except PermissionError as e:
        raise HTTPException(409, f"{e}. Change it in docker-compose.yml or the service settings.")
    run_scan()
    return music_folders()


# ---------------- online metadata (Find release) ----------------
def _lookup_album(album_id: str) -> dict:
    a = library.album(album_id)
    if not a:
        raise HTTPException(404)
    return a


@app.get("/api/metadata/settings")
def metadata_settings():
    return metadata.settings.public()


@app.put("/api/metadata/settings")
async def put_metadata_settings(request: Request):
    metadata.settings.update(await request.json())
    return metadata.settings.public()


@app.post("/api/album/{album_id}/lookup")
async def lookup(album_id: str, request: Request):
    """Search MusicBrainz/Discogs. Body may override the query; defaults come from the album."""
    a = _lookup_album(album_id)
    body = await request.json()
    q = {"catno": body.get("catno", a.get("catalog") or a["curation"]["pressing"].get("catalog")),
         "barcode": body.get("barcode", a.get("barcode")),
         "title": body.get("title", a.get("work_title") or a["title"]),
         "artist": body.get("artist", a["album_artist"])}
    q = {k: (v or "").strip() for k, v in q.items()}
    res = await metadata.search(a, q, body.get("sources") or ["musicbrainz", "discogs"])
    res["query"] = q
    return res


@app.post("/api/album/{album_id}/identify")
async def identify(album_id: str):
    """Identify the release from the audio itself (AcoustID), for untagged rips."""
    a = _lookup_album(album_id)
    tracks = a["tracks"][:3]
    try:
        paths = [str(await cue_cache.get(t)) if cue.is_cue(t) else t["path"] for t in tracks]
        results = await metadata.acoustid_identify(paths, [t.get("lead_in") or 0 for t in tracks])
    except metadata.LookupError_ as e:
        return {"results": [], "errors": {"acoustid": str(e)}}
    return {"results": results, "errors": {}}


@app.get("/api/album/{album_id}/lookup/{source}/{rid}")
async def lookup_details(album_id: str, source: str, rid: str):
    a = _lookup_album(album_id)
    try:
        rel = await metadata.details(source, rid)
    except metadata.LookupError_ as e:
        raise HTTPException(502, str(e))
    if not rel:
        raise HTTPException(404, "release not found")
    return {"release": rel, "suggestions": metadata.suggestions(rel, a["curation"]),
            "timings": metadata.timing_comparison(rel, a["tracks"]),
            "links": a["curation"].get("links") or {}}


@app.post("/api/album/{album_id}/lookup/apply")
async def lookup_apply(album_id: str, request: Request):
    """Apply chosen fields from a release into provenance and remember the match."""
    a = _lookup_album(album_id)
    body = await request.json()
    rel = await metadata.details(body["source"], body["id"])
    if not rel:
        raise HTTPException(404, "release not found")
    chosen = set(body.get("fields") or [])
    data: dict = {}
    for s in metadata.suggestions(rel, a["curation"]):
        if s["field"] not in chosen:
            continue
        group, _, key = s["field"].partition(".")
        if key:
            data.setdefault(group, {})[key] = s["suggested"]
        else:
            data[group] = s["suggested"]
    if body.get("link", True):
        links = dict(a["curation"].get("links") or {})
        if rel["source"] == "musicbrainz":
            links.update(musicbrainz_release=rel["id"], musicbrainz_release_group=rel.get("release_group"))
        else:
            links.update(discogs_release=rel["id"], discogs_master=rel.get("master_id"))
        data["links"] = links
    rec = library.set_curation(album_id, data)
    library.rebuild_albums()     # a linked release group can regroup versions
    return {"curation": rec, "work_id": library.album(album_id)["work_id"]}


@app.post("/api/album/{album_id}/lookup/image")
async def lookup_image(album_id: str, request: Request):
    """Download a cover from the matched release into the art picker (and optionally use it)."""
    _lookup_album(album_id)
    body = await request.json()
    url = body.get("url") or ""
    if not re.match(r"^https?://([a-z0-9-]+\.)*(coverartarchive\.org|archive\.org|discogs\.com)/", url) \
            and not url.startswith(os.environ.get("TONEARM_TEST_IMAGE_BASE", "\0")):
        raise HTTPException(400, "images can only come from Cover Art Archive or Discogs")
    try:
        p = await metadata.fetch_image(album_id, url, body.get("label") or "cover")
    except metadata.LookupError_ as e:
        raise HTTPException(502, str(e))
    v = library.choose_art(album_id, f"file:{p}") if body.get("use") else None
    if not body.get("use"):
        library.rebuild_albums()
    return {"source": f"file:{p}", "art_v": v}


@app.get("/api/versions/{work_id}")
def versions(work_id: str, reference: str | None = None):
    v = library.versions(work_id, reference)
    if not v:
        raise HTTPException(404)
    return v


@app.get("/api/artists")
def artists():
    return library.artists()


@app.get("/api/artist/{key}")
def artist(key: str):
    name = library.artist_name(key)
    if not name:
        raise HTTPException(404)
    return {"key": key, "name": name}


@app.get("/api/search")
def search(q: str):
    return library.search(q) if q.strip() else {"artists": [], "albums": [], "tracks": []}


@app.get("/api/track/{track_id}")
def track(track_id: int):
    t = library.track(track_id)
    if not t:
        raise HTTPException(404)
    return t


@app.get("/api/track/{track_id}/peaks")
def peaks(track_id: int):
    p = library.peaks(track_id)
    return {"peaks": list(p) if p else None}


@app.get("/art/{album_id}/{version}.jpg")
def art_versioned(album_id: str, version: str):
    """Form used for renderers (Eversolo): .jpg path, version busts their cache."""
    return art(album_id, "l")


@app.get("/art/{album_id}")
def art(album_id: str, size: str = "l", v: str = ""):
    a = library._q("SELECT art_key FROM albums WHERE id=?", (album_id,))
    key = (a[0]["art_key"] if a else None) or album_id
    p = config.ART_DIR / (f"{key}_s.jpg" if size == "s" else f"{key}.jpg")
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/jpeg", headers={
        # an address with a cover version in it never changes what it shows
        "Cache-Control": "public, max-age=31536000, immutable" if v else "public, max-age=86400",
        "transferMode.dlna.org": "Interactive",
        "contentFeatures.dlna.org": "DLNA.ORG_PN=JPEG_LRG;DLNA.ORG_OP=01;DLNA.ORG_FLAGS=00f00000000000000000000000000000"})


# ---------------- media serving ----------------
def _dlna_headers(mime: str, seekable=True):
    flags = DLNA_FLAGS if seekable else DLNA_FLAGS.replace("OP=01", "OP=00")
    return {"transferMode.dlna.org": "Streaming",
            "contentFeatures.dlna.org": flags,
            "Accept-Ranges": "bytes" if seekable else "none"}


@app.api_route("/media/{name}", methods=["GET", "HEAD"])
async def media(name: str, request: Request):
    """Original files, byte for byte, with HTTP range support."""
    try:
        track_id = int(name.split(".")[0])
    except ValueError:
        raise HTTPException(404)
    t = library.track(track_id)
    if not t or not Path(t["path"]).exists():
        raise HTTPException(404)
    path = Path(t["path"])
    if cue.is_cue(t):
        try:
            path = await cue_cache.get(t)        # just this track, cut out of the album file
        except RuntimeError as e:
            log.warning("%s", e)
            raise HTTPException(500, "can't cut this track out of its album file")
    ext = path.suffix.lower()
    mime = MIME.get(ext, [mimetypes.guess_type(path.name)[0] or "application/octet-stream"])[0]
    size = path.stat().st_size
    headers = _dlna_headers(mime)
    rng = request.headers.get("range")
    start, end = 0, size - 1
    status = 200
    if rng and rng.startswith("bytes="):
        a, _, b = rng[6:].split(",")[0].partition("-")
        if a:
            start = int(a)
            end = int(b) if b else size - 1
        elif b:
            start = max(0, size - int(b))
        end = min(end, size - 1)
        if start > end:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(end - start + 1)
    if request.method == "HEAD":
        return Response(status_code=status, headers=headers, media_type=mime)

    cached = prefetch.cache.get(str(path))
    if cached is not None and len(cached) == size:
        async def from_ram():
            view = memoryview(cached)[start:end + 1]
            for i in range(0, len(view), 1 << 18):
                yield bytes(view[i:i + (1 << 18)])
        return StreamingResponse(from_ram(), status_code=status, headers=headers, media_type=mime)

    def body():
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1 << 16, left))
                if not chunk:
                    break
                left -= len(chunk)
                yield chunk
    return StreamingResponse(body(), status_code=status, headers=headers, media_type=mime)


@app.api_route("/transcode/{name}", methods=["GET", "HEAD"])
async def transcode(name: str, request: Request):
    """FLAC for renderers that can't take the original format.

    PCM sources keep their rate and depth (lossless). DSD becomes 24-bit PCM at
    DSD64 -> 176.4 kHz, DSD128+ -> 352.8 kHz.
    """
    track_id = int(name.split(".")[0])
    t = library.track(track_id)
    if not t:
        raise HTTPException(404)
    headers = _dlna_headers("audio/flac", seekable=False)
    if request.method == "HEAD":
        return Response(headers=headers, media_type="audio/flac")
    args = [config.FFMPEG, "-nostdin", "-v", "error", *cue.source_args(t), "-map", "0:a:0"]
    if t["is_dsd"]:
        rate = 176400 if (t["sample_rate"] or 0) <= 2822400 else 352800
        args += ["-af", config.resample_filter(rate), "-sample_fmt", "s32",
                 "-bits_per_raw_sample", "24"]
    elif (t.get("bit_depth") or 16) > 16:
        args += ["-sample_fmt", "s32", "-bits_per_raw_sample", str(min(t["bit_depth"], 24))]
    args += ["-c:a", "flac", "-compression_level", "1", "-f", "flac", "-"]

    async def body():
        proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL)
        try:
            while True:
                chunk = await proc.stdout.read(1 << 16)
                if not chunk:
                    break
                yield chunk
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
    return StreamingResponse(body(), headers=headers, media_type="audio/flac")


@app.api_route("/up/{name}", methods=["GET", "HEAD"])
async def upsampled(name: str, request: Request, z: str = "", q: int = -1):
    """A PCM track upsampled to DSD for a network renderer, as a DFF file made on the fly.

    The zone's upsampling settings apply; its neighbours in the zone's queue are
    used at gapless joins. Byte ranges work (the renderer seeks with them)."""
    from . import dsp, upstream
    try:
        track_id = int(name.split(".")[0])
    except ValueError:
        raise HTTPException(404)
    t = library.track(track_id)
    if not t or t["is_dsd"] or not Path(t["path"]).exists():
        raise HTTPException(404)
    prev = nxt = None
    zone = zones.zones.get(z) if z else None
    if zone is not None and q >= 0:
        cur = zone.track_at(q)
        if cur and cur["id"] == track_id:
            prev, nxt = zone.track_at(q - 1) if q > 0 else None, zone.track_at(q + 1)
    from . import eq as eqmod
    s = dsp.settings(z) if z else dict(dsp.DEFAULTS)
    kind = "wav" if name.endswith(".wav") else "dff"
    eqc = eqmod.engine_config(z) if z else None
    if kind == "wav" and not eqc:
        raise HTTPException(404)
    try:
        p = await upstream.plan(t, prev, nxt, s, eqc, kind)
    except Exception as e:
        log.warning("upsampled stream for %s: %s", track_id, e)
        raise HTTPException(500, "can't prepare this track")
    mime = "audio/x-dff" if kind == "dff" else "audio/wav"
    headers = _dlna_headers(mime)
    start, end, status = 0, p.size - 1, 200
    rng = request.headers.get("range")
    if rng and rng.startswith("bytes="):
        a, _, b = rng[6:].split(",")[0].partition("-")
        if a:
            start = int(a)
            end = int(b) if b else p.size - 1
        elif b:
            start = max(0, p.size - int(b))
        end = min(end, p.size - 1)
        if start > end:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{p.size}"})
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{p.size}"
    headers["Content-Length"] = str(end - start + 1)
    if request.method == "HEAD":
        return Response(status_code=status, headers=headers, media_type=mime)
    key = (track_id, z, q, kind, json.dumps(s, sort_keys=True), eqc)
    return StreamingResponse(upstream.stream(p, start, end, key), status_code=status, headers=headers, media_type=mime)


# ---------------- zones ----------------
@app.get("/api/zones")
def get_zones():
    return zones.summary()


def _zone(zone_id: str):
    try:
        return zones.get(zone_id)
    except KeyError:
        raise HTTPException(404, "zone not found")


@app.get("/api/dsp")
def dsp_info():
    """The upsampling engine: whether it's installed, its filters and modulators."""
    from . import dsp
    return {"available": bool(dsp.engine_path()), "catalogue": dsp.catalogue(), "rates": list(dsp.DSD_RATES)}


@app.get("/api/zones/{zone_id}/volume")
def zone_volume(zone_id: str):
    from . import volume
    z = _zone(zone_id)
    return {"settings": volume.settings(zone_id), "scale": z._vol_dict(),
            "native_db": list(z._native_db) if z._native_db else None}


@app.put("/api/zones/{zone_id}/volume")
async def zone_volume_set(zone_id: str, request: Request):
    """Volume display (number or dB, calibration) and safety limits for a zone."""
    from . import volume
    z = _zone(zone_id)
    s = volume.save(zone_id, await request.json())
    try:
        await z.enforce_volume_limit()       # a new, lower limit applies right away
    except Exception as e:
        log.info("couldn't apply the new limit on %s: %s", z.name, e)
    z.notify()
    return {"settings": s, "scale": z._vol_dict()}


@app.get("/api/zones/{zone_id}/dsp")
def zone_dsp(zone_id: str):
    from . import dsp
    return dsp.settings(zone_id)


@app.put("/api/zones/{zone_id}/dsp")
async def zone_dsp_set(zone_id: str, request: Request):
    """Change a zone's upsampling; if it's playing, carry on from the same spot with the new settings."""
    from . import dsp
    z = _zone(zone_id)
    s = dsp.save(zone_id, await request.json())
    try:
        if z.state in ("playing", "buffering") and z.track_at(z.index):
            await z.start(z.index, z.current_position())
    except Exception:
        # the setting is saved either way; it applies from the next track you play
        log.exception("couldn't restart %s with new upsampling settings", z.name)
    return s


# ---------------- EQ and room correction ----------------
EQ_KINDS = ("agent", "upnp")      # zones where Tonearm can process the audio


def _eq_view(z) -> dict:
    from . import dsp, eq as eqmod
    s = eqmod.settings(z.id)
    rate = 96000.0
    return {"settings": s, "supported": z.kind in EQ_KINDS, "available": bool(dsp.engine_path()) and eqmod.engine_supports(),
            "response": eqmod.response(s, rate), "effective_preamp": eqmod.effective_preamp(s),
            "active": eqmod.active(s), "filters": eqmod.filters(), "types": list(eqmod.TYPES)}


@app.get("/api/zones/{zone_id}/eq")
def zone_eq(zone_id: str):
    return _eq_view(_zone(zone_id))


@app.put("/api/zones/{zone_id}/eq")
async def zone_eq_set(zone_id: str, request: Request):
    """Change a zone's EQ; if it's playing, carry on from the same spot with it."""
    from . import eq as eqmod
    z = _zone(zone_id)
    if z.kind not in EQ_KINDS:
        raise HTTPException(400, "EQ works on Tonearm players and network streamers")
    eqmod.save(zone_id, await request.json())
    try:
        if z.state in ("playing", "buffering") and z.track_at(z.index):
            await z.start(z.index, z.current_position())
    except Exception:
        log.exception("couldn't restart %s with new EQ", z.name)
    return _eq_view(z)


@app.post("/api/eq/response")
async def eq_response(request: Request):
    """Response curve for unsaved settings (the editor's live preview)."""
    from . import eq as eqmod
    body = await request.json()
    s = {**eqmod.DEFAULTS, **body}
    s["bands"] = [b for b in (eqmod._clean_band(x) for x in body.get("bands", [])) if b]
    return {"response": eqmod.response(s), "effective_preamp": eqmod.effective_preamp(s)}


@app.post("/api/eq/import")
async def eq_import(request: Request):
    """Parametric EQ from REW / AutoEQ / Equalizer APO text."""
    from . import eq as eqmod
    text = (await request.body()).decode("utf-8", errors="ignore")
    out = eqmod.import_text(text)
    if not out["bands"] and not out["preamp"]:
        raise HTTPException(400, "No filters found. Paste lines like: Filter 1: ON PK Fc 100 Hz Gain -3 dB Q 1.4")
    return out


@app.put("/api/eq/filters")
async def eq_filter_upload(request: Request, name: str = "filter.wav"):
    """Upload a room-correction filter (impulse response WAV) as the request body."""
    from . import eq as eqmod
    body = await request.body()
    if len(body) > 200 * 1024 * 1024:
        raise HTTPException(413, "That file is over 200 MB")
    try:
        return eqmod.store_filter(name, body)
    except ValueError as e:
        raise HTTPException(400, f"Not a usable filter: {e}")


@app.delete("/api/eq/filters/{name}")
def eq_filter_delete(name: str):
    from . import eq as eqmod
    p = eqmod.CONV_DIR / Path(name).name
    if p.exists():
        p.unlink()
    return {"ok": True}


@app.post("/api/zones/{zone_id}/play")
async def zone_play(zone_id: str, request: Request):
    """Body: {track_ids:[...]} or {album_id, shuffle?}, plus optional index and position."""
    z = _zone(zone_id)
    body = await request.json()
    ids = body.get("track_ids")
    if not ids and body.get("album_id"):
        ids = library.album_track_ids(body["album_id"])
    if not ids:
        raise HTTPException(400, "nothing to play")
    if body.get("shuffle"):
        import random
        random.shuffle(ids)
    index, position = int(body.get("index", 0)), float(body.get("position", 0))

    async def go():
        try:
            await z.guard_start_volume()          # safety: never start louder than the zone's start limit
        except Exception as e:
            log.info("start volume guard on %s: %s", z.name, e)
        await z.play_tracks(ids, index, position)

    if z.kind == "upnp" and not z.online and getattr(z, "mac", None):
        # switched off: turn it on, then play (the answer comes back at once; the zone shows "waking")
        async def wake_then_play():
            if await z.power_on():
                await asyncio.sleep(2)            # renderers often need a moment after answering
                await go()
        asyncio.create_task(wake_then_play())
        z.power_state = "waking"
        return z.to_dict()
    await go()
    return z.to_dict()


@app.get("/api/zones/{zone_id}/eversolo")
def zone_eversolo(zone_id: str):
    from .zones import power
    z = _zone(zone_id)
    if not getattr(z, "eversolo", False):
        raise HTTPException(404, "Not an Eversolo")
    return power.screen_settings(z.id)


@app.put("/api/zones/{zone_id}/eversolo")
async def zone_eversolo_set(zone_id: str, request: Request):
    from .zones import power
    z = _zone(zone_id)
    if not getattr(z, "eversolo", False):
        raise HTTPException(404, "Not an Eversolo")
    st = power.save_screen_settings(z.id, await request.json())
    z._screen_on = None            # assert the right state on the next check
    return st


@app.put("/api/zones/{zone_id}/airplay")
async def zone_airplay_set(zone_id: str, request: Request):
    """{"password": "..."} saves it (null/"" removes it); {"forget_pairing": true}.
    The password is kept on the server and never sent back."""
    z = _zone(zone_id)
    if z.kind != "airplay":
        raise HTTPException(404, "Not an AirPlay device")
    body = await request.json()
    if "password" in body:
        await z.set_password((body.get("password") or "").strip() or None)
    if body.get("forget_pairing"):
        await z.forget_pairing()
    return z.airplay_info()


@app.post("/api/zones/{zone_id}/airplay/pair")
async def zone_airplay_pair(zone_id: str, request: Request):
    """{} asks the device to show a code; {"pin": "1234"} finishes; {"cancel": true}."""
    z = _zone(zone_id)
    if z.kind != "airplay":
        raise HTTPException(404, "Not an AirPlay device")
    body = await request.json()
    try:
        if body.get("cancel"):
            await z.pair_cancel()
            return {"ok": True}
        if body.get("pin") not in (None, ""):
            if not str(body["pin"]).strip().isdigit():
                raise HTTPException(400, "The code is the digits shown on the device.")
            ok = await z.pair_finish(body["pin"])
            if not ok:
                raise HTTPException(400, "That code wasn't accepted. Start again to get a new one.")
            return {"ok": True, **z.airplay_info()}
        return await z.pair_begin()
    except HTTPException:
        raise
    except Exception as e:
        log.warning("AirPlay pairing with %s failed: %s", z.name, e)
        raise HTTPException(400, f"Pairing failed: {e}")


# ---------------- streamers by IP address ----------------
def _streamer_list():
    from .zones import power
    man = power.manual()
    out = []
    for z in zones.zones.values():
        if z.kind == "upnp":
            out.append({"zone": z.id, "name": z.name, "ip": z.ip, "mac": z.mac, "online": z.online,
                        "model": z.details.get("model"), "manual": z.ip in man, "eversolo": z.eversolo})
    for ip, m in man.items():
        if not any(x["ip"] == ip for x in out):
            out.append({"zone": None, "name": None, "ip": ip, "mac": m.get("mac"), "online": False, "manual": True})
    return sorted(out, key=lambda x: ((x["name"] or "~").lower(), x["ip"] or ""))


@app.get("/api/streamers")
def streamers():
    return _streamer_list()


@app.post("/api/streamers")
async def streamer_add(request: Request):
    """Add a network streamer by IP address (and, optionally, its MAC for turning it on).
    Looks for it right away; if it's off and the MAC is given, wakes it first."""
    from .zones import power
    body = await request.json()
    ip = (body.get("ip") or "").strip()
    if not power.valid_ip(ip):
        raise HTTPException(400, "Enter an IP address like 192.168.1.50")
    mac = None
    if body.get("mac"):
        mac = power.norm_mac(body["mac"])
        if not mac:
            raise HTTPException(400, "That MAC address doesn't look right (like a8:b1:c2:d3:e4:f5)")
    power.set_manual(ip, mac)
    # a zone at that address already: just give it the MAC
    z = next((z for z in zones.zones.values() if z.kind == "upnp" and z.ip == ip), None)
    if z is not None:
        if mac:
            z.mac = mac
            power.remember(z.r.udn, mac=mac)
            z.notify()
        return {"found": True, "zone": z.id, "name": z.name, "streamers": _streamer_list()}
    up = getattr(zones, "upnp", None)
    if up is None:
        raise HTTPException(503, "Renderer discovery isn't running")
    woke = False
    for attempt in range(2):
        await up.search_once()
        z = next((z for z in zones.zones.values() if z.kind == "upnp" and z.ip == ip), None)
        if z or attempt or not mac:
            break
        # nothing answered: maybe it's off. Wake it and look again.
        woke = True
        await power.wake(mac, ip)
        for _ in range(45):
            await asyncio.sleep(2)
            if await upnp_answers(ip):
                break
    if z is None:
        return {"found": False, "woke": woke, "streamers": _streamer_list(),
                "message": f"No streamer answered at {ip}" + (" after waking it" if woke else "")
                           + ". Tonearm will keep looking for it there."}
    if mac:
        z.mac = mac
        power.remember(z.r.udn, mac=mac)
    return {"found": True, "zone": z.id, "name": z.name, "streamers": _streamer_list()}


async def upnp_answers(ip: str) -> bool:
    from .zones.upnp import ssdp_search
    return bool(await ssdp_search(timeout=1.0, host=ip))


@app.delete("/api/streamers/{ip}")
def streamer_remove(ip: str):
    from .zones import power
    power.set_manual(ip, remove=True)
    return _streamer_list()


@app.post("/api/zones/{zone_id}/transfer")
async def zone_transfer(zone_id: str, request: Request):
    """Move what's playing (queue, track and position) to another zone; this one stops."""
    src = _zone(zone_id)
    dst = _zone((await request.json()).get("to") or "")
    if dst.id == src.id:
        raise HTTPException(400, "Choose a different zone")
    if not src.queue:
        raise HTTPException(400, f"Nothing is queued on {src.name}")
    queue, index, pos = list(src.queue), src.index, src.current_position()
    was_playing = src.state in ("playing", "buffering")
    try:
        await src.stop()
    except Exception:
        log.info("transfer: couldn't stop %s", src.name)
    try:
        await dst.guard_start_volume()
    except Exception:
        pass
    await dst.play_tracks(queue, index, pos)
    if not was_playing:
        try:
            await dst.pause()
        except Exception:
            pass
    return {"from": src.to_dict(), "to": dst.to_dict()}


_sleep: dict[str, dict] = {}       # zone id -> {"at": epoch | None, "end_of_track": track index | None, "task"}


def _sleep_view(zid: str) -> dict:
    t = _sleep.get(zid)
    if not t:
        return {"active": False}
    return {"active": True, "at": t.get("at"), "end_of_track": t.get("end_of_track") is not None,
            "left": round(t["at"] - time.time()) if t.get("at") else None}


@app.get("/api/zones/{zone_id}/sleep")
def zone_sleep(zone_id: str):
    _zone(zone_id)
    return _sleep_view(zone_id)


@app.post("/api/zones/{zone_id}/sleep")
async def zone_sleep_set(zone_id: str, request: Request):
    """Sleep timer: {"minutes": n} or {"end_of_track": true}; {} cancels. Pauses the zone
    (and turns an Eversolo off, if asked with "power_off": true)."""
    z = _zone(zone_id)
    body = await request.json()
    old = _sleep.pop(zone_id, None)
    if old and old.get("task"):
        old["task"].cancel()
    if not body.get("minutes") and not body.get("end_of_track"):
        return _sleep_view(zone_id)
    entry = {"at": time.time() + float(body["minutes"]) * 60 if body.get("minutes") else None,
             "end_of_track": z.index if body.get("end_of_track") else None}

    async def run():
        try:
            while True:
                await asyncio.sleep(1)
                if entry["at"] and time.time() >= entry["at"]:
                    break
                if entry["end_of_track"] is not None and (z.index != entry["end_of_track"] or z.state == "stopped"):
                    break
            await z.pause()
            if body.get("power_off") and getattr(z, "eversolo", False):
                await z.power_off()
            log.info("sleep timer: %s paused", z.name)
        except asyncio.CancelledError:
            return
        except Exception:
            log.exception("sleep timer on %s", z.name)
        finally:
            if _sleep.get(zone_id) is entry:
                _sleep.pop(zone_id, None)
                z.notify()
    entry["task"] = asyncio.create_task(run())
    _sleep[zone_id] = entry
    z.notify()
    return _sleep_view(zone_id)


@app.post("/api/zones/{zone_id}/power")
async def zone_power(zone_id: str, request: Request):
    """{"action": "on" | "off" | "forget"}: Wake-on-LAN, the Eversolo's own power-off,
    or forget a remembered renderer that's gone for good."""
    from .zones import power
    z = _zone(zone_id)
    if z.kind != "upnp":
        raise HTTPException(400, "Power control is for network streamers")
    action = (await request.json()).get("action")
    try:
        if action == "on":
            asyncio.create_task(z.power_on())
            z.power_state = "waking"
        elif action == "off":
            if not await z.power_off():
                raise HTTPException(502, f"{z.name} didn't accept the power-off command")
        elif action == "forget":
            if z.online:
                raise HTTPException(400, f"{z.name} is on; only switched-off streamers can be forgotten")
            power.forget(z.r.udn)
            if z._poller:
                z._poller.cancel()
            if getattr(zones, "upnp", None):
                zones.upnp.known.pop(z.r.location, None)
            zones.remove(z.id)
            return {"ok": True}
        else:
            raise HTTPException(400, "action must be on, off or forget")
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    return z.to_dict()


@app.post("/api/zones/{zone_id}/control")
async def zone_control(zone_id: str, request: Request):
    z = _zone(zone_id)
    body = await request.json()
    action, value = body.get("action"), body.get("value")
    actions = {
        "toggle": z.toggle, "pause": z.pause, "resume": z.resume, "stop": z.stop,
        "next": z.next, "previous": z.previous,
    }
    if action in actions:
        await actions[action]()
    elif action == "seek":
        await z.seek(float(value))
    elif action == "repeat":
        await z.set_repeat(bool(value))
    elif action == "jump":
        await z.jump(int(value))
    elif action == "volume":
        # older apps send the device's 0-100; it goes through the same safety limits
        sc = z.vol_scale()
        await z.set_volume_display(sc.from_number(int(value)) if sc.mode != "native_db" else
                                   sc.lo + (sc.hi - sc.lo) * int(value) / 100)
    elif action == "volume_display":
        await z.set_volume_display(float(value))
    elif action == "volume_step":
        # +1 / -1 steps (keyboard, phone buttons): one device step each
        sc = z.vol_scale()
        cur = z.vol_display(sc)
        up = float(value) > 0
        if cur is not None and sc.mode == "calibrated":
            # a 0-100 renderer: one step is at least one of its positions, so it always moves
            await z.set_volume_display(sc.from_number(max(0, min(100, z.volume + (1 if up else -1)))) + (sc.step / 4 if up else -sc.step / 4))
        elif cur is not None:
            await z.set_volume_display(cur + sc.step * (1 if up else -1))
    elif action == "mute":
        await z.set_mute(bool(value))
    elif action == "device" and isinstance(z, AgentZone):
        await z.select_device(str(value))
    else:
        raise HTTPException(400, f"unknown action {action}")
    return z.to_dict()


@app.post("/api/zones/{zone_id}/queue")
async def zone_queue(zone_id: str, request: Request):
    z = _zone(zone_id)
    body = await request.json()
    op = body.get("op")
    ids = body.get("track_ids") or (library.album_track_ids(body["album_id"]) if body.get("album_id") else [])
    if op in ("add", "next"):
        await z.enqueue(ids, next_up=(op == "next"))
    elif op == "remove":
        await z.remove(int(body["index"]))
    elif op == "move":
        await z.move(int(body["from"]), int(body["to"]))
    elif op == "clear":
        await z.clear()
    else:
        raise HTTPException(400, f"unknown op {op}")
    return z.to_dict()


@app.post("/api/zones/{zone_id}/switch")
async def zone_switch(zone_id: str, request: Request):
    """Version A/B: swap the playing track for its counterpart in another version,
    at the same position. Body: {track_id}."""
    z = _zone(zone_id)
    body = await request.json()
    new_id = int(body["track_id"])
    pos = z.current_position()
    target = library.track(new_id)
    if not target:
        raise HTTPException(404)
    cur = z.track_at(z.index)
    if cur:         # the same moment in the music: lead-ins and speed differ between versions
        from .abx import Lineup
        pos = max(0.0, min(Lineup(library.lineup(cur, target), cur, target).at(pos), max(0.0, target["duration"] - 1)))
    ids = library.album_track_ids(target["album_id"])
    await z.play_tracks(ids, ids.index(new_id), pos)
    return z.to_dict()


@app.post("/api/zones/{zone_id}/compare")
async def zone_compare(zone_id: str, request: Request):
    """Compare versions of a song by ear (server/abx.py). Body: {"op": ...}
    start {track_ids: [reference first], song}; select {i}; x; match {on}; loop {start|null, seconds};
    blind {a, b}; answer {is: "A"|"B"}; score; close_blind; end {play: track_id|null}."""
    from . import abx
    z = _zone(zone_id)
    b = await request.json()
    op = b.get("op")
    if op == "start":
        if not isinstance(z, AgentZone):
            raise HTTPException(400, f"Comparing needs a PC or Mac running the Tonearm player; {z.name} can't switch fast enough")
        if not z.online:
            raise HTTPException(400, f"{z.name} is offline")
        tracks = [library.track(int(i)) for i in dict.fromkeys(b.get("track_ids") or [])]
        if len(tracks) < 2 or not all(tracks):
            raise HTTPException(400, "Choose at least two versions")
        tracks = tracks[:abx.MAX_VERSIONS]
        cur, pos = z.track_at(z.index), 0.0
        cmps = [None] + [library.lineup(tracks[0], t) for t in tracks[1:]]
        for t, c in zip(tracks, cmps):        # carry on from the spot that's playing now
            if cur and cur["id"] == t["id"] and z.state in ("playing", "paused"):
                pos = abx.Lineup(c, tracks[0], t).back(z.current_position()) if c or t is not tracks[0] else z.current_position()
        if not cur or cur["id"] not in {t["id"] for t in tracks}:
            z.queue = library.album_track_ids(tracks[0]["album_id"])
            z.base, z.index = list(z.queue), z.queue.index(tracks[0]["id"])
        await z.start_compare(abx.Session(b.get("song") or tracks[0]["title"], tracks, cmps, z.rates, pos))
        return z.to_dict()
    c = getattr(z, "compare", None)
    if not c:
        raise HTTPException(400, "No comparison is running on this zone")
    try:
        if op == "select":
            c.select(int(b["i"]))
        elif op == "x":
            c.play_x()
        elif op == "match":
            c.match = bool(b.get("on"))
        elif op == "loop":
            c.set_loop(None if b.get("start") is None else float(b["start"]), float(b.get("seconds") or 15))
        elif op == "blind":
            c.start_blind(int(b["a"]), int(b["b"]))
        elif op == "answer":
            if b.get("is") not in ("A", "B"):
                raise ValueError("answer A or B")
            c.answer(b["is"])
        elif op == "score":
            c.end_blind()
        elif op == "close_blind":
            c.close_blind()
        elif op == "end":
            pos = z.current_position()
            t = next((v for v in c.versions if v.track["id"] == b.get("play")), None)
            if t:           # carry on with that version, bit-perfect again
                ids = library.album_track_ids(t.track["album_id"])
                await z.play_tracks(ids, ids.index(t.track["id"]), max(0.0, t.lineup.at(pos)))
            else:
                await z.stop()
        else:
            raise ValueError(f"unknown op {op}")
    except ValueError as e:
        raise HTTPException(400, str(e))
    z.notify()
    return z.to_dict()


@app.get("/api/zones/{zone_id}/queue")
def zone_queue_tracks(zone_id: str):
    z = _zone(zone_id)
    return {"index": z.index, "tracks": library.tracks(z.queue)}


# ---------------- websockets ----------------
@app.websocket("/ws")
async def ws_ui(ws: WebSocket):
    await ws.accept()
    q: asyncio.Queue = asyncio.Queue(maxsize=500)
    zones.listeners.add(q)
    try:
        await ws.send_json({"type": "zones", "zones": zones.summary()})

        async def pump():
            while True:
                await ws.send_json(await q.get())

        async def ticker():
            # periodic position refresh for playing zones
            while True:
                await asyncio.sleep(1)
                playing = [z.to_dict() for z in zones.zones.values() if z.state == "playing"]
                if playing:
                    await ws.send_json({"type": "positions",
                                        "zones": {z["id"]: z["position"] for z in playing}})

        async def drain():
            while True:
                await ws.receive_text()

        await asyncio.gather(pump(), ticker(), drain())
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        zones.listeners.discard(q)


@app.websocket("/ws/agent")
async def ws_agent(ws: WebSocket):
    await ws.accept()
    zone: AgentZone | None = None
    try:
        hello = json.loads(await ws.receive_text())
        if hello.get("type") != "hello" or not hello.get("agent_id"):
            await ws.close(code=4000)
            return
        zid = "agent:" + hello["agent_id"]
        old = zones.zones.get(zid)
        if isinstance(old, AgentZone):
            # reconnect: keep the queue
            zone = old
            await zone.reattach(ws)
            zone.name = hello.get("name") or zone.name
        else:
            zone = AgentZone(hello["agent_id"], hello.get("name") or "Windows PC", ws, library, zones.notify)
            zones.add(zone)
        zone.memory = int(hello.get("memory") or 0)
        await zone.on_message({"type": "devices", "devices": hello.get("devices", []),
                               "device": hello.get("device")})
        log.info("agent connected: %s", zone.name)
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            if msg.get("text"):
                await zone.on_message(json.loads(msg["text"]))
    except (WebSocketDisconnect, RuntimeError, json.JSONDecodeError):
        pass
    finally:
        if zone and zone.ws is ws:        # not when the player has already reconnected
            await zone.close()
            zone.state = "stopped"
            zones.notify(zone)
            log.info("agent disconnected: %s", zone.name)


@app.websocket("/ws/phone")
async def ws_phone(ws: WebSocket):
    """A phone running the Tonearm app, offered as a zone (headphones, Bluetooth)."""
    from .zones.phone import PhoneZone
    await ws.accept()
    zone = None
    try:
        hello = json.loads(await ws.receive_text())
        if hello.get("type") != "hello" or not hello.get("device_id"):
            await ws.close(code=4000)
            return
        zid = "phone:" + str(hello["device_id"])[:40]
        old = zones.zones.get(zid)
        if isinstance(old, PhoneZone):
            old.ws, old.online, zone = ws, True, old
            old.name = hello.get("name") or old.name
        else:
            zone = PhoneZone(str(hello["device_id"])[:40], hello.get("name") or "Phone",
                             hello.get("platform") or "android", ws, library, zones.notify)
            zone._warm = lambda tracks, platform: (phone_cache.warm(tracks, platform), cue_cache.warm(tracks))
            zones.add(zone)
        zone.notify()
        log.info("phone connected: %s", zone.name)
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            if msg.get("text"):
                await zone.on_message(json.loads(msg["text"]))
    except (WebSocketDisconnect, RuntimeError, json.JSONDecodeError):
        pass
    finally:
        if zone and zone.ws is ws:
            zone.online = False
            if zone.state == "buffering":
                zone.state = "stopped"
            zones.notify(zone)
            log.info("phone disconnected: %s", zone.name)


class PhoneCache:
    """FLAC conversions for phones (DSD and formats phones can't play), kept on
    disk so the phone can seek in them. Recently used files stay, up to ~3 GB."""

    LIMIT = 3 << 30

    NAME = "phone"

    def __init__(self):
        self.dir = config.DATA_DIR / "cache" / self.NAME
        self.dir.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[int, asyncio.Task] = {}

    def path(self, t: dict) -> Path:
        part = f"-{t['cue_start']}-{t['cue_end']}" if cue.is_cue(t) else ""
        return self.dir / f"{t['id']}-{int(t.get('mtime') or 0)}{part}.flac"

    async def get(self, t: dict) -> Path:
        p = self.path(t)
        if p.exists():
            os.utime(p)
            return p
        job = self.jobs.get(t["id"])
        if not job or job.done():
            job = self.jobs[t["id"]] = asyncio.create_task(self._make(t, p))
        await asyncio.shield(job)
        return p

    async def _make(self, t: dict, p: Path):
        tmp = p.with_suffix(".part")
        args = self._args(t) + [str(tmp)]
        proc = await asyncio.create_subprocess_exec(*args, stderr=asyncio.subprocess.DEVNULL)
        await proc.wait()
        if proc.returncode != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"conversion failed for {t['path']}")
        tmp.replace(p)
        self._trim()

    def _args(self, t: dict) -> list[str]:
        args = [config.FFMPEG, "-nostdin", "-v", "error", "-y", *cue.source_args(t), "-map", "0:a:0", "-ac", "2"]
        if t.get("is_dsd"):
            # 24/88.2: more than the phone's own output and Bluetooth can carry
            args += ["-af", config.resample_filter(88200), "-sample_fmt", "s32", "-bits_per_raw_sample", "24"]
        elif (t.get("sample_rate") or 0) > 192000:
            args += ["-af", config.convert_filter(96000 if t["sample_rate"] % 48000 == 0 else 88200),
                     "-sample_fmt", "s32", "-bits_per_raw_sample", "24"]
        elif (t.get("bit_depth") or 16) > 16:
            args += ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"]
        return args + ["-c:a", "flac", "-compression_level", "2", "-f", "flac"]

    def _trim(self):
        files = sorted(self.dir.glob("*.flac"), key=lambda f: f.stat().st_mtime)
        total = sum(f.stat().st_size for f in files)
        while files and total > self.LIMIT:
            f = files.pop(0)
            total -= f.stat().st_size
            f.unlink(missing_ok=True)

    def warm(self, tracks: list[dict], platform: str):
        """Convert the next few tracks ahead of time, so they start instantly."""
        from .zones.phone import phone_delivery
        for t in tracks:
            if phone_delivery(t, platform)[1] and not self.path(t).exists() and t["id"] not in self.jobs:
                self.jobs[t["id"]] = asyncio.create_task(self._make(t, self.path(t)))


class CueCache(PhoneCache):
    """Tracks cut out of album images (CUE), as FLAC with the samples unchanged, for
    endpoints that play files: network renderers and phones."""
    NAME = "cue"

    def _args(self, t: dict) -> list[str]:
        args = [config.FFMPEG, "-nostdin", "-v", "error", "-y", *cue.source_args(t), "-map", "0:a:0"]
        if (t.get("bit_depth") or 16) > 16:
            args += ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"]
        return args + ["-map_metadata", "-1", "-c:a", "flac", "-compression_level", "2", "-f", "flac"]

    def warm(self, tracks: list[dict]):
        for t in tracks:
            if t and cue.is_cue(t) and not self.path(t).exists() and t["id"] not in self.jobs:
                self.jobs[t["id"]] = asyncio.create_task(self._make(t, self.path(t)))


phone_cache = PhoneCache()
cue_cache = CueCache()
prefetch.cut_ahead = cue_cache.warm


@app.api_route("/phone/{name}", methods=["GET", "HEAD"])
async def phone_file(name: str, request: Request):
    """A track converted to FLAC for a phone, served with range requests (seekable)."""
    t = library.track(int(name.split(".")[0]))
    if not t:
        raise HTTPException(404)
    try:
        p = await phone_cache.get(t)
    except Exception as e:
        raise HTTPException(500, str(e))
    return FileResponse(p, media_type="audio/flac")


# ---------------- web app ----------------
app.mount("/static", StaticFiles(directory=STATIC), name="static")
# The phone app's web build (mobile/dist), so it also runs in a phone's browser at /app
APP_WEB = Path(__file__).parent.parent / "mobile" / "dist"
if APP_WEB.is_dir():
    app.mount("/app", StaticFiles(directory=APP_WEB, html=True), name="app")


@app.get("/")
def index():
    # scripts and styles carry a fingerprint of their contents: after an update the
    # window (or browser) fetches the new ones instead of using a cached copy
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for name in ("app.js", "app.css"):
        try:
            tag = hashlib.sha1((STATIC / name).read_bytes()).hexdigest()[:10]
        except OSError:
            continue
        html = html.replace(f"/static/{name}\"", f"/static/{name}?v={tag}\"")
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})


def main():
    import uvicorn
    print(f"\nTonearm is running. Open http://{lan_ip()}:{config.HTTP_PORT} on any device on your network.\n"
          f"Music: {', '.join(map(str, config.MUSIC_DIRS))}\nData:  {config.DATA_DIR}\n")
    uvicorn.run(app, host="0.0.0.0", port=config.HTTP_PORT, log_level="warning")


if __name__ == "__main__":
    main()
