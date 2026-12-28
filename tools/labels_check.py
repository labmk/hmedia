"""Art and Food on HMfoto (6.44.0, docs/architecture.md), in Chromium and WebKit.

Against a SCRATCH `photos` instance holding invented pictures: 9 of them, the
first three labelled `art` and the next three `food` (never the operator's
media). Phone and desktop.

- The Tools menu (the wrench, 8.02.0) carries Art and Food as checkbox items after
  Favourites, each row at least 44px.
- Art sends `label=art` and shows 3; Food moves to `label=food` and shows 3
  with Art unlit; pressing the lit one shows all 9 again.
- Places draws the same two buttons; Art there sends `label=art` to the pins.
- An item's detail has Art and Food toggles; Food moves it there and Art goes
  dark (a PATCH with `label`), and putting it back restores the fixture.
- The select bar's Modify offers a Label choice.
- Nothing scrolls sideways.

    BASE=http://127.0.0.1:8471 python3 tools/labels_check.py   # signs in through shot_auth (vendor/hmkit/tools)

Prints one line per failure and `ok` totals; exit 1 on any failure.
"""
import os
import sys

from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

BASE = os.environ.get("BASE", "http://127.0.0.1:8471")
SHOTS = os.environ.get("SHOTS", "")
ENGINES = os.environ.get("ENGINES", "chromium webkit").split()
CASES = [("phone", {"width": 390, "height": 844}), ("desktop", {"width": 1280, "height": 900})]

fails = []
oks = 0


def check(cond, what):
    global oks
    if cond:
        oks += 1
    else:
        fails.append(what)
        print("FAIL", what)


def settle(page, ms=700):
    page.wait_for_timeout(ms)
    page.wait_for_load_state("networkidle")


def cards(page):
    return page.locator("#timeline-grid .meme-card").count()


def painted(page, sel):
    return page.evaluate("""(sel) => {
        const b = document.querySelector(sel);
        if (!b) return false;
        const r = b.getBoundingClientRect();
        const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
        return !!hit && b.contains(hit) && !!b.querySelector('svg');
    }""", sel)


def tool(page, name, close=True):
    """Press an item of the Tools menu (8.02.0: the heart, the label buttons and Select moved
    behind the wrench). A filter item keeps the menu open, so it is closed again unless the
    caller reads the checked state first (`close=False`)."""
    if page.locator("#tools-menu.hidden").count():
        page.click("#tools-btn")
    page.click(f'#tools-menu [data-tool="{name}"]')
    if close and not page.locator("#tools-menu.hidden").count():
        page.keyboard.press("Escape")


def tool_checked(page, name):
    if page.locator("#tools-menu.hidden").count():
        page.click("#tools-btn")
    return page.get_attribute(f'#tools-menu [data-tool="{name}"]', "aria-checked")


def run(p, engine, name, viewport):
    tag = f"{engine}/{name}"
    browser = getattr(p, engine).launch()
    ctx = browser.new_context(viewport=viewport)
    ctx.add_cookies([shot_auth.cookie(BASE)])
    page = ctx.new_page()
    reqs = []
    page.on("request", lambda r: reqs.append(r.url) if "/api/" in r.url else None)
    page.goto(BASE + "/", wait_until="networkidle")
    page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
    settle(page)

    # The menu: Art and Food are checkbox items of the Tools menu (8.02.0), each at least 44px.
    page.click("#tools-btn")
    order = page.evaluate("[...document.querySelectorAll('#tools-menu [role=menuitemcheckbox]')].map(b => b.dataset.tool)")
    check(order[:3] == ["favourites", "label-art", "label-food"], f"{tag}: Art and Food follow favourites in the menu ({order})")
    for l in ("art", "food"):
        box = page.locator(f'#tools-menu [data-tool="label-{l}"]').bounding_box()
        check(box and box["height"] >= 44, f"{tag}: {l} is a 44px row")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/labels-{engine}-{name}-bar.png")
    page.keyboard.press("Escape")

    # One at a time.
    check(cards(page) == 9, f"{tag}: 9 before any label ({cards(page)})")
    reqs.clear()
    tool(page, "label-art", close=False)
    settle(page)
    check(any("label=art" in u for u in reqs), f"{tag}: Art sends label=art")
    check(cards(page) == 3, f"{tag}: Art shows 3 ({cards(page)})")
    check(tool_checked(page, "label-art") == "true", f"{tag}: Art checked")
    tool(page, "label-food", close=False)
    settle(page)
    check(cards(page) == 3 and tool_checked(page, "label-art") == "false"
          and tool_checked(page, "label-food") == "true", f"{tag}: Food replaces Art")
    tool(page, "label-food")
    settle(page)
    check(cards(page) == 9, f"{tag}: the lit one pressed again shows all ({cards(page)})")

    # The detail's toggles: the first photo is Art in the fixture.
    # A tap opens the viewer; its info button opens the detail with the toggles.
    page.locator("#timeline-grid .meme-card").last.click()
    page.wait_for_selector(".viewer-bar .card-info", state="visible", timeout=10000)
    page.click(".viewer-bar .card-info")
    page.wait_for_selector(".meme-label", timeout=10000)
    settle(page, 400)
    check(page.locator(".meme-label").count() == 2, f"{tag}: detail has two label toggles")
    on = page.evaluate("[...document.querySelectorAll('.meme-label')].map(b => b.dataset.label + ':' + b.getAttribute('aria-pressed'))")
    check(on == ["art:true", "food:false"], f"{tag}: detail shows Art lit ({on})")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/labels-{engine}-{name}-detail.png")
    page.click(".meme-label[data-label=food]")
    settle(page, 500)
    on = page.evaluate("[...document.querySelectorAll('.meme-label')].map(b => b.getAttribute('aria-pressed'))")
    check(on == ["false", "true"], f"{tag}: Food moves it off Art ({on})")
    page.click(".meme-label[data-label=art]")
    settle(page, 500)
    page.evaluate("location.hash = '#timeline'")
    settle(page)

    # Modify offers the label.
    page.wait_for_selector("#tools-btn", state="visible", timeout=10000)
    tool(page, "select")
    page.locator("#timeline-grid .meme-card").first.click()
    page.click("#modify-btn")
    settle(page, 300)
    opts = page.evaluate("[...document.querySelectorAll('dialog.modify select[name=__label] option')].map(o => o.value)")
    check(opts == ["", "art", "food", "__none"], f"{tag}: Modify offers Label ({opts})")
    page.click("dialog.modify button[value=cancel]")
    settle(page, 300)
    page.evaluate("app.toggleSelectMode(false)")

    # Places: the same two buttons narrow the pins.
    page.click("#map-btn")
    settle(page)
    check(page.locator(".map-labels #label-art-btn").count() == 1, f"{tag}: Places has the buttons")
    reqs.clear()
    page.click(".map-labels #label-art-btn")
    settle(page)
    check(any("/map/points" in u and "label=art" in u for u in reqs), f"{tag}: Places sends label=art")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/labels-{engine}-{name}-places.png")

    sideways = page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1")
    check(not sideways, f"{tag}: nothing scrolls sideways")
    browser.close()


with sync_playwright() as p:
    for engine in ENGINES:
        for name, viewport in CASES:
            try:
                run(p, engine, name, viewport)
            except Exception as e:  # a harness that stops is a failure, not a skip
                check(False, f"{engine}/{name}: {type(e).__name__}: {' | '.join(l.strip() for l in str(e).splitlines()[:4])}")
print(f"ok {oks}, failed {len(fails)}")
sys.exit(1 if fails else 0)
