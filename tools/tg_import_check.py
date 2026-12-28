"""The Telegram-export import, measured in a browser against a real export.

Why this exists as its own harness: the parsing happens in the BROWSER, over a
file the server never sees, so no backend test can reach it - and the failure
it guards against is silent. An export whose dates are not read still imports
19,053 memes perfectly happily; they are simply all dated the day of the
import, and nobody finds out until they open the timeline months later.

Every check is written to FAIL against the build before this feature, and the
first one is the important one: the browser's parse is compared against
numbers computed independently in Python from the same file. A parser checked
only against itself is checking that it agrees with itself.

    python3 tools/seed.py telegram $EXPORT    # an invented export (8.02.2)
    podman run --rm --network=host \
      -v $PWD/tools:/w:ro -v $PWD/vendor/hmkit/tools:/hmtoken:ro -v $EXPORT:/export:ro -e HMEME_EXPORT=/export \
      -e HMEME_URL=http://127.0.0.1:8399/ \
      mcr.microsoft.com/playwright/python:v1.49.0-jammy \
      sh -c "pip install -q playwright==1.49.0 && python /w/tg_import_check.py"
"""
import asyncio
import base64
import os
import re
import sys

from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

URL = os.environ.get("HMEME_URL", "http://127.0.0.1:8399/")
EXPORT = os.environ.get("HMEME_EXPORT", "/export/tg_test_upload")

problems = []


def bad(msg):
    problems.append(msg)


# ---------------------------------------------------------------- python side

MSG = re.compile(r'<div class="message ([^"]*)" id="message(\d+)"')
HREF = re.compile(r'<a class="(photo_wrap|video_file_wrap|animated_wrap)[^"]*" href="([^"]+)"')


def parse_in_python(html):
    """The same job, done independently, so the browser has something to be
    wrong against. Deliberately a different implementation - regex over the
    raw text rather than a DOM walk - because two copies of one algorithm
    agree about their shared mistakes."""
    parts = MSG.split(html)
    media = captions = favourites = dated = 0
    for i in range(1, len(parts), 3):
        body = parts[i + 2]
        if not HREF.search(body):
            continue
        media += 1
        if '<div class="text">' in body:
            captions += 1
        if 'class="reaction"' in body:
            favourites += 1
        if re.search(r'class="pull_right date details" title="', body):
            dated += 1
    return {"media": media, "captions": captions,
            "favourites": favourites, "dated": dated}


async def sign_in(page):
    await page.context.add_cookies([shot_auth.cookie(URL)])
    await page.goto(URL, wait_until="networkidle")
    await page.wait_for_selector("#main-app:not(.hidden)", timeout=15000)


# ---------------------------------------------------------------- the checks

async def check_parser_agrees_with_python(page, html):
    """The browser and Python must see the same export."""
    expected = parse_in_python(html)
    got = await page.evaluate(
        """(html) => {
            if (!window.tgexport) return {error: 'tgexport is not loaded'};
            const r = window.tgexport.parse([html]);
            let captions = 0, favourites = 0, dated = 0;
            r.byPath.forEach(m => {
                if (m.caption) captions++;
                if (m.favorite) favourites++;
                if (m.when) dated++;
            });
            return {media: r.byPath.size, captions, favourites, dated,
                    stats: r.stats};
        }""", html)
    if got.get("error"):
        bad(f"parser: {got['error']}")
        return
    for k in ("media", "captions", "favourites", "dated"):
        if got[k] != expected[k]:
            bad(f"parser disagrees with python on {k}: "
                f"browser {got[k]} vs python {expected[k]}")
    if got["dated"] != got["media"]:
        bad(f"parser dated only {got['dated']} of {got['media']} media messages "
            "- an undated import files the whole archive under the import date")
    print(f"  parser: {got['media']} media, {got['captions']} captions, "
          f"{got['favourites']} favourites, {got['dated']} dated")


async def check_normalisation_matches_decomposed_filenames(page):
    """Seven videos in a real export are stored decomposed on disk and written
    precomposed in the href. Unnormalised they match nothing and silently lose
    their date and caption."""
    if not await page.evaluate("() => !!window.tgexport"):
        bad("tgexport is not loaded, so nothing normalises filenames")
        return
    same = await page.evaluate(
        """() => {
            const nfd = '2601_\\u0412\\u0438\\u0434\\u0435\\u043e \\u0423\\u043b\\u0435\\u0308\\u0442.mp4';
            const nfc = '2601_\\u0412\\u0438\\u0434\\u0435\\u043e \\u0423\\u043b\\u0451\\u0442.mp4';
            return {raw: nfd === nfc, keyed: window.tgexport.key(nfd) === window.tgexport.key(nfc)};
        }""")
    if same["raw"]:
        bad("the normalisation fixture is wrong - the two spellings are already equal")
    if not same["keyed"]:
        bad("key() does not reconcile NFD and NFC filenames: the Cyrillic-named "
            "videos in an export will match nothing")


