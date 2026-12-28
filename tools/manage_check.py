"""The management surface, driven through a real browser.

Covers what a unit test cannot: that the timeline keeps loading past the first
page, that the search box is IN the timeline rather than a menu item of its
own, that the size control changes what is painted, that a delete button
appears for the right person. (The admin bulk list went with Administration,
HMC#557.)

The oracles are deliberately painted ones - a rendered column count, a card
count that grows, an <img> that resolved - because every one of these bugs was
invisible to something that read the code back.

Run it against a `memes`-profile instance: Random, the another-one button and Grid size are
that profile's; the photos profile has none of them and stops at the first.

Against a SCRATCH instance signed in through `shot_auth` (docs/development.md has the recipe); the
admin and the plain person are two tokens, since HMC owns the accounts:

    podman run --rm --network=host -v $PWD/tools:/w:ro -v $PWD/vendor/hmkit/tools:/hmtoken:ro \\
      -e HMEME_URL=http://127.0.0.1:8399/ mcr.microsoft.com/playwright/python:v1.49.0-jammy \\
      sh -c "pip install -q playwright==1.49.0 && python /w/manage_check.py"
"""
import asyncio, os, sys
from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

URL = os.environ.get("HMEME_URL", "http://127.0.0.1:8399/")
ADMIN = "probeadmin"   # the two people the token names; HMC owns the accounts, nothing to create
PLAIN = "probeuser"
ENGINES = os.environ.get("HMEME_ENGINES", "chromium,webkit").split(",")

# The timeline asks for this many at a time (app.js restartTimeline).
PAGE = 40


async def open_account(page, what):
    """Reach Account or Administration through the account menu.

    They were top-level nav buttons (`#settings-btn`, `#admin-btn`) until
    2026-08-30 and are now behind the account button at the far right - which
    is itself the assertion: a harness that still finds a top-level Settings
    button is looking at the old chrome.
    """
    await page.click("#account-btn")
    await page.wait_for_selector("#account-menu:not(.hidden)", timeout=8000)
    item = await page.query_selector(f"#account-menu .account-item[data-action='{what}']")
    if item is None:
        raise AssertionError(f"no '{what}' entry behind the account button")
    await item.click()


async def sign_in(page, user, level):
    """HMC's token is the only way in: the context carries the cookie `shot_auth` signs for
    `user` at `level` (`admin` or `user`), minted now because it lives 15 minutes."""
    await page.context.add_cookies([shot_auth.cookie(URL, user, level)])
    await page.goto(URL, wait_until="networkidle")
    await page.wait_for_selector("#main-app:not(.hidden)", timeout=15000)


async def cards(page):
    return await page.evaluate("() => document.querySelectorAll('.meme-card').length")


