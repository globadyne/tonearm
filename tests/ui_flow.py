"""The web app, used the way a person would: every name goes where you'd expect,
versions fan out, going back lands where you were, and edits show at once.

Needs a running server with a player connected (agent --null) and a library that
has at least one work in several versions:
    TONEARM_URL=http://127.0.0.1:8686 python3 tests/ui_flow.py"""
import asyncio, json, os, sys, urllib.request
from playwright.async_api import async_playwright

B = os.environ.get("TONEARM_URL", "http://127.0.0.1:8686")
get = lambda p: json.load(urllib.request.urlopen(B + p))
Z = [z["id"] for z in get("/api/zones") if z["kind"] == "agent"][0]
works = get("/api/works")
many = max((w for w in works if len(w["versions"]) > 1), key=lambda w: len(get("/api/album/" + w["versions"][0]["id"])["tracks"]))
single = next(w for w in works if len(w["versions"]) == 1)
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {detail}"))


async def run(p, size, phone):
    b = await p.chromium.launch()
    errs = []
    ctx = await b.new_context(viewport=size, has_touch=phone, is_mobile=phone)
    pg = await ctx.new_page()
    pg.on("pageerror", lambda e: errs.append(str(e)))
    await pg.add_init_script(f"localStorage.setItem('zone', JSON.stringify('{Z}'))")
    at = lambda: pg.evaluate("location.hash")
    wait = pg.wait_for_timeout
    zone = lambda: next(z for z in get("/api/zones") if z["id"] == Z)

    async def go(h, ms=700):
        await pg.evaluate("h => location.hash = h", h); await wait(ms)

    print("—", "phone" if phone else "computer")
    await pg.goto(B + "/#/library"); await wait(1500)
    check("Each work appears once", await pg.locator(".card").count() == min(len(works), 120))
    card = pg.locator(f'.card[data-w="{many["id"]}"]')
    await card.locator(".t").click(); await wait(500)
    check("Tapping a stack fans out its versions", await pg.locator(".fan .fan-v").count() == len(many["versions"]) and await at() == "#/library")
    await pg.locator(".fan [data-shut]").click(); await wait(200)
    check("Stack puts them back", await pg.locator(".fan").count() == 0 and await card.is_visible())
    await card.locator(".t").click(); await wait(400)
    await pg.locator(".fan .fan-v").nth(1).click(); await wait(700)
    check("A fanned version opens its album", await at() == "#/album/" + many["versions"][1]["id"], await at())
    check("Album has a tab per version", await pg.locator(".vtabs a").count() == len(many["versions"]))
    await pg.locator(".vtabs a").first.click(); await wait(500)
    check("A tab switches version", await at() == "#/album/" + many["versions"][0]["id"] and await pg.locator('.vtabs a[aria-current="true"]').count() == 1)
    await pg.locator("#back").click(); await wait(600)
    check("Back leaves the album, versions still fanned out", await at() == "#/library" and await pg.locator(".fan .fan-v").count() == len(many["versions"]), await at())
    await pg.locator(f'.card[data-w="{single["id"]}"] .t').click(); await wait(600)
    check("A single version opens straight away", await at() == "#/album/" + single["versions"][0]["id"], await at())
    await pg.locator(".album-artist a").click(); await wait(600)
    check("Album artist opens the artist", (await at()).startswith("#/artist/") and await pg.locator("h1").first.inner_text() == single["artist"], await at())
    await pg.locator("#back").click(); await wait(500)
    check("Back returns to the album", (await at()).startswith("#/album/"), await at())

    # filters
    await go("#/library")
    media = {v.get("medium") for w in works for v in w["versions"]} - {None}
    if "Vinyl" in media:
        await pg.locator('.words [data-f="Vinyl"]').click(); await wait(200)
        n = sum(any(v.get("medium") == "Vinyl" for v in w["versions"]) for w in works)
        check("Vinyl shows works that have a vinyl version", await pg.locator(".card").count() == n, await pg.locator(".card").count())
        check("and puts that version in front", "LP" in (await pg.locator(".card .m").first.inner_text())[:3])
    await pg.locator('[data-facet="decade"]').click(); await wait(200)
    await pg.locator(".words.sub button").first.click(); await wait(200)
    check("A decade narrows the library", 0 < await pg.locator(".card").count() < len(works) + 1 and "s" in await pg.locator('[data-facet="decade"]').inner_text())
    await pg.locator('.words [data-f=""]').click(); await wait(200)
    check("All brings everything back", await pg.locator(".card").count() == min(len(works), 120))

    # playing
    await go("#/album/" + many["versions"][0]["id"])
    await pg.locator("#a-play").click(); await wait(1800)
    check("Play starts this version", zone()["now_playing"]["album_id"] == many["versions"][0]["id"])
    check("The playing track is marked", await pg.locator("tr.playing").count() == 1)
    if phone:
        await pg.locator("#t-title").click(); await wait(900)
        check("Tapping the player bar opens Now Playing", await at() == "#/now", await at())
    else:
        await pg.locator("#t-title a").click(); await wait(500)
        check("Player bar title opens the album", (await at()).startswith("#/album/"), await at())
        await pg.locator(".t-cover").click(); await wait(900)
        check("Player bar cover opens Now Playing", await at() == "#/now", await at())
    if await pg.locator("#np-ver").count():
        await pg.locator("button#np-ver").click(); await wait(800)
        to = pg.locator("#sw [data-to]")
        check("Switch version lists the others", await to.count() >= 1)
        await to.first.click(); await wait(1500)
        check("and carries on in the one you tap", zone()["now_playing"]["album_id"] != many["versions"][0]["id"] and zone()["position"] > .5, zone()["now_playing"])
    await pg.locator("[data-zp-open]:visible").first.click(); await wait(400)
    check("The zone's name opens volume and zone controls", await pg.locator("#zpanel").is_visible())
    await pg.keyboard.press("Escape")
    await pg.locator("#np-up").click(); await wait(700)
    check("Up next opens the queue", await at() == "#/queue", await at())
    await pg.locator("#back").click(); await wait(500)
    check("Back returns to Now Playing", await at() == "#/now", await at())
    await pg.locator(".np-artist a").first.click(); await wait(500)
    check("Now Playing artist opens the artist", (await at()).startswith("#/artist/"), await at())

    # search
    await go("#/library")
    if phone:
        await pg.locator("#q-open").click()
    await pg.locator("#q").type(many["title"][:5], delay=60); await wait(900)
    check("Search finds the album", await pg.locator(".card").count() >= len(many["versions"]) and await pg.locator("#q").is_visible())
    before = zone()["now_playing"]["id"]
    if await pg.locator("table.tracks .lnk").count():
        await pg.locator("table.tracks .lnk").first.click(); await wait(500)
        check("A link in the results doesn't start playback", (await at()).startswith("#/artist/") and zone()["now_playing"]["id"] == before, await at())
        await pg.go_back(); await wait(500)
    await pg.go_back(); await wait(500)
    check("One step back leaves the search", await at() == "#/library", await at())

    # an edit shows at once
    aid = single["versions"][0]["id"]
    await go("#/album/" + aid)
    await pg.locator("#a-edit").click(); await wait(500)
    word = "XT-" + ("P" if phone else "C") + "-1A"
    await pg.locator('#prov [name="pressing.matrix"]').fill(word)
    await pg.locator('#prov button[type="submit"]').click(); await wait(900)
    check("A saved matrix number appears on the sleeve", word in await pg.locator("#sleeve").inner_text())
    await go("#/library"); await go("#/album/" + aid, 300)
    check("and is there when you come back", word in await pg.locator("#sleeve").inner_text())

    # every section, reachable and drawn
    for name, h, sel in (("Home", "#/", "#synopsis"), ("Versions", "#/versions", ".vlist .fan"), ("Artists", "#/artists", ".list li"),
                         ("Zones", "#/zones", ".zone-card"), ("Settings", "#/settings", ".themes"), ("Side by side", "#/work/" + many["id"], ".vtable")):
        await go(h)
        over = await pg.evaluate("document.documentElement.scrollWidth - innerWidth")
        check(f"{name} draws and fits", await pg.locator(sel).count() and over <= 0, over)
    nav = ".tabbar" if phone else ".topnav"
    for name, h in (("Home", "#/"), ("Library", "#/library"), ("Versions", "#/versions")):
        await pg.locator(f"{nav} a", has_text=name).click(); await wait(400)
        check(f"{name} in the main navigation", await at() == h and await pg.locator(f'{nav} a[aria-current="page"]').inner_text() == name)

    # restarted without the server: the last copy is still there
    await pg.reload(); await wait(800)
    await pg.route("**/api/works", lambda r: r.abort())
    await go("#/library", 500)
    check("The library shows from this device's own copy", await pg.locator(".card").count() > 0)
    check("No script errors", not errs, errs[:3])
    await b.close()


async def main():
    async with async_playwright() as p:
        await run(p, {"width": 1280, "height": 860}, False)
        await run(p, {"width": 390, "height": 844}, True)
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)

asyncio.run(main())
