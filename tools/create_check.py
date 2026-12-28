"""Does the editor actually work? Drag a caption and look at the pixels.

Written because everything in this view is invisible to a markup check: a
caption is drawn onto a canvas, moved by a pointer, and coloured by a slider.
None of that leaves a DOM node to assert about. The one question that matters -
"did the words move where I put them" - is answered by reading the canvas back.

Against a SCRATCH instance signed in through `shot_auth` (docs/development.md has the recipe):

    podman run --rm --network=host -v $PWD/tools:/w:ro -v $PWD/vendor/hmkit/tools:/hmtoken:ro \\
      -e HMEME_URL=http://127.0.0.1:8399/ mcr.microsoft.com/playwright/python:v1.49.0-jammy \\
      sh -c "pip install -q playwright==1.49.0 && python /w/create_check.py"
"""
import asyncio, os, sys
from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

URL = os.environ.get("HMEME_URL", "http://127.0.0.1:8399/")


BANNER_JS = """() => {
    const b = document.getElementById('update-banner');
    if (!b) return null;
    const r = b.getBoundingClientRect();
    const btn = document.getElementById('update-reload');
    return {w: r.width, h: r.height,
            inViewport: r.bottom <= innerHeight + 1 && r.top >= 0,
            btn: btn ? btn.getBoundingClientRect().height : 0};
}"""


