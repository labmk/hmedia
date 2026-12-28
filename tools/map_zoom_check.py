"""Pinch, drag, ctrl-wheel and taps on the Places map and an item's detail map (hmedia#229).

Against a scratch instance with the map module (PROFILE=photos), at least two
items with a place and a home set; see docs/development.md. Drives Chromium and
WebKit at 375 and 1440 wide with synthetic pointer and wheel events (Linux
WebKit has no touch constructors) and real mouse clicks for the taps.

    HMEME_URL=http://127.0.0.1:8791 python3 tools/map_zoom_check.py   # signs in through shot_auth (vendor/hmkit/tools)
"""
import asyncio
import os
import sys

from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

URL = os.environ.get("HMEME_URL", "http://127.0.0.1:8791")
ENGINES = os.environ.get("HMEME_ENGINES", "chromium,webkit").split(",")

VB = "(sel) => { const b = document.querySelector(sel).viewBox.baseVal; return [b.x, b.y, b.width, b.height]; }"

# Pointer sequences on the SVG: ids, start points, end points, steps. Returns
# whether the wheel / click that followed was taken (defaultPrevented).
GESTURE = """([sel, ptrs, steps]) => {
  const svg = document.querySelector(sel), r = svg.getBoundingClientRect();
  const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
  const ev = (type, id, x, y) => svg.dispatchEvent(new PointerEvent(type, {pointerId: id, pointerType: 'touch',
      isPrimary: id === 1, clientX: cx + x, clientY: cy + y, bubbles: true, cancelable: true, button: 0, buttons: 1}));
  ptrs.forEach(p => ev('pointerdown', p.id, p.from[0], p.from[1]));
  for (let i = 1; i <= steps; i++) ptrs.forEach(p => ev('pointermove', p.id,
      p.from[0] + (p.to[0] - p.from[0]) * i / steps, p.from[1] + (p.to[1] - p.from[1]) * i / steps));
  ptrs.forEach(p => ev('pointerup', p.id, p.to[0], p.to[1]));
}"""

WHEEL = """([sel, ctrl]) => {
  const svg = document.querySelector(sel), r = svg.getBoundingClientRect();
  const w = new WheelEvent('wheel', {deltaY: -120, ctrlKey: ctrl, clientX: r.left + r.width / 2,
      clientY: r.top + r.height / 2, bubbles: true, cancelable: true});
  svg.dispatchEvent(w);
  return w.defaultPrevented;
}"""

# A pin's radius on screen: its r times the SVG's scale (getBoundingClientRect
# lies about SVG in WebKit; the matrix does not).
PIN_PX = """(sel) => { const svg = document.querySelector(sel), c = svg.querySelector('.pin circle');
  return parseFloat(c.getAttribute('r')) * svg.getScreenCTM().a; }"""

# The pin's centre on screen, and whether elementFromPoint finds the pin there.
PIN_AT = """(sel) => { const svg = document.querySelector(sel), c = svg.querySelector('.pin circle');
  const p = new DOMPoint(+c.getAttribute('cx'), +c.getAttribute('cy')).matrixTransform(svg.getScreenCTM());
  const hit = document.elementFromPoint(p.x, p.y);
  return [p.x, p.y, !!(hit && hit.closest('.pin'))]; }"""