async def check_timeline(page, problems, notes, engine):
    await page.click("#timeline-btn")
    await page.wait_for_selector(".meme-card", timeout=15000)

    # ---- the chrome (hmkit blocks/ui.md, "Where they go") ---------------
    chrome = await page.evaluate("""() => {
        const h = document.querySelector('.header');
        const r = h.getBoundingClientRect();
        const ids = ['random-btn', 'timeline-btn', 'upload-btn', 'ai-btn', 'account-btn'];
        const boxes = {};
        for (const id of ids) {
            const el = document.getElementById(id);
            if (!el) { boxes[id] = null; continue; }
            const b = el.getBoundingClientRect();
            const hit = document.elementFromPoint(
                Math.round(b.left + b.width / 2), Math.round(b.top + b.height / 2));
            boxes[id] = { w: Math.round(b.width), h: Math.round(b.height),
                          x: Math.round(b.left),
                          // #random-btn is the app's MARK, an <img> of the
                          // icon, not an svg.ic glyph (it is also the logo).
                          glyph: !!el.querySelector(id === 'random-btn' ? 'img' : 'svg.ic'),
                          named: !!(el.getAttribute('aria-label') || '').trim(),
                          painted: !!(hit && hit.closest && hit.closest('#' + id)) };
        }
        return { headerH: Math.round(r.height), boxes,
                 gone: ['categories-btn', 'collections-btn', 'settings-btn', 'logout-btn']
                        .filter(i => document.getElementById(i)) };
    }""")
    notes.append(f"{engine}: header {chrome['headerH']}px, {chrome['boxes']}")

    if chrome["gone"]:
        problems.append(f"{engine}: removed nav items still in the DOM: {chrome['gone']}")
    # It has to stay ONE ROW. It was 243px when the zones stacked, which is a
    # quarter of a phone screen before any content - and is what hid the flash.
    if chrome["headerH"] > 100:
        problems.append(f"{engine}: the header is {chrome['headerH']}px - it is stacking again")

    for cid, box in chrome["boxes"].items():
        if box is None:
            problems.append(f"{engine}: {cid} is missing")
            continue
        if not box["glyph"]:
            problems.append(f"{engine}: {cid} has no glyph - the icon module did not load")
        if not box["named"]:
            problems.append(f"{engine}: {cid} is icon-only with no accessible name")
        if min(box["w"], box["h"]) < 44:
            problems.append(f"{engine}: {cid} is {box['w']}x{box['h']} - under the 44px floor")
        if not box["painted"]:
            problems.append(f"{engine}: {cid} is not hit-testable at its own centre")

    # The account button is the LAST thing and must not move when the two
    # action buttons come and go with the view.
    account_x = chrome["boxes"]["account-btn"]["x"]

    # (10) the header is gone and the two controls are there
    if await page.query_selector("h2:text('Timeline')"):
        problems.append(f"{engine}: the Timeline header is still drawn")

    # Report a MISSING control and stop, rather than throwing on it three lines
    # later. Run against a build without the timeline bar, the first version of
    # this recorded the absence correctly and then crashed inside
    # getComputedStyle - so the bite was a stack trace instead of a finding,
    # which is the least useful way to be right.
    # The column-count control is the Grid size item of the Tools menu (8.02.0), so the wrench
    # is opened to look for it and closed again.
    missing = [sel for sel in ("#timeline-search", "#tools-btn")
               if not await page.query_selector(sel)]
    if not missing:
        await page.click("#tools-btn")
        if not await page.query_selector("#tools-menu [data-tool=grid]"):
            missing.append("#tools-menu [data-tool=grid]")
        await page.keyboard.press("Escape")
    for sel in missing:
        problems.append(f"{engine}: {sel} is missing from the timeline bar")
    if missing:
        return

    # (8) and the separate Search menu item is gone
    if await page.query_selector("#search-btn"):
        problems.append(f"{engine}: the separate Search nav item is still there")

    # the search field must clear the 16px floor or iOS zooms on focus
    size = await page.evaluate(
        "() => parseFloat(getComputedStyle(document.getElementById('timeline-search')).fontSize)")
    if size < 16:
        problems.append(f"{engine}: the search field is {size}px - iOS zooms below 16")

    # (9) INFINITE SCROLL. The sentinel used to be display:none'd whenever
    # there was more, so the observer fired exactly once and the feed stopped
    # dead at the first page. Scroll to the bottom repeatedly and watch it grow.
    first = await cards(page)
    total = await page.evaluate("""async () => {
        const r = await api.getStats();
        return r.meme_count;
    }""")
    notes.append(f"{engine}: first page {first} cards, library has {total}")

    # THE FIXTURE HAS TO CONTAIN THE CONDITION. Against a library smaller than
    # one page there is no second page to fail to load, so both assertions
    # below would report the app for the instance being small - which is the
    # harness diagnosing a collision it created (hmkit blocks/testing.md).
    # TWO pages, not one. With a library of exactly one-and-a-half pages the
    # observer fires once on load, pulls the rest before the first count is
    # even read, and "it did not grow" is then true and meaningless.
    if total <= PAGE * 2:
        notes.append(f"{engine}: only {total} memes - skipping the paging checks, "
                     f"they need more than two pages of {PAGE}")
        return
    if first < PAGE:
        problems.append(f"{engine}: first page is {first} cards, expected {PAGE}")

    # Patient, and deliberately so. The first version stopped at the FIRST
    # wait that showed no growth, so one slow page - a request that had not
    # come back inside 1.2s - was indistinguishable from a feed that cannot
    # grow, and WebKit reported the defect on a healthy build about one run in
    # three. Two consecutive quiet waits, not one, and longer waits.
    grew, quiet = first, 0
    for _ in range(10):
        await page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
        await page.wait_for_timeout(1500)
        now = await cards(page)
        if now == grew:
            quiet += 1
            if quiet >= 2:
                break
        else:
            quiet = 0
            grew = now
    notes.append(f"{engine}: after scrolling {grew} cards")
    if grew <= first:
        problems.append(f"{engine}: the feed did not grow past its first page "
                        f"({first} -> {grew}) - the observer fired once")

    # the sentinel must keep a box, which is what lets it fire again
    box = await page.evaluate("""() => {
        const l = document.getElementById('timeline-loader');
        if (!l) return null;
        const r = l.getBoundingClientRect();
        return { display: getComputedStyle(l).display, h: r.height };
    }""")
    if box and box["display"] == "none":
        problems.append(f"{engine}: the scroll sentinel is display:none - "
                        f"an element with no box can never intersect again")

    # (10) the size button changes the PAINTED column count
    before = await page.evaluate(
        "() => getComputedStyle(document.getElementById('timeline-grid')).gridTemplateColumns.split(' ').length")
    await page.click("#tools-btn")
    await page.click('#tools-menu [data-tool="grid"]')
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(400)
    after = await page.evaluate(
        "() => getComputedStyle(document.getElementById('timeline-grid')).gridTemplateColumns.split(' ').length")
    notes.append(f"{engine}: columns {before} -> {after}")
    if before == after:
        problems.append(f"{engine}: the size button did not change the columns ({before})")

    # nothing may scroll sideways at any column count
    over = await page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    if over > 1:
        problems.append(f"{engine}: the page scrolls sideways by {over}px")

    # The actions belong to the view screens only, and the account does not
    # move when they disappear.
    await open_account(page, "settings")
    await page.wait_for_selector("#export-me", timeout=15000)
    off = await page.evaluate("""() => {
        const vis = [...document.querySelectorAll('.view-action')]
            .filter(e => !e.classList.contains('hidden')).length;
        const a = document.getElementById('account-btn').getBoundingClientRect();
        return { actionsVisible: vis, accountX: Math.round(a.left) };
    }""")
    notes.append(f"{engine}: off a view -> {off}")
    if off["actionsVisible"]:
        problems.append(f"{engine}: {off['actionsVisible']} action buttons still drawn "
                        f"on a screen they do nothing on")
    if off["accountX"] != account_x:
        problems.append(f"{engine}: the account button moved {account_x} -> "
                        f"{off['accountX']} when the actions went")
    await page.click("#timeline-btn")
    await page.wait_for_selector("#timeline-search", timeout=10000)

    # (8) the box filters the feed in place
    await page.fill("#timeline-search", "zzzzznotathing")
    await page.wait_for_timeout(1500)
    empty = await cards(page)
    labelled = await page.evaluate(
        "() => document.querySelectorAll('.meme-card .tag-picture').length")
    await page.fill("#timeline-search", "")
    await page.wait_for_timeout(1500)
    back = await cards(page)
    notes.append(f"{engine}: search 'zzzzz' -> {empty} cards ({labelled} labelled "
                 f"as picture matches), cleared -> {back}")

    # NOT "zero". CLIP always returns its nearest neighbours - measured, it
    # cannot tell `qwertyuiop` from `cat` by score - so the protection is that
    # there are FEW of them and every one says it matched the picture rather
    # than the words. A page full of unlabelled results would be the failure.
    if empty > 8:
        problems.append(f"{engine}: a query matching nothing returned {empty} cards - "
                        f"that is the library coming back in a new order")
    if empty and labelled != empty:
        problems.append(f"{engine}: {empty - labelled} of {empty} results for a "
                        f"nonsense query are not labelled as picture matches")
    if back == 0:
        problems.append(f"{engine}: clearing the box did not bring the feed back")