async def run(pw, name):
    problems = []
    browser = await getattr(pw, name).launch()
    ctx = await browser.new_context(viewport={"width": 390, "height": 844})
    await ctx.add_cookies([shot_auth.cookie(URL)])
    page = await ctx.new_page()
    errs = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    await page.goto(URL, wait_until="networkidle")
    await page.wait_for_selector(".header", timeout=15000)
    await page.evaluate("app.loadView('create')")
    await page.wait_for_selector("#meme-canvas", timeout=15000)
    await page.wait_for_timeout(600)

    # The two source boxes must be FRAMED - they merged into the editor before.
    framed = await page.evaluate("""() => [...document.querySelectorAll('.create-source')]
        .map(s => getComputedStyle(s).borderTopWidth)""")
    if len(framed) != 2 or any(f in ('', '0px') for f in framed):
        problems.append(f"{name}: source boxes are not framed ({framed})")

    # Type into the first line, then read the canvas: text must appear.
    await page.fill("#cap-t-0", "HELLO")
    await page.wait_for_timeout(300)
    before = await page.evaluate("""() => {
        const c = document.getElementById('meme-canvas');
        const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        let ink = 0;
        for (let i = 0; i < d.length; i += 4) if (d[i] < 40 && d[i+1] < 40) ink++;
        return {ink, w: c.width, h: c.height};
    }""")
    if before["ink"] < 50:
        problems.append(f"{name}: typing drew nothing on the canvas ({before['ink']} dark px)")

    # THE SKIRT. The canvas must be taller than the picture, so a caption can
    # be dragged below it.
    img_h = await page.evaluate("() => app._imgH")
    if not img_h or before["h"] <= img_h:
        problems.append(f"{name}: no room under the picture (canvas {before['h']}, image {img_h})")

    # Add lines up to the cap, and no further.
    for _ in range(4):
        await page.click("#cap-add")
    n = await page.evaluate("() => app._caps.length")
    if n != 3:
        problems.append(f"{name}: {n} caption fields, expected the cap of 3")

    # DRAG. The one thing that cannot be checked any other way.
    #
    # SCROLL IT INTO VIEW FIRST. `bounding_box` is viewport-relative and
    # `page.mouse` takes viewport coordinates, so after the four clicks above
    # scrolled the page the canvas top was off-screen and the press landed
    # somewhere else entirely - reported as "dragging did not move the
    # caption", which is the expensive direction: the code was right. Exactly
    # hmkit blocks/testing.md's `elementFromPoint` rule in another costume.
    # `scroll_into_view_if_needed` is NOT enough: after the four clicks the
    # canvas top sat at y = -369 with 57 of its 426 pixels showing, which
    # Playwright counts as in view. Centre it explicitly and re-measure.
    await page.evaluate(
        "() => document.getElementById('meme-canvas')"
        "        .scrollIntoView({block: 'center'})")
    await page.wait_for_timeout(200)
    box = await page.locator("#meme-canvas").bounding_box()
    if box["y"] < 0:
        problems.append(f"{name}: the canvas is off-screen at y={box['y']:.0f}")

    # THE HEADER IS STICKY AND COVERS THINGS. A press aimed at the top of the
    # canvas was swallowed by the bar above it - no pointerdown at all - which
    # reported as "dragging does not work" while the drag was fine. Asserted
    # rather than merely avoided: if the canvas ever slides under the header
    # again, a person's press is swallowed the same way.
    covered = await page.evaluate(
        "([x, y]) => { const e = document.elementFromPoint(x, y);"
        "  return e ? (e.id || e.className || e.tagName) : 'nothing'; }",
        [box["x"] + box["width"] * 0.5, box["y"] + 6])
    if "meme-canvas" not in str(covered):
        problems.append(f"{name}: the top of the canvas is covered by {covered!r}")
    y0 = await page.evaluate("() => app._caps[0].y")
    await page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * y0)
    await page.mouse.down()
    await page.mouse.move(box["x"] + box["width"] * 0.25, box["y"] + box["height"] * 0.6, steps=8)
    await page.mouse.up()
    await page.wait_for_timeout(200)
    moved = await page.evaluate("() => ({x: app._caps[0].x, y: app._caps[0].y})")
    if abs(moved["x"] - 0.5) < 0.05 or abs(moved["y"] - y0) < 0.05:
        problems.append(f"{name}: dragging did not move the caption ({moved}, was y={y0})")

    # The colour slider must change what is painted.
    await page.evaluate("() => app.setCaption(0, 'colour', 4)")
    await page.wait_for_timeout(200)
    yellowish = await page.evaluate("""() => {
        const c = document.getElementById('meme-canvas');
        const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        let n = 0;
        for (let i = 0; i < d.length; i += 4)
            if (d[i] > 200 && d[i+1] > 180 && d[i+2] < 120) n++;
        return n;
    }""")
    if yellowish < 20:
        problems.append(f"{name}: the colour slider changed nothing ({yellowish} yellow px)")

    # THE STALE-VERSION BANNER (hmkit design/webapp.md 5b). An installed PWA
    # has no reload button, so this banner is the only way back from a frontend
    # that no longer matches its API. Driven by pretending the page loaded on
    # an older build: what is checked is that a DIFFERENCE produces the offer,
    # not that any particular version does.
    await page.evaluate("() => { app._loadedVersion = '0.0.1-old'; }")
    await page.evaluate("() => app.checkVersion()")
    await page.wait_for_timeout(500)
    banner = await page.evaluate(BANNER_JS)
    if not banner:
        problems.append(f"{name}: no update banner when the version changed")
    else:
        if not banner["inViewport"]:
            problems.append(f"{name}: the update banner is off-screen ({banner})")
        if banner["btn"] < 28:
            problems.append(f"{name}: the reload button is {banner['btn']}px")

    if errs:
        problems.append(f"{name}: page errors {errs[:2]}")
    print(f"  {name}: canvas {before['w']}x{before['h']} image {img_h} "
          f"ink {before['ink']} moved {moved} yellow {yellowish}")
    await browser.close()
    return problems


async def main():
    async with async_playwright() as pw:
        problems = []
        for name in ("chromium", "webkit"):
            problems += await run(pw, name)
    print(f"--- {len(problems)} problems ---")
    for p in problems:
        print("  " + p)
    return 1 if problems else 0

sys.exit(asyncio.run(main()))