async def run(p, engine, width, problems):
    tag = f"{engine} {width}"
    browser = await getattr(p, engine).launch()
    ctx = await browser.new_context(viewport={"width": width, "height": 900})
    await ctx.add_cookies([shot_auth.cookie(URL)])
    page = await ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    await page.goto(URL)
    await page.wait_for_timeout(2000)
    await page.evaluate("() => { location.hash = '#map'; }")
    await page.evaluate("() => window.app && window.app.loadView ? window.app.loadView('map') : null")
    sel = ".mapview .worldmap"
    await page.wait_for_selector(sel, timeout=15000)
    fit = await page.evaluate(VB, sel)
    px0 = await page.evaluate(PIN_PX, sel)

    if await page.evaluate(WHEEL, [sel, False]) or (await page.evaluate(VB, sel)) != fit:
        problems.append(f"{tag}: a plain wheel was taken by the map")
    if not await page.evaluate(WHEEL, [sel, True]) or (await page.evaluate(VB, sel))[2] >= fit[2]:
        problems.append(f"{tag}: ctrl-wheel did not zoom in")
    await page.click(".mapview .mapzoom [data-reset]")
    if (await page.evaluate(VB, sel)) != fit:
        problems.append(f"{tag}: Reset did not return to the fitted view")

    await page.evaluate(GESTURE, [sel, [{"id": 1, "from": [-20, 0], "to": [-80, 0]},
                                        {"id": 2, "from": [20, 0], "to": [80, 0]}], 8])
    pinched = await page.evaluate(VB, sel)
    if not pinched[2] < fit[2] * 0.5:
        problems.append(f"{tag}: pinch to 3x left width {pinched[2]:.2f} of {fit[2]:.2f}")
    px1 = await page.evaluate(PIN_PX, sel)
    if abs(px1 - px0) > 0.5:
        problems.append(f"{tag}: a pin changed size on screen with the zoom ({px0:.2f} -> {px1:.2f} px)")

    await page.evaluate(GESTURE, [sel, [{"id": 3, "from": [0, 0], "to": [60, 20]}], 6])
    dragged = await page.evaluate(VB, sel)
    if dragged[0] == pinched[0] and dragged[1] == pinched[1]:
        problems.append(f"{tag}: a one-finger drag did not pan")
    # The click a drag ends in must not open a place.
    await page.evaluate("(sel) => document.querySelector(sel).querySelector('.pin').dispatchEvent("
                        "new MouseEvent('click', {bubbles: true, cancelable: true}))", sel)
    if await page.locator("#map-items .mapthumb").count():
        problems.append(f"{tag}: the click after a drag opened a place")

    await page.click(".mapview .mapzoom [data-reset]")
    before = (await page.evaluate(VB, sel))[2]
    await page.evaluate(GESTURE, [sel, [{"id": 4, "from": [0, 0], "to": [0, 0]}], 0])
    await page.evaluate(GESTURE, [sel, [{"id": 5, "from": [2, 1], "to": [2, 1]}], 0])
    if not abs((await page.evaluate(VB, sel))[2] - before / 2) < 0.01:
        problems.append(f"{tag}: double tap did not zoom in 2x")

    # A real tap on a pin still opens its place, and every thumbnail opens.
    await page.click(".mapview .mapzoom [data-reset]")
    x, y, hit = await page.evaluate(PIN_AT, sel)
    if not hit:
        problems.append(f"{tag}: elementFromPoint does not find the pin at its centre")
    await page.mouse.click(x, y)
    try:
        await page.wait_for_selector("#map-items .mapthumb", timeout=5000)
    except Exception:
        problems.append(f"{tag}: a tap on a pin did not open its place")
        await browser.close()
        return
    await page.click("#map-items .mapthumb")
    await page.wait_for_selector(".meme-detail", timeout=10000)
    if "not found" in (await page.inner_text("#main-content")).lower():
        problems.append(f"{tag}: a place's thumbnail opened 'not found'")
    dsel = "#detail-map .worldmap"
    try:
        await page.wait_for_selector(dsel, timeout=8000)
    except Exception:
        problems.append(f"{tag}: no map on the detail of an item with a place")
        await browser.close()
        return
    dfit = await page.evaluate(VB, dsel)
    await page.evaluate(GESTURE, [dsel, [{"id": 6, "from": [-15, 0], "to": [-45, 0]},
                                         {"id": 7, "from": [15, 0], "to": [45, 0]}], 6])
    if not (await page.evaluate(VB, dsel))[2] < dfit[2]:
        problems.append(f"{tag}: pinch did not zoom the detail map")
    if await page.locator("#detail-map .home").count() != 1:
        problems.append(f"{tag}: home not drawn on the detail map of a photo taken there")
    await page.click("#detail-map .mapzoom [data-reset]")
    await page.locator(dsel).scroll_into_view_if_needed()
    x, y, hit = await page.evaluate(PIN_AT, dsel)
    if not hit:
        problems.append(f"{tag}: elementFromPoint does not find the detail pin at ({x:.0f}, {y:.0f})")
    await page.mouse.click(x, y)
    try:
        await page.wait_for_selector("#map-items .mapthumb", timeout=8000)
    except Exception:
        problems.append(f"{tag}: the detail map's pin did not open the Places view on it")
    scroll = await page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    if scroll > 0:
        problems.append(f"{tag}: horizontal page scroll of {scroll} px")
    if errors:
        problems.append(f"{tag}: page errors {errors[:3]}")
    await browser.close()


async def main():
    problems = []
    async with async_playwright() as p:
        for engine in ENGINES:
            for width in (375, 1440):
                await run(p, engine, width, problems)
    for line in problems:
        print("FAIL", line)
    print(f"{len(problems)} problem(s) over {len(ENGINES) * 2} runs")
    sys.exit(1 if problems else 0)


asyncio.run(main())
