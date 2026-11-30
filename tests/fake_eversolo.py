"""A stand-in for the Eversolo DMP-A8 as a DLNA renderer, strict enough to catch
the mistakes real renderers punish:

- downloads like a streamer: HEAD, then ranged GETs in 1 MB pieces, and checks
  every response (206, Content-Range, Content-Length, DLNA headers);
- gapless: on the end of a track it switches to NextURI and reports the new
  TrackURI; with no NextURI it goes to STOPPED;
- answers Seek (REL_TIME), Pause, Play, Stop, GetPositionInfo with h:mm:ss,
  GetTransportInfo, volume and mute, and lets a test turn the volume "knob";
- protocolInfo lists FLAC, WAV, DSF and DFF, as the A8 does.

Each track 'plays' for TRACK_SECONDS. GET /log returns what happened.
Run:  python3 tests/fake_eversolo.py [port]
"""
import asyncio, hashlib, html, re, sys, time
import aiohttp
from aiohttp import web

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8790
TRACK_SECONDS = 3
log, problems = [], []
st = {"uri": None, "next": None, "meta": None, "state": "NO_MEDIA_PRESENT", "t0": 0.0, "pos0": 0.0,
      "files": {}, "vol": 40, "mute": "0", "art": None}

DESC = f'''<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><specVersion><major>1</major><minor>0</minor></specVersion><device>
<deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>
<friendlyName>Eversolo DMP-A8 (test)</friendlyName><manufacturer>Eversolo</manufacturer><modelName>DMP-A8</modelName><UDN>uuid:fake-eversolo-a8</UDN>
<serviceList>
<service><serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType><serviceId>urn:upnp-org:serviceId:AVTransport</serviceId><controlURL>/avt</controlURL><eventSubURL>/avt/ev</eventSubURL><SCPDURL>/avt.xml</SCPDURL></service>
<service><serviceType>urn:schemas-upnp-org:service:RenderingControl:1</serviceType><serviceId>urn:upnp-org:serviceId:RenderingControl</serviceId><controlURL>/rc</controlURL><eventSubURL>/rc/ev</eventSubURL><SCPDURL>/rc.xml</SCPDURL></service>
<service><serviceType>urn:schemas-upnp-org:service:ConnectionManager:1</serviceType><serviceId>urn:upnp-org:serviceId:ConnectionManager</serviceId><controlURL>/cm</controlURL><eventSubURL>/cm/ev</eventSubURL><SCPDURL>/cm.xml</SCPDURL></service>
</serviceList></device></root>'''
import os
_types = ["audio/flac", "audio/x-flac", "audio/wav", "audio/x-wav", "audio/L16", "audio/mpeg", "audio/mp4"]
if not os.environ.get("FAKE_NO_DSD"):        # FAKE_NO_DSD=1: a renderer without DSD, to test conversion
    _types += ["audio/x-dsf", "audio/dsf", "audio/x-dff", "audio/dff"]
SINK = ",".join(f"http-get:*:{m}:*" for m in _types)


def problem(msg):
    problems.append(msg)
    log.append(("PROBLEM", msg))


def hms(t):
    t = max(0, int(t))
    return f"{t // 3600}:{t % 3600 // 60:02}:{t % 60:02}"


async def download(uri):
    """Fetch like a streamer: HEAD, then 1 MB ranged GETs, checking each answer."""
    h = hashlib.sha256()
    try:
        async with aiohttp.ClientSession() as s:
            async with s.head(uri) as r:
                if r.status != 200:
                    problem(f"HEAD {r.status} for {uri[-30:]}")
                size = int(r.headers.get("Content-Length") or 0)
                ctype = r.headers.get("Content-Type")
                if r.headers.get("Accept-Ranges") != "bytes" and size:
                    problem(f"no Accept-Ranges for {uri[-30:]}")
                if not r.headers.get("transferMode.dlna.org"):
                    log.append(("note", "no transferMode.dlna.org header"))
            got = 0
            if size:
                while got < size:
                    end = min(size, got + (1 << 20)) - 1
                    async with s.get(uri, headers={"Range": f"bytes={got}-{end}"}) as r:
                        if r.status != 206:
                            problem(f"range GET answered {r.status}")
                        cr = r.headers.get("Content-Range", "")
                        if cr != f"bytes {got}-{end}/{size}":
                            problem(f"Content-Range {cr!r}, wanted bytes {got}-{end}/{size}")
                        b = await r.read()
                        if len(b) != end - got + 1:
                            problem(f"short range body {len(b)} != {end - got + 1}")
                        h.update(b)
                        got += len(b)
                        if not b:
                            break
            else:   # live transcode: no length, read to the end
                async with s.get(uri) as r:
                    while chunk := await r.content.read(1 << 16):
                        h.update(chunk)
                        got += len(chunk)
            st["files"][uri] = {"sha256": h.hexdigest(), "type": ctype, "bytes": got}
    except Exception as e:
        problem(f"download failed {uri[-30:]}: {e}")