async def check_the_import_panel_is_drawn(page):
    await page.evaluate("app.loadUploadForm()")
    await page.wait_for_timeout(400)
    if not await page.locator("#tg-import").count():
        bad("no import panel on the upload view")
        return True
    if not await page.locator("#tg-folder[webkitdirectory]").count():
        bad("the folder input is not a directory picker")


async def check_a_picked_folder_is_summarised(page, html, files):
    """Drive the real handler with a real FileList.

    Playwright cannot set `webkitRelativePath` through set_input_files, so the
    File objects are built in the page - which is also the only way to test
    the matching, since that is entirely about relative paths.
    """
    ok = await page.evaluate(
        """async ([html, files]) => {
            const mk = (name, path, b64, type) => {
                const bin = atob(b64);
                const arr = new Uint8Array(bin.length);
                for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
                const f = new File([arr], name, {type});
                Object.defineProperty(f, 'webkitRelativePath', {value: path});
                return f;
            };
            const list = [mk('messages.html', 'exp/messages.html',
                             btoa(unescape(encodeURIComponent(html))), 'text/html')];
            files.forEach(f => list.push(mk(f.name, 'exp/' + f.path, f.b64, 'image/jpeg')));
            await app.tgFolderPicked({files: list});
            const sum = document.getElementById('tg-summary');
            return {html: sum.innerHTML, hasStart: !!document.getElementById('tg-start'),
                    queue: (app.tgQueue || []).length};
        }""", [html, files])
    if not ok["hasStart"]:
        bad(f"a picked folder produced no start button; summary was: {ok['html'][:200]}")
    if ok["queue"] != len(files):
        bad(f"queue holds {ok['queue']} files, expected {len(files)} "
            "- the HTML paths are not matching the picked files")


async def check_the_import_applies_date_caption_and_favourite(page, expect):
    """The whole point. Runs the real import and reads the memes back."""
    await page.evaluate("app.tgImportStart()")
    await page.wait_for_function(
        "() => !document.getElementById('tg-stop')", timeout=180000)
    got = await page.evaluate(
        "async () => await api.request('/memes/?limit=100')")
    memes = got.get("memes") or []
    if not memes:
        bad("the import stored nothing")
        return
    by_caption = {m.get("ocr_text") or "": m for m in memes}
    for cap, want in expect.items():
        match = next((m for m in memes if cap and cap in (m.get("ocr_text") or "")), None)
        if match is None:
            bad(f"no meme carries the caption {cap!r} - captions are not being stored")
            continue
        created = (match.get("file_created_at") or "")[:10]
        if created != want["date"]:
            bad(f"{cap!r} is dated {created!r}, expected {want['date']!r} "
                "- the post date is not reaching the meme")
        if bool(match.get("is_favorite")) != want["favorite"]:
            bad(f"{cap!r} favourite is {match.get('is_favorite')}, "
                f"expected {want['favorite']} - reactions are not being imported")
    print(f"  imported {len(memes)} memes")


