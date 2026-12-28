"""The photo correction review screen (hmedia#289 part 3), in Chromium and WebKit.

Against a SCRATCH `photos` instance signed in through `shot_auth` (never the operator's
media), with invented dusty pictures run through the correction job so that at least
one proposed finding per engine is waiting; docs/development.md has the recipe.

- The account menu opens "Remove dust and spots"; at every width and in light and dark,
  each card's before and after pictures are decoded and painted (elementFromPoint), the
  page has no sideways scroll and the Accept/Reject buttons sit inside their card.
- A real click on the comparison moves the split there: the after picture's clip and the
  line follow the pointer; a drag carries it; ArrowRight on the range moves it one step.
- Accept removes the card (one write per engine), its photo then offers "Back to the
  original" and its thumbnail URL names the corrected picture.
- No script error.

    podman run --rm --network=host -v $PWD/tools:/w:ro -v $PWD/vendor/hmkit/tools:/hmtoken:ro \\
      -e BASE=http://127.0.0.1:8430 mcr.microsoft.com/playwright/python:v1.49.0-jammy \\
      sh -c "pip install -q playwright==1.49.0 && python /w/corrections_check.py"

Prints one line per failure and `ok` totals; exit 1 on any failure.
"""
import os
import sys

from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

BASE = os.environ.get("BASE", "http://127.0.0.1:8430")
ENGINES = os.environ.get("ENGINES", "chromium,webkit").split(",")
WIDTHS = [int(w) for w in os.environ.get("WIDTHS", "360,402,1440").split(",")]
SHOTS = os.environ.get("SHOTS", "")
GLARE = os.environ.get("GLARE") == "1"   # the instance has the glare model mounted

failures, passes = [], [0]


def check(ok, what):
    if ok:
        passes[0] += 1
    else:
        failures.append(what)
        print("FAIL", what)


def settle(page, ms=700):
    page.wait_for_timeout(ms)
    page.wait_for_load_state("networkidle")


# Every card: both pictures decoded, the split painted where it is drawn, the buttons
# inside the card's box.
CARDS = """() => [...document.querySelectorAll('.corr-item')].map(li => {
    const s = li.querySelector('.corr-split'), r = s.getBoundingClientRect(), L = li.getBoundingClientRect();
    const imgs = [...s.querySelectorAll('img')];
    let hit = null;
    if (r.top >= 0 && r.bottom <= innerHeight) {
        const e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        hit = !!(e && s.contains(e));
    }
    const btns = [...li.querySelectorAll('.corr-actions .btn')].every(b => {
        const q = b.getBoundingClientRect();
        return q.width > 0 && q.left >= L.left - 1 && q.right <= L.right + 1;
    });
    return {cid: li.dataset.cid, decoded: imgs.every(i => i.complete && i.naturalWidth > 0),
            hit, w: r.width, btns};
})"""


def open_view(page):
    page.goto(BASE + "/")
    settle(page, 1200)
    page.click("#tools-btn")  # Remove dust and spots moved from the account menu to Tools (8.02.0)
    page.click('#tools-menu [data-tool="corrections"]')
    page.wait_for_selector(".corrections h2")
    settle(page)
    # lazy pictures below the fold load as they come into view
    page.evaluate("() => document.querySelectorAll('.corr-item img').forEach(i => i.loading = 'eager')")
    # polled, not wait_for_function: WebKit refuses that under the page's CSP even with bypass_csp
    for _ in range(50):
        if page.evaluate("() => [...document.querySelectorAll('.corr-item img')].every(i => i.complete)"):
            break
        page.wait_for_timeout(200)