async def fetch_art(url):
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(url) as r:
                b = await r.read()
                st["art"] = {"status": r.status, "type": r.headers.get("Content-Type"), "bytes": len(b)}
    except Exception as e:
        problem(f"art fetch failed: {e}")


def position():
    if st["state"] == "PLAYING":
        return st["pos0"] + time.time() - st["t0"]
    return st["pos0"]


def tick():
    if st["state"] == "PLAYING" and position() >= TRACK_SECONDS:
        if st["next"]:
            log.append(("gapless", st["next"].split("/")[-1]))
            st.update(uri=st["next"], next=None, pos0=0.0, t0=time.time())
            asyncio.ensure_future(download(st["uri"]))
        else:
            st.update(state="STOPPED", pos0=0.0)
            log.append(("ended",))


def resp(action, svc, inner=""):
    return web.Response(headers={"Content-Type": 'text/xml; charset="utf-8"'}, text=(
        '<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
        f'<u:{action}Response xmlns:u="{svc}">{inner}</u:{action}Response></s:Body></s:Envelope>'))


def fault(code, desc):
    return web.Response(status=500, content_type="text/xml", text=(
        '<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><s:Fault>'
        '<faultcode>s:Client</faultcode><faultstring>UPnPError</faultstring><detail><UPnPError xmlns="urn:schemas-upnp-org:control-1-0">'
        f'<errorCode>{code}</errorCode><errorDescription>{desc}</errorDescription></UPnPError></detail></s:Fault></s:Body></s:Envelope>'))