async def check_another_button(page, problems, notes, engine):
    """The one control on the random screen, and it must not move.

    The gesture here is "next, next, next", so a button that sits under the
    meme lands somewhere different for every picture - off the screen for a
    tall one, halfway up for a short one. Measured across several memes: the
    rectangle has to be identical, and it has to be reachable without
    scrolling.
    """
    await page.click("#random-btn")
    await page.wait_for_selector(".btn-another", timeout=15000)
    boxes = []
    for _ in range(4):
        await page.wait_for_timeout(1200)
        box = await page.evaluate("""() => {
            const b = document.querySelector('.btn-another');
            if (!b) return null;
            const r = b.getBoundingClientRect();
            const hit = document.elementFromPoint(
                Math.round(r.left + r.width / 2), Math.round(r.top + r.height / 2));
            return { x: Math.round(r.left), y: Math.round(r.top),
                     h: Math.round(r.height),
                     onScreen: r.bottom <= window.innerHeight + 1 && r.top >= 0,
                     hittable: !!(hit && hit.closest && hit.closest('.btn-another')),
                     // hmedia#121: Previous is fixed to the dice's left.
                     prev: (() => { const p = document.getElementById('random-prev');
                                    if (!p) return null;
                                    const q = p.getBoundingClientRect();
                                    return { x: Math.round(q.left), y: Math.round(q.top),
                                             right: Math.round(q.right) }; })() };
        }""")
        if box is None:
            problems.append(f"{engine}: no 'another one' button on the random screen")
            return
        boxes.append(box)
        await page.click(".btn-another")

    notes.append(f"{engine}: another-one button {boxes[0]} over {len(boxes)} memes")
    if len({(b["x"], b["y"]) for b in boxes}) != 1:
        problems.append(f"{engine}: the button moved between memes: "
                        f"{[(b['x'], b['y']) for b in boxes]}")
    if len({(b["prev"] or {}).get("x") for b in boxes}) != 1:
        problems.append(f"{engine}: Previous moved between memes: "
                        f"{[b['prev'] for b in boxes]}")
    for b in boxes:
        if not b["prev"] or b["prev"]["right"] > b["x"]:
            problems.append(f"{engine}: Previous is missing or not left of the dice: {b['prev']}")
        if not b["onScreen"]:
            problems.append(f"{engine}: the button is off the screen at y={b['y']}")
        if not b["hittable"]:
            problems.append(f"{engine}: the button is not tappable at its own centre")
        if b["h"] < 44:
            problems.append(f"{engine}: the button is {b['h']}px - under the tap floor")


