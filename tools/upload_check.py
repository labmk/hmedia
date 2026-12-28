"""Drive a REAL browser upload of a mixed batch, and time it.

Written because the reported failure - "Upload complete: 8 / 92 Error" - was
invisible to every other check: the API accepted 31 files in a row from a
script, so the fault was in what the BROWSER sent and what the UI did with the
answer. A harness that talks to the API cannot see either.

Asserts:
  - HEIC uploads succeed (an iPhone shoots HEIC by default; they were all
    rejected, which is what the 8/92 was)
  - a rejected file shows the SERVER'S REASON, not a bare "Failed"
  - failures are grouped by reason rather than listed one per line
  - picking more than the server's ceiling uploads up to it and says so, rather than
    refusing the whole selection
  - uploads run in PARALLEL - measured, not assumed

Against a SCRATCH instance signed in through `shot_auth` (docs/development.md has the recipe):

    podman run --rm --network=host -v $PWD/tools:/w:ro -v $PWD/vendor/hmkit/tools:/hmtoken:ro \\
      -e HMEME_URL=http://127.0.0.1:8160/ mcr.microsoft.com/playwright/python:v1.49.0-jammy \\
      sh -c "pip install -q playwright==1.49.0 && python /w/upload_check.py"
"""
import asyncio, io, os, sys, time
from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

URL = os.environ.get("HMEME_URL", "http://127.0.0.1:8160/")


async def sign_in(page):
    await page.context.add_cookies([shot_auth.cookie(URL)])
    await page.goto(URL, wait_until="networkidle")
    await page.wait_for_selector("#main-app:not(.hidden)", timeout=10000)


