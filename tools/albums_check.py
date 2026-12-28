"""Albums on hmfoto's page (hmedia#233 step B), in Chromium and WebKit.

Against a SCRATCH `photos` instance with invented pictures and two albums
(never the operator's media). ALBUM names the album with chapters, ORDER its
photo ids in album order and CHAPTERS the heading before each of them ("" for
none), as the seed made them; docs/development.md has the recipe.

- The timeline draws the Albums row: one tile per album, cover painted and hit
  where it is drawn (elementFromPoint, the oracle both engines agree on).
- A tile opens the album: the request carries `collection`, the cards come in
  album order, each chapter heading stands right before its photo.
- The jump bar names the album; the row and the scrubber are gone.
- A photo opens and Back returns to the album, still in its order.
- "Everything" leaves: the row is back and the whole archive shows.
- Typing a search leaves the album.
- No sideways page scroll, no script error, no write request.

    podman run --rm --network=host -v $PWD/tools:/w:ro -v $PWD/vendor/hmkit/tools:/hmtoken:ro \\
      -e BASE=http://127.0.0.1:8423 -e ALBUM=1 -e ORDER=6,1,4,2 -e "CHAPTERS=Arrival,,The last day," \\
      mcr.microsoft.com/playwright/python:v1.49.0-jammy \\
      sh -c "pip install -q playwright==1.49.0 && python /w/albums_check.py"

Prints one line per failure and `ok` totals; exit 1 on any failure.
"""
import os
import sys

from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

BASE = os.environ.get("BASE", "http://127.0.0.1:8423")
ALBUM = os.environ.get("ALBUM", "1")
ORDER = os.environ.get("ORDER", "6,1,4,2").split(",")
CHAPTERS = os.environ.get("CHAPTERS", "Arrival,,The last day,").split(",")
ENGINES = os.environ.get("ENGINES", "chromium,webkit").split(",")

failures, passes = [], [0]


def check(ok, what):
    if ok:
        passes[0] += 1
    else:
        failures.append(what)
        print("FAIL", what)


def settle(page, ms=900):
    page.wait_for_timeout(ms)
    page.wait_for_load_state("networkidle")


# The grid in document order: ("h", text) for a chapter heading, ("c", id) for a card.
GRID = """() => [...document.querySelectorAll('#timeline-grid > *')].map(n =>
    n.classList.contains('chapter-head') ? ['h', n.textContent.trim()] : ['c', n.dataset.id || ''])"""

# Every tile: painted (elementFromPoint at its cover's centre lands inside it) and decoded.
TILES = """() => [...document.querySelectorAll('#albums-row .album-tile')].map(t => {
    const img = t.querySelector('img'), r = img.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return {hit: !!(hit && t.contains(hit)), decoded: img.naturalWidth > 0,
            title: t.querySelector('.album-title').textContent.trim(), w: r.width};
})"""

SIDEWAYS = "() => document.scrollingElement.scrollWidth - window.innerWidth"


def expected():
    out = []
    for cid, ch in zip(ORDER, CHAPTERS):
        if ch:
            out.append(["h", ch])
        out.append(["c", cid])
    return out


def run(p, engine, name, viewport):
    tag = f"{engine}/{name}"
    browser = getattr(p, engine).launch()
    ctx = browser.new_context(viewport=viewport)
    ctx.add_cookies([shot_auth.cookie(BASE)])
    page = ctx.new_page()
    reqs, writes, errors = [], [], []

    def on_request(r):
        if "/api/" not in r.url:
            return
        reqs.append(r.url)
        if r.method not in ("GET", "HEAD") and "/api/auth/" not in r.url:
            writes.append(f"{r.method} {r.url}")
    page.on("request", on_request)
    page.on("pageerror", lambda e: errors.append(str(e)))

    page.goto(BASE + "/", wait_until="networkidle")
    page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
    settle(page)

    tiles = page.evaluate(TILES)
    check(page.locator("#albums-row").is_visible() and len(tiles) == 2, f"{tag}: albums row with 2 tiles ({len(tiles)})")
    check(all(t["hit"] and t["decoded"] for t in tiles), f"{tag}: every cover painted and hit {tiles}")
    check(page.evaluate(SIDEWAYS) <= 0, f"{tag}: no sideways scroll on the timeline")

    reqs.clear()
    page.locator(f"#albums-row .album-tile[data-args*='\"{ALBUM}\"']").click()
    settle(page)
    check(any(f"collection={ALBUM}" in u for u in reqs), f"{tag}: the album request carries collection")
    grid = page.evaluate(GRID)
    check(grid == expected(), f"{tag}: album order and chapters {grid} != {expected()}")
    check(page.locator("#timeline-jump").is_visible(), f"{tag}: jump bar names the album")
    check(page.locator("#albums-row").is_hidden(), f"{tag}: row hidden inside the album")
    strip = page.locator("#scrubber")
    check(strip.count() == 0 or strip.is_hidden(), f"{tag}: scrubber hidden inside the album")
    heads = page.locator("#timeline-grid .chapter-head")
    if heads.count():
        box = heads.first.bounding_box()
        hit = page.evaluate("([x, y]) => { const n = document.elementFromPoint(x, y); "
                            "return !!(n && n.closest('.chapter-head')); }",
                            [box["x"] + 4, box["y"] + box["height"] / 2])
        check(hit, f"{tag}: chapter heading painted where it is drawn")
    check(page.evaluate(SIDEWAYS) <= 0, f"{tag}: no sideways scroll in the album")

    page.locator("#timeline-grid .meme-card .meme-card-media").nth(1).click()
    settle(page)
    check(page.locator(".meme-detail, dialog.viewer[open]").count() > 0, f"{tag}: a photo opens")
    page.keyboard.press("Escape") if page.locator("dialog.viewer[open]").count() else page.go_back()
    settle(page, 1500)
    check(page.evaluate(GRID) == expected(), f"{tag}: Back returns to the album in order")

    page.locator("#timeline-jump [data-on-click=clearJump]").click()
    settle(page)
    check(page.locator("#albums-row").is_visible(), f"{tag}: Everything brings the row back")
    check(page.locator("#timeline-grid .chapter-head").count() == 0
          and page.locator("#timeline-grid .meme-card").count() > len(ORDER), f"{tag}: Everything shows the archive")

    page.locator(f"#albums-row .album-tile[data-args*='\"{ALBUM}\"']").click()
    settle(page)
    search = page.locator("#timeline-search")
    if not search.is_visible():
        page.locator("#search-toggle, [data-on-click='toggleSearch']").first.click()
    search.fill("zzz")
    settle(page, 1200)
    check(page.locator("#timeline-jump").is_hidden(), f"{tag}: a search leaves the album")

    check(not errors, f"{tag}: script errors {errors}")
    check(not writes, f"{tag}: write requests {writes}")
    browser.close()


def main():
    with sync_playwright() as p:
        for engine in ENGINES:
            for name, vp in (("390", {"width": 390, "height": 844}), ("1280", {"width": 1280, "height": 900})):
                run(p, engine, name, vp)
    print(f"ok {passes[0]}, failed {len(failures)}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
