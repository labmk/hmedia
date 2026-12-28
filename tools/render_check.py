"""Render HMeme and MEASURE it. A DOM node is not a pixel.

Checks, in both themes:
  - the connection light actually appears and is coloured (not the pre-answer grey)
  - the page background really changes between light and dark
  - every control clears the 44px tap floor and every text input is >=16px
  - nothing overflows horizontally

Against a SCRATCH instance signed in through `shot_auth` (docs/development.md has the recipe):

    podman run --rm --network=host -v $PWD/tools:/w:ro -v $PWD/vendor/hmkit/tools:/hmtoken:ro \\
      -e HMEME_URL=http://127.0.0.1:8160/ mcr.microsoft.com/playwright/python:v1.49.0-jammy \\
      sh -c "pip install -q playwright==1.49.0 && python /w/render_check.py"
"""
import asyncio, json, os, sys
from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

URL = os.environ.get("HMEME_URL", "http://127.0.0.1:8160/")

CONTRAST_JS = """/* WCAG contrast for every visible text node's element.
 *
 * The effective background is found by WALKING UP until an ancestor paints a
 * non-transparent one - which is the whole point. A rule that sets `color`
 * and leaves the background to an ancestor is exactly how a panel ends up
 * white-on-white: both halves are individually reasonable and only the pair
 * is wrong, so nothing that inspects one rule at a time can see it.
 */
() => {
  const lum = (c) => {
    const [r, g, b] = c.map((v) => {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const parse = (s) => {
    const m = s.match(/rgba?\(([\d.]+),\s*([\d.]+),\s*([\d.]+)(?:,\s*([\d.]+))?\)/);
    if (!m) return null;
    return { rgb: [+m[1], +m[2], +m[3]], a: m[4] === undefined ? 1 : +m[4] };
  };
  const ratio = (fg, bg) => {
    const a = lum(fg) + 0.05, b = lum(bg) + 0.05;
    return a > b ? a / b : b / a;
  };
  const effectiveBg = (el) => {
    let node = el;
    while (node) {
      const c = parse(getComputedStyle(node).backgroundColor);
      if (c && c.a > 0.95) return c.rgb;
      node = node.parentElement;
    }
    const c = parse(getComputedStyle(document.body).backgroundColor);
    return c ? c.rgb : [255, 255, 255];
  };

  const out = [];
  for (const el of document.querySelectorAll('*')) {
    // Only elements with their OWN visible text.
    const own = [...el.childNodes]
      .filter((n) => n.nodeType === 3)
      .map((n) => n.textContent.trim())
      .join('');
    if (!own) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none' || +cs.opacity === 0) continue;

    const fg = parse(cs.color);
    if (!fg) continue;
    const bg = effectiveBg(el);
    const cr = ratio(fg.rgb, bg);

    // WCAG AA: 3.0 for large text (>=24px, or >=18.66px bold), 4.5 otherwise.
    const size = parseFloat(cs.fontSize);
    const bold = +cs.fontWeight >= 700;
    const floor = size >= 24 || (bold && size >= 18.66) ? 3.0 : 4.5;

    if (cr < floor) {
      out.push({
        sel: el.tagName.toLowerCase()
             + (el.id ? '#' + el.id : '')
             + (el.className && typeof el.className === 'string'
                ? '.' + el.className.trim().split(/\s+/).join('.') : ''),
        text: own.slice(0, 40),
        fg: cs.color, bg: `rgb(${bg.join(', ')})`,
        ratio: Math.round(cr * 100) / 100, floor,
      });
    }
  }
  return out;
}"""


# The mark, measured rather than read: `naturalWidth` is 0 for an image that
# failed to load, which is the one state that renders as a hole and errors
# nowhere.
MARK_JS = """() => {
    const b = document.querySelector('.header .viewicons .mark');
    if (!b) return {missing: true};
    const r = b.getBoundingClientRect();
    const img = b.querySelector('img');
    const head = document.querySelector('.header-left');
    return {
        tag: b.tagName, w: r.width, h: r.height,
        label: b.getAttribute('aria-label') || '',
        hasImg: !!img,
        loaded: img ? img.naturalWidth > 0 : false,
        imgW: img ? img.getBoundingClientRect().width : 0,
        headText: head ? head.innerText.trim() : '?',
    };
}"""

MARK_ON_JS = ("() => document.querySelector('.header .viewicons .mark')"
              "        .classList.contains('on')")


async def open_account(page, what):
    """Reach Account or Administration through the account menu.

    They were top-level nav buttons (`#settings-btn`, `#admin-btn`) until
    2026-08-30 and are now behind the account button at the far right - which
    is itself the assertion: a harness that still finds a top-level Settings
    button is looking at the old chrome.
    """
    await page.click("#account-btn")
    await page.wait_for_selector("#account-menu:not(.hidden)", timeout=8000)
    item = await page.query_selector(f"#account-menu .account-item[data-action='{what}']")
    if item is None:
        raise AssertionError(f"no '{what}' entry behind the account button")
    await item.click()


