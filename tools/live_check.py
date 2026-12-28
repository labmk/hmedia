"""Live Photos in the web UI (hmedia#186): one tile, a LIVE mark, the motion on hover.

Uploads an invented still and movie that share a made-up Apple content
identifier (made by `seed.py live` inside the backend image, which has
ffmpeg), then in Chromium and WebKit:

- the grid holds ONE tile for the pair, and its LIVE mark is painted
  (elementFromPoint at the mark's centre lands on the card, not on nothing:
  the mark takes no taps, so the hit is its card);
- hovering the tile lays a <video> over it that loads the motion (readyState
  >= 2, so the bytes really came through /motion);
- the share menu offers "Download the motion";
- a second pair with NO identifier, `IMG_0002.JPG` + `IMG_0002.MOV`, is one
  tile too: the file name pairs them (6.28.0);
- opening the detail view lays the motion over the still once;
- on a phone (touch, no hover) the Live tile nearest the middle of the
  screen plays without a press.

    podman run --rm --network=host -v $PWD/tools:/w:ro -v $PWD/vendor/hmkit/tools:/hmtoken:ro \\
      -v <fixtures>:/fx:ro -e HMEME_URL=http://127.0.0.1:8399/ \\
      mcr.microsoft.com/playwright/python:v1.49.0-jammy \\
      sh -c "pip install -q playwright==1.49.0 && python /w/live_check.py"
"""
import asyncio
import base64
import os
import sys

from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

URL = os.environ.get("HMEME_URL", "http://127.0.0.1:8399/")
FX = os.environ.get("LIVE_FX", "/fx")

UPLOAD = """async ([name, type, b64]) => {
  const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
  const fd = new FormData();
  fd.append('files', new File([bytes], name, {type}));
  const h = {};
  if (window.api && api.token) h['Authorization'] = 'Bearer ' + api.token;
  const r = await fetch((window.HM_BASE || '') + '/api/memes/batch',
                        {method: 'POST', body: fd, headers: h, credentials: 'include'});
  return r.status;
}"""


async def run(p, engine, upload):
    browser = await getattr(p, engine).launch()
    ctx = await browser.new_context(viewport={"width": 1000, "height": 900})
    await ctx.add_cookies([shot_auth.cookie(URL)])
    page = await ctx.new_page()
    problems = []
    await page.goto(URL)
    await page.wait_for_selector(".meme-card", timeout=20000) if not upload else await page.wait_for_timeout(2500)
    if upload:
        for name, typ in (("IMG_0001.JPG", "image/jpeg"), ("IMG_0001.MOV", "video/quicktime"),
                          ("IMG_0002.JPG", "image/jpeg"), ("IMG_0002.MOV", "video/quicktime")):
            b64 = base64.b64encode(open(os.path.join(FX, name), "rb").read()).decode()
            st = await page.evaluate(UPLOAD, [name, typ, b64])
            if st not in (200, 201):
                problems.append(f"upload {name}: HTTP {st}")
        await page.reload()
        await page.wait_for_selector(".meme-card", timeout=20000)
    tiles = await page.locator("[data-motion]").count()
    movies = await page.locator(".meme-card .meme-play").count()
    if tiles != 2:
        problems.append(f"{tiles} Live tiles, expected 2 (one by identifier, one by name)")
    if movies:
        problems.append(f"the motion shows as {movies} separate video tile(s)")
    if tiles:
        mark = page.locator("[data-motion] .meme-live").first
        box = await mark.bounding_box()
        hit = await page.evaluate("""([x, y]) => { const e = document.elementFromPoint(x, y);
            return !!(e && e.closest('[data-motion]')); }""",
                                  [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2]) if box else False
        if not hit:
            problems.append("the LIVE mark is not painted on its card")
        await page.locator("[data-motion]").first.hover()
        # Until the motion plays it must be transparent, or a slow load is a black
        # square over the still (hmedia#278).
        cover = await page.evaluate("""() => { const v = document.querySelector('video.meme-live-motion');
            return v ? {playing: v.classList.contains('playing'), opacity: getComputedStyle(v).opacity} : null; }""")
        if cover and not cover["playing"] and cover["opacity"] != "0":
            problems.append(f"the motion covers the still before it plays: {cover}")
        ready = False
        for _ in range(40):   # polled: a 2 s motion ends and is removed, so a wait can miss it
            ready = await page.evaluate("""() => { const v = document.querySelector('video.meme-live-motion');
                return !!(v && v.readyState >= 2); }""")
            if ready:
                break
            await page.wait_for_timeout(200)
        if not ready:
            state = await page.evaluate("""() => { const v = document.querySelector('video.meme-live-motion');
                return v ? {src: v.src, ready: v.readyState, err: v.error && v.error.code} : null; }""")
            # An open-source engine without H.264 cannot decode an iPhone's motion; the
            # element, its src and the bytes are what this page controls (MEDIA_ERR_SRC_NOT_SUPPORTED = 4).
            if not state:
                problems.append("hover laid no video over the still")
            elif state["err"] != 4:
                problems.append(f"hover did not load the motion: {state}")
            else:
                st = await page.evaluate("async (u) => (await fetch(u, {headers: {Range: 'bytes=0-1'}})).status",
                                         state["src"])
                print(f"{engine}: no H.264 decoder here; the motion answers {st} to a Range request")
                if st != 206:
                    problems.append(f"the motion route answered {st} to Range")
        await page.mouse.move(5, 5)
        await page.wait_for_timeout(300)
        if await page.locator("video.meme-live-motion").count():
            problems.append("the motion stays after the pointer leaves")
        # The share menu is asked from the detail view: a bare timeline tile
        # (hmedia#179) carries no bar, so the viewer is the one place every
        # profile offers it.
        await page.locator(".meme-card [data-motion]").first.click()
        await page.wait_for_selector("dialog.viewer", timeout=5000)
        if not await moved(page, "dialog.viewer video.meme-live-motion"):
            problems.append("the detail view did not play the motion on opening")
        share = page.locator("dialog.viewer .meme-share").first
        if await share.count():
            await share.click()
            if not await page.locator(".share-menu a[href$='/motion']").count():
                problems.append("the share menu offers no motion download")
            await page.keyboard.press("Escape")
        else:
            problems.append("no share button in the detail view")
        await page.keyboard.press("Escape")
    await browser.close()
    if engine == "chromium":   # WebKit has no is_mobile emulation
        problems += await phone(p, engine)
    return problems


async def moved(page, sel):
    """Whether a motion appeared within 3 s (polled: it removes itself when it ends)."""
    for _ in range(15):
        if await page.locator(sel).count():
            return True
        await page.wait_for_timeout(200)
    return False


async def phone(p, engine):
    """No hover on a phone: the Live tile crossing the middle of the screen plays."""
    browser = await getattr(p, engine).launch()
    ctx = await browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    await ctx.add_cookies([shot_auth.cookie(URL)])
    page = await ctx.new_page()
    problems = []
    await page.goto(URL)
    await page.wait_for_selector(".meme-card", timeout=20000)
    if not await page.evaluate("matchMedia('(hover: none)').matches"):
        problems.append("phone emulation still reports hover")
    if not await moved(page, ".meme-card-media[data-motion] video.meme-live-motion"):
        problems.append("the tile in focus did not play on a phone")
    await browser.close()
    return problems


async def main():
    failed = False
    async with async_playwright() as p:
        for i, engine in enumerate(("chromium", "webkit")):
            problems = await run(p, engine, upload=(i == 0))
            print(f"{engine}: {'ok' if not problems else '; '.join(problems)}")
            failed |= bool(problems)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