async def control(req):
    body = await req.text()
    sa = req.headers.get("SOAPACTION", "").strip('"')
    if "#" not in sa:
        problem("request without a SOAPACTION header")
        return fault(401, "Invalid Action")
    svc, action = sa.split("#")
    g = lambda tag: (re.search(f"<{tag}>(.*?)</{tag}>", body, re.S) or [None, None])[1]
    if g("InstanceID") is None and action not in ("GetProtocolInfo",):
        problem(f"{action} without InstanceID")
    tick()
    if action == "GetProtocolInfo":
        return resp(action, svc, f"<Source></Source><Sink>{SINK}</Sink>")
    if action == "SetAVTransportURI":
        uri = html.unescape(g("CurrentURI") or "")
        meta = html.unescape(g("CurrentURIMetaData") or "")
        if not meta.startswith("<DIDL-Lite"):
            problem("SetAVTransportURI without DIDL-Lite metadata (the A8 shows nothing)")
        if 'protocolInfo="' not in meta:
            problem("DIDL <res> without protocolInfo")
        m = re.search(r"<upnp:albumArtURI[^>]*>(.*?)</upnp:albumArtURI>", meta)
        if m:
            asyncio.ensure_future(fetch_art(html.unescape(m.group(1))))
        st.update(uri=uri, next=None, meta=meta, state="STOPPED", pos0=0.0)
        log.append(("set", uri.split("/")[-1]))
        asyncio.ensure_future(download(uri))
    elif action == "SetNextAVTransportURI":
        st["next"] = html.unescape(g("NextURI") or "") or None
        log.append(("next", (st["next"] or "").split("/")[-1]))
    elif action == "Play":
        if not st["uri"]:
            return fault(701, "Transition not available")
        if st["state"] != "PLAYING":
            st.update(state="PLAYING", t0=time.time())
        log.append(("play",))
    elif action == "Pause":
        st.update(pos0=position(), state="PAUSED_PLAYBACK")
        log.append(("pause",))
    elif action == "Stop":
        st.update(state="STOPPED", pos0=0.0)
        log.append(("stop",))
    elif action == "Seek":
        if g("Unit") not in ("REL_TIME", "ABS_TIME"):
            return fault(710, "Seek mode not supported")
        hh, mm, ss = (g("Target") or "0:00:00").split(":")
        st.update(pos0=int(hh) * 3600 + int(mm) * 60 + float(ss), t0=time.time())
        log.append(("seek", g("Target")))
    elif action == "GetTransportInfo":
        return resp(action, svc, f"<CurrentTransportState>{st['state']}</CurrentTransportState>"
                                 "<CurrentTransportStatus>OK</CurrentTransportStatus><CurrentSpeed>1</CurrentSpeed>")
    elif action == "GetPositionInfo":
        return resp(action, svc, f"<Track>1</Track><TrackDuration>{hms(TRACK_SECONDS)}</TrackDuration>"
                                 f"<TrackMetaData>{html.escape(st['meta'] or '')}</TrackMetaData>"
                                 f"<TrackURI>{html.escape(st['uri'] or '')}</TrackURI>"
                                 f"<RelTime>{hms(position())}</RelTime><AbsTime>NOT_IMPLEMENTED</AbsTime>"
                                 "<RelCount>2147483647</RelCount><AbsCount>2147483647</AbsCount>")
    elif action == "GetMediaInfo":
        return resp(action, svc, f"<NrTracks>1</NrTracks><CurrentURI>{html.escape(st['uri'] or '')}</CurrentURI>"
                                 f"<NextURI>{html.escape(st['next'] or '')}</NextURI>")
    elif action == "GetVolume":
        return resp(action, svc, f"<CurrentVolume>{st['vol']}</CurrentVolume>")
    elif action == "SetVolume":
        st["vol"] = int(g("DesiredVolume"))
        st["db"] = None
        log.append(("vol", st["vol"]))
    elif action in ("GetVolumeDBRange", "GetVolumeDB", "SetVolumeDB") and not os.environ.get("FAKE_DB"):
        return fault(401, "Invalid Action")
    elif action == "GetVolumeDBRange":      # FAKE_DB=1: a renderer that speaks dB (-99.5 .. 0)
        return resp(action, svc, f"<MinValue>{int(-99.5 * 256)}</MinValue><MaxValue>0</MaxValue>")
    elif action == "GetVolumeDB":
        db = st.get("db") if st.get("db") is not None else (st["vol"] - 100) * 0.995
        return resp(action, svc, f"<CurrentVolume>{int(round(db * 256))}</CurrentVolume>")
    elif action == "SetVolumeDB":
        db = int(g("DesiredVolume")) / 256
        st["db"] = db
        st["vol"] = max(0, min(100, round(100 + db / 0.995)))
        log.append(("voldb", db))
    elif action == "GetMute":
        return resp(action, svc, f"<CurrentMute>{st['mute']}</CurrentMute>")
    elif action == "SetMute":
        st["mute"] = g("DesiredMute")
        log.append(("mute", st["mute"]))
    else:
        return fault(401, "Invalid Action")
    return resp(action, svc)


async def knob(req):
    st["vol"] = int(req.query["v"])
    st["db"] = None
    return web.json_response({"vol": st["vol"]})


async def subscribe(req):
    return web.Response(status=200, headers={"SID": "uuid:fake-sub", "TIMEOUT": "Second-1800"})

app = web.Application()
app.router.add_get("/desc.xml", lambda r: web.Response(text=DESC, content_type="text/xml"))
for p in ("/avt", "/rc", "/cm"):
    app.router.add_post(p, control)
    app.router.add_route("SUBSCRIBE", p + "/ev", subscribe)
app.router.add_get("/knob", knob)
app.router.add_get("/log", lambda r: web.json_response({"log": log, "problems": problems, "files": st["files"],
                                                        "art": st["art"], "state": st["state"], "vol": st["vol"]}))
web.run_app(app, port=PORT, print=None)