async def check_a_dead_folder_stops_the_run_fast(page, html, files, many):
    """The reported failure: 16,540 doomed requests and no diagnosis.

    A browser can lose the export folder mid-run - the File objects a
    directory picker hands over are handles, not bytes - and once the backing
    store is gone every one of them is dead at once. What that looked like was
    sixteen thousand consecutive `file: Field required` responses, an hour of
    OCR capacity spent on empty bodies, and a message naming a server field
    rather than the actual problem.

    A zero-byte File stands in for a dead handle here: it takes the same
    branch, and it is the one shape of unreadable file a test can build.
    """
    if not await page.evaluate("() => typeof app.tgImportStart === 'function'"):
        bad("no import runner, so a dead folder cannot be handled at all")
        return
    result = await page.evaluate(
        """async ([html, files]) => {
            const mk = (name, path, b64, type, empty) => {
                const bin = empty ? '' : atob(b64);
                const arr = new Uint8Array(bin.length);
                for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
                const f = new File([arr], name, {type});
                Object.defineProperty(f, 'webkitRelativePath', {value: path});
                return f;
            };
            const list = [mk('messages.html', 'exp/messages.html',
                             btoa(unescape(encodeURIComponent(html))), 'text/html', false)];
            // Every media file unreadable, and MANY of them, so a run that
            // did not stop early would be plainly visible in the count.
            files.forEach(f => list.push(mk(f.name, 'exp/' + f.path, '', 'image/jpeg', true)));
            await app.tgFolderPicked({files: list});
            const total = (app.tgQueue || []).length;
            await app.tgImportStart();
            const counts = (document.getElementById('tg-counts') || {}).textContent || '';
            const fail = (document.getElementById('tg-failures') || {}).innerHTML || '';
            return {total, counts, fail, lost: !!app.tgHandlesLost,
                    hasRetry: !!document.getElementById('tg-retry'),
                    failed: (app.tgFailed || []).length};
        }""", [html, files])

    if not result["lost"]:
        bad("a folder of unreadable files did not trip the circuit breaker - "
            f"the run would have sent all {result['total']} requests")
    if "Field required" in result["fail"]:
        bad("the failure is still reported as a server field name rather than "
            "as the browser being unable to read the file")
    # THE DIAGNOSIS MUST SURVIVE. A DOMException's name is what separates
    # "the folder moved" from "macOS will not give us the bytes" from "the
    # sandbox refused", and the first version of this feature replaced all
    # three with one friendly sentence - which is how a real report came back
    # saying only that the folder was lost, on a machine where it had not
    # been.
    if "(" not in result["fail"] or ")" not in result["fail"]:
        bad("the failure reason carries no error name - the message says what "
            "went wrong in general and not what the browser actually said")
    if not result["hasRetry"]:
        bad("no retry control after a failed run - a restart-from-failed is "
            "the whole point of keeping the failures")
    print(f"  dead folder: stopped after {result['failed']} of {result['total']}, "
          f"breaker={result['lost']}, retry offered={result['hasRetry']}")


async def check_retry_runs_only_what_failed(page, html, files):
    """Same paths as the run that failed, this time with bytes behind them."""
    """Restart-from-failed, re-bound to fresh handles.

    Retrying the File objects that failed is guaranteed to fail again when the
    cause was the browser losing the folder, so the retry looks the failures
    up in the CURRENT queue by path. Here the folder is picked again with
    readable files, which is exactly what a person would do.
    """
    if not await page.evaluate("() => typeof app.tgRetryFailed === 'function'"):
        bad("no retry control: a run that fails part way cannot be restarted "
            "from the failures, so the only option is a full second pass")
        return
    result = await page.evaluate(
        """async ([html, files]) => {
            const mk = (name, path, b64, type) => {
                const bin = atob(b64);
                const arr = new Uint8Array(bin.length);
                for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
                const f = new File([arr], name, {type});
                Object.defineProperty(f, 'webkitRelativePath', {value: path});
                return f;
            };
            // Re-pick, this time with real bytes. app.tgFailed survives it.
            const failedBefore = (app.tgFailed || []).length;
            const list = [mk('messages.html', 'exp/messages.html',
                             btoa(unescape(encodeURIComponent(html))), 'text/html')];
            files.forEach(f => list.push(mk(f.name, 'exp/' + f.path, f.b64, 'image/jpeg')));
            await app.tgFolderPicked({files: list});
            const retrying = (app.tgFailed || []).length;
            await app.tgRetryFailed();
            const counts = (document.getElementById('tg-counts') || {}).textContent || '';
            return {failedBefore, retrying, counts,
                    stillFailed: (app.tgFailed || []).length,
                    reasons: (app.tgFailed || []).map(f => f.reason).slice(0, 3)};
        }""", [html, files])

    counts = result["counts"]
    if not result["retrying"]:
        bad("nothing was recorded as failed, so the retry had nothing to run")
        return
    # The retry must run the FAILED count, not the whole queue - the point of
    # restart-from-failed is that it does not repeat 19,000 successful files.
    if counts and f"/ {result['retrying']}" not in counts.replace(",", ""):
        bad(f"retry ran over the wrong set: counts read {counts!r}, "
            f"expected a total of {result['retrying']}")
    if result["stillFailed"]:
        bad(f"{result['stillFailed']} still failing after a retry with readable "
            f"files: {result['reasons']}")
    print(f"  retry: {result['retrying']} re-run, {result['stillFailed']} still failing")


