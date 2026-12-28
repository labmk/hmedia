"""Do the pictures actually appear?

Reported from a phone as "I can't open any meme - image failed to load". Every
harness in this directory had been driving the app over plain HTTP and none of
them had ever asserted that an <img> RESOLVED - they checked markup, layout and
upload arithmetic, all of which are perfectly happy with a broken image.

The oracle is `naturalWidth`: a browser reports 0 for an <img> whose request
failed, whatever the element's CSS box says. `complete` is true for a failure
too, so it cannot be the test.

Against a SCRATCH instance signed in through `shot_auth` (docs/development.md has the recipe):

    podman run --rm --network=host -v $PWD/tools:/w:ro -v $PWD/vendor/hmkit/tools:/hmtoken:ro \\
      -e HMEME_URL=http://127.0.0.1:8160/ mcr.microsoft.com/playwright/python:v1.49.0-jammy \\
      sh -c "pip install -q playwright==1.49.0 && python /w/image_check.py"
"""
import asyncio, os, sys
from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

URL = os.environ.get("HMEME_URL", "http://127.0.0.1:8160/")
ENGINES = os.environ.get("HMEME_ENGINES", "chromium,webkit").split(",")


async def run(pw, engine, problems, notes):
    browser = await getattr(pw, engine).launch()
    # A phone, because that is where it was reported.
    ctx = await browser.new_context(viewport={"width": 390, "height": 844})
    await ctx.add_cookies([shot_auth.cookie(URL)])
    page = await ctx.new_page()
    failed = []
    page.on("response", lambda r: (r.status >= 400 and "/api/memes/" in r.url)
            and failed.append(f"{r.status} {r.url.split('/api/')[-1]}"))

    await page.goto(URL, wait_until="networkidle")
    await page.wait_for_selector("#main-app:not(.hidden)", timeout=15000)

    # Is the HMC token cookie even kept? A `Secure` cookie is silently discarded
    # on http://, and it is the ONLY credential an <img> can send.
    cookies = await ctx.cookies()
    names = [c["name"] for c in cookies]
    notes.append(f"{engine}: cookies after sign-in {names}")
    if "hm_access" not in names:
        problems.append(f"{engine}: the token cookie was not kept - an <img> "
                        f"has no other credential, so no picture can load")

    await page.click("#timeline-btn")
    await page.wait_for_timeout(3000)

    grid = await page.evaluate("""() => {
        const imgs = [...document.querySelectorAll('.meme-card img')];
        return { total: imgs.length,
                 broken: imgs.filter(i => i.complete && i.naturalWidth === 0).length,
                 pending: imgs.filter(i => !i.complete).length };
    }""")
    notes.append(f"{engine}: timeline images {grid}")
    if grid["total"] == 0:
        problems.append(f"{engine}: no images in the timeline at all")
    elif grid["broken"]:
        problems.append(f"{engine}: {grid['broken']} of {grid['total']} timeline "
                        f"images did not load")

    # And the opened picture, which is what was reported.
    #
    # A card that is NOT a video: a clip opens as a <video>, and this check is about whether an
    # IMAGE loads. A tile opens the VIEWER (hmedia#179), not the detail page: the harness waited
    # for `.meme-detail` after a tap and timed out on a view that is reached another way now.
    # Earlier it waited for `.meme-detail-img`, gone in 2.5.0. A harness naming an element by a
    # class only one view uses goes stale the moment that view stops being the one opened.
    card = await page.query_selector(".meme-card:not(:has(video)):not(:has(.video-badge))")
    if card is None:
        card = await page.query_selector(".meme-card")
    if card:
        await (await card.query_selector("[data-on-click=openViewer]") or card).click()
        await page.wait_for_selector("dialog.viewer[open] .viewer-media img", timeout=10000)
        await page.wait_for_timeout(2500)
        detail = await page.evaluate("""() => {
            const i = document.querySelector('dialog.viewer[open] .viewer-media img');
            return i ? { complete: i.complete, w: i.naturalWidth, alt: i.alt } : null;
        }""")
        notes.append(f"{engine}: viewer image {detail}")
        if not detail or (detail["complete"] and detail["w"] == 0):
            problems.append(f"{engine}: opening a picture shows a broken image")

    if failed:
        notes.append(f"{engine}: failed meme requests {sorted(set(failed))[:6]}")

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
