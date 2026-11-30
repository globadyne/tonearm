"""Local stand-ins for MusicBrainz, Cover Art Archive, Discogs and AcoustID,
serving recorded fixtures. Used by the tests; run: python tests/mock_services.py [port]"""
import copy
import io
import json
import sys
from pathlib import Path

from aiohttp import web
from PIL import Image

FX = Path(__file__).parent / "fixtures"
load = lambda n: json.loads((FX / n).read_text())
seen = {"discogs_auth": [], "acoustid": [], "ua": set()}


def jpeg(color):
    b = io.BytesIO()
    Image.new("RGB", (600, 600), color).save(b, "JPEG")
    return b.getvalue()


async def mb_search(req):
    seen["ua"].add(req.headers.get("User-Agent"))
    return web.json_response(load("mb_search.json"))


async def mb_release(req):
    r = load("mb_release.json")
    if req.match_info["id"] != r["id"]:
        r = load("mb_search.json")["releases"][1] | {"media": [], "relations": [], "cover-art-archive": {"count": 0}}
    return web.json_response(r)


async def caa(req):
    base = f"http://{req.host}"
    d = load("caa_release.json")
    for img in d["images"]:
        img["image"] = base + "/img/" + img["types"][0].lower() + ".jpg"
        img["thumbnails"] = {k: img["image"] for k in img["thumbnails"]}
    return web.json_response(d)


async def img(req):
    return web.Response(body=jpeg((40, 80, 160) if "front" in req.match_info["name"] else (200, 200, 190)),
                        content_type="image/jpeg")


async def dg_search(req):
    seen["discogs_auth"].append(req.headers.get("Authorization"))
    if not req.headers.get("Authorization"):
        return web.json_response({"message": "You must authenticate"}, status=401)
    return web.json_response(load("discogs_search.json"))


async def dg_release(req):
    r = load("discogs_release_7955138.json")
    if req.match_info["id"] == "90410001":   # the Japanese SHM-SACD, shaped like a real entry
        r = copy.deepcopy(r) | {"id": 90410001, "title": "Trio 64", "country": "Japan", "year": 2012, "released": "2012-07-25",
                                "uri": "https://www.discogs.com/release/90410001-Bill-Evans-Trio-64",
                                "labels": [{"name": "Verve Records", "catno": "UCGU-9041"}],
                                "formats": [{"name": "SACD", "qty": "1", "descriptions": ["Album", "Reissue", "SHM-SACD", "Limited Edition"]}],
                                "identifiers": [{"type": "Barcode", "value": "4988005717696"},
                                                {"type": "Matrix / Runout", "value": "UCGU-9041 MADE IN JAPAN"}],
                                "companies": [{"name": "Universal Music Japan", "entity_type_name": "Manufactured By"}],
                                "extraartists": r["extraartists"] + [{"name": "Example Engineer", "role": "Remastered By"}],
                                "notes": "DSD master produced by Verve, 2008."}
        r["tracklist"] = r["tracklist"][:8]
    return web.json_response(r)


async def acoustid(req):
    form = await req.post()
    seen["acoustid"].append({"client": form.get("client"), "fp": (form.get("fingerprint") or "")[:8],
                             "duration": form.get("duration")})
    if not form.get("client"):
        return web.json_response({"status": "error", "error": {"message": "invalid API key"}}, status=400)
    return web.json_response(load("acoustid_lookup.json"))


async def stats(req):
    return web.json_response({k: list(v) if isinstance(v, set) else v for k, v in seen.items()})


def app():
    a = web.Application()
    a.router.add_get("/ws/2/release", mb_search)
    a.router.add_get("/ws/2/release/{id}", mb_release)
    a.router.add_get("/release/{id}", caa)
    a.router.add_get("/img/{name}", img)
    a.router.add_get("/database/search", dg_search)
    a.router.add_get("/releases/{id}", dg_release)
    a.router.add_post("/v2/lookup", acoustid)
    a.router.add_get("/_seen", stats)
    return a


if __name__ == "__main__":
    web.run_app(app(), port=int(sys.argv[1]) if len(sys.argv) > 1 else 8791, print=None)
