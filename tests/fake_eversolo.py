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

# ---- power: off/on like the real unit (FAKE_MAC, FAKE_CTRL_PORT, FAKE_WOL_PORT) ----
import asyncio as _aio, socket as _sock
FAKE_MAC = os.environ.get("FAKE_MAC", "a8:b1:c2:d3:e4:f5")
power = {"on": os.environ.get("FAKE_START_OFF") != "1", "wakes": 0, "offs": 0}


@web.middleware
async def powered(request, handler):
    if not power["on"] and request.path not in ("/log", "/knob", "/power"):
        # switched off: nothing answers (the connection just drops, as with a real unit)
        request.transport.close()
        raise web.HTTPServiceUnavailable()
    return await handler(request)


async def ctrl_model(request):
    if not power["on"]:
        request.transport.close()
        raise web.HTTPServiceUnavailable()
    return web.json_response({"model": "DMP-A8", "net_mac": FAKE_MAC.upper().replace(":", "-"), "ableRemoteBoot": True})


async def ctrl_power(request):
    if request.query.get("tag") == "poweroff" and power["on"]:
        power["offs"] += 1
        async def off():
            await _aio.sleep(1)
            power["on"] = False
        _aio.get_event_loop().create_task(off())
        log.append(("poweroff",))
    return web.json_response({"status": 200})


class _Wol(_aio.DatagramProtocol):
    def datagram_received(self, data, addr):
        mac = bytes.fromhex(FAKE_MAC.replace(":", ""))
        if data[:6] == b"\xff" * 6 and data[6:] == mac * 16 and not power["on"]:
            power["wakes"] += 1
            log.append(("wake", addr[0]))
            async def boot():
                await _aio.sleep(3)       # boots in a few seconds
                power["on"] = True
            _aio.get_event_loop().create_task(boot())


class _Ssdp(_aio.DatagramProtocol):
    """Answers an M-SEARCH sent straight to it (Tonearm's 'add by IP address')."""
    def connection_made(self, t):
        self.t = t

    def datagram_received(self, data, addr):
        if power["on"] and data.startswith(b"M-SEARCH"):
            self.t.sendto((f"HTTP/1.1 200 OK\r\nST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n"
                           f"LOCATION: http://127.0.0.1:{PORT}/desc.xml\r\nUSN: uuid:fake-eversolo-a8\r\n\r\n").encode(), addr)


async def _side_servers(app):
    loop = _aio.get_event_loop()
    await loop.create_datagram_endpoint(_Ssdp, local_addr=("0.0.0.0", int(os.environ.get("FAKE_SSDP_PORT", "41900"))))
    s = _sock.socket(_sock.AF_INET, _sock.SOCK_DGRAM)
    s.setsockopt(_sock.SOL_SOCKET, _sock.SO_REUSEADDR, 1)
    s.setsockopt(_sock.SOL_SOCKET, _sock.SO_BROADCAST, 1)
    s.bind(("0.0.0.0", int(os.environ.get("FAKE_WOL_PORT", "40009"))))
    await loop.create_datagram_endpoint(_Wol, sock=s)
    ctrl = web.Application()
    ctrl.router.add_get("/ControlCenter/getModel", ctrl_model)
    ctrl.router.add_get("/ZidooMusicControl/v2/setPowerOption", ctrl_power)

    async def sendkey(request):
        log.append(("key", request.query.get("key")))
        return web.json_response({"status": 200})
    ctrl.router.add_get("/ZidooControlCenter/RemoteControl/sendkey", sendkey)
    runner = web.AppRunner(ctrl)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.environ.get("FAKE_CTRL_PORT", "9529"))).start()


async def set_power(request):
    power["on"] = request.query.get("on") == "1"
    return web.json_response(power)


app = web.Application(middlewares=[powered])
app.on_startup.append(_side_servers)
app.router.add_get("/power", set_power)
app.router.add_get("/desc.xml", lambda r: web.Response(text=DESC, content_type="text/xml"))
for p in ("/avt", "/rc", "/cm"):
    app.router.add_post(p, control)
    app.router.add_route("SUBSCRIBE", p + "/ev", subscribe)
app.router.add_get("/knob", knob)
app.router.add_get("/log", lambda r: web.json_response({"log": log, "problems": problems, "files": st["files"], "power": power,
                                                        "art": st["art"], "state": st["state"], "vol": st["vol"]}))
web.run_app(app, port=PORT, print=None)