def run(p, engine):
    browser = getattr(p, engine).launch()
    accepted = False
    for scheme in ("light", "dark"):
        for width in WIDTHS:
            tag = f"{engine} {width} {scheme}"
            ctx = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme, bypass_csp=True)
            ctx.add_cookies([shot_auth.cookie(BASE)])
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            open_view(page)
            cards = page.evaluate(CARDS)
            check(len(cards) > 0, f"{tag}: no proposed finding shown")
            check(all(c["decoded"] for c in cards), f"{tag}: a before/after picture did not decode")
            check(all(c["hit"] is not False for c in cards) and any(c["hit"] for c in cards),
                  f"{tag}: a comparison is not painted where it is drawn")
            check(all(c["btns"] for c in cards), f"{tag}: Accept/Reject outside the card")
            check(page.evaluate("() => document.documentElement.scrollWidth <= innerWidth"),
                  f"{tag}: sideways page scroll")
            # glare is offered beside the run button where the model is mounted (GLARE=1), on screen
            glare = page.evaluate("""() => { const c = document.getElementById('corr-glare');
                if (!c) return null; const r = c.closest('label').getBoundingClientRect();
                const e = document.elementFromPoint(r.left + 8, r.top + r.height / 2);
                return r.width > 0 && r.height >= 43 && r.right <= innerWidth && !!e && !!e.closest('.corr-glare'); }""")
            check(glare is (True if GLARE else None), f"{tag}: glare choice {glare}, expected {GLARE}")
            if SHOTS:
                page.screenshot(path=f"{SHOTS}/corr-{engine}-{width}-{scheme}.png")

            # a real click at a fifth of the way across moves the split there
            split = page.locator(".corr-split").first
            box = split.bounding_box()
            page.mouse.click(box["x"] + box["width"] * 0.2, box["y"] + box["height"] / 2)
            page.wait_for_timeout(150)
            got = page.evaluate("""() => { const s = document.querySelector('.corr-split');
                return [s.querySelector('.corr-slider').value,
                        getComputedStyle(s.querySelector('.corr-after')).clipPath,
                        parseFloat(getComputedStyle(s, '::after').left) / s.getBoundingClientRect().width]; }""")
            check(abs(int(got[0]) - 20) <= 1, f"{tag}: click at 20% set the slider to {got[0]}")
            check(f"{got[0]}%" in got[1], f"{tag}: after picture clip did not follow ({got[1]})")
            check(abs(got[2] - int(got[0]) / 100) < 0.03, f"{tag}: split line at {got[2]:.2f}")
            # a drag carries it, and the keyboard still moves it one step
            page.mouse.move(box["x"] + box["width"] * 0.3, box["y"] + box["height"] / 2)
            page.mouse.down()
            page.mouse.move(box["x"] + box["width"] * 0.7, box["y"] + box["height"] / 2, steps=5)
            page.mouse.up()
            v = int(page.locator(".corr-slider").first.input_value())
            check(abs(v - 70) <= 1, f"{tag}: drag to 70% left the slider at {v}")
            page.locator(".corr-slider").first.focus()
            page.keyboard.press("ArrowRight")
            v2 = int(page.locator(".corr-slider").first.input_value())
            check(v2 == v + 1 and f"{v2}%" in page.evaluate(
                "() => document.querySelector('.corr-split').style.getPropertyValue('--split')"),
                f"{tag}: ArrowRight moved the split {v} -> {v2}")

            if not accepted and width == WIDTHS[0]:
                accepted = True
                first = page.locator(".corr-item:has(.corr-actions .btn-primary:not([disabled]))").first
                cid = first.get_attribute("data-cid")
                meme = page.evaluate(f"async () => (await (await fetch('{BASE}/api/corrections?state=proposed&limit=200')).json()).items.find(i => i.id == {cid}).meme_id")
                n = page.locator(".corr-item").count()
                first.locator(".corr-actions .btn-primary").click()
                settle(page)
                check(page.locator(f'.corr-item[data-cid="{cid}"]').count() == 0,
                      f"{tag}: accepted card still shown")
                check(page.locator(".corr-item").count() == n - 1 or n == 1,
                      f"{tag}: accept removed more than its card")
                page.goto(f"{BASE}/#meme-{meme}")
                settle(page, 1200)
                page.evaluate(f"() => app.openMeme({meme})")
                settle(page, 1200)
                labels = page.locator(".meme-detail .btn").all_inner_texts()
                check(any("original" in t.lower() for t in labels),
                      f"{tag}: detail has no Back to the original ({labels})")
                corrected = page.evaluate(f"async () => (await (await fetch('{BASE}/api/memes/{meme}')).json()).corrected")
                check(bool(corrected), f"{tag}: meme JSON has no corrected after accept")
                src = page.evaluate("() => document.querySelector('.meme-detail img')?.src || ''")
                check(f"c={corrected}" in src, f"{tag}: detail picture URL does not name the corrected file ({src})")
                if SHOTS:
                    page.screenshot(path=f"{SHOTS}/corr-detail-{engine}.png")
            check(not errors, f"{tag}: script error {errors[:1]}")
            ctx.close()
    browser.close()


with sync_playwright() as p:
    for e in ENGINES:
        run(p, e)

print(f"ok {passes[0]} checks, {len(failures)} failures")
sys.exit(1 if failures else 0)