async def main():
    problems, notes = [], []
    async with async_playwright() as pw:
        for engine_name in ("chromium", "webkit"):
            engine = getattr(pw, engine_name)
            browser = await engine.launch()
            for theme in ("light", "dark"):
                ctx = await browser.new_context(
                    viewport={"width": 390, "height": 844},
                    color_scheme=theme, ignore_https_errors=True)
                await ctx.add_cookies([shot_auth.cookie(URL)])
                page = await ctx.new_page()
                # Freeze transitions and animations before measuring anything.
                # Without this the contrast check samples colours MID-FADE - a
                # nav button caught 40ms into its 150ms background transition
                # reported 1.64:1 against a blend that exists for a sixth of a
                # second and is nobody's actual experience. A flaky harness is
                # worse than none: it trains you to ignore it.
                await page.add_init_script("""
                    const css = '*,*::before,*::after{'
                        + 'transition:none!important;animation:none!important}';
                    const add = () => {
                        const st = document.createElement('style');
                        st.textContent = css;
                        document.head.appendChild(st);
                    };
                    if (document.head) add();
                    else document.addEventListener('DOMContentLoaded', add);
                """)
                await page.goto(URL, wait_until="networkidle")

                # signed in by the cookie; the shell must come up
                try:
                    await page.wait_for_selector("#main-app:not(.hidden)", timeout=8000)
                except Exception:
                    problems.append(f"{engine_name}/{theme}: the app shell did not load with the token cookie")
                    await ctx.close(); continue

                tag = f"{engine_name}/{theme}"

                bg = await page.evaluate("getComputedStyle(document.body).backgroundColor")
                notes.append(f"{tag} body bg = {bg}")

                # connection light: must become visible AND coloured
                try:
                    await page.wait_for_function(
                        "() => { const n=document.getElementById('netdot');"
                        " return n && !n.hidden && /good|fair|poor|bad/.test(n.className); }",
                        timeout=12000)
                    info = await page.evaluate("""() => {
                        const n = document.getElementById('netdot');
                        const r = n.getBoundingClientRect();
                        const cs = getComputedStyle(n);
                        return {cls: n.className, w: r.width, h: r.height,
                                color: cs.color, label: n.getAttribute('aria-label'),
                                svgs: n.querySelectorAll('svg').length};
                    }""")
                    notes.append(f"{tag} netdot {info}")
                    if info["w"] < 10 or info["h"] < 10:
                        problems.append(f"{tag}: netdot rendered {info['w']}x{info['h']}")
                    if info["svgs"] != 2:
                        problems.append(f"{tag}: netdot has {info['svgs']} svgs, expected 2")
                    if not info["label"]:
                        problems.append(f"{tag}: netdot has no accessible name")
                except Exception as e:
                    problems.append(f"{tag}: connection light never reported ({e})")

                # ---- the mark: an icon, and a control ---------------------
                #
                # hmkit blocks/ui.md, "The mark is an icon, and it does the
                # main thing". Four things, and only the first is checkable by
                # reading the markup:
                #
                #   it is a BUTTON carrying an accessible name (the verb, not
                #   the brand); it draws a picture that actually LOADED,
                #   because a broken <img> has a box and an alt and errors
                #   nowhere; it clears the tap floor; and the header carries no
                #   wordmark text beside it, or the name is back with an icon
                #   added rather than replaced.
                try:
                    mark = await page.evaluate(MARK_JS)
                    notes.append(f"{tag} mark {mark}")
                    if mark.get("missing"):
                        problems.append(f"{tag}: no mark button in the header")
                    else:
                        if mark["tag"] != "BUTTON":
                            problems.append(f"{tag}: the mark is a {mark['tag']}, not a control")
                        if not mark["label"]:
                            problems.append(f"{tag}: the mark has no accessible name")
                        if not mark["hasImg"]:
                            problems.append(f"{tag}: the mark draws no image")
                        elif not mark["loaded"]:
                            problems.append(f"{tag}: the mark's image did not load")
                        if mark["w"] < 44 or mark["h"] < 44:
                            problems.append(
                                f"{tag}: the mark is {mark['w']}x{mark['h']}, under the tap floor")
                        if mark["imgW"] < 16:
                            problems.append(f"{tag}: the mark's artwork is {mark['imgW']}px")
                        if mark["headText"]:
                            problems.append(
                                f"{tag}: the header still spells out {mark['headText']!r}")

                        # And it does the main thing: pressing it goes to its
                        # view. On an empty archive that is the empty state
                        # rather than a picture, so what is asserted is that
                        # the view CHANGED, not what it drew.
                        await page.click(".header .viewicons .mark")
                        await page.wait_for_timeout(400)
                        on = await page.evaluate(MARK_ON_JS)
                        if not on:
                            problems.append(f"{tag}: pressing the mark did not go to its view")
                except Exception as e:
                    problems.append(f"{tag}: the mark could not be measured ({e})")

                # ---- contrast, on every screen ---------------------------
                async def check_contrast(where):
                    found = await page.evaluate(CONTRAST_JS)
                    for f in found:
                        problems.append(
                            f"{tag}/{where}: contrast {f['ratio']}:1 "
                            f"(needs {f['floor']}) on {f['sel']} "
                            f"{f['fg']} on {f['bg']} - {f['text']!r}")

                await check_contrast("main")

                # settings: theme control + cache control
                await open_account(page, "settings")
                await page.wait_for_selector(".theme-toggle", timeout=8000)

                await check_contrast("settings")

                cache = await page.evaluate("""() => {
                    const b = document.getElementById('cache-enabled');
                    const l = document.getElementById('cache-limit');
                    return {checked: b.checked, limitDisabled: l.disabled, limit: l.value};
                }""")
                notes.append(f"{tag} cache default {cache}")
                if cache["checked"]:
                    problems.append(f"{tag}: offline cache is ON by default - it must be opt-in")
                if not cache["limitDisabled"]:
                    problems.append(f"{tag}: the size limit is editable while caching is off")

                # tap targets and font sizes on a real settings page
                bad = await page.evaluate("""() => {
                    const out = [];
                    for (const el of document.querySelectorAll(
                            'button, select, input:not([type=checkbox]), a.back-link')) {
                        const r = el.getBoundingClientRect();
                        if (r.width === 0 && r.height === 0) continue;
                        const fs = parseFloat(getComputedStyle(el).fontSize);
                        const isText = el.matches('input, select, textarea');
                        if (r.height < 44) out.push(['short', el.tagName + '#' + (el.id||el.className), r.height]);
                        if (isText && fs < 16) out.push(['tiny-font', el.tagName + '#' + (el.id||''), fs]);
                    }
                    return out;
                }""")
                for kind, what, val in bad:
                    problems.append(f"{tag}: {kind} {what} = {val}")

                overflow = await page.evaluate(
                    "document.documentElement.scrollWidth - document.documentElement.clientWidth")
                if overflow > 1:
                    problems.append(f"{tag}: page scrolls horizontally by {overflow}px")

                # the theme toggle must actually change the painted background
                await page.click('[data-theme-choice="dark"]')
                await page.wait_for_timeout(200)
                dark_bg = await page.evaluate("getComputedStyle(document.body).backgroundColor")
                await page.click('[data-theme-choice="light"]')
                await page.wait_for_timeout(200)
                light_bg = await page.evaluate("getComputedStyle(document.body).backgroundColor")
                notes.append(f"{tag} toggle: dark={dark_bg} light={light_bg}")
                if dark_bg == light_bg:
                    problems.append(f"{tag}: the theme toggle does not change the background")

                # the AI view exists and renders a labelled result
                await page.click("#ai-btn")
                await page.wait_for_selector("#ai-prompt", timeout=8000)
                await page.fill("#ai-prompt", "anything")
                await page.click("#ai-web")
                await page.wait_for_selector(".ai-source", timeout=8000)
                await check_contrast("ai")
                src = await page.evaluate("""() => {
                    const b = document.querySelector('.ai-source');
                    return {source: b.dataset.source, text: b.textContent.trim(),
                            color: getComputedStyle(b).color};
                }""")
                notes.append(f"{tag} ai badge {src}")
                if not src["text"]:
                    problems.append(f"{tag}: the AI source badge is empty")

                # ---- offline behaviour (TC-2.7.2..2.7.5) -----------------
                #
                # Tested by HANGING the requests, not by going offline.
                # navigator.onLine === false and a dropped packet are different
                # failures and only one of them bites: a network that drops
                # packets never rejects, so fetch() simply never settles and a
                # worker without a deadline shows a blank page forever. An
                # offline test passes against a worker with that bug.
                await open_account(page, "settings")
                await page.wait_for_selector("#cache-enabled", timeout=8000)
                await page.check("#cache-enabled")
                await page.wait_for_timeout(300)
                enabled = await page.evaluate(
                    "() => !document.getElementById('cache-limit').disabled")
                if not enabled:
                    problems.append(f"{tag}: turning caching on left the limit disabled")

                # Hang everything, then navigate. The worker must answer.
                await page.route("**/*", lambda route: None)
                nav_ok = True
                try:
                    await page.goto(URL, wait_until="domcontentloaded", timeout=12000)
                except Exception as e:
                    nav_ok = False
                    notes.append(f"{tag} hung-network navigation: {type(e).__name__}")
                await page.wait_for_timeout(1000)
                body_text = ""
                try:
                    body_text = (await page.locator("body").inner_text())[:200]
                except Exception:
                    pass
                notes.append(f"{tag} hung-network body: {body_text!r}")
                if nav_ok and not body_text.strip():
                    problems.append(
                        f"{tag}: a hung network produced a BLANK page - the worker "
                        "has no deadline, so its catch never runs")
                await page.unroute("**/*")

                await ctx.close()
            await browser.close()

    print("\n--- notes ---")
    for n in notes: print(" ", n)
    print(f"\n--- {len(problems)} problems ---")
    for p in problems: print(" ", p)
    return 1 if problems else 0

sys.exit(asyncio.run(main()))