async def check_images(page, problems, notes, engine, who):
    grid = await page.evaluate("""() => {
        const imgs = [...document.querySelectorAll('.meme-card img')];
        return { total: imgs.length,
                 broken: imgs.filter(i => i.complete && i.naturalWidth === 0).length };
    }""")
    notes.append(f"{engine}/{who}: images {grid}")
    if grid["total"] and grid["broken"]:
        problems.append(f"{engine}/{who}: {grid['broken']} of {grid['total']} images broken")


async def check_delete_button(page, problems, notes, engine, who):
    # Since 2.6.0 NOBODY gets a delete button on a feed tile: a destructive
    # control on every tile is the thing you do least in the easiest place to
    # hit. Delete lives on the opened item. This asserted "an admin sees one on
    # every card" until 5.9.1, a rule two major versions stale.
    counts = await page.evaluate("""() => ({
        cards: document.querySelectorAll('.meme-card').length,
        buttons: document.querySelectorAll('.meme-card .meme-del').length,
    })""")
    notes.append(f"{engine}/{who}: delete buttons {counts}")
    if counts["buttons"]:
        problems.append(f"{engine}/{who}: {counts['buttons']} delete buttons on "
                        f"{counts['cards']} feed tiles - there should be none")


async def run(pw, engine, problems, notes):
    browser = await getattr(pw, engine).launch()
    ctx = await browser.new_context(viewport={"width": 390, "height": 844})
    page = await ctx.new_page()
    page.on("pageerror", lambda e: problems.append(f"{engine}: pageerror {e}"))

    await sign_in(page, ADMIN, "admin")
    await check_timeline(page, problems, notes, engine)
    await check_another_button(page, problems, notes, engine)
    # Back to the grid: measured on the random screen these saw ONE card.
    await page.click("#timeline-btn")
    await page.wait_for_selector(".meme-card", timeout=15000)
    await check_images(page, problems, notes, engine, "admin")
    await check_delete_button(page, problems, notes, engine, "admin")
    await ctx.close()

    # A plain user: no admin button, and no delete on somebody else's memes.
    ctx = await browser.new_context(viewport={"width": 390, "height": 844})
    page = await ctx.new_page()
    page.on("pageerror", lambda e: problems.append(f"{engine}/user: pageerror {e}"))
    await sign_in(page, PLAIN, "user")
    # Administration must not be OFFERED to a plain user. It lives behind the
    # account button now, so the check is that the entry is absent from the
    # menu rather than that a top-level button is hidden.
    await page.click("#account-btn")
    await page.wait_for_selector("#account-menu:not(.hidden)", timeout=8000)
    if await page.query_selector("#account-menu .account-item[data-action='admin']"):
        problems.append(f"{engine}: a plain user is offered Administration")
    await page.keyboard.press("Escape")
    await page.click("#timeline-btn")
    await page.wait_for_selector(".meme-card", timeout=15000)
    await check_images(page, problems, notes, engine, "user")
    await check_delete_button(page, problems, notes, engine, "user")
    await ctx.close()
    await browser.close()


async def main():
    problems, notes = [], []
    async with async_playwright() as pw:
        for engine in ENGINES:
            await run(pw, engine, problems, notes)
    print("\n--- notes ---")
    for n in notes:
        print(" ", n)
    print(f"\n--- {len(problems)} problems ---")
    for p in problems:
        print(" ", p)
    return 1 if problems else 0


sys.exit(asyncio.run(main()))
