"""Upload the operator's OWN files, through a real browser, and count.

Every previous upload harness built its files with `canvas.toBlob()` - so every
one of them uploaded a small, clean, EXIF-less JPEG that no phone has ever
produced. The reported failures came from a gallery: real JPEGs with EXIF and
orientation tags, PNGs with spaces and parentheses in their names, and HEIC,
which is what an iPhone shoots by default.

Point it at a directory and it uploads what is actually in it, in batches of
the server's ceiling - which is what the UI tells the operator to do with a
larger selection. `seed.py gallery <dir>` makes an invented one of that shape;
a real gallery is for a by-hand run on a scratch instance, never committed.

Against a SCRATCH instance signed in through `shot_auth` (docs/development.md has the recipe),
started with `MAX_FILES_PER_BATCH=40` so a 50-file gallery reaches the over-the-ceiling path:

    podman run --rm --network=host -v $PWD/tools:/w:ro -v $PWD/vendor/hmkit/tools:/hmtoken:ro \\
      -v $HMEME_FILES:/files:ro -e HMEME_URL=http://127.0.0.1:8160/ \\
      mcr.microsoft.com/playwright/python:v1.49.0-jammy \\
      sh -c "pip install -q playwright==1.49.0 && python /w/real_upload_check.py"
"""
import asyncio, os, sys, time
from pathlib import Path
from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

URL = os.environ.get("HMEME_URL", "http://127.0.0.1:8160/")
SRC = Path(os.environ.get("HMEME_FILES", "/files"))
LIMIT = int(os.environ.get("HMEME_LIMIT", "0"))
ENGINES = os.environ.get("HMEME_ENGINES", "chromium").split(",")

# What the picker offers when someone chooses "images" on a phone.
EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif"}

# The app takes the first CEILING of a larger selection and SAYS SO rather than refusing the whole
# thing. The ceiling is the server's (/api/settings/limits, 500 by default) and is read from the
# page: this harness once hard-coded 100 and reported every batch of a 500-ceiling build as short.
# Start the instance with a small MAX_FILES_PER_BATCH to reach the over-the-ceiling path cheaply.

# A batch of 100 files that takes longer than this is the reported bug, not a slow
# afternoon: three concurrent uploads used to cost 273s of OCR for six files
# because tesseract's OpenMP team is sized from the host's cores and spins
# against the cgroup's quota. Loose enough to survive a busy box, tight enough
# that the collapse cannot hide under it.
SLOW_BATCH_S = float(os.environ.get("HMEME_SLOW_BATCH_S", "120"))


def pick():
    files = sorted(p for p in SRC.iterdir()
                   if p.is_file() and p.suffix.lower() in EXTS)
    return files[:LIMIT] if LIMIT else files


async def upload_batch(page, selection, ceiling, problems, notes, engine, label):
    """Submit one selection and check what the operator is told about it."""
    await page.set_input_files("#file", [str(p) for p in selection])
    t0 = time.time()
    await page.click("#upload-form button[type=submit]")
    await page.wait_for_selector("#upload-result .success", timeout=900000)
    elapsed = time.time() - t0

    summary = (await page.locator("#upload-result").inner_text()).strip()
    # The app's own record of the run (what the diagnostics package carries). The per-file rows
    # this used to count are removed as each file finishes, so after the run they counted 0 and
    # every batch read as short: the "wrong count" was this harness, not the app.
    got = await page.evaluate("() => app.lastUploadSummary")
    notes.append(f"{engine} {label}: {len(selection)} picked, {elapsed:.1f}s, "
                 f"ok {got['ok']}, had {got['duplicates']}, failed {got['failed']} :: {summary!r}")

    attempted = min(len(selection), ceiling)
    if got["selected"] != len(selection) or got["attempted"] != attempted:
        problems.append(f"{engine} {label}: the app saw {got['selected']} picked and tried "
                        f"{got['attempted']}; expected {len(selection)} and {attempted}")

    if len(selection) > ceiling and str(len(selection)) not in summary:
        problems.append(f"{engine} {label}: {len(selection)} picked, only {ceiling} "
                        f"uploaded, and the summary does not name the number left out")

    # A bare "Failed" is the bug that started this: it is what a CONNECTION
    # error looks like from the client, and it is indistinguishable from a
    # rejection the server took the trouble to explain.
    bare = sum(v for k, v in got["reasons"].items() if k in ("Failed", "Error", "", None))
    if bare:
        problems.append(f"{engine} {label}: {bare} files show no reason at all")

    accounted = got["ok"] + got["duplicates"]
    if accounted != attempted:
        problems.append(f"{engine} {label}: {accounted} of {attempted} attempted "
                        f"accounted for; the rest: {got['reasons']}")
    if f": {got['ok']}" not in summary:
        problems.append(f"{engine} {label}: the summary does not show the {got['ok']} uploaded")

    if elapsed > SLOW_BATCH_S * (attempted / 100):
        problems.append(f"{engine} {label}: {elapsed:.0f}s for {attempted} files - "
                        f"over the {SLOW_BATCH_S:.0f}s-per-100 ceiling")
    return elapsed


async def run(pw, engine, files, problems, notes):
    browser = await getattr(pw, engine).launch()
    ctx = await browser.new_context(viewport={"width": 390, "height": 844})
    await ctx.add_cookies([shot_auth.cookie(URL)])
    page = await ctx.new_page()
    page.on("pageerror", lambda e: problems.append(f"{engine}: pageerror {e}"))
    page.on("response", lambda r: (r.status >= 500) and
            problems.append(f"{engine}: {r.status} {r.request.method} {r.url}"))

    await page.goto(URL, wait_until="networkidle")
    await page.wait_for_selector("#main-app:not(.hidden)", timeout=15000)
    await page.click("#upload-btn")
    await page.wait_for_selector("#file", timeout=8000)

    ceiling = await page.evaluate("() => app.uploadLimits.maxFiles")
    notes.append(f"{engine}: ceiling {ceiling}, {len(files)} files, "
                 f"{sum(p.stat().st_size for p in files) / 1e6:.1f} MB")

    total = 0.0
    for n in range(0, len(files), ceiling):
        # The FIRST submission is the whole selection, so the over-the-ceiling
        # message is exercised; each later one is the next slice, which is what
        # the UI asks the operator to do.
        selection = files if n == 0 else files[n:n + ceiling]
        total += await upload_batch(page, selection, ceiling, problems, notes, engine,
                                    f"batch {n // ceiling + 1}")
    notes.append(f"{engine}: {total:.1f}s for all {len(files)}")

    await ctx.close()
    await browser.close()


async def main():
    files = pick()
    if not files:
        print(f"no images under {SRC}", file=sys.stderr)
        return 2
    problems, notes = [], []
    async with async_playwright() as pw:
        for engine in ENGINES:
            await run(pw, engine, files, problems, notes)
    print("\n--- notes ---")
    for n in notes:
        print(" ", n)
    print(f"\n--- {len(problems)} problems ---")
    for p in problems:
        print(" ", p)
    return 1 if problems else 0


sys.exit(asyncio.run(main()))
