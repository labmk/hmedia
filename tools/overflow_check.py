"""What sticks out past the right edge, and by how much.

`document.scrollWidth > clientWidth` says a page scrolls sideways; it does not
say WHICH element is doing it, and on a page of tables that is the whole
question. This walks every element, finds the ones whose right edge is past the
viewport, and reports the WIDEST ANCESTOR that is at fault - a table sticking
out drags forty cells with it, and listing all forty hides the one thing to fix.

Horizontal scroll is the phone bug that never shows up on the machine it was
built on. Wide content is allowed to scroll INSIDE its own container; the page
body is not (hmkit design/style.md).

Against a SCRATCH instance signed in through `shot_auth` (docs/development.md has the recipe):

    podman run --rm --network=host -v $PWD/tools:/w:ro -v $PWD/vendor/hmkit/tools:/hmtoken:ro \\
      -e HMEME_URL=http://127.0.0.1:8160/ mcr.microsoft.com/playwright/python:v1.49.0-jammy \\
      sh -c "pip install -q playwright==1.49.0 && python /w/overflow_check.py"
"""
import asyncio, os, sys
from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

URL = os.environ.get("HMEME_URL", "http://127.0.0.1:8160/")
ENGINES = os.environ.get("HMEME_ENGINES", "chromium,webkit").split(",")

# The narrow end of the range this app is actually used at: an iPhone mini /
# SE is 375, a 13/14/15 is 390. Test the narrowest, because a fix that works
# there works at 390.
WIDTHS = [int(w) for w in os.environ.get("HMEME_WIDTHS", "375,390").split(",")]

PROBE = """() => {
    const vw = document.documentElement.clientWidth;
    const out = [];
    for (const el of document.querySelectorAll('body *')) {
        const r = el.getBoundingClientRect();
        if (r.width === 0 && r.height === 0) continue;
        const over = Math.round(r.right - vw);
        if (over <= 1) continue;
        // Only the OUTERMOST offender: if this element's parent is also over,
        // the parent is the thing to fix and this is a passenger.
        const p = el.parentElement;
        if (p) {
            const pr = p.getBoundingClientRect();
            if (pr.right - vw > 1) continue;
        }
        // AND NOT ONE THAT IS ALREADY CONTAINED. A wide table inside an
        // `overflow-x: auto` wrapper still has a rectangle sticking out past
        // the viewport - that is what scrolling means - and it is the correct
        // outcome, not a defect. Reporting it made the fix look like it had
        // not worked.
        let a = el.parentElement, contained = false;
        while (a && a !== document.body) {
            const ox = getComputedStyle(a).overflowX;
            if (ox === 'auto' || ox === 'scroll' || ox === 'hidden') { contained = true; break; }
            a = a.parentElement;
        }
        if (contained) continue;
        const cs = getComputedStyle(el);
        out.push({
            tag: el.tagName.toLowerCase(),
            cls: (el.className || '').toString().split(' ').filter(Boolean).slice(0, 2).join('.'),
            id: el.id || '',
            over, width: Math.round(r.width),
            scrollW: el.scrollWidth, clientW: el.clientWidth,
            overflowX: cs.overflowX,
        });
    }
    return {
        vw,
        bodyOverflow: Math.round(document.documentElement.scrollWidth - vw),
        offenders: out.sort((a, b) => b.over - a.over).slice(0, 12),
    };
}"""


async def open_account(page, what):
    await page.click("#account-btn")
    await page.wait_for_selector("#account-menu:not(.hidden)", timeout=8000)
    item = await page.query_selector(f"#account-menu .account-item[data-action='{what}']")
    if item is None:
        raise AssertionError(f"no '{what}' entry behind the account button")
    await item.click()


async def run(pw, engine, width, problems, notes):
    b = await getattr(pw, engine).launch()
    ctx = await b.new_context(viewport={"width": width, "height": 844})
    await ctx.add_cookies([shot_auth.cookie(URL)])
    page = await ctx.new_page()
    await page.goto(URL, wait_until="networkidle")
    await page.wait_for_selector("#main-app:not(.hidden)", timeout=15000)

    views = [("timeline", lambda: page.click("#timeline-btn")),
             ("random", lambda: page.click("#random-btn")),
             ("account", lambda: open_account(page, "settings")),
             ("admin", lambda: open_account(page, "admin"))]

    for name, go in views:
        try:
            await go()
        except Exception as e:
            notes.append(f"{engine}@{width} {name}: not reachable ({e})")
            continue
        await page.wait_for_timeout(2500)
        res = await page.evaluate(PROBE)
        notes.append(f"{engine}@{width} {name}: page overflows by {res['bodyOverflow']}px")
        for o in res["offenders"]:
            notes.append(f"      +{o['over']:>4}px  {o['tag']}.{o['cls']}{'#'+o['id'] if o['id'] else ''}"
                         f"  w={o['width']} scrollW={o['scrollW']} overflow-x={o['overflowX']}")
        if res["bodyOverflow"] > 1:
            worst = res["offenders"][0] if res["offenders"] else {}
            problems.append(f"{engine}@{width} {name}: the page scrolls sideways by "
                            f"{res['bodyOverflow']}px - widest offender "
                            f"{worst.get('tag')}.{worst.get('cls')} (+{worst.get('over')}px)")
    await b.close()


async def main():
    problems, notes = [], []
    async with async_playwright() as pw:
        for engine in ENGINES:
            for width in WIDTHS:
                await run(pw, engine, width, problems, notes)
    print("\n--- notes ---")
    for n in notes:
        print(" ", n)
    print(f"\n--- {len(problems)} problems ---")
    for p in problems:
        print(" ", p)
    return 1 if problems else 0


sys.exit(asyncio.run(main()))
