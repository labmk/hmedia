"""HMfoto's compact timeline bar (hmedia#217, hmobile#151), in Chromium and WebKit.

Against a SCRATCH instance with the `photos` profile and invented pictures
(never the operator's media): the issue's verify line, measured rather than
read back. Phone, phone with large text, and desktop.

- It opens on the photos: no Random, no year ruler, no column count.
- Photos and Places are the two view tabs; Places loads the map.
- Two controls in one row - search and the Tools wrench (8.02.0; the heart, headings,
  direction and select are items of its menu) - each at
  least 44px, all the same size, each glyph painted (elementFromPoint at its
  centre lands on the button: the only visibility oracle both engines agree
  on, docs/development.md).
- Search starts as an icon; pressing it opens the field; a query narrows the
  grid and its request carries `q`; closing clears it.
- The heart sends `favorite=true` and shows only favourites.
- Headings cycles none -> day -> month with headings drawn for each.
- Select shows the bar, picks a card, Done leaves selection mode.
- A card opens the viewer and Back returns.
- The grid is full width and nothing is empty below it at the bottom edge.
- No write request leaves the page (sign-in aside), and nothing scrolls sideways.

    podman run --rm --network=host -v $PWD/tools:/w:ro -v $PWD/vendor/hmkit/tools:/hmtoken:ro \\
      mcr.microsoft.com/playwright/python:v1.49.0-jammy \\
      sh -c "pip install -q playwright==1.49.0 && python /w/foto_bar_check.py"

BASE names the scratch instance (signed in through `shot_auth`). `TABS` (default
`timeline-btn map-btn`) names the view tabs the profile draws; when it starts
with `random-btn` (paintings, recipes, memes: hmedia#221) the page must land on
Random, which must draw, step back and open its card, and the bar checks run on
the timeline tab. Without `map-btn` (recipes) Places is not checked. Prints one line per
failure and `ok` totals; exit 1 on any failure.
"""
import os
import sys

from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

BASE = os.environ.get("BASE", "http://127.0.0.1:8417")
SHOTS = os.environ.get("SHOTS", "")
TABS = os.environ.get("TABS", "timeline-btn map-btn").split()
RANDOM = TABS[0] == "random-btn"
# The bar's controls: the search toggle and the wrench (8.02.0). The heart, headings, direction and
# select moved into the Tools menu (`tool()`); the name FOUR is kept.
FOUR = ["search-toggle-btn", "tools-btn"]
CASES = [("phone", {"width": 390, "height": 844}, 1.0),
         ("phone-large", {"width": 390, "height": 844}, 1.5),
         ("desktop", {"width": 1280, "height": 900}, 1.0)]

fails = []
oks = 0


def check(cond, what):
    global oks
    if cond:
        oks += 1
    else:
        fails.append(what)
        print("FAIL", what)


def cards(page):
    return page.locator("#timeline-grid .meme-card").count()


def settle(page, ms=900):
    page.wait_for_timeout(ms)
    page.wait_for_load_state("networkidle")


def tool(page, name, close=True):
    """Press an item of the Tools menu. Filter and cycle items keep it open, so it is closed
    again unless the caller reads the item first (`close=False`)."""
    if page.locator("#tools-menu.hidden").count():
        page.click("#tools-btn")
    page.click(f'#tools-menu [data-tool="{name}"]')
    if close and not page.locator("#tools-menu.hidden").count():
        page.keyboard.press("Escape")


def tool_text(page, name):
    if page.locator("#tools-menu.hidden").count():
        page.click("#tools-btn")
    return page.inner_text(f'#tools-menu [data-tool="{name}"]').strip()