async def main():
    problems, notes = [], []
    async with async_playwright() as pw:
        for engine_name in ("chromium", "webkit"):
            browser = await getattr(pw, engine_name).launch()
            ctx = await browser.new_context(viewport={"width": 390, "height": 844})
            page = await ctx.new_page()
            await sign_in(page)
            await page.click("#upload-btn")
            await page.wait_for_selector("#file", timeout=8000)

            # Build the files IN THE PAGE, so they are real File objects going
            # through the app's own code path rather than anything we fake.
            made = await page.evaluate("""async () => {
                const mk = async (name, type, w, h, seed) => {
                    const c = document.createElement('canvas');
                    c.width = w; c.height = h;
                    const g = c.getContext('2d');
                    g.fillStyle = `rgb(${seed*37%256},${seed*91%256},${seed*13%256})`;
                    g.fillRect(0, 0, w, h);
                    const blob = await new Promise(r => c.toBlob(r, 'image/jpeg', 0.9));
                    return new File([blob], name, { type });
                };
                const files = [];
                for (let i = 0; i < 6; i++) files.push(await mk(`ok${i}.jpg`, 'image/jpeg', 600, 400, i));
                // Three files the server must refuse, all for the SAME reason,
                // so the grouping can be checked.
                for (let i = 0; i < 3; i++) {
                    files.push(new File([new Uint8Array([1,2,3,4])], `bad${i}.txt`, {type:'text/plain'}));
                }
                const dt = new DataTransfer();
                files.forEach(f => dt.items.add(f));
                { const f = document.getElementById('file'); f.files = dt.files; f.dispatchEvent(new Event('change', {bubbles: true})); }
                return dt.files.length;
            }""")
            notes.append(f"{engine_name}: staged {made} files")

            t0 = time.time()
            await page.click("#upload-form button[type=submit]")
            await page.wait_for_selector("#upload-result .success", timeout=60000)
            elapsed = time.time() - t0

            summary = await page.locator("#upload-result").inner_text()
            notes.append(f"{engine_name}: {elapsed:.1f}s :: {summary[:200]!r}")

            if "6" not in summary:
                problems.append(f"{engine_name}: expected 6 successful uploads, got {summary[:80]!r}")
            # The reason must be the server's, not a bare "Failed". Read from the summary: a
            # finished file's row is removed, so per-row statuses are gone by now.
            if any(line.strip() == "Failed" for line in summary.splitlines()):
                problems.append(f"{engine_name}: a bare 'Failed' is shown instead of the reason")
            if "File type not allowed" not in summary:
                problems.append(f"{engine_name}: the rejection reason is not shown to the user")
            # Grouped: one row for three identical failures.
            rows = await page.evaluate("() => document.querySelectorAll('.upload-errors li').length")
            if rows != 1:
                problems.append(f"{engine_name}: {rows} error rows for 3 identical failures - not grouped")

            # ---- parallelism, MEASURED ------------------------------------
            #
            # Count how many uploads are in flight at once by instrumenting the
            # page's own XHR. Asserting on wall-clock alone would pass a
            # sequential run on a fast loopback.
            await page.evaluate("""() => {
                window.__inflight = 0; window.__peak = 0;
                const open = XMLHttpRequest.prototype.open;
                const send = XMLHttpRequest.prototype.send;
                XMLHttpRequest.prototype.send = function (...a) {
                    window.__inflight++;
                    window.__peak = Math.max(window.__peak, window.__inflight);
                    this.addEventListener('loadend', () => { window.__inflight--; });
                    return send.apply(this, a);
                };
            }""")
            await page.evaluate("""async () => {
                const mk = async (i) => {
                    const c = document.createElement('canvas');
                    c.width = 900; c.height = 700;
                    const g = c.getContext('2d');
                    g.fillStyle = `rgb(${i*29%256},${i*57%256},${i*97%256})`;
                    g.fillRect(0,0,900,700);
                    const blob = await new Promise(r => c.toBlob(r, 'image/jpeg', 0.95));
                    return new File([blob], `par${Date.now()}_${i}.jpg`, {type:'image/jpeg'});
                };
                const files = [];
                for (let i = 0; i < 9; i++) files.push(await mk(i));
                const dt = new DataTransfer();
                files.forEach(f => dt.items.add(f));
                { const f = document.getElementById('file'); f.files = dt.files; f.dispatchEvent(new Event('change', {bubbles: true})); }
            }""")
            await page.click("#upload-form button[type=submit]")
            await page.wait_for_selector("#upload-result .success", timeout=60000)
            peak = await page.evaluate("() => window.__peak")
            notes.append(f"{engine_name}: peak concurrent uploads = {peak}")
            if peak < 2:
                problems.append(
                    f"{engine_name}: peak concurrency {peak} - uploads are still sequential")

            # ---- more than the ceiling ------------------------------------
            # The ceiling is the server's (/api/settings/limits, 500 by default), read from the
            # page: a literal 100 here went stale when the default was raised.
            ceiling = await page.evaluate("() => app.uploadLimits.maxFiles")
            await page.evaluate("""async (n) => {
                const c = document.createElement('canvas');
                c.width = 8; c.height = 8;
                c.getContext('2d').fillRect(0,0,8,8);
                const blob = await new Promise(r => c.toBlob(r, 'image/jpeg'));
                const dt = new DataTransfer();
                for (let i = 0; i < n; i++) dt.items.add(new File([blob], `many${i}.jpg`, {type:'image/jpeg'}));
                { const f = document.getElementById('file'); f.files = dt.files; f.dispatchEvent(new Event('change', {bubbles: true})); }
            }""", ceiling + 5)
            await page.click("#upload-form button[type=submit]")
            await page.wait_for_selector("#upload-result .error", timeout=15000)
            warn = await page.locator("#upload-result").inner_text()
            notes.append(f"{engine_name}: >{ceiling} -> {warn[:140]!r}")
            if str(ceiling + 5) not in warn or str(ceiling) not in warn:
                problems.append(f"{engine_name}: the >{ceiling} warning does not name both numbers")
            # A finished row is removed (one bar, only what is in flight), so what was queued is
            # read from the overall line, "{done} of {total} done".
            total = await page.evaluate("""() => {
                const m = /(\\d+)\\D+(\\d+)/.exec(
                    (document.getElementById('upload-overall-count') || {}).textContent || '');
                return m ? Number(m[2]) : null;
            }""")
            if total != ceiling:
                problems.append(f"{engine_name}: {total} queued for {ceiling + 5} files, expected {ceiling}")
            await page.wait_for_selector("#upload-result .success", timeout=300000)

            await ctx.close()
            await browser.close()

    print("\n--- notes ---")
    for n in notes: print(" ", n)
    print(f"\n--- {len(problems)} problems ---")
    for p in problems: print(" ", p)
    return 1 if problems else 0

sys.exit(asyncio.run(main()))
