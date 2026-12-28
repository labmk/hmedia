"""Does the nav draw what the profile declares? Rendered, not read back.

WHY THIS EXISTS. `applyModules()` sets `el.hidden = true` for every module a
deployment does not have, and it was correct, and it did NOTHING - for every
deployment, from the day it was written. The browser's rule is
`[hidden] { display: none }` in the USER-AGENT stylesheet, and any author rule
beats a UA rule whatever the specificity; `.nav-btn { display: inline-flex }`
is an author rule. So hmart and hmfood drew the meme editor's button from the
day they existed, and hmfoto offered "Make a photograph" for a module it does
not have.

Nothing could see it. `/api/version` reported the right module list, the routes
answered 404, and a test of `applyModules` would have asserted the attribute
that was being ignored. **The fault only exists in the pixels**, which is this
repo's oldest lesson and one I had to be told twice: a blank card returns 200,
a canvas is not a picture, and an element with `hidden` set can be on screen.

    python3 tools/nav_check.py <base-url> <profile>   # against a scratch instance

Needs a hmedia backend it can start, and it signs in as "tester" through `shot_auth`, so that
instance runs with `shot_auth.env()` (README "Signing in") and its mock-hmc; see docs/development.md.
"""
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

PROFILES = {
    "memes":     {"random", "timeline", "upload", "create", "ai", "bulk", "account"},
    "photos":    {"random", "timeline", "upload", "map", "bulk", "people", "ai", "account"},
}

# `upload` and `account` are not modules - every archive takes uploads and every
# signed-in person has an account - so they are expected everywhere. Listing
# them rather than special-casing keeps this table readable as "what you see".
ALWAYS = {"random", "timeline", "upload", "ai", "account"}


def visible_buttons(base: str) -> dict:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 420, "height": 900})
        ctx.add_cookies([shot_auth.cookie(base, "tester", "admin")])
        page = ctx.new_page()
        page.goto(base, wait_until="networkidle")
        page.wait_for_timeout(3500)
        out = {}
        for el in page.query_selector_all(".nav-btn"):
            name = (el.get_attribute("id") or "").replace("-btn", "")
            out[name] = el.is_visible()
        # `bulk`'s control is the Select item of the Tools menu (`#tools-menu
        # [data-tool=select]`, 8.02.0: it was `#select-btn`; not a `.nav-btn` -
        # it lives behind the wrench in the timeline toolbar, not the tab
        # bar), so it was never picked up by the loop above. Until hmedia#97 (2026-09-19)
        # PROFILES still named "bulk" for `photos`, and that entry silently
        # matched nothing on any profile, before or after - a check that
        # cannot fail is worse than no check. Query it directly so `bulk`
        # actually gets verified now that four profiles carry the module.
        if page.query_selector("#tools-btn"):
            page.click("#tools-btn")
            page.wait_for_selector("#tools-menu:not(.hidden)", timeout=5000)
        sel = page.query_selector("#tools-menu [data-tool=select]")
        if sel:
            out["bulk"] = sel.is_visible()
        browser.close()
        return out


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8298"
    profile = sys.argv[2] if len(sys.argv) > 2 else None
    if not profile:
        print("usage: nav_check.py <base-url> <profile>")
        return 2

    want = PROFILES[profile]
    got = visible_buttons(base)
    problems = []
    for name, is_visible in sorted(got.items()):
        if not name:
            continue
        should = name in want
        if is_visible != should:
            problems.append(
                f"{profile}: {name} is {'shown' if is_visible else 'hidden'} "
                f"but should be {'shown' if should else 'hidden'}")
    for p in problems:
        print("  PROBLEM", p)
    print(f"{profile}: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