def run(p, engine, name, viewport, scale):
    tag = f"{engine}/{name}"
    browser = getattr(p, engine).launch()
    ctx = browser.new_context(viewport=viewport)
    ctx.add_cookies([shot_auth.cookie(BASE)])
    page = ctx.new_page()
    reqs, writes = [], []

    def on_request(r):
        if "/api/" not in r.url:
            return
        reqs.append(r.url)
        # Sign-in, and the sign-out a fresh page sends for a stale session.
        if r.method not in ("GET", "HEAD") and "/api/auth/" not in r.url:
            writes.append(f"{r.method} {r.url} after {page.url.split('#')[-1]!r}")
    page.on("request", on_request)

    page.goto(BASE + "/", wait_until="networkidle")
    page.wait_for_selector(".random-view" if RANDOM else "#timeline-grid .meme-card", timeout=15000)
    if scale != 1.0:
        page.evaluate(f"document.documentElement.style.fontSize = '{int(scale * 100)}%'")
    settle(page)

    if RANDOM:
        # Random is the landing tab and works: a draw, a step back, its card opens.
        check(page.get_attribute("#random-btn", "aria-selected") == "true", f"{tag}: lands on Random")
        first = page.evaluate("app.currentMemeId")
        for _ in range(4):
            page.click(".btn-another")
            settle(page, 500)
            if page.evaluate("app.currentMemeId") != first:
                break
        check(page.evaluate("app.currentMemeId") != first, f"{tag}: Random draws another")
        page.click("#random-prev")
        settle(page, 500)
        check(page.evaluate("app.currentMemeId") == first, f"{tag}: Random steps back")
        # Random's card opens by its info button: its picture is the display, not a tap target.
        page.locator(".random-view [data-on-click=openMeme]").first.click()
        settle(page)
        check(page.locator(".meme-detail, dialog.viewer[open]").count() > 0, f"{tag}: Random card opens")
        page.keyboard.press("Escape") if page.locator("dialog.viewer[open]").count() else page.go_back()
        settle(page)
        page.click("#timeline-btn")
        page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
        settle(page)
    else:
        # Opens on the photos; what went is absent.
        check(page.evaluate("location.hash") in ("#timeline", ""), f"{tag}: lands on timeline")
        check(page.locator(".random-view").count() == 0, f"{tag}: no random takeover")
        check(not page.locator("#random-btn").is_visible(), f"{tag}: no Random tab")
    check(page.locator("#scrubber").count() == 0, f"{tag}: no year ruler")
    check(page.locator("#grid-size-btn").count() == 0, f"{tag}: no column-count button")
    check(page.locator("#fav-filter-btn, #grouping-btn, #order-btn, #select-btn").count() == 0, f"{tag}: the moved buttons are gone from the bar")

    # Photos / Places tabs.
    tabs = page.evaluate("""[...document.querySelectorAll('.viewicons [role=tab]')]
        .filter(e => !e.hidden && e.offsetParent).map(e => e.id)""")
    check(tabs == TABS, f"{tag}: view tabs {tabs}")

    # The controls (five: the direction button came with 6.42.0).
    rects = page.evaluate("""(ids) => ids.map(id => {
        const b = document.getElementById(id); if (!b) return null;
        const r = b.getBoundingClientRect();
        const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
        const svg = b.querySelector('svg'); const g = svg && svg.getBoundingClientRect();
        return {w: r.width, h: r.height, top: Math.round(r.top), hit: !!hit && b.contains(hit),
                glyph: g ? [g.width, g.height] : null, label: b.getAttribute('aria-label') || ''};
    })""", FOUR)
    for cid, r in zip(FOUR, rects):
        check(r is not None, f"{tag}: {cid} present")
        if not r:
            continue
        check(r["w"] >= 44 and r["h"] >= 44, f"{tag}: {cid} {r['w']}x{r['h']} >= 44")
        check(r["hit"], f"{tag}: {cid} hit-tests to itself")
        check(r["glyph"] and r["glyph"][0] > 0 and r["glyph"][1] > 0, f"{tag}: {cid} glyph painted {r['glyph']}")
        check(bool(r["label"]), f"{tag}: {cid} accessible name")
    real = [r for r in rects if r]
    check(len({(round(r["w"]), round(r["h"])) for r in real}) == 1, f"{tag}: equal sizes")
    check(len({r["top"] for r in real}) == 1, f"{tag}: one row")

    # Full-width grid, nothing empty at the bottom edge.
    geo = page.evaluate("""() => {
        const g = document.getElementById('timeline-grid').getBoundingClientRect();
        const m = document.getElementById('main-content').getBoundingClientRect();
        const cs = getComputedStyle(document.getElementById('timeline-grid'));
        const ms = getComputedStyle(document.getElementById('main-content'));
        // The skin's own margin is the skin's (album is edge to edge, gallery is not); what
        // must not be there is a column kept for a ruler.
        return {gw: g.width, mw: m.width - parseFloat(ms.paddingLeft) - parseFloat(ms.paddingRight),
                pr: parseFloat(cs.paddingRight),
                sx: document.documentElement.scrollWidth - document.documentElement.clientWidth};
    }""")
    check(geo["pr"] == 0 and geo["gw"] >= geo["mw"] - 1, f"{tag}: full-width grid {geo}")
    check(geo["sx"] <= 0, f"{tag}: no sideways scroll {geo['sx']}")
    page.mouse.wheel(0, 600)
    settle(page, 500)
    bottom = page.evaluate(f"""() => {{
        // A quarter across, not the middle: two columns put their gap in the middle.
        const e = document.elementFromPoint({viewport['width']} / 4, innerHeight - 3);
        return e ? (e.closest('.meme-card') ? 'card' : (e.id || e.className || e.tagName)) : null;
    }}""")
    check(bottom == "card", f"{tag}: a card at the bottom edge, got {bottom!r}")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{engine}-{name}.png")
    page.evaluate("scrollTo(0, 0)")

    # Search: icon -> field -> narrowed -> closed.
    total = cards(page)
    check(page.locator("#timeline-search").is_hidden(), f"{tag}: search starts as an icon")
    page.click("#search-toggle-btn")
    check(page.locator("#timeline-search").is_visible(), f"{tag}: search field opens")
    check(page.evaluate("document.activeElement && document.activeElement.id") == "timeline-search",
          f"{tag}: field focused")
    check(page.get_attribute("#search-toggle-btn", "aria-expanded") == "true", f"{tag}: aria-expanded")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{engine}-{name}-search.png")
    reqs.clear()
    page.fill("#timeline-search", "beach")
    settle(page, 1200)
    n = cards(page)
    check(n == 5, f"{tag}: 'beach' finds the 5 invented beach pictures, got {n}")
    check(any("q=beach" in u for u in reqs), f"{tag}: query sent as q=beach")
    page.click("#search-toggle-btn")
    settle(page, 1200)
    check(page.locator("#timeline-search").is_hidden(), f"{tag}: search closes")
    check(cards(page) == total, f"{tag}: closing clears the query ({cards(page)} vs {total})")

    # Favourites.
    reqs.clear()
    tool(page, "favourites", close=False)
    settle(page, 1200)
    check(page.get_attribute('#tools-menu [data-tool="favourites"]', "aria-checked") == "true", f"{tag}: favourites checked")
    check(any("favorite=true" in u for u in reqs), f"{tag}: favorite=true requested")
    check(cards(page) == 8, f"{tag}: 8 invented favourites, got {cards(page)}")
    tool(page, "favourites")
    settle(page, 1200)
    check(cards(page) == total, f"{tag}: heart off restores")

    # Headings: none -> day -> month -> none.
    seen = []
    for _ in range(3):
        tool(page, "grouping", close=False)
        settle(page, 1200)
        seen.append((tool_text(page, "grouping"),
                     page.locator("#timeline-grid .group-head").count()))
    check(seen[0][1] > 0 and seen[1][1] > 0 and seen[2][1] == 0, f"{tag}: headings per mode {seen}")
    check(len({s[0] for s in seen}) == 3, f"{tag}: label names each mode")

    # Direction (6.42.0): newest first by default, one press asks for oldest
    # first, and the label names the way the list now runs.
    before = tool_text(page, "order")
    n_before = len(reqs)
    tool(page, "order", close=False)
    settle(page, 1200)
    check(any("order=asc" in u and "sort_by=taken" in u for u in reqs[n_before:]), f"{tag}: direction asks order=asc")
    check(tool_text(page, "order") != before, f"{tag}: direction label changes")
    tool(page, "order", close=False)
    settle(page, 1200)
    check(tool_text(page, "order") == before, f"{tag}: direction back to newest first")
    page.keyboard.press("Escape")

    # Select.
    tool(page, "select")
    check(page.locator("#select-bar").is_visible(), f"{tag}: select bar shown")
    page.locator("#timeline-grid .meme-card").first.click()
    check(page.inner_text("#select-count").strip().startswith("1"), f"{tag}: one picked")
    page.click("#select-done-btn")
    check(page.locator("#select-bar").is_hidden(), f"{tag}: Done leaves selection")

    # Viewer and back.
    page.locator("#timeline-grid .meme-card .meme-card-media").first.click()
    settle(page)
    opened = page.locator(".meme-detail, dialog.viewer[open]").count() > 0
    check(opened, f"{tag}: viewer opens")
    page.keyboard.press("Escape") if page.locator("dialog.viewer[open]").count() else page.go_back()
    settle(page)
    check(page.locator("#timeline-grid .meme-card").count() > 0, f"{tag}: back to photos")

    # Places.
    if "map-btn" not in TABS:
        check(not writes, f"{tag}: no writes {writes[:3]}")
        browser.close()
        return
    page.click("#map-btn")
    settle(page, 1500)
    check(page.evaluate("location.hash") == "#map", f"{tag}: Places opens the map view")
    check(page.get_attribute("#map-btn", "aria-selected") == "true", f"{tag}: Places tab selected")
    page.click("#timeline-btn")
    settle(page)
    check(page.get_attribute("#timeline-btn", "aria-selected") == "true", f"{tag}: Photos tab selected")

    check(not writes, f"{tag}: no writes {writes[:3]}")
    browser.close()


with sync_playwright() as p:
    for engine in os.environ.get("ENGINES", "chromium webkit").split():
        for name, vp, scale in CASES:
            try:
                run(p, engine, name, vp, scale)
            except Exception as e:  # a crash is a failure, not a pass
                check(False, f"{engine}/{name}: crashed {type(e).__name__}: {str(e)[:200]}")

print(f"ok {oks}, failed {len(fails)}")
sys.exit(1 if fails else 0)