async def check_a_transient_read_is_retried(page):
    """The commonest macOS cause is not permanent.

    A dataless iCloud placeholder faults in on demand: the first read fails
    while the file is still being fetched and a read a moment later succeeds.
    Declaring the folder lost on the first refusal turns a slow folder into an
    impossible one - so a file that fails once and then works must import.
    """
    if not await page.evaluate("() => typeof app.tgReadBytes === 'function'"):
        bad("no retrying reader: a file that is briefly unavailable is treated "
            "as permanently unreadable")
        return
    out = await page.evaluate(
        """async () => {
            const f = new File([new Uint8Array([1,2,3,4])], 'flaky.jpg', {type: 'image/jpeg'});
            let calls = 0;
            f.arrayBuffer = function () {
                calls += 1;
                if (calls < 3) {
                    const e = new Error('not available yet');
                    e.name = 'NotReadableError';
                    return Promise.reject(e);
                }
                return Promise.resolve(new Uint8Array([1,2,3,4]).buffer);
            };
            try {
                const got = await app.tgReadBytes(f);
                return {ok: true, calls, size: got.size, name: got.name};
            } catch (e) {
                return {ok: false, calls, message: e.message};
            }
        }""")
    if not out["ok"]:
        bad(f"a file that failed twice and then read fine was given up on "
            f"after {out['calls']} attempt(s): {out.get('message')}")
    elif out["size"] != 4:
        bad(f"the retried read produced {out['size']} bytes, expected 4")
    else:
        print(f"  transient read: recovered on attempt {out['calls']}")


async def main():
    html_path = os.path.join(EXPORT, "messages.html")
    if not os.path.exists(html_path):
        print(f"no export at {EXPORT}", file=sys.stderr)
        return 2
    html = open(html_path, encoding="utf-8").read()

    # Real media from the export, and DELIBERATELY the messages that carry a
    # caption or a reaction. Taking the first six found nothing to assert
    # against - the channel opens with six plain pictures - so the checks
    # passed while proving nothing about captions or favourites, which is
    # exactly the shape of harness this repo keeps learning not to write.
    wanted, expect = [], {}
    parts = MSG.split(html)
    for i in range(1, len(parts), 3):
        body = parts[i + 2]
        h = HREF.search(body)
        if not h or not h.group(2).startswith("photos/"):
            continue
        path = h.group(2)
        if not os.path.exists(os.path.join(EXPORT, path)):
            continue
        cap = re.search(r'<div class="text">\s*(.*?)\s*</div>', body, re.S)
        fav = 'class="reaction"' in body
        date = re.search(r'title="(\d{1,2} \w+ \d{4})', body)
        if not (cap or fav):
            continue
        wanted.append(path)
        if cap and date:
            text = re.sub(r"<[^>]+>", "", cap.group(1)).strip()
            if text:
                import datetime as _dt
                d = _dt.datetime.strptime(date.group(1), "%d %B %Y").date()
                expect[text[:40]] = {"date": d.isoformat(), "favorite": fav}
        if len(wanted) >= 6:
            break
    print(f"fixture: {len(wanted)} files, {len(expect)} with a caption to check")

    # A SECOND, LARGER fixture for the circuit-breaker check, which cannot
    # trip on six files - the threshold is 25 consecutive unreadable files, so
    # a harness with fewer than that is asserting about a branch it can never
    # reach. These carry no bytes at all (they stand in for dead handles), so
    # forty of them cost nothing.
    many = []
    for m in HREF.finditer(html):
        path = m.group(2)
        full = os.path.join(EXPORT, path)
        if path.startswith("photos/") and os.path.exists(full):
            with open(full, "rb") as fh:
                many.append({"name": os.path.basename(path), "path": path,
                             "b64": base64.b64encode(fh.read()).decode()})
        if len(many) >= 40:
            break
    print(f"breaker fixture: {len(many)} files (threshold is 25 consecutive)")
    files = []
    for p in wanted:
        with open(os.path.join(EXPORT, p), "rb") as fh:
            files.append({"name": os.path.basename(p), "path": p,
                          "b64": base64.b64encode(fh.read()).decode()})

    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await (await browser.new_context(viewport={"width": 1280, "height": 900})).new_page()
        await sign_in(page)
        print("parser")
        await check_parser_agrees_with_python(page, html)
        await check_normalisation_matches_decomposed_filenames(page)
        print("panel")
        missing = await check_the_import_panel_is_drawn(page)
        if missing:
            print("  (no panel - the checks below cannot run)")
        else:
            await check_a_picked_folder_is_summarised(page, html, files)
            print("import")
            await check_the_import_applies_date_caption_and_favourite(page, expect)
            print("failure handling")
            await check_a_dead_folder_stops_the_run_fast(page, html, many, many)
            await check_a_transient_read_is_retried(page)
            await check_retry_runs_only_what_failed(page, html, many)
        await browser.close()

    print()
    if problems:
        print(f"{len(problems)} problems")
        for p in problems:
            print(" -", p)
        return 1
    print("0 problems")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
