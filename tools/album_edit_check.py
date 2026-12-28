"""Albums made and edited by hand on hmfoto's page (hmedia#262), in Chromium and WebKit.

Against a SCRATCH `photos` instance (never the operator's media), seeded with
six invented photos (ids 1 to 6, all on one screen) and one album `Invented
trip` holding 1, 2, 3 with the chapter `1: Arrival`. It WRITES: reseed between
engines (ENGINES runs one by default). docs/development.md has the recipe.

- Select mode's Add to album puts two photos at the album's end, in screen order.
- Add to album with a new name makes a second album from the selection.
- Inside the album, In album > Move to start moves a photo first; the chapter
  stays on the photo it started at.
- In album > Remove from album takes a photo out; it stays in the archive.
- Rename keeps the album's id; the bar shows the new name.
- Delete album removes the album; all six photos still answer.
- No script error, no sideways page scroll.

    podman run --rm --network=host -v $PWD/tools:/w:ro -v $PWD/vendor/hmkit/tools:/hmtoken:ro \\
      -e BASE=http://127.0.0.1:8424 mcr.microsoft.com/playwright/python:v1.49.0-jammy \\
      sh -c "pip install -q playwright==1.49.0 && python /w/album_edit_check.py"

Prints one line per failure and `ok` totals; exit 1 on any failure.
"""
import json
import os
import sys
import urllib.request

from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

BASE = os.environ.get("BASE", "http://127.0.0.1:8424")
ENGINE = os.environ.get("ENGINE", "chromium")
WIDTH = int(os.environ.get("WIDTH", "390"))

failures, passes = [], [0]


def check(ok, what):
    if ok:
        passes[0] += 1
    else:
        failures.append(what)
        print("FAIL", what)


def api(path, token, method="GET"):
    """(status, body) of a read through the API, beside the page."""
    req = urllib.request.Request(BASE + path, method=method, headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None


def ids(album):
    return [u.rsplit("/", 1)[1] for u in album["items"]]


def settle(page, ms=700):
    page.wait_for_timeout(ms)
    page.wait_for_load_state("networkidle")


def pick(page, *card_ids):
    if not page.locator("#timeline-grid.selecting").count():
        page.click("#tools-btn")
        page.click('#tools-menu [data-tool="select"]')
    for cid in card_ids:
        page.click(f'#timeline-grid .meme-card[data-id="{cid}"]')
    check(page.evaluate("() => app.selected.size") == len(card_ids), f"picked {card_ids}")


def in_album(page, choice):
    page.click("#select-inalbum-btn")
    page.click(f'dialog.album-pick button[value="{choice}"]')
    settle(page)


def main():
    tok = shot_auth.token()   # the same HMC token the page carries, as a Bearer for the reads beside it
    with sync_playwright() as p:
        browser = getattr(p, ENGINE).launch()
        ctx = browser.new_context(viewport={"width": WIDTH, "height": 844})
        ctx.add_cookies([shot_auth.cookie(BASE)])
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(BASE + "/", wait_until="networkidle")
        page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
        settle(page)
        screen = page.evaluate("() => [...document.querySelectorAll('#timeline-grid .meme-card')].map(c => c.dataset.id)")

        # Add two to the existing album, in the order they are on the screen.
        pick(page, "5", "4")
        check(page.locator("#select-album-btn").is_visible(), "Add to album shown in select mode")
        check(not page.locator("#select-inalbum-btn").is_visible(), "In album hidden outside an album")
        page.click("#select-album-btn")
        page.locator("dialog.album-pick button", has_text="Invented trip").click()
        settle(page)
        _, album = api("/api/hm/collections/1", tok)
        added = [x for x in screen if x in ("4", "5")]
        check(ids(album) == ["1", "2", "3"] + added, f"add appends in screen order: {ids(album)}")

        # A new album from a selection.
        pick(page, "6")
        page.click("#select-album-btn")
        page.fill("dialog.album-pick input[name=title]", "Second invented")
        page.click('dialog.album-pick button[value="new"]')
        settle(page)
        _, listed = api("/api/hm/collections", tok)
        second = [a for a in listed["items"] if a["title"] == "Second invented"]
        check(len(second) == 1 and ids(second[0]) == ["6"], "new album made from the selection")

        # Into the album: move one to the start, the chapter stays on photo 1.
        page.locator("#albums-row .album-tile", has_text="Invented trip").click()
        settle(page)
        check(page.locator("#album-rename-btn").is_visible(), "Rename on the album bar")
        pick(page, "4")
        check(page.locator("#select-inalbum-btn").is_visible(), "In album shown inside an album")
        in_album(page, "start")
        _, album = api("/api/hm/collections/1", tok)
        check(ids(album)[0] == "4" and album["chapters"] == [f"{ids(album).index('1') + 1}: Arrival"],
              f"move to start, chapter kept on its photo: {ids(album)} {album['chapters']}")
        grid = page.evaluate("() => [...document.querySelectorAll('#timeline-grid .meme-card')].map(c => c.dataset.id)")
        check(grid == ids(album), f"grid redrawn in the new order: {grid}")

        # Remove one; it stays in the archive.
        pick(page, "2")
        in_album(page, "remove")
        _, album = api("/api/hm/collections/1", tok)
        check("2" not in ids(album) and api("/api/hm/items/2", tok)[0] == 200, "removed, photo kept")

        # Rename keeps the id.
        page.once("dialog", lambda d: d.accept("Renamed trip"))
        page.click("#album-rename-btn")
        settle(page)
        status, album = api("/api/hm/collections/1", tok)
        check(status == 200 and album["title"] == "Renamed trip", "renamed, same id")
        check("Renamed trip" in page.locator("#timeline-jump").inner_text(), "bar shows the new name")

        overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        check(overflow <= 0, f"no sideways scroll ({overflow}px)")

        # Delete the album; every photo answers.
        page.once("dialog", lambda d: d.accept())
        page.click("#album-delete-btn")
        settle(page)
        check(api("/api/hm/collections/1", tok)[0] == 404, "album deleted")
        check(all(api(f"/api/hm/items/{i}", tok)[0] == 200 for i in "123456"), "all six photos kept")
        check(page.locator("#timeline-jump").is_hidden(), "back to the whole archive")

        check(not errors, f"script errors: {errors}")
        browser.close()
    print(f"{ENGINE}: ok {passes[0]}, failed {len(failures)}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
