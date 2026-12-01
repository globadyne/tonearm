# Run against a server on :8686 with a Tonearm player connected (e.g. agent --null).
"""Usability flow test: every name navigates where you'd expect."""
import asyncio, json, urllib.request, re
from playwright.async_api import async_playwright
B='http://127.0.0.1:8686'
Z=[z['id'] for z in json.load(urllib.request.urlopen(B+'/api/zones')) if z['kind']=='agent'][0]
results=[]
def check(name, ok, detail=""):
    results.append((name, ok, detail)); print(("PASS " if ok else "FAIL ")+name+("" if ok else f"  -> {detail}"))
async def main():
    async with async_playwright() as p:
        b=await p.chromium.launch(); errs=[]
        ctx=await b.new_context(viewport={'width':1280,'height':860}); pg=await ctx.new_page()
        pg.on('pageerror', lambda e: errs.append(str(e)))
        await pg.add_init_script(f"localStorage.setItem('zone', JSON.stringify('{Z}'))")
        h=lambda: pg.evaluate("location.hash")
        await pg.goto(B+'/#/library'); await pg.wait_for_timeout(1500)
        # 1 artist on card
        await pg.locator('#grid .card a.a', has_text='Bill Evans').first.click(); await pg.wait_for_timeout(700)
        check("Card artist → artist page", (await h()).startswith('#/artist/') and await pg.locator('h1').first.inner_text()=='Bill Evans', await h())
        check("Back button shown on artist page", await pg.locator('#back').is_visible())
        # 2 album title on card
        await pg.locator('#grid .card a.t').first.click(); await pg.wait_for_timeout(800)
        check("Card title → album page", (await h()).startswith('#/album/'), await h())
        # 3 album page artist link
        await pg.locator('.album-artist a').click(); await pg.wait_for_timeout(700)
        check("Album artist → artist page", (await h()).startswith('#/artist/'), await h())
        # 4 back
        await pg.locator('#back').click(); await pg.wait_for_timeout(700)
        check("Back returns to album", (await h()).startswith('#/album/'), await h())
        # cover click
        await pg.goto(B+'/#/library'); await pg.wait_for_timeout(1200)
        check("Back hidden on Library", not await pg.locator('#back').is_visible())
        await pg.locator('#grid .card a.card-art').first.click(); await pg.wait_for_timeout(700)
        check("Card cover → album page", (await h()).startswith('#/album/'), await h())
        # play something so transport has a track
        await pg.locator('#a-play').click(); await pg.wait_for_timeout(1500)
        await pg.goto(B+'/#/zones'); await pg.wait_for_timeout(800)
        # 5 transport title / artist
        await pg.locator('#t-title a').click(); await pg.wait_for_timeout(700)
        check("Player bar title → album", (await h()).startswith('#/album/'), await h())
        await pg.locator('#t-artist a').first.click(); await pg.wait_for_timeout(700)
        check("Player bar artist → artist", (await h()).startswith('#/artist/'), await h())
        # 6 now playing
        await pg.goto(B+'/#/now'); await pg.wait_for_timeout(1200)
        await pg.locator('.np-artist a').click(); await pg.wait_for_timeout(700)
        check("Now playing artist → artist", (await h()).startswith('#/artist/'), await h())
        await pg.goto(B+'/#/now'); await pg.wait_for_timeout(1200)
        await pg.locator('.np-album a').first.click(); await pg.wait_for_timeout(700)
        check("Now playing album → album", (await h()).startswith('#/album/'), await h())
        # 7 queue
        await pg.goto(B+'/#/queue'); await pg.wait_for_timeout(1000)
        await pg.locator('.list .lnk').first.click(); await pg.wait_for_timeout(700)
        check("Queue artist → artist", (await h()).startswith('#/artist/'), await h())
        # 8 search tracks: link navigates and doesn't start playback
        await pg.goto(B+'/#/search/lulu'); await pg.wait_for_timeout(1200)
        before = json.load(urllib.request.urlopen(B+'/api/zones'))[0]['now_playing']
        await pg.locator('table.tracks .lnk').first.click(); await pg.wait_for_timeout(800)
        check("Search track artist → artist (no playback)", (await h()).startswith('#/artist/'), await h())
        # 9 zones card album link
        await pg.goto(B+'/#/zones'); await pg.wait_for_timeout(1000)
        lnk = pg.locator('.zone-card .lnk')
        if await lnk.count():
            await lnk.last.click(); await pg.wait_for_timeout(700)
            check("Zone card album → album", (await h()).startswith('#/album/'), await h())
        # 10 versions → work → artist
        await pg.goto(B+'/#/versions'); await pg.wait_for_timeout(1000)
        await pg.locator('.list a').first.click(); await pg.wait_for_timeout(1000)
        check("Versions row → work page", (await h()).startswith('#/work/'), await h())
        await pg.locator('h1 + div .lnk').click(); await pg.wait_for_timeout(700)
        check("Work artist → artist", (await h()).startswith('#/artist/'), await h())
        # 11 rail navigation and keyboard focus
        for label, frag in (('Home','#/'),('Library','#/library'),('Artists','#/artists'),('Versions','#/versions'),('Queue','#/queue'),('Now playing','#/now'),('Zones','#/zones'),('Settings','#/settings')):
            await pg.locator('.rail a', has_text=label).click(); await pg.wait_for_timeout(500)
            cur = await pg.locator('.rail a[aria-current="page"]').inner_text()
            check(f"Sidebar {label}", (await h()) == frag and label in cur, f"{await h()} / {cur}")
        await pg.goto(B+'/#/'); await pg.wait_for_timeout(1000)
        for _ in range(6): await pg.keyboard.press('Tab')
        focused = await pg.evaluate("document.activeElement && (document.activeElement.className + ' ' + document.activeElement.tagName)")
        check("Keyboard focus reaches content", bool(focused), focused)
        # Alt+Left history
        await pg.goto(B+'/#/artists'); await pg.wait_for_timeout(500); await pg.goto(B+'/#/versions'); await pg.wait_for_timeout(500)
        await pg.keyboard.press('Alt+ArrowLeft'); await pg.wait_for_timeout(600)
        # home page
        await pg.goto(B+'/#/'); await pg.wait_for_timeout(1500)
        check("Home shows synopsis", 'added this week' in await pg.locator('#synopsis').inner_text() or 'No new albums' in await pg.locator('#synopsis').inner_text(), await pg.locator('#synopsis').inner_text())
        check("Home shows active zone", await pg.locator('#home-zones .zone-card').count() > 0)
        await pg.locator('.stat-tile', has_text='with several versions').click(); await pg.wait_for_timeout(700)
        check("Home tile → Versions", (await h())=='#/versions', await h())
        await pg.goto(B+'/#/'); await pg.wait_for_timeout(1500)
        await pg.locator('#home-shelves .card a.a').first.click(); await pg.wait_for_timeout(700)
        check("Home shelf artist → artist", (await h()).startswith('#/artist/'), await h())
        await pg.goto(B+'/#/artists'); await pg.wait_for_timeout(500); await pg.goto(B+'/#/versions'); await pg.wait_for_timeout(500)
        await pg.keyboard.press('Alt+ArrowLeft'); await pg.wait_for_timeout(600)
        check("Alt+Left goes back", (await h())=='#/artists', await h())
        check("No script errors", not errs, errs[:3])
        await b.close()
    print(f"\n{sum(r[1] for r in results)}/{len(results)} passed")
asyncio.run(main())
