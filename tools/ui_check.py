"""The screens, measured in a browser rather than read back.

Renamed from `ui_240_check.py` in 2.5.0: a harness named after one release is
one nobody runs after that release, and every assertion in here is about a
screen rather than about a version.

Every assertion here corresponds to something reported or built in this
release, and each is written so that it FAILS against the build before it -
a harness that passes either way is checking nothing:

  - the timeline separates its memes (reported: "they merge visually")
  - the random view opens at the top (reported: opens scrolled down in the PWA)
  - Memology's pictures are big, its years filter, its cards open
  - a video is a poster with a play badge in the grid and a <video> in detail
  - a meme can be corrected, and the correction sticks
  - the upload zone is a real target and does not swallow taps

Run it against a scratch instance with a few memes, at least one video, and
three Memology entries:

    podman run --rm --network=host -v $PWD/tools:/w:ro -v $PWD/vendor/hmkit/tools:/hmtoken:ro \
      -e HMEME_URL=http://127.0.0.1:8399/ \
      mcr.microsoft.com/playwright/python:v1.49.0-jammy \
      sh -c "pip install -q playwright==1.49.0 && python /w/ui_check.py"
"""
import asyncio
import os
import sys
import time

from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shot_auth  # noqa: E402

URL = os.environ.get("HMEME_URL", "http://127.0.0.1:8399/")

# A check whose control has moved sat out Playwright's 30s default on every click, once per
# engine and viewport, and a full run passed seven minutes. An action waits ACTION_MS at most and
# a check CHECK_LIMIT_S; a missing control is reported, not waited for. The engines stay one after
# the other: run side by side they edited the same items and read each other's corrections.
ACTION_MS = int(os.environ.get("ACTION_MS", "8000"))
CHECK_LIMIT_S = float(os.environ.get("CHECK_LIMIT_S", "60"))
ENGINES = os.environ.get("ENGINES", "chromium,webkit").split(",")
PHONE = {"width": 390, "height": 844}
DESK = {"width": 1280, "height": 900}

problems = []
notes = []


def bad(msg):
    problems.append(msg)


def note(msg):
    notes.append(msg)


async def sign_in(page):
    # HMC's token is the only way in; minted per call, it lives 15 minutes.
    await page.context.add_cookies([shot_auth.cookie(URL)])
    await page.goto(URL, wait_until="networkidle")
    await page.wait_for_selector("#main-app:not(.hidden)", timeout=15000)


async def go(page, view):
    await page.evaluate(f"app.loadView('{view}')")
    await page.wait_for_timeout(900)


async def check_timeline(page, engine):
    """The items must be visibly SEPARATE, and the separator is a one-column
    rule - in a grid the same selector draws a line down the middle of a
    contact sheet.

    THE GAP IS A SKIN AXIS AND THIS CHECK HAD TO LEARN THAT. `album` sets a
    2px hairline on purpose - in a photo library the pictures ARE the page -
    so a flat "at least 20px" was the memes rule asserted against a
    deployment that had deliberately chosen otherwise, and it fired 8 times
    the first time this harness was pointed at hmfoto. The invariant that
    survives both is the one worth keeping: **whatever the skin asks for is
    what is drawn**, and at one-across there is something between two cards -
    a gap, a rule, or both.
    """
    await go(page, "timeline")
    await page.wait_for_selector(".meme-card", timeout=15000)

    await page.evaluate("app.setGridCols(1)")
    await page.wait_for_timeout(200)
    measured = await page.evaluate("""() => {
        const root = getComputedStyle(document.documentElement);
        const grid = document.getElementById('timeline-grid');
        return { gap: getComputedStyle(grid).rowGap,
                 declared: root.getPropertyValue('--grid-gutter').trim() };
    }""")
    px = float((measured["gap"] or "0px").replace("px", ""))
    declared = measured["declared"]
    if declared:
        want = float(declared.replace("px", "") or 0)
        if abs(px - want) > 1:
            bad(f"{engine}: the skin asks for a {want}px gutter and the grid "
                f"draws {px}px")
    elif px < 20:
        bad(f"{engine}: timeline row gap is {px}px - the items still touch")

    # The LINE, measured on the second card rather than read out of the
    # stylesheet: a rule that does not apply computes to 0px here.
    border = await page.evaluate("""() => {
        const cards = document.querySelectorAll('#timeline-grid .meme-card');
        if (cards.length < 2) return null;
        const s = getComputedStyle(cards[1]);
        return { w: s.borderTopWidth, style: s.borderTopStyle };
    }""")
    if border is None:
        note(f"{engine}: fewer than two memes - separator not exercised")
    elif float(border["w"].replace("px", "")) < 1 or border["style"] == "none":
        # A hairline gutter and no rule is a contact sheet, which is what
        # `album` is for. What must never happen is BOTH absent.
        if px >= 20:
            bad(f"{engine}: no separator between items at one-across ({border})")
        elif px < 1:
            # Tile against tile is what a `bare` skin asked for (hmedia#179,
            # album, from the phone); anywhere else it is "the memes merge".
            if await page.evaluate("document.getElementById('timeline-grid').dataset.tile") == "bare":
                note(f"{engine}: bare tiles, edge to edge by request")
            else:
                bad(f"{engine}: no gap AND no separator between items ({border})")
        else:
            note(f"{engine}: a {px}px gutter and no rule - a contact sheet")
    else:
        note(f"{engine}: separator {border['w']} {border['style']}, gap {px}px")

    # ...and NOT between the cards of a row, where it would be a line through
    # the middle of the grid.
    await page.evaluate("app.setGridCols(3)")
    await page.wait_for_timeout(200)
    multi = await page.evaluate("""() => {
        const c = document.querySelectorAll('#timeline-grid .meme-card');
        if (c.length < 2) return null;
        return getComputedStyle(c[1]).borderTopWidth;
    }""")
    if multi and float(multi.replace("px", "")) >= 1:
        bad(f"{engine}: the separator is still drawn at three-across ({multi})")
    await page.evaluate("app.setGridCols(1)")


async def check_random_opens_at_top(page, engine):
    """Reported: installed, it sometimes opens already scrolled down."""
    await go(page, "timeline")
    await page.wait_for_selector(".meme-card", timeout=15000)
    await page.evaluate("window.scrollTo(0, 600)")
    await page.wait_for_timeout(200)
    await go(page, "random")
    await page.wait_for_timeout(600)
    y = await page.evaluate("window.scrollY")
    if y > 2:
        bad(f"{engine}: the random view opened at scrollY={y}, not at the top")
    restore = await page.evaluate("history.scrollRestoration")
    if restore != "manual":
        bad(f"{engine}: history.scrollRestoration is {restore!r} - the browser "
            "will restore the previous session's scroll on relaunch")
    note(f"{engine}: random opens at {y}, scrollRestoration={restore}")


async def check_video(page, engine):
    """A video is a first-class meme: a poster and a play badge in the grid,
    and something that actually plays in the detail view."""
    await go(page, "timeline")
    await page.wait_for_selector(".meme-card", timeout=15000)
    found = await page.evaluate("""() => {
        const play = document.querySelector('.meme-card .meme-play');
        if (!play) return null;
        const card = play.closest('.meme-card');
        const img = card.querySelector('img.meme-poster');
        const r = play.getBoundingClientRect();
        return {
            id: card.dataset.memeId,
            badge: { w: Math.round(r.width), h: Math.round(r.height) },
            poster: !!img,
            posterLoaded: img ? (img.naturalWidth > 0) : false,
        };
    }""")
    if not found:
        bad(f"{engine}: no video in the timeline - is one seeded?")
        return
    if not found["poster"]:
        bad(f"{engine}: the video card has no poster image")
    if not found["posterLoaded"]:
        bad(f"{engine}: the video poster did not load "
            "(a thumbnail served as video/mp4 renders as nothing)")
    if found["badge"]["w"] < 44:
        bad(f"{engine}: the play badge is {found['badge']} - under the tap floor")

    # IT PLAYS IN THE VIEWER (hmedia#179; in the grid since #116). A tap on
    # the badge, or anywhere on the tile, opens the clip full screen over the
    # timeline, with its own controls and `playsinline` so iOS does not take
    # it out of the app.
    await page.click(f'.meme-card[data-meme-id="{found["id"]}"] .meme-play')
    await page.wait_for_timeout(900)
    played = await page.evaluate("""() => {
        const v = document.querySelector('dialog.viewer[open] video');
        const stillTimeline = !!document.getElementById('timeline-grid');
        return { video: !!v, paused: v ? v.paused : null,
                 inline: v ? v.hasAttribute('playsinline') : null,
                 controls: v ? v.controls : null, stillTimeline };
    }""")
    if not played["video"]:
        bad(f"{engine}: the play badge did not open the clip in the viewer")
    if not played["stillTimeline"]:
        bad(f"{engine}: pressing play left the timeline")
    # Playwright's Chromium ships without an H.264 decoder, so an mp4 clip
    # cannot play there at all - that is the harness, not the app. WebKit
    # decodes it and is where this is measured.
    h264 = await page.evaluate(
        """document.createElement('video').canPlayType('video/mp4; codecs="avc1.42E01E"')""")
    if not h264:
        note(f"{engine}: no H.264 in this engine, playback not measured")
    elif played["video"] and played["paused"]:
        bad(f"{engine}: the clip is in the viewer but not playing")
    if played["video"] and not (played["inline"] and played["controls"]):
        bad(f"{engine}: the viewer's clip lacks playsinline or controls: {played}")
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(300)
    note(f"{engine}: play-in-viewer {played}")

    await go(page, "timeline")
    await page.wait_for_selector(".meme-card", timeout=15000)

    await page.evaluate(f"app.openMeme({found['id']})")
    await page.wait_for_timeout(900)
    vid = await page.evaluate("""() => {
        // The detail view draws the same card as everything else, so the
        // <video> is inside it rather than carrying a class of its own.
        const v = document.querySelector('.meme-detail .meme-card video');
        if (!v) return null;
        const r = v.getBoundingClientRect();
        return { w: Math.round(r.width), h: Math.round(r.height),
                 controls: v.controls, playsinline: v.hasAttribute('playsinline'),
                 poster: !!v.getAttribute('poster') };
    }""")
    if not vid:
        bad(f"{engine}: the video's detail view has no <video> element")
        return
    if vid["w"] < 100 or vid["h"] < 60:
        bad(f"{engine}: the <video> has no size ({vid}) - a collapsed box "
            "looks exactly like a video that will not play")
    if not vid["controls"]:
        bad(f"{engine}: the <video> has no controls")
    if not vid["playsinline"]:
        bad(f"{engine}: the <video> is missing playsinline - iOS will take it "
            "full screen and out of the installed app")
    note(f"{engine}: video {vid}")


async def check_editing(page, engine):
    """The whole point of 2.4.0: the record can be corrected.

    The OCR box IS the subject here, and three of the four profiles do not
    read words off a picture - so on those deployments there is nothing to
    correct and this check has no fixture. Said out loud rather than waited
    for: it used to sit on `wait_for_selector('#meme-text')` until it timed
    out, which reads as a fault in the app.
    """
    if not await page.evaluate("app.runsOcr"):
        note(f"{engine}: this profile reads no words off a picture - "
             "the OCR box is not exercised")
        return
    await go(page, "timeline")
    await page.wait_for_selector(".meme-card", timeout=15000)
    meme_id = await page.evaluate(
        "document.querySelector('#timeline-grid .meme-card').dataset.memeId")
    await page.evaluate(f"app.openMeme({meme_id})")

    # THE FIELD IS LIVE, with no button in front of it.
    # A Correct button was a tap asking permission to type; Cancel is what was
    # really being guarded, and it is still there.
    await page.wait_for_selector("#meme-text", timeout=10000)
    if await page.locator("#meme-edit-btn").count():
        bad(f"{engine}: there is still a button in front of the text field")
    for label in ("saveMeme", "cancelEditMeme"):
        if not await page.locator(f'[data-on-click="{label}"]').count():
            bad(f"{engine}: the meme screen has no {label} control")

    phrase = f"corrected by {engine} harness"
    await page.fill("#meme-text", phrase)
    await page.click('[data-on-click="saveMeme"]')
    await page.wait_for_timeout(1500)

    shown = await page.evaluate("""() => {
        const t = document.getElementById('meme-text');
        return { text: t ? t.value : null };
    }""")
    if not shown["text"] or phrase not in shown["text"]:
        bad(f"{engine}: the corrected text is not in the field after saving "
            f"({shown['text']!r})")

    # It is recorded as a person's words, which is what protects it from the
    # next machine writer.
    await page.reload(wait_until="networkidle")
    await page.wait_for_timeout(500)
    await page.evaluate(f"app.openMeme({meme_id})")
    await page.wait_for_timeout(1200)
    after = await page.evaluate("""() => {
        const t = document.getElementById('meme-text');
        return { text: t ? t.value : '',
                 source: !!document.querySelector('.text-source') };
    }""")
    if phrase not in after["text"]:
        bad(f"{engine}: the correction did not survive a reload ({after['text']!r})")
    # AND CANCEL LEAVES WITHOUT SAVING. It used to put
    # the field back and keep you on the screen; two controls in one bar that
    # both mean "I am finished here" must not do different things. So the
    # assertion moved with the behaviour: the screen is gone, and what was
    # typed was NOT stored.
    await page.fill("#meme-text", "typed and abandoned")
    await page.click('[data-on-click="cancelEditMeme"]')
    await page.wait_for_timeout(1200)
    still_there = await page.evaluate(
        "!!document.getElementById('meme-text')")
    if still_there:
        bad(f"{engine}: Cancel left you on the detail screen")
    await page.evaluate(f"app.openMeme({meme_id})")
    await page.wait_for_selector("#meme-text", timeout=10000)
    await page.wait_for_timeout(400)
    kept = await page.evaluate("document.getElementById('meme-text').value")
    if "abandoned" in kept:
        bad(f"{engine}: Cancel SAVED what was typed ({kept!r})")
    if phrase not in kept:
        bad(f"{engine}: Cancel lost the words that had been saved ({kept!r})")
    if not after["source"]:
        bad(f"{engine}: no mark saying a person wrote these words")
    note(f"{engine}: edit saved and reloaded, human mark {after['source']}")


async def check_views_share_their_parts(page, engine):
    """One element for one idea, in EVERY view of the app (hmkit blocks/ui.md).

    No per-view check can catch this class of defect: each screen is
    internally consistent, so each passes alone and the fault exists only in
    the comparison. That is how one view came to have its own card, its own
    button sizes and its own crop with nothing failing.

    The pair was Memology against the meme screen until 5.3.0 took the canon
    out. It is now the CAPTION QUEUE against the meme screen, which is the
    same test of the same rule: both draw `cardShell` with a `textField` in it
    and a save bar under it, and they are written in different places.
    """

    def shape(sel):
        return """(sel) => {
            const el = document.querySelector(sel);
            if (!el) return null;
            const s = getComputedStyle(el);
            return { h: Math.round(el.getBoundingClientRect().height),
                     font: s.fontSize, radius: s.borderRadius, pad: s.padding };
        }"""

    await go(page, "caption")
    try:
        await page.wait_for_selector("#cap-q-text", timeout=15000)
    except Exception:
        # NOTHING LEFT TO CAPTION is a real state of a tidy archive, and it is
        # a fixture without the condition rather than a failure.
        note(f"{engine}: the caption queue is empty - nothing to compare against")
        return
    cap_btn = await page.evaluate(shape("x"), ".meme-card .btn-primary")
    cap_fld = await page.evaluate(shape("x"), ".meme-card textarea.fld")

    await go(page, "timeline")
    await page.wait_for_selector(".meme-card", timeout=15000)
    meme_id = await page.evaluate(
        "document.querySelector('#timeline-grid .meme-card').dataset.memeId")
    await page.evaluate(f"app.openMeme({meme_id})")
    await page.wait_for_selector("#meme-desc", timeout=10000)
    meme_btn = await page.evaluate(shape("x"), ".meme-card .btn-primary")
    meme_fld = await page.evaluate(shape("x"), ".meme-card textarea.fld")

    if not (cap_btn and meme_btn):
        bad(f"{engine}: could not compare the two views' primary buttons")
        return
    for key in ("h", "font", "radius", "pad"):
        if cap_btn[key] != meme_btn[key]:
            bad(f"{engine}: the Save button differs between the caption queue "
                f"and the meme screen - {key}: {cap_btn[key]} vs {meme_btn[key]}")
    if cap_fld and meme_fld:
        for key in ("font", "radius", "pad"):
            if cap_fld[key] != meme_fld[key]:
                bad(f"{engine}: the text field differs between the two views - "
                    f"{key}: {cap_fld[key]} vs {meme_fld[key]}")
    note(f"{engine}: shared button {meme_btn}, shared field "
         f"{meme_fld['font'] if meme_fld else '-'}")


SKINS = ("default", "gallery", "kitchen", "album", "feed")


async def check_skins_are_paint_only(page, engine):
    """One project, four looks - and the check is the COMPARISON.

    A skin is internally consistent by construction, so every one of them
    passes on its own and the fault can only exist between them: this is
    `check_views_share_their_parts` extended one dimension. What must be
    identical is everything a person's hands learn - the tap-target height,
    the radii, the field type size, the page inset, the nav. What may differ
    is the paint plus exactly three axes (styles/skins.css).

    It also asserts the two things a skin could most easily get wrong:

      - a skin that only redefines colours is DEAD PAINT if none of its
        declared axes actually reach the screen, which is what `gallery` was
        for a release - referenced by nothing and therefore never rendered
      - `album`'s square crop must NOT reach the one-picture views. The crop
        is scoped to `.meme-grid` and the scoping is the whole claim: a
        photo you have opened deliberately is shown whole.
    """
    original = await page.evaluate("document.documentElement.dataset.skin || ''")

    async def measured(skin, theme):
        await page.evaluate(
            "([s, t]) => {"
            "  const r = document.documentElement;"
            "  if (s === 'default') delete r.dataset.skin; else r.dataset.skin = s;"
            "  r.setAttribute('data-theme', t);"
            # THE STORED COLUMN COUNT HAS TO GO, or this measures a preference
            # instead of the axis. `getGridCols` keeps whatever the viewer last
            # chose when the new skin also offers it, which is right for a
            # person and useless for a check: the first run reported gallery at
            # one column on a desktop - correct behaviour, and not the thing
            # under test.
            "  try { localStorage.removeItem('hmedia_grid_cols'); } catch (e) {}"
            "}", [skin, theme])
        await go(page, "timeline")
        await page.wait_for_selector(".meme-card", timeout=15000)
        await page.wait_for_timeout(300)
        return await page.evaluate("""() => {
            const root = getComputedStyle(document.documentElement);
            const tok = n => root.getPropertyValue(n).trim();
            const grid = document.getElementById('timeline-grid');
            const card = document.querySelector('#timeline-grid .meme-card');
            const media = document.querySelector('#timeline-grid .meme-card-media img,'
                                               + '#timeline-grid .meme-card-media video');
            const nav = [...document.querySelectorAll('.viewicons .nav-btn')];
            const btn = document.querySelector('.nav-btn.icon-btn');
            const h2 = document.querySelector('h2') || document.createElement('h2');
            const cs = el => el ? getComputedStyle(el) : {};
            const box = el => el ? Math.round(el.getBoundingClientRect().height) : null;
            /* The contrast the skin's own ink actually achieves on its own
               ground, computed rather than trusted: a skin may restate the
               muted and faint inks, and only with the measured ratio. */
            const lum = c => {
                const m = (c || '').match(/\\d+/g) || [0, 0, 0];
                const v = m.slice(0, 3).map(x => {
                    const s = x / 255;
                    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
                });
                return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2];
            };
            const ratio = (a, b) => {
                const l = [lum(a), lum(b)].sort((x, y) => y - x);
                return Math.round(((l[0] + 0.05) / (l[1] + 0.05)) * 100) / 100;
            };
            const probe = (colour, bg) => {
                const d = document.createElement('div');
                d.style.color = colour; d.style.backgroundColor = bg;
                document.body.appendChild(d);
                const s = getComputedStyle(d);
                const out = [s.color, s.backgroundColor];
                d.remove();
                return out;
            };
            const faint = probe('var(--text-faint)', 'var(--bg-raised)');
            return {
                /* MUST NOT DIFFER */
                controlH: tok('--control-h'),
                textMd: tok('--text-md'),
                space3: tok('--space-3'),
                // A BARE TILE'S CORNER IS THE TILE AXIS (hmedia#179), not the
                // shared radius: the operator asked for square tiles in album,
                // and for memes that touch (feed, flush) in 6.17.1.
                radius: (grid && ['bare', 'flush'].includes(grid.dataset.tile))
                    ? 'tile' : cs(card).borderRadius,
                pageInset: cs(document.getElementById('main-content')).padding,
                navCount: nav.length,
                navH: box(btn),
                fieldFont: (() => {
                    const f = document.querySelector('input, textarea');
                    return f ? getComputedStyle(f).fontSize : null;
                })(),
                /* MAY DIFFER - the three axes plus the paint */
                display: cs(h2).fontFamily,
                gap: cs(grid).rowGap,
                bleed: cs(grid).marginLeft,
                cols: (grid && grid.dataset.cols) || null,
                tile: (grid && grid.dataset.tile) || null,
                mediaRatio: cs(media).aspectRatio,
                mediaFit: cs(media).objectFit,
                ground: tok('--base-0'),
                accent: tok('--accent'),
                /* MEASURED, not trusted */
                faintRatio: ratio(faint[0], faint[1]),
            };
        }""")

    fixed = ("controlH", "textMd", "space3", "radius", "pageInset",
             "navCount", "navH", "fieldFont")
    axes = ("display", "gap", "bleed", "cols", "tile", "mediaRatio", "mediaFit",
            "ground", "accent")

    # BOTH THEMES, because a skin defines its ramp three times (system, light,
    # dark) and a token whose only definition sits in one of them is the
    # classic unreadable-page bug. Measuring light alone proves a third of it.
    seen = {}
    for theme in ("light", "dark"):
        for skin in SKINS:
            seen[(skin, theme)] = await measured(skin, theme)
    for theme in ("light", "dark"):
        base = seen[("default", theme)]
        for skin in SKINS[1:]:
            got = seen[(skin, theme)]
            where = f"skin '{skin}' ({theme})"
            for key in fixed:
                if key == "radius" and got[key] == "tile":
                    continue
                if got[key] != base[key]:
                    bad(f"{engine}: {where} moved {key}, which every skin "
                        f"shares - {base[key]} vs {got[key]}")
            if not any(got[key] != base[key] for key in axes):
                bad(f"{engine}: {where} reaches the screen in no way at all "
                    "- it is declared and never rendered")
            # The floor from tokens.css, met against THIS skin's own ground.
            # 5.3:1 is the number written next to --text-faint there, and a
            # skin that moves the ground either keeps it or restates the ink
            # with its own measurement.
            if got["faintRatio"] < 5.3:
                bad(f"{engine}: {where} puts --text-faint at "
                    f"{got['faintRatio']}:1 on its own ground, under the "
                    "5.3 floor")

    # The crop is scoped, and this is the assertion that says so.
    await page.evaluate("document.documentElement.dataset.skin = 'album'")
    await go(page, "timeline")
    await page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
    meme_id = await page.evaluate(
        "document.querySelector('#timeline-grid .meme-card').dataset.memeId")
    await page.evaluate(f"app.openMeme({meme_id})")
    await page.wait_for_selector(".meme-detail", timeout=10000)
    await page.wait_for_timeout(400)
    detail = await page.evaluate("""() => {
        const el = document.querySelector('.meme-detail .meme-card img,'
                                        + '.meme-detail .meme-card video');
        if (!el) return null;
        const s = getComputedStyle(el);
        return { ratio: s.aspectRatio, fit: s.objectFit };
    }""")
    # A CROP IS THE SKIN'S SQUARE, not any stated ratio: a picture with a
    # stored shape states its own (`--nat-ratio`, e.g. 400 / 300), which is
    # the opposite of a crop. Read as one, a Live photo first in the
    # timeline failed this (6.17.0).
    if detail and (detail["ratio"] in ("1", "1 / 1") or detail["fit"] == "cover"):
        bad(f"{engine}: album crops the ONE-picture view too "
            f"({detail['ratio']}) - the whole point of scoping it to the grid")

    # Put it back, or every check after this one measures a photo library.
    await page.evaluate(
        "(s) => { const r = document.documentElement;"
        "         if (s) r.dataset.skin = s; else delete r.dataset.skin;"
        "         r.removeAttribute('data-theme');"
        "         try { localStorage.removeItem('hmedia_grid_cols'); } catch (e) {} }",
        original)
    await go(page, "timeline")
    note(f"{engine}: skins " + " · ".join(
        f"{k[0]}/{k[1]}={v['cols']}col/{v['gap']}/{v['mediaRatio']}"
        f"/faint {v['faintRatio']}:1" for k, v in seen.items()))

async def check_back_returns_you_to_where_you_were(page, engine):
    """Reported as: open an item, press Back, and you are at the top again.

    Measured as a POSITION, not as "a card is highlighted": the assertion is
    that the card you opened is on screen after coming back, which is the
    literal promise. Loading a second page first is what makes it bite - with
    one page the timeline is short enough that the top of the list and the
    card are the same place, so the check would pass against the broken build.
    """
    await go(page, "timeline")
    await page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
    # Get a second page in, then go a long way down.
    await page.evaluate("app.loadMoreTimelineMemes()")
    await page.wait_for_timeout(1200)
    picked = await page.evaluate("""() => {
        const cards = [...document.querySelectorAll('#timeline-grid .meme-card')];
        if (cards.length < 6) return null;
        const card = cards[cards.length - 2];
        card.scrollIntoView({ block: 'center' });
        return { id: card.dataset.memeId, y: Math.round(window.scrollY) };
    }""")
    if not picked or not picked["id"]:
        note(f"{engine}: fewer than six items - back-position not exercised")
        return
    if picked["y"] < 200:
        note(f"{engine}: the list does not scroll here ({picked['y']}px) - "
             "back-position not exercised")
        return

    await page.evaluate(f"app.openMeme({picked['id']})")
    await page.wait_for_selector(".meme-detail", timeout=10000)
    await page.evaluate("app.goBack()")
    await page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
    await page.wait_for_timeout(1500)
    where = await page.evaluate("""(id) => {
        const card = document.querySelector(`.meme-card[data-id="${id}"]`);
        if (!card) return { found: false, y: Math.round(window.scrollY) };
        const r = card.getBoundingClientRect();
        return { found: true, onScreen: r.bottom > 0 && r.top < window.innerHeight,
                 y: Math.round(window.scrollY) };
    }""", picked["id"])
    if not where["found"]:
        bad(f"{engine}: after Back the card that was opened is not in the list")
        return
    if not where["onScreen"]:
        bad(f"{engine}: after Back the card is in the list but off screen "
            f"(scroll {where['y']}px, was {picked['y']}px)")
    note(f"{engine}: back landed at {where['y']}px (left from {picked['y']}px)")


async def check_the_detail_controls_the_operator_asked_for(page, engine):
    """A flag beside the heart, a describe button, and Cancel that leaves.

    All three are invisible to a markup check for the same reason: the
    elements existed before and did the wrong thing. `own_work` WAS rendered -
    as a text box, because a `flag` field fell through to `lineField` - and
    Cancel WAS there, resetting the fields instead of leaving. So each
    assertion is about behaviour or geometry, never about presence.
    """
    await go(page, "timeline")
    await page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
    meme_id = await page.evaluate(
        "document.querySelector('#timeline-grid .meme-card').dataset.memeId")
    await page.evaluate(f"app.openMeme({meme_id})")
    # `#meme-desc`, which EVERY profile draws - not `#meme-text`, which only a
    # deployment that reads words off a picture has. Waiting for the wrong one
    # made this check time out on three of the four profiles, and a timeout
    # reads as a fault in the app rather than as a check asking for something
    # that was never there.
    await page.wait_for_selector("#meme-desc", timeout=10000)
    await page.wait_for_timeout(300)

    got = await page.evaluate("""() => {
        const row = document.querySelector('.fav-row');
        const flag = document.querySelector('.fav-row .meme-flag');
        const desc = document.getElementById('describe-btn');
        const box = (el) => el ? Math.round(el.getBoundingClientRect().height) : null;
        return {
            flags: (app.profileFieldList || []).filter(f => f.kind === 'flag').length,
            flagInRow: !!flag,
            flagIsNotATextBox: !document.querySelector('.form-group input#attr-own_work'),
            flagH: box(flag),
            flagPressed: flag ? flag.getAttribute('aria-pressed') : null,
            heartH: box(document.querySelector('.fav-row .meme-fav')),
            hasAi: app.has('ai'),
            describe: !!desc,
            describeH: box(desc),
            cancelIsBack: /goBack/.test(String(app.cancelEditMeme)),
        };
    }""")

    if got["flags"]:
        if not got["flagInRow"]:
            bad(f"{engine}: this profile declares a flag and it is not beside "
                "the heart")
        if not got["flagIsNotATextBox"]:
            bad(f"{engine}: the flag is still drawn as a text field")
        if got["flagH"] and got["flagH"] < 44:
            bad(f"{engine}: the flag toggle is {got['flagH']}px, under the "
                "44px floor")
        if got["flagPressed"] not in ("true", "false"):
            bad(f"{engine}: the flag does not say which way it points "
                f"(aria-pressed={got['flagPressed']!r})")
    else:
        note(f"{engine}: this profile declares no flag - not exercised")

    if got["hasAi"]:
        if not got["describe"]:
            bad(f"{engine}: the deployment has the ai module and the detail "
                "view has no describe control")
        elif got["describeH"] and got["describeH"] < 44:
            bad(f"{engine}: the describe button is {got['describeH']}px, "
                "under the 44px floor")
    if not got["cancelIsBack"]:
        bad(f"{engine}: Cancel does not do what Back does")
    note(f"{engine}: detail controls {got}")


async def check_the_detail_view_reads_as_one_hierarchy(page, engine):
    """The action row, the place, and where the machine's words sit (5.4.0).

    FOUND WHILE WRITING THIS: four checks in this file opened a meme with
    `card.dataset.id`, and the card carries `data-meme-id` - so the value was
    `undefined`, `app.openMeme(undefined)` drew nothing, and each of them sat
    on a `wait_for_selector` until it timed out. A harness that cannot pass is
    not one that fails loudly; it is one somebody quietly stops running.

    Every one of these was present-and-wrong rather than absent, which is why
    each assertion measures a painted value and not a selector:

    - **Delete was an OUTLINE button** in a row whose only filled control was
      Save, so the one action that cannot be undone was the quietest thing on
      the screen. Measured by its background being a real fill, not by a class
      name - the class was already `btn-danger`.
    - **Cancel was a filled grey button** next to the filled accent one: two
      controls competing for the same glance, and the grey one throws work
      away. Measured as transparent, and still a full tap target - what came
      off is the fill, never the 44px.
    - **`where` showed `g:2861650`** in a text box. The server has resolved it
      on every serialisation since places existed and nothing read the answer,
      so the check is that what is ON SCREEN is not what is STORED.
    - **The words-on-the-picture box sat in the middle** of the short fields
      somebody is actually filling in. It is last now, and in a well: measured
      by its position relative to the description, not by a class.
    """
    await go(page, "timeline")
    await page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
    meme_id = await page.evaluate(
        "document.querySelector('#timeline-grid .meme-card').dataset.memeId")
    await page.evaluate(f"app.openMeme({meme_id})")
    await page.wait_for_selector("#meme-desc", timeout=10000)
    # THE POINTER GOES AWAY FIRST, and this is not fussiness.
    #
    # `.btn-quiet` is transparent at rest and takes a grey fill on hover.
    # Chromium keeps the pointer where the previous check left it, so this
    # measured the HOVER colour and reported "Cancel still has a fill" - in
    # one engine, in one viewport, and only when another check had run before
    # it. The value it printed was even the right value for a hovered button:
    # a wrong answer that looks exactly like a real finding. A check of a
    # resting style has to be taken at rest.
    await page.mouse.move(0, 0)
    await page.wait_for_timeout(300)

    got = await page.evaluate("""() => {
        const paint = (el) => {
            if (!el) return null;
            const s = getComputedStyle(el);
            const r = el.getBoundingClientRect();
            return { bg: s.backgroundColor, color: s.color, cls: el.className,
                     h: Math.round(r.height), top: Math.round(r.top) };
        };
        // SCOPED TO THE DETAIL VIEW'S OWN BAR. Unscoped, this took the first
        // `.cardbar .btn` in the document - and run after another check that
        // had left a dialog on screen, that was a different Cancel with a
        // different fill, so the check reported the old build's colour off a
        // build where the button had been changed. One engine, one viewport,
        // only in a particular order: the shape of a wrong answer that looks
        // like a real finding.
        const bar = (sel) => [...document.querySelectorAll('.meme-detail .cardbar .btn')]
            .filter(b => sel.test(b.getAttribute('onclick') || ''));
        const del = bar(/deleteMemeConfirm/)[0];
        const cancel = bar(/cancelEditMeme/)[0];
        const save = bar(/saveMeme/)[0];
        const placeKey = document.getElementById('attr-where');
        const placeBox = document.getElementById('attr-where-q');
        const desc = document.getElementById('meme-desc');
        const text = document.getElementById('meme-text');
        return {
            barFound: !!document.querySelector('.meme-detail .cardbar'),
            del: paint(del), cancel: paint(cancel), save: paint(save),
            fields: (app.profileFieldList || []).map(f => f.key),
            placeStored: placeKey ? placeKey.value : null,
            placeShown: placeBox ? placeBox.value : null,
            placeIsHidden: placeKey ? placeKey.type === 'hidden' : null,
            descTop: desc ? Math.round(desc.getBoundingClientRect().top) : null,
            textTop: text ? Math.round(text.getBoundingClientRect().top) : null,
            textInWell: !!(text && text.closest('.textwell')),
        };
    }""")

    def opaque(paint):
        """A real fill, not `transparent` and not `rgba(...,0)`."""
        if not paint:
            return False
        bg = paint["bg"].replace(" ", "")
        return bg not in ("transparent", "rgba(0,0,0,0)")

    # SOLID MEANS THE DANGER COLOUR, not merely "has a background".
    #
    # The first version of this asserted only that Delete was not transparent
    # - and the outline button it was written to catch has
    # `background: var(--bg-raised)`, which is as opaque as anything else. So
    # it reported 16 problems against the old build and NOT the one it was
    # written for. A check that passes the thing it exists to fail is worse
    # than no check.
    danger = await page.evaluate(
        "() => getComputedStyle(document.documentElement)"
        ".getPropertyValue('--danger').trim()")
    danger_rgb = await page.evaluate(
        "(c) => { const d = document.createElement('div');"
        " d.style.color = c; document.body.appendChild(d);"
        " const v = getComputedStyle(d).color; d.remove(); return v; }", danger)

    if not got["barFound"]:
        bad(f"{engine}: no action bar in the detail view - nothing measured")
        return
    if got["save"] and not opaque(got["save"]):
        bad(f"{engine}: Save has no fill ({got['save']['bg']})")
    if got["del"]:
        if got["del"]["bg"].replace(" ", "") != danger_rgb.replace(" ", ""):
            bad(f"{engine}: Delete is not filled with the danger colour "
                f"({got['del']['bg']} against {danger_rgb}) - it is the one "
                "action that cannot be undone and it reads as the quietest "
                "control on the row")
        if got["del"]["h"] < 44:
            bad(f"{engine}: Delete is {got['del']['h']}px, under the floor")
    else:
        note(f"{engine}: this account may not delete - Delete not exercised")
    if got["cancel"]:
        if opaque(got["cancel"]):
            bad(f"{engine}: Cancel still has a fill ({got['cancel']['bg']}, "
                f"class {got['cancel']['cls']!r}) - it competes with Save for "
                "the same glance")
        if got["cancel"]["h"] < 44:
            bad(f"{engine}: Cancel is {got['cancel']['h']}px - the fill comes "
                "off, never the tap target")

    # THE FIELDS THIS PROFILE STILL HAS. `occasion` and `note` went in 5.4.0
    # on the measurement that 0 of 103 photos had either.
    for gone in ("occasion", "note"):
        if gone in got["fields"]:
            bad(f"{engine}: the profile still declares '{gone}'")

    if got["placeStored"] is not None:
        if not got["placeStored"]:
            # A FIXTURE WITHOUT THE CONDITION. The profile has a place field
            # and the item on screen has no place, so every assertion below
            # about what is SHOWN would pass by being unreachable. Said out
            # loud rather than counted as a pass.
            bad(f"{engine}: no place is stored on the item this opened - the "
                "fixture cannot exercise the field")
        if not got["placeIsHidden"]:
            bad(f"{engine}: the place key is in a visible box - the stored "
                "value is the one thing a person cannot do anything with")
        if got["placeStored"] and got["placeShown"] == got["placeStored"]:
            bad(f"{engine}: the place shows its stored key ({got['placeShown']!r}) "
                "rather than a name")
        if got["placeStored"] and not got["placeShown"]:
            bad(f"{engine}: a place is stored ({got['placeStored']!r}) and the "
                "screen shows nothing for it")
        note(f"{engine}: place stored {got['placeStored']!r} shown {got['placeShown']!r}")
    else:
        note(f"{engine}: this profile has no place field - not exercised")

    if got["textTop"] is not None:
        if got["descTop"] is not None and got["textTop"] < got["descTop"]:
            bad(f"{engine}: the words-on-the-picture box is above the "
                "description ({got['textTop']} < {got['descTop']})")
        if not got["textInWell"]:
            bad(f"{engine}: the words-on-the-picture box is not set apart")


async def check_the_features_that_call_the_api_actually_answer(page, engine):
    """PRESS THE BUTTON AND WATCH THE NETWORK.

    Five features called `api.request('/api/…')` when the client already adds
    that prefix, so every one of them asked for `/api/api/…` and got a 404:
    the map, the bulk modify (two callers), the bulk screen's search, and the
    backup panel's preview, thumbnail status, warm and import. Some shipped in
    3.9.0 and none had ever worked.

    A text check now refuses the pattern (`test_no_api_call_repeats_the_api_
    prefix`), which is cheaper and catches the next one at source. This is the
    behavioural half, and it asserts the thing the text check cannot: that
    opening these screens produces **no 404 at all**, whatever the path. A
    request counter rather than a screenshot, because the map's own failure
    message was indistinguishable from a deployment that simply has no map.
    """
    missing = []
    page.on("response", lambda r: missing.append(f"{r.status} {r.url}")
            if r.status in (404, 405) and "/api/" in r.url else None)

    # The map only where the deployment offers it: memes has no map module, its button is not
    # drawn, and a forced loadView('map') there 404s by design.
    views = ("timeline", "map") if await page.evaluate("app.has('map')") else ("timeline",)
    for view in views:
        try:
            await go(page, view)
            await page.wait_for_timeout(1500)
        except Exception as e:
            bad(f"{engine}: opening {view} raised {type(e).__name__}")

    # The backup panel is a fold, and its numbers arrive only when it opens.
    opened = await page.evaluate("""() => {
        const f = [...document.querySelectorAll('details')].find(
            d => d.querySelector('#thumb-status, [data-on-click="warmThumbnails"]'));
        if (!f) return false;
        f.open = true;
        return true;
    }""")
    if opened:
        await page.wait_for_timeout(1500)
    else:
        note(f"{engine}: no backup fold on this screen - not exercised")

    if missing:
        bad(f"{engine}: these API calls 404'd: {sorted(set(missing))[:4]}")
    else:
        note(f"{engine}: timeline and map made no failing API call")


async def check_the_map_says_what_actually_went_wrong(page, engine):
    """A wiring failure must not be reported as a property of the deployment.

    The catch printed "the map is not available on this deployment" for any
    failure at all, which is the one message guaranteed to stop somebody
    looking - and for a release what it was catching was a 404. So: where the
    deployment HAS the module, that message must not be what appears.
    """
    has_map = await page.evaluate("app.has('map')")
    await go(page, "map")
    await page.wait_for_timeout(1800)
    shown = await page.evaluate(
        "(document.getElementById('main-content').textContent || '').trim()")
    unavailable = await page.evaluate("api.t('map.unavailable')")
    if not has_map:
        note(f"{engine}: no map module here - not exercised")
        return
    if unavailable and unavailable in shown:
        bad(f"{engine}: the deployment HAS the map module and the screen says "
            "it does not")
    # AN EMPTY MAP IS A THIRD OUTCOME, and not a failure. A fixture with no
    # places cannot exercise the drawing at all, so it says so rather than
    # being counted either way - a harness that passes because there was
    # nothing to look at is worse than one that fails.
    empty = await page.evaluate("api.t('map.empty')")
    if empty and empty in shown:
        note(f"{engine}: the archive has no places - map drawing not exercised")
        return
    drawn = await page.evaluate(
        "!!document.querySelector('#main-content svg, .mapwrap, .worldmap')")
    if not drawn and "error" not in shown.lower():
        bad(f"{engine}: the map view drew neither a map nor an error ({shown[:60]!r})")
    note(f"{engine}: map drawn={drawn}")

async def check_the_grid_asks_for_a_SCALED_copy(page, engine):
    """Reported as "no thumbnails, full size photos are provided straight in
    the timeline and random view", with "CPU spikes in the browser and
    extremely slow" in the same breath.

    The assertion is on the URL the card actually requests, because that is
    what the report was about - an `<img>` pointed at `/file` is the original,
    and on hmfoto that averages 4.5 MB. Measured from the network rather than
    read out of the template: `cardMedia` has several branches and it is the
    one that runs that matters.
    """
    asked = []
    page.on("request", lambda r: asked.append(r.url)
            if "/api/memes/" in r.url else None)

    await go(page, "timeline")
    await page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
    await page.wait_for_timeout(1200)
    grid_files = [u for u in asked if u.endswith("/file")]
    grid_views = [u for u in asked if "/view?size=card" in u]
    if grid_files:
        bad(f"{engine}: the grid asked for {len(grid_files)} ORIGINAL file(s) "
            f"- e.g. {grid_files[0]}")
    if not grid_views:
        # A poster for a video is the thumbnail, so an archive of only clips
        # legitimately asks for neither. Say so rather than passing quietly.
        note(f"{engine}: the grid asked for no scaled copy - "
             "videos only, or nothing loaded")

    asked.clear()
    meme_id = await page.evaluate(
        "document.querySelector('#timeline-grid .meme-card').dataset.memeId")
    await page.evaluate(f"app.openMeme({meme_id})")
    await page.wait_for_selector(".meme-detail", timeout=10000)
    await page.wait_for_timeout(1200)
    if any(u.endswith("/file") for u in asked):
        bad(f"{engine}: the detail view asked for the ORIGINAL file")
    note(f"{engine}: grid asked for {len(grid_views)} card copies, "
         f"detail for {len([u for u in asked if 'size=display' in u])} display")


async def check_the_day_and_month_views(page, engine):
    """Headings when grouped, and none when not.

    The heading must also come from the SAME date the list is ordered by: a
    list ordered by upload and grouped by capture repeats the same day every
    few cards, which is the fault this feature would have shipped with. So the
    assertion is that the keys are strictly decreasing - a repeat means the
    two dates have come apart.
    """
    await go(page, "timeline")
    await page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)

    await page.evaluate("app.setGrouping('none')")
    await page.wait_for_timeout(1200)
    flat = await page.evaluate(
        "document.querySelectorAll('#timeline-grid .group-head').length")
    if flat:
        bad(f"{engine}: ungrouped and there are still {flat} headings")

    for mode in ("day", "month"):
        await page.evaluate(f"app.setGrouping('{mode}')")
        await page.wait_for_timeout(1500)
        got = await page.evaluate("""() => {
            const heads = [...document.querySelectorAll('#timeline-grid .group-head')];
            return { n: heads.length,
                     keys: heads.map(h => h.dataset.key),
                     words: heads.map(h => (h.textContent || '').trim()) };
        }""")
        if not got["n"]:
            bad(f"{engine}: grouped by {mode} and no heading was drawn")
            continue
        if len(set(got["keys"])) != len(got["keys"]):
            bad(f"{engine}: grouped by {mode} and a period appears twice "
                f"({got['keys']}) - the list is ordered by a different date "
                "from the one it is grouped by")
        if got["keys"] != sorted(got["keys"], reverse=True):
            bad(f"{engine}: grouped by {mode} and the periods are out of "
                f"order ({got['keys']})")
        # A HEADING IS WORDS, not a key. `2026-09` over a run of cards is a
        # label nobody reads as a month.
        if any(k in w for k, w in zip(got["keys"], got["words"])):
            bad(f"{engine}: a {mode} heading shows the raw key ({got['words'][:2]})")
        note(f"{engine}: {mode} -> {got['n']} headings, first {got['words'][:1]}")

    await page.evaluate("app.setGrouping('none')")
    await page.wait_for_timeout(800)


async def check_the_card_bars_and_choosing(page, engine):
    """hmedia#116: one bar under every card and no date on it (2026-10-15:
    grouped by day, the date repeated the heading on every card), details
    behind a button, a still that ignores a tap, a whole day in one tap, a long press that starts
    choosing, and a sideways drag that picks a run.

    Each assertion fails against 5.7.2: there were no bars, a tap on a
    picture opened the details, and none of the gestures existed."""
    await go(page, "timeline")
    await page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
    await page.evaluate("app.setGrouping('none')")
    await page.wait_for_timeout(1200)

    bars = await page.evaluate("""() => {
        const c = document.querySelector('#timeline-grid .meme-card[data-id]');
        const top = c.querySelector(':scope > .card-top');
        const bottom = c.querySelector(':scope > .card-bottom');
        const media = c.querySelector(':scope > .meme-card-media');
        const order = [...c.children].map(e => e.className.split(' ')[0]);
        return { top: !!top, bottom: !!bottom,
                 date: !!c.querySelector('.card-date'),
                 heart: !!(bottom && bottom.firstElementChild
                           && bottom.firstElementChild.classList.contains('meme-fav')),
                 info: !!(bottom && bottom.lastElementChild
                          && bottom.lastElementChild.classList.contains('card-info')),
                 infoH: bottom ? Math.round(bottom.querySelector('.card-info')
                                  .getBoundingClientRect().height) : 0,
                 pickIn: !!(bottom && bottom.querySelector(':scope > .card-pick')),
                 pickShown: bottom && bottom.querySelector('.card-pick')
                     ? getComputedStyle(bottom.querySelector('.card-pick')).display : '',
                 order };
    }""")
    if bars["top"] or not bars["bottom"]:
        bad(f"{engine}: a card is not picture + one bar below ({bars['order']})")
        return
    if bars["order"][:2] != ["meme-card-media", "card-bar"]:
        bad(f"{engine}: the bar is not below the picture ({bars['order']})")
    if bars["date"]:
        bad(f"{engine}: a card still shows its date")
    if not bars["pickIn"]:
        bad(f"{engine}: the select ring is not in the bottom bar")
    if not (bars["heart"] and bars["info"]):
        bad(f"{engine}: bottom bar is not heart-left, info-right")
    if bars["infoH"] < 44:
        bad(f"{engine}: the info button is {bars['infoH']}px, under the tap floor")
    if bars["pickShown"] != "none":
        bad(f"{engine}: the select ring shows outside select mode")

    # A TAP ON A STILL OPENS THE VIEWER over the timeline (hmedia#179, 6.17.0; until then it was
    # ignored), Escape closes it, and the info button opens the details. The check went on
    # asserting the old tap for a year, and the viewer it left open swallowed every later click.
    still = await page.evaluate("""() => {
        const c = [...document.querySelectorAll('#timeline-grid .meme-card[data-id]')]
            .find(c => !c.querySelector('.meme-play'));
        return c ? c.dataset.id : null; }""")
    if still:
        await page.click(f'#timeline-grid .meme-card[data-id="{still}"] .meme-card-media')
        await page.wait_for_timeout(600)
        if not await page.evaluate("!!document.getElementById('timeline-grid')"):
            bad(f"{engine}: a tap on a still picture left the timeline")
            await go(page, "timeline")
            await page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
        else:
            if not await page.evaluate("!!document.querySelector('dialog.viewer[open]')"):
                bad(f"{engine}: a tap on a still picture did not open the viewer")
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(400)
            if await page.evaluate("!!document.querySelector('dialog.viewer[open]')"):
                bad(f"{engine}: Escape left the viewer open")
                await go(page, "timeline")
            await page.click(f'#timeline-grid .meme-card[data-id="{still}"] .card-info')
            await page.wait_for_timeout(900)
            if not await page.evaluate("!!document.querySelector('.meme-detail')"):
                bad(f"{engine}: the info button did not open the details")
            await go(page, "timeline")
            await page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)

    if not await page.evaluate("app.has('bulk')"):
        note(f"{engine}: no bulk module here, choosing not checked")
        return

    # LONG PRESS starts choosing and picks the card, and the release does
    # not toggle it straight back.
    box = await page.locator("#timeline-grid .meme-card[data-id]").first.bounding_box()
    await page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    await page.mouse.down()
    await page.wait_for_timeout(700)
    await page.mouse.up()
    await page.wait_for_timeout(200)
    lp = await page.evaluate("""() => ({
        mode: app.selectMode, n: app.selected.size,
        picked: document.querySelector('#timeline-grid .meme-card[data-id]')
            .classList.contains('picked') })""")
    if not (lp["mode"] and lp["picked"] and lp["n"] == 1):
        bad(f"{engine}: long press did not start choosing with that card picked ({lp})")

    # A SIDEWAYS DRAG from the first card to the third picks all three.
    await page.evaluate("app.toggleSelectMode(false); app.toggleSelectMode(true)")
    cards = page.locator("#timeline-grid .meme-card[data-id]")
    # The densest grid this screen offers, so three cards share the viewport;
    # the edge auto-scroll is not what this measures.
    cols_before = await page.evaluate("app.getGridCols()")
    await page.evaluate("app.setGridCols(Math.max(...app.gridSizes())); window.scrollTo(0, 0)")
    await page.wait_for_timeout(600)
    a = await cards.nth(0).bounding_box() if await cards.count() >= 3 else None
    c = await cards.nth(2).bounding_box() if a else None
    vh = page.viewport_size["height"]
    if not a or c["y"] + min(c["height"] / 2, 120) > vh - 80:
        note(f"{engine}: three cards do not share the screen here, drag not measured")
    else:
        ax, ay = a["x"] + a["width"] / 2, a["y"] + min(a["height"] / 2, 120)
        await page.mouse.move(ax, ay)
        await page.mouse.down()
        await page.mouse.move(ax + 30, ay, steps=4)
        await page.mouse.move(c["x"] + c["width"] / 2, c["y"] + min(c["height"] / 2, 120), steps=8)
        await page.mouse.up()
        await page.wait_for_timeout(200)
        run = await page.evaluate("""() => [...document.querySelectorAll(
            '#timeline-grid .meme-card[data-id]')].slice(0, 4)
            .map(c => c.classList.contains('picked'))""")
        if run[:3] != [True, True, True]:
            bad(f"{engine}: a drag from the first card to the third picked {run}")
        else:
            note(f"{engine}: drag-select picked {run}")
    await page.evaluate(f"app.setGridCols({cols_before})")

    # A WHOLE DAY IN ONE TAP, and the same tap takes it back.
    await page.evaluate("app.toggleSelectMode(false)")
    await page.evaluate("app.setGrouping('day')")
    await page.wait_for_timeout(1500)
    await page.evaluate("app.toggleSelectMode(true)")
    head = page.locator("#timeline-grid .group-head").first
    key = await head.get_attribute("data-key")
    await head.locator(".group-pick").click()
    await page.wait_for_timeout(1500)
    day = await page.evaluate("""(key) => {
        const cards = [...document.querySelectorAll(
            `#timeline-grid .meme-card[data-group="${key}"]`)];
        return { n: cards.length, picked: cards.filter(c => c.classList.contains('picked')).length,
                 head: document.querySelector(`#timeline-grid .group-head[data-key="${key}"]`)
                     .classList.contains('picked'), sel: app.selected.size };
    }""", key)
    if not day["n"] or day["picked"] != day["n"] or not day["head"]:
        bad(f"{engine}: ticking a day did not pick all of it ({day})")
    await head.locator(".group-pick").click()
    await page.wait_for_timeout(300)
    left = await page.evaluate("app.selected.size")
    if left:
        bad(f"{engine}: unticking the day left {left} selected")
    note(f"{engine}: day {key} ticked {day['picked']}/{day['n']}")
    await page.evaluate("app.toggleSelectMode(false); app.setGrouping('none')")
    await page.wait_for_timeout(800)


async def check_the_scrubber(page, engine):
    """A strip of stops down the right edge, drawn only where it earns it.

    Two assertions, and the second is the one worth having: pressing a stop
    must CHANGE the list, because the control does not scroll - it restarts
    the timeline inside a window, and a stop that quietly did nothing would
    look identical to one that worked.
    """
    await go(page, "timeline")
    await page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
    await page.wait_for_timeout(1400)
    state = await page.evaluate("""() => {
        const strip = document.getElementById('scrubber');
        const stops = strip ? strip.querySelectorAll('.scrub-stop') : [];
        const box = strip && !strip.hidden ? strip.getBoundingClientRect() : null;
        const sel = (c) => strip ? strip.querySelectorAll(c).length : 0;
        return { present: !!strip, hidden: strip ? strip.hidden : null,
                 stops: stops.length, width: box ? Math.round(box.width) : 0,
                 monthStops: sel('.scrub-m'), yearStops: sel('.scrub-y'),
                 // A LABEL ONLY WHERE THERE IS A CHOICE (operator, #88): a
                 // year is named from two years, a month from two months in
                 // its year. One of anything is not a choice, and a label
                 // over a strip with nothing to choose is furniture.
                 namedYears: sel('.scrub-y span'),
                 years: (app._scrubYears || []).length,
                 periods: (app._scrub || []).length };
    }""")
    if not state["present"]:
        # hmedia#217: the compact bar (both profiles today) drops the scrubber, by design.
        if await page.evaluate("app.timelineBar === 'compact'"):
            note(f"{engine}: compact timeline bar, no scrubber by design - not exercised")
        else:
            bad(f"{engine}: the timeline has no scrubber element at all")
        return
    if state["periods"] < 3:
        # Two periods is a strip with one thing to choose, and 44px of a
        # phone's narrowest dimension for that is worse than nothing.
        if not state["hidden"]:
            bad(f"{engine}: only {state['periods']} periods and the scrubber "
                "is drawn anyway")
        note(f"{engine}: {state['periods']} periods - scrubber not exercised")
        return
    if state["hidden"]:
        bad(f"{engine}: {state['periods']} periods and no scrubber")
        return
    # EVERY PERIOD REACHABLE, counting both levels: the strip is years with
    # their months hanging off them since 4.9.0, so the months alone are the
    # periods and the years are extra stops on top.
    if state["monthStops"] != state["periods"]:
        bad(f"{engine}: {state['periods']} months and {state['monthStops']} "
            "month stops - every period has to be reachable")
    if state["periods"] and not state["yearStops"]:
        bad(f"{engine}: the strip has months and no years to hang them on")

    if state["years"] >= 2 and state["namedYears"] != state["yearStops"]:
        bad(f"{engine}: {state['years']} years and only "
            f"{state['namedYears']} of {state['yearStops']} are labelled")
    if state["years"] == 1 and state["namedYears"]:
        bad(f"{engine}: one year and it is labelled - there is nothing to "
            "choose between")

    await page.evaluate("""() => {
        const stops = document.querySelectorAll('.scrub-y');
        stops[stops.length - 1].click();
    }""")
    await page.wait_for_timeout(1800)
    after = await page.evaluate("""() => ({
        until: app._timelineUntil,
        taken: [...document.querySelectorAll('#timeline-grid .meme-card')]
            .map(c => c.dataset.taken || ''),
    })""")
    if not after["until"]:
        bad(f"{engine}: pressing a stop did not put the timeline in a window")
    else:
        # THE LIST IS IN THE WINDOW, which is the assertion that holds. The
        # first version asserted that the top CARD changed, and that is not
        # guaranteed: with a fixture uploaded all at once, filtering to a year
        # can leave the same item at the top and the jump has still worked.
        # A check that can fail on a correct build is worse than no check.
        late = [t for t in after["taken"] if t and t[:len(after["until"])] > after["until"]]
        if late:
            bad(f"{engine}: jumped to {after['until']} and the list still "
                f"holds later items ({late[:2]})")
        elif not after["taken"]:
            bad(f"{engine}: jumped to {after['until']} and the list is empty")
    note(f"{engine}: scrubber {state['stops']} stops, jumped to {after['until']}")
    await page.evaluate("app.clearJump()")
    await page.wait_for_timeout(1000)

async def check_create_spacing(page, engine):
    """"+ another one" belongs to neither of its neighbours.

    It sat flush under the last caption's slider and flush over the sentence
    below, so it read as part of both. Measured as real gaps, because a margin
    in the stylesheet can be collapsed away by whatever is next to it.
    """
    await go(page, "create")
    await page.wait_for_selector("#cap-add", timeout=15000)
    gaps = await page.evaluate("""() => {
        const btn = document.getElementById('cap-add');
        const list = document.getElementById('cap-list');
        const note = document.querySelector('.create-fields .cache-usage');
        if (!btn || !list || !note) return null;
        const b = btn.getBoundingClientRect();
        return { above: Math.round(b.top - list.getBoundingClientRect().bottom),
                 below: Math.round(note.getBoundingClientRect().top - b.bottom),
                 h: Math.round(b.height) };
    }""")
    if not gaps:
        note(f"{engine}: create view not laid out - skipped")
        return
    for side in ("above", "below"):
        if gaps[side] < 12:
            bad(f"{engine}: '+ another one' has only {gaps[side]}px {side} it - "
                "it reads as part of its neighbour")
    note(f"{engine}: cap-add gaps {gaps}")


async def check_favourites(page, engine):
    """The heart: on every card, in the detail view, and as a filter.

    It replaced the delete button in the card's corner - a destructive control
    on every tile of a scrolling feed was the thing you do least in the easiest
    place to hit by accident.
    """
    await go(page, "timeline")
    await page.wait_for_selector(".meme-card", timeout=15000)

    # THE BIN IS GONE from the feed. Deleting still exists, in the detail view.
    if await page.locator(".meme-card .meme-del").count():
        bad(f"{engine}: the delete button is still on the cards")

    hearts = page.locator("#timeline-grid .meme-card .meme-fav")
    if not await hearts.count():
        bad(f"{engine}: no heart on the cards")
        return

    first = hearts.first
    meme_id = await page.evaluate(
        "document.querySelector('#timeline-grid .meme-card').dataset.memeId")
    before = await first.get_attribute("aria-pressed")
    await first.click()
    await page.wait_for_timeout(900)
    after = await first.get_attribute("aria-pressed")
    if before == after:
        bad(f"{engine}: pressing the heart did not change its state ({before})")

    # A TOGGLE SHOWS WHICH WAY IT POINTS - and not by colour alone, or it is
    # lost on a card whose picture is already red.
    look = await page.evaluate("""() => {
        const b = document.querySelector('#timeline-grid .meme-card .meme-fav');
        const s = getComputedStyle(b);
        return { on: b.classList.contains('on'), colour: s.color, opacity: s.opacity,
                 w: Math.round(b.getBoundingClientRect().width),
                 h: Math.round(b.getBoundingClientRect().height),
                 label: b.getAttribute('aria-label') };
    }""")
    if look["w"] < 44 or look["h"] < 44:
        bad(f"{engine}: the heart is {look['w']}x{look['h']} - under the tap floor")
    if not look["label"]:
        bad(f"{engine}: the heart has no accessible name")

    # It survives a reload: the press really reached the server.
    #
    # BACK TO THE TIMELINE EXPLICITLY after the reload. A reload lands on the
    # app's default view, which is `random` - and that draws a meme card too,
    # so waiting for `.meme-card` succeeds on the wrong screen and every query
    # after it reads null. The first version of this check did exactly that and
    # reported "no favourites filter in the timeline bar" from the random view.
    await page.reload(wait_until="networkidle")
    await go(page, "timeline")
    await page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
    still = await page.evaluate(
        f"""(() => {{
            const b = document.querySelector(
                '.meme-card[data-meme-id="{meme_id}"] .meme-fav');
            return b ? b.getAttribute('aria-pressed') : null;
        }})()""")
    if still is None:
        bad(f"{engine}: meme {meme_id} is not on the timeline after a reload")
        return
    if still != after:
        bad(f"{engine}: the heart did not survive a reload ({after} -> {still})")

    # THE FILTER, beside the column-count control.
    btn = page.locator("#fav-filter-btn")
    if not await btn.count():
        bad(f"{engine}: no favourites filter in the timeline bar")
        return
    total = await page.locator("#timeline-grid .meme-card").count()
    await btn.click()
    await page.wait_for_timeout(1200)
    only = await page.locator("#timeline-grid .meme-card").count()
    if only >= total:
        bad(f"{engine}: the favourites filter did not narrow the grid "
            f"({total} -> {only})")
    if await btn.get_attribute("aria-pressed") != "true":
        bad(f"{engine}: the pressed filter does not say it is pressed")
    await btn.click()
    await page.wait_for_timeout(1200)
    back = await page.locator("#timeline-grid .meme-card").count()
    if back != total:
        bad(f"{engine}: turning the filter off did not restore the grid "
            f"({total} -> {only} -> {back})")

    # And it is in the detail view too, as the same state.
    await page.evaluate(f"app.openMeme({meme_id})")
    await page.wait_for_selector("#meme-text", timeout=10000)
    detail = await page.evaluate("""() => {
        const b = document.querySelector('.meme-detail .meme-fav');
        const l = document.querySelector('.fav-label');
        const del = document.querySelector('.meme-detail .btn-danger');
        return b ? { pressed: b.getAttribute('aria-pressed'),
                     label: l ? l.textContent.trim() : null,
                     canDelete: !!del } : null;
    }""")
    if not detail:
        bad(f"{engine}: no heart in the detail view")
    else:
        if detail["pressed"] != still:
            bad(f"{engine}: the detail view disagrees with the card about the "
                f"heart ({detail['pressed']} vs {still})")
        if not detail["label"]:
            bad(f"{engine}: the heart in the detail view has no label saying "
                "what is true now")
        if not detail["canDelete"]:
            bad(f"{engine}: deleting came off the card and is not in the "
                "detail view either")
    note(f"{engine}: heart {look}, filter {total} -> {only} -> {back}")


async def check_the_select_bar_is_labelled(page, engine):
    """EVERY BUTTON ON THE SELECT BAR SAYS WHAT IT DOES, and a picked card shows a tick.

    hmedia#141: on a phone the bar showed two empty dark buttons. Their labels
    were set by `[onclick*=...]`, and the strict-CSP change renamed every
    onclick to data-on-click, so the selectors matched nothing. The picked mark
    was one diagonal stripe, which reads as "not allowed". Checked by painted
    text and by the pseudo-element that draws the tick.
    """
    await go(page, "timeline")
    await page.wait_for_selector(".meme-card", timeout=15000)
    await page.evaluate("app.toggleSelectMode()")
    await page.evaluate("app.selectAllOnScreen()")
    await page.wait_for_timeout(300)
    empty = await page.evaluate("""() => [...document.querySelectorAll('#select-bar button')]
        .filter(b => !b.textContent.trim()).map(b => b.id || b.className)""")
    if empty:
        bad(f"{engine}: select bar buttons with no label: {empty}")
    tick = await page.evaluate("""() => {
        const m = document.querySelector('.meme-card.picked .card-pick');
        if (!m) return null;
        const a = getComputedStyle(m, '::after');
        return a.content !== 'none' && parseFloat(a.width) > 0 && a.borderBottomWidth !== '0px';
    }""")
    # NOTHING PAINTS OVER THE BAR WHEN SCROLLED (HMC#294): it shared top 0
    # and z-index 3 with the day heads, so the next date covered Delete, and
    # it slid behind the app header. elementFromPoint, the only visibility
    # oracle both engines agree on.
    await page.evaluate("window.scrollTo(0, 1200)")
    await page.wait_for_timeout(300)
    # Only drawn buttons: Album and In album are display:none where there is no albums module,
    # and an empty box at 0,0 hits the header.
    covered = await page.evaluate("""() => [...document.querySelectorAll('#select-bar button')]
        .filter(b => b.getClientRects().length)
        .filter(b => { const q = b.getBoundingClientRect();
            const hit = document.elementFromPoint(q.x + q.width / 2, q.y + q.height / 2);
            return !b.contains(hit); }).map(b => b.id)""")
    if covered:
        bad(f"{engine}: scrolled, something paints over select bar buttons: {covered}")
    await page.evaluate("window.scrollTo(0, 0)")
    if tick is None:
        bad(f"{engine}: select all picked no card")
    elif not tick:
        bad(f"{engine}: a picked card shows no tick")
    # BY CLICK, NOT BY CALL (hmedia#178). The buttons carry no `data-args`,
    # so the dispatcher hands the handler its event, and every call above
    # passes none: Done never left the mode while this check stayed green.
    await page.click("#select-done-btn")
    await page.wait_for_timeout(200)
    left = await page.evaluate("""() => ({ mode: app.selectMode,
        bar: document.getElementById('select-bar').hidden,
        picked: document.querySelectorAll('.meme-card.picked').length })""")
    if left != {"mode": False, "bar": True, "picked": 0}:
        bad(f"{engine}: Done did not leave select mode: {left}")
    await page.click("#select-btn")
    await page.wait_for_timeout(200)
    if await page.evaluate("app.selectMode") is not True:
        bad(f"{engine}: the select button did not enter select mode")
    await page.click("#select-btn")
    await page.wait_for_timeout(200)
    if await page.evaluate("app.selectMode") is not False:
        bad(f"{engine}: the select button did not leave select mode")


async def check_the_select_actions_reach_the_server(page, engine):
    """MODIFY AND DELETE, BY CLICK, AS FAR AS THE SERVER (6.17.1).

    Found on the phone: after Done was fixed (hmedia#178), Modify and Delete
    still did nothing. Modify passed its body to `api.request` as an object,
    `fetch` sent "[object Object]" and every save answered 422 with "nothing
    was changed". Delete asks `confirm()`, which HMobile's web view answers
    with false until the app implements the dialog (a hmobile issue, not
    this one, refs hmobile#64) - so here a dismissed confirm must send nothing, and an
    accepted one must delete.
    """
    await go(page, "timeline")
    await page.wait_for_selector(".meme-card", timeout=15000)
    sent = []
    page.on("response", lambda r: sent.append((r.url.split("/api")[-1], r.status))
            if "/bulk/" in r.url else None)

    async def pick(n):
        if not await page.evaluate("app.selectMode"):
            await page.click("#select-btn")
        cards = page.locator("#timeline-grid .meme-card")
        for i in range(n):
            await cards.nth(i).click()
        await page.wait_for_timeout(150)

    await pick(2)
    await page.click("#modify-btn")
    await page.fill("dialog.modify [data-date-display]", "06.05.2021")
    await page.click("dialog.modify button[value=apply]")
    await page.wait_for_timeout(900)
    got = [s for s in sent if s[0].startswith("/bulk/attrs")]
    if got != [("/bulk/attrs", 200)]:
        bad(f"{engine}: Modify did not save: {got}")
    sent.clear()

    before = await page.locator("#timeline-grid .meme-card").count()
    await pick(1)
    page.once("dialog", lambda d: asyncio.ensure_future(d.dismiss()))
    await page.click("#select-del-btn")
    await page.wait_for_timeout(500)
    if sent:
        bad(f"{engine}: a dismissed delete still asked the server: {sent}")
    page.once("dialog", lambda d: asyncio.ensure_future(d.accept()))
    await page.click("#select-del-btn")
    await page.wait_for_timeout(1200)
    after = await page.locator("#timeline-grid .meme-card").count()
    if [s for s in sent if s[0].startswith("/bulk/delete")] != [("/bulk/delete", 200)] \
            or after != before - 1:
        bad(f"{engine}: an accepted delete did not delete: {sent}, {before} -> {after}")


async def check_the_favourites_filter_starts_off(page, engine):
    """OPENING A VIEW STARTS WITH THE FAVOURITES FILTER OFF (hmtree#96, about
    this app). Turned on in the timeline, it is off in Random, off again on the
    way back to the timeline, and off after a reload: it is no longer kept."""
    async def on():
        return await page.evaluate("app.favouriteOnly()")
    await go(page, "timeline")
    if await on():
        bad(f"{engine}: the timeline opened with the favourites filter on")
    await page.evaluate("app.toggleFavouriteFilter()")
    await page.wait_for_timeout(400)
    if not await on():
        bad(f"{engine}: the favourites filter did not turn on")
    await go(page, "random")
    if await on():
        bad(f"{engine}: Random opened with the filter still on")
    await go(page, "timeline")
    if await on():
        bad(f"{engine}: the timeline reopened with the filter still on")
    await page.evaluate("app.toggleFavouriteFilter()")
    await page.reload(wait_until="networkidle")
    await page.wait_for_timeout(800)
    if await on():
        bad(f"{engine}: the filter came back after a reload")


async def check_the_share_button(page, engine):
    """hmedia#131: a share button in the middle of the card bar, gone while
    selecting; a tap opens a menu that fetches the ORIGINAL first; Share… or
    Download, by what this browser can share; and, governed only, a real
    multipart POST of that file to /_hmc/share. Fails against 6.09.6, which
    had no share button at all."""
    await go(page, "timeline")
    await page.wait_for_selector("#timeline-grid .meme-card", timeout=15000)
    await page.wait_for_timeout(800)
    bar = await page.evaluate("""() => {
        const b = document.querySelector('#timeline-grid .meme-card[data-id] .card-bottom');
        const r = e => e && e.getBoundingClientRect();
        const s = b && b.querySelector('.meme-share');
        if (!s) return null;
        // elementFromPoint answers only inside the viewport.
        s.scrollIntoView({ block: 'center' });
        const hs = r(b.querySelector('.meme-fav')), ss = r(s), is = r(b.querySelector('.card-info'));
        const hit = document.elementFromPoint(ss.x + ss.width / 2, ss.y + ss.height / 2);
        return { between: hs.right <= ss.left && ss.right <= is.left,
                 hit: !!(hit && hit.closest('.meme-share') === s),
                 h: Math.round(ss.height), name: s.getAttribute('aria-label') || '' };
    }""")
    if not bar:
        bad(f"{engine}: no share button on the card bar")
        return
    if not bar["between"]:
        bad(f"{engine}: share is not between the heart and the details")
    if not bar["hit"]:
        bad(f"{engine}: share is covered (elementFromPoint misses it)")
    if bar["h"] < 44 or not bar["name"]:
        bad(f"{engine}: share is {bar['h']}px high, name {bar['name']!r}")
    await page.evaluate("app.toggleSelectMode(true)")
    await page.wait_for_timeout(300)
    if await page.evaluate("""() => { const s = document.querySelector(
            '#timeline-grid .meme-card .card-bottom .meme-share');
            return !!s && getComputedStyle(s).display !== 'none'; }"""):
        bad(f"{engine}: share still drawn while selecting")
    await page.evaluate("app.toggleSelectMode(false)")
    await page.wait_for_timeout(300)

    async def open_menu():
        await page.click("#timeline-grid .meme-card[data-id] .card-bottom .meme-share")
        await page.wait_for_selector("dialog.share-menu[open]", timeout=5000)
        await page.wait_for_function(
            "() => document.querySelector('dialog.share-menu .share-state').textContent === ''",
            timeout=10000)
        return await page.evaluate("""() => {
            const d = document.querySelector('dialog.share-menu');
            const vis = e => !!e && !e.hidden && getComputedStyle(e).display !== 'none';
            const os = d.querySelector('[data-act="os"]'), dl = d.querySelector('[data-act="download"]');
            const hm = d.querySelector('[data-act="hm"]');
            return { os: vis(os) && !os.disabled, dl: vis(dl), dlHref: dl ? dl.getAttribute('href') : '',
                     hm: vis(hm) && !hm.disabled, hmDrawn: !!hm };
        }""")
    m = await open_menu()
    if not (m["os"] or m["dl"]) or (m["os"] and m["dl"]):
        bad(f"{engine}: the menu should offer exactly one of Share… / Download ({m})")
    if m["dl"] and not m["dlHref"].endswith("/file"):
        bad(f"{engine}: Download does not point at the original ({m['dlHref']})")
    # Every deployment runs under HMC since 7.00.0 (`governed` is always true in /api/auth/me),
    # so the menu draws Send to an hm app from the start; the ungoverned menu no longer exists.
    if not m["hmDrawn"]:
        bad(f"{engine}: 'Send to an hm app' missing on an HMC deployment")
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(200)

    # Governed: the same menu gains Send to an hm app, and it POSTs the file.
    # The form is read at submit time in every engine. Its bytes on the wire
    # are read on Chromium only: Playwright's WebKit interception hands a
    # route the file part EMPTY, while real WebKit sends it (measured
    # 2026-10-21 against an echo server: 5000 of 5000 bytes in both engines).
    posted = {}
    async def catch(route):
        posted["ct"] = route.request.headers.get("content-type", "")
        posted["body"] = route.request.post_data_buffer or b""
        await route.fulfill(status=200, content_type="text/html", body="<p>send table</p>")
    wire = engine.startswith("chromium")
    if wire:
        await page.route("**/_hmc/share", catch)
    else:
        await page.evaluate("""() => { HTMLFormElement.prototype.submit = function () {
            const i = this.querySelector('input[type=file]');
            window.__sent = { action: this.getAttribute('action'), enctype: this.enctype,
                method: this.method, field: i && i.name, n: i ? i.files.length : 0,
                size: i && i.files[0] ? i.files[0].size : 0, name: i && i.files[0] ? i.files[0].name : '' };
        }; }""")
    await page.evaluate("app.currentUser.governed = true")
    m = await open_menu()
    if not m["hm"]:
        bad(f"{engine}: governed, but no usable 'Send to an hm app'")
    elif wire:
        await page.click("dialog.share-menu [data-act='hm']")
        await page.wait_for_timeout(1500)
        body = posted.get("body", b"")
        if not posted.get("ct", "").startswith("multipart/form-data"):
            bad(f"{engine}: /_hmc/share got {posted.get('ct')!r}, not a multipart form")
        # the first card may be a seeded JPEG, the seeded clip (MP4) or a harness upload (PNG)
        elif b'name="file"' not in body or not any(
                m in body for m in (b"\x89PNG", b"\xff\xd8\xff", b"ftyp")):
            bad(f"{engine}: /_hmc/share got no picture in its file field ({len(body)} bytes)")
        await page.unroute("**/_hmc/share")
        # The form navigated to the stub send table: back, for the next check.
        await page.goto(URL, wait_until="networkidle")
        await page.wait_for_selector("#main-app:not(.hidden)", timeout=15000)
    else:
        await page.click("dialog.share-menu [data-act='hm']")
        await page.wait_for_timeout(500)
        sent = await page.evaluate("window.__sent || null")
        if not sent or sent["action"] != "/_hmc/share" or sent["method"] != "post" \
                or sent["enctype"] != "multipart/form-data" or sent["field"] != "file" \
                or sent["n"] != 1 or sent["size"] < 1 or "." not in sent["name"]:
            bad(f"{engine}: the form for /_hmc/share is wrong: {sent}")
        # The stubbed submit goes nowhere and the modal menu stays open in the top layer, where
        # it covered the select bar of the next check: a fresh load, as the Chromium branch does.
        await page.goto(URL, wait_until="networkidle")
        await page.wait_for_selector("#main-app:not(.hidden)", timeout=15000)


async def check_icon_buttons_have_ink(page, engine):
    """EVERY ICON BUTTON PAINTS SOMETHING.

    The favourites filter shipped as an empty box. The glyph was in the DOM the
    whole time, with its `width="18"` intact, measuring **0x18**: `.btn` is
    defined below `.btn-icon` at equal specificity, so its padding won the
    property, a 44px button carried 48px of padding, the content box clamped to
    zero and the inline SVG collapsed. The column-count button beside it had
    the same defect and hid it, because a text glyph overflows a zero content
    box and is still painted while an SVG is not.

    So the assertion is not "the element exists" and not "an svg is inside it" -
    both were true. It is that the glyph has a RECTANGLE (hmkit
    blocks/testing.md: a DOM node is not a pixel).
    """
    await go(page, "timeline")
    await page.wait_for_selector(".meme-card", timeout=15000)
    bad_ones = await page.evaluate("""() => {
        const out = [];
        document.querySelectorAll('.btn-icon, .icon-btn, .meme-fav, .nav-btn')
          .forEach(b => {
            if (b.offsetParent === null && b.getBoundingClientRect().width === 0) return;
            const r = b.getBoundingClientRect();
            if (r.width === 0) return;                    // genuinely hidden
            const g = b.querySelector('svg, img');
            const gr = g ? g.getBoundingClientRect() : null;
            const hasText = (b.textContent || '').trim().length > 0;
            if (!g && hasText) return;                     // a text control
            if (!g || gr.width < 8 || gr.height < 8) {
                out.push({ id: b.id || b.className,
                           box: [Math.round(r.width), Math.round(r.height)],
                           glyph: gr ? [Math.round(gr.width), Math.round(gr.height)] : null });
            }
          });
        return out;
    }""")
    for b in bad_ones:
        bad(f"{engine}: icon control {b['id']!r} is {b['box']} with a glyph of "
            f"{b['glyph']} - it paints nothing")
    if not bad_ones:
        note(f"{engine}: every icon control paints a glyph")


async def check_ai_says_no(page, engine):
    """No result is no result: the AI screen must not answer with a random meme."""
    await go(page, "ai")
    await page.wait_for_timeout(600)
    box = await page.evaluate("""async () => {
        // No Authorization header: this runs IN the page, so the session
        // cookie goes with it. Since hmedia#46 there is no token in storage to
        // read, and reaching for one would test nothing but its absence.
        const r = await fetch('/api/ai/meme-from-db?prompt=anything');
        if (!r.ok) return { status: r.status };
        const b = await r.json();
        return { status: r.status, source: b.source, hasMeme: !!(b.meme && b.meme.id),
                 said: b.ai_response };
    }""")
    if box.get("status") == 404:
        note(f"{engine}: archive empty - AI no-answer not exercised")
        return
    if box.get("source") != "no_answer":
        bad(f"{engine}: AI with no integration answered {box.get('source')!r}")
    if box.get("hasMeme"):
        bad(f"{engine}: the AI handed back a meme it did not choose - "
            "no result is no result")
    if not box.get("said"):
        bad(f"{engine}: the AI said nothing about why there is no answer")
    note(f"{engine}: ai {box.get('source')}, meme={box.get('hasMeme')}")


async def check_paste_control(page, engine):
    """Pasting works on iOS only through the async clipboard reader, which
    needs a tap and a secure origin - so it needs a button, and the button must
    be honest about where it cannot work."""
    await go(page, "upload")
    await page.wait_for_selector("#dropzone", timeout=10000)
    state = await page.evaluate("""() => {
        const btn = document.getElementById('paste-btn');
        const note = document.getElementById('paste-note');
        return {
            secure: window.isSecureContext,
            canRead: !!(navigator.clipboard && navigator.clipboard.read),
            btn: !!btn, btnShown: btn ? !btn.hidden : false,
            noteShown: note ? !note.hidden : false,
            noteText: note ? note.textContent.trim() : '',
            h: btn ? Math.round(btn.getBoundingClientRect().height) : 0,
        };
    }""")
    if not state["btn"]:
        bad(f"{engine}: there is no paste button at all")
        return
    # EXACTLY ONE of the two is shown. A button that is present and silently
    # inert is worse than one that is absent with a sentence saying why.
    if state["btnShown"] == state["noteShown"]:
        bad(f"{engine}: the paste button and its explanation are both "
            f"{'shown' if state['btnShown'] else 'hidden'} ({state})")
    if state["btnShown"] and state["h"] < 44:
        bad(f"{engine}: the paste button is {state['h']}px - under the tap floor")
    if state["noteShown"] and not state["noteText"]:
        bad(f"{engine}: the paste control is absent and nothing says why")
    note(f"{engine}: paste secure={state['secure']} shown={state['btnShown']} "
         f"note={state['noteShown']}")


async def check_upload_zone(page, engine):
    """The zone must be a real target, and the hidden input must not be lying
    on top of the page swallowing taps - hmtrip's 'show map opened the photo
    picker' bug."""
    await go(page, "upload")
    await page.wait_for_selector("#dropzone", timeout=10000)
    m = await page.evaluate("""() => {
        const z = document.getElementById('dropzone');
        const i = document.getElementById('file');
        const zr = z.getBoundingClientRect();
        const ir = i.getBoundingClientRect();
        const mid = document.elementFromPoint(zr.left + zr.width / 2,
                                              zr.top + zr.height / 2);
        return {
            zone: { w: Math.round(zr.width), h: Math.round(zr.height) },
            inputPointer: getComputedStyle(i).pointerEvents,
            inputBox: { w: Math.round(ir.width), h: Math.round(ir.height) },
            hitsLabel: !!(mid && mid.closest('#dropzone')),
            accept: i.getAttribute('accept') || '',
            multiple: i.multiple,
        };
    }""")
    if m["zone"]["h"] < 60:
        bad(f"{engine}: the drop zone is only {m['zone']['h']}px tall")
    if not m["hitsLabel"]:
        bad(f"{engine}: the middle of the drop zone is not the drop zone - "
            "something is covering it")
    if m["inputPointer"] != "none":
        bad(f"{engine}: the hidden file input still takes pointer events "
            f"({m['inputPointer']}) - it will swallow taps on what follows")
    if "video" not in m["accept"] and ".mp4" not in m["accept"]:
        bad(f"{engine}: the picker does not offer video ({m['accept']!r}) - "
            "a phone gallery will grey out every clip")
    if not m["multiple"]:
        bad(f"{engine}: the picker takes one file at a time")
    note(f"{engine}: dropzone {m['zone']}, input pointer-events {m['inputPointer']}")


async def check_no_section_is_stuck_loading(page, engine):
    """EVERY PANEL THAT SAYS IT IS LOADING MUST STOP SAYING IT.

    The anonymous-access panel shipped with its loader written into
    `loadSettings()` while its fold lived in Administration, so nothing ever
    filled it and it sat on its placeholder forever. Reported from a phone as
    "an empty card with … in the middle".

    Nothing caught it, and the reason is worth keeping: every other check here
    asks whether a control BEHAVES correctly, and this one never rendered -
    there was no control to interrogate. A view test that only exercises what
    it can see is blind to a section that never arrives.

    So the assertion is the placeholder: sweep the whole view for `.loading`
    and require it to be gone. **Not scoped to `<details class="foldsec">`** -
    the first version was, and it therefore reported "settings - all 0 sections
    rendered" for a page whose sections are plain `.settings-section` divs. A
    check that passes because it was looking at nothing is worse than one that
    fails.
    """
    for view in ("settings", "caption", "create"):
        await go(page, view)
        await page.wait_for_timeout(1200)
        # A fold's contents load on `toggle`, so a closed one is not evidence
        # either way. Open everything that can open, then wait for the fetches.
        opened = await page.evaluate("""() => {
            const d = document.querySelectorAll('details');
            d.forEach(x => { x.open = true; });
            return d.length;
        }""")
        await page.wait_for_timeout(2500)

        stuck = await page.evaluate(r"""() => {
            const out = [];
            document.querySelectorAll('#main-content .loading').forEach(el => {
                const box = el.closest('details, .settings-section, section') || el;
                out.push({ where: box.id || box.className || '(unnamed)',
                           text: (el.textContent || '').trim().slice(0, 24) });
            });
            return out;
        }""")
        for x in stuck:
            bad(f"{engine}: {view} - {x['where']!r} never finished loading "
                f"({x['text']!r})")

        # And nothing that opened is an empty box.
        empties = await page.evaluate(r"""() => {
            const out = [];
            document.querySelectorAll('details.foldsec').forEach(d => {
                const body = d.querySelector('.foldbody');
                if (!body) return;
                const t = (body.textContent || '').replace(/\s+/g, '');
                if (t.length < 12) out.push({ id: d.id || '(unnamed)', t: t });
            });
            return out;
        }""")
        for x in empties:
            bad(f"{engine}: {view} - section {x['id']!r} is empty ({x['t']!r})")

        if not stuck and not empties:
            note(f"{engine}: {view} - nothing stuck loading ({opened} folds opened)")


async def check_upload_actually_uploads(page, engine):
    """A FILE GOES IN. Not "the form looks right" - a POST reaches the server.

    `check_upload_zone` measured the zone, the accept list and the hidden
    input's pointer-events, and passed happily for three releases while **web
    upload was completely dead**: `uploadMemeBatch(..., 3, when)` referenced a
    variable nobody had declared, so the submit handler threw a ReferenceError
    after rendering the file rows and before sending a byte. Every row sat at
    "Pending" forever and nothing was said.

    `tools/upload_check.py` would have caught it and was not run - which is the
    real lesson, and the reason this lives in the harness that IS run on every
    change. A check that exists is not a check that ran.
    """
    posts = []
    page.on("request", lambda r: posts.append(r.url)
            if r.method == "POST" and "/api/memes" in r.url else None)
    errs = []
    page.on("pageerror", lambda e: errs.append(str(e)))

    await go(page, "upload")
    await page.wait_for_selector("#file", timeout=10000)

    png = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
           "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    import base64
    await page.set_input_files("#file", {
        "name": f"harness-{engine.replace('/', '-')}.png",
        "mimeType": "image/png",
        "buffer": base64.b64decode(png),
    })
    await page.wait_for_timeout(300)
    await page.click("#upload-form button[type=submit]")

    try:
        await page.wait_for_selector("#upload-result .success, #upload-result .error",
                                     timeout=45000)
    except Exception:
        bad(f"{engine}: the upload never finished - no result at all "
            f"(page errors: {errs[:2]})")
        return

    if not posts:
        bad(f"{engine}: submitting the upload form sent NO request "
            f"(page errors: {errs[:2]})")
    if errs:
        bad(f"{engine}: the upload threw: {errs[:2]}")

    said = await page.evaluate(
        "(document.getElementById('upload-result') || {}).textContent || ''")
    # A duplicate is a success - the picture is in the archive either way, and
    # the harness runs repeatedly against the same instance.
    if "complete" not in said.lower() and "already" not in said.lower():
        bad(f"{engine}: upload did not report success ({said.strip()[:80]!r})")
    else:
        note(f"{engine}: upload {len(posts)} POST(s), {said.strip()[:48]!r}")


async def check_flash_goes_away(page, engine):
    """A MESSAGE DISAPPEARS - on its own, and on a tap.

    Errors used to stay up until something replaced them, so "There is no
    picture on the clipboard" sat over the page indefinitely with no way to put
    it away. Both halves are asserted, because either alone is the bug: a
    message that only auto-dismisses cannot be got rid of when it is in the way,
    and one that only dismisses on a tap is still sitting there tomorrow.
    """
    await go(page, "timeline")
    await page.wait_for_timeout(400)

    # ---- it goes away by itself
    await page.evaluate("app.flash('harness auto', 'error')")
    await page.wait_for_timeout(200)
    if await page.evaluate("document.getElementById('flash').classList.contains('hidden')"):
        bad(f"{engine}: the message never appeared")
        return
    await page.wait_for_timeout(3600)
    if not await page.evaluate("document.getElementById('flash').classList.contains('hidden')"):
        bad(f"{engine}: an error message is still up after 3.6s")

    # ---- and it goes away when tapped, before its time is up
    await page.evaluate("app.flash('harness tap', 'error')")
    await page.wait_for_timeout(200)
    await page.click("#flash")
    await page.wait_for_timeout(200)
    if not await page.evaluate("document.getElementById('flash').classList.contains('hidden')"):
        bad(f"{engine}: tapping the message did not dismiss it")

    # ---- and Escape, for anybody not using a pointer
    await page.evaluate("app.flash('harness esc', 'error')")
    await page.wait_for_timeout(200)
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(200)
    if not await page.evaluate("document.getElementById('flash').classList.contains('hidden')"):
        bad(f"{engine}: Escape did not dismiss the message")

    note(f"{engine}: flash auto-dismisses, taps away, and answers Escape")


async def check_no_credential_in_storage(page, engine):
    """THE SESSION IS THE COOKIE, and nothing else (hmedia#46).

    The app used to keep a bearer copy in `localStorage` beside the `HttpOnly`
    cookie - two credentials for one session, exactly one of them readable by
    any script that got into the page. Survivable at a thirty-minute session;
    since 2.7.0 a session lasts thirty days.

    Asserted after a real sign-in, and asserted to still WORK after a reload,
    because "no token in storage" is trivially satisfiable by breaking
    authentication.
    """
    keys = await page.evaluate("""() => {
        try { return Object.keys(localStorage); } catch (e) { return ['<blocked>']; }
    }""")
    leaked = [k for k in keys if "token" in k.lower() or "auth" in k.lower()]
    if leaked:
        bad(f"{engine}: a credential is in localStorage: {leaked}")

    # ...and the cookie alone carries the session across a reload.
    await page.reload(wait_until="networkidle")
    await page.wait_for_timeout(1200)
    signed_in = await page.evaluate(
        "!document.getElementById('main-app').classList.contains('hidden')")
    if not signed_in:
        bad(f"{engine}: the session did not survive a reload without a stored token")
    note(f"{engine}: localStorage holds {sorted(keys)}, session survives a reload")


async def check_caption_queue(page, engine):
    """One meme at a time, and "it has no words" is an answer (hmedia#49)."""
    await go(page, "caption")
    await page.wait_for_timeout(1500)
    state = await page.evaluate("""() => {
        const box = document.getElementById('cap-q-text');
        const empty = document.querySelector('.empty-state');
        return { field: !!box, done: !!empty,
                 noWords: !!document.querySelector('[data-on-click="saveCaptionQueue"][data-args]'),
                 img: !!document.querySelector('.meme-detail .meme-card img, .meme-detail .meme-card video') };
    }""")
    if state["done"]:
        note(f"{engine}: caption queue is empty - not exercised")
        return
    if not state["field"]:
        bad(f"{engine}: the caption queue shows no box to type in")
        return
    if not state["img"]:
        bad(f"{engine}: the caption queue shows no picture to describe")
    if not state["noWords"]:
        bad(f"{engine}: no way to say a meme has no words - the queue would "
            "hand the same wordless picture back for ever")

    # Saving nothing with nothing pressed must not silently mark it done.
    await page.click('[data-on-click="saveCaptionQueue"]:not([data-args])')
    await page.wait_for_timeout(600)
    if not await page.evaluate(
            "!!document.querySelector('#cap-q-error .error')"):
        bad(f"{engine}: an empty save was accepted without a word being typed")
    note(f"{engine}: caption queue offers a picture, a box and an answer")


async def check_accessibility_basics(page, engine):
    """The half of accessibility that is on for everybody (hmedia#51).

    Not an audit - a full one wants a real tool and a real screen reader. These
    are the four things that were measurably absent and that no amount of
    careful markup elsewhere makes up for.
    """
    # 1. THE DOCUMENT LANGUAGE FOLLOWS THE INTERFACE. A screen reader picks its
    #    voice from this, so a Russian interface announced as `lang="en"` is
    #    read letter by letter in an English voice.
    await go(page, "timeline")
    await page.wait_for_timeout(600)
    lang = await page.evaluate("document.documentElement.lang")
    locale = await page.evaluate("localStorage.getItem('hmeme_locale') || 'en'")
    if (lang or "").split("-")[0] != locale.split("-")[0]:
        bad(f"{engine}: <html lang> is {lang!r} while the interface is {locale!r}")

    # 2. THE SKIP LINK EXISTS AND BECOMES VISIBLE WHEN FOCUSED. A link hidden
    #    with display:none cannot be focused at all, which is the usual way of
    #    getting this wrong.
    before_top = await page.evaluate("""() => {
        const a = document.querySelector('.skip-link');
        return a ? a.getBoundingClientRect().top : null;
    }""")
    # A REAL Tab, not `el.focus()`. Pressing the key is what makes
    # `:focus-visible` match, which `.focus()` from script deliberately does
    # not - that is the entire purpose of the pseudo-class.
    #
    # And FROM THE TOP OF THE DOCUMENT. After a view change focus sits in
    # <main> by design, and `blur()` leaves the sequential starting point
    # there - so Tab moves forward from the middle of the page and never
    # reaches the skip link, which is first. A reload is the only reliable way
    # back to "nothing has been focused yet", which is where a keyboard user
    # actually starts. The second version of this check missed that and
    # reported a working skip link as unreachable in Chromium while WebKit,
    # which resets the point differently, passed.
    await page.reload(wait_until="networkidle")
    await page.wait_for_timeout(900)
    await page.keyboard.press("Tab")
    await page.wait_for_timeout(400)
    skip = await page.evaluate("""(before) => {
        const a = document.querySelector('.skip-link');
        if (!a) return null;
        return { href: a.getAttribute('href'),
                 before: before,
                 after: a.getBoundingClientRect().top,
                 focused: document.activeElement === a };
    }""", before_top)
    if not skip:
        bad(f"{engine}: there is no skip link")
    else:
        if not skip["focused"]:
            bad(f"{engine}: the skip link cannot take focus")
        if skip["after"] <= skip["before"]:
            bad(f"{engine}: the skip link does not become visible when focused "
                f"({skip['before']} -> {skip['after']})")

    # 3. FOCUS MOVES WITH THE VIEW. Without it a keyboard user is silently
    #    returned to the top of the document on every navigation.
    await page.evaluate("document.querySelector('.skip-link').blur()")
    await page.evaluate("app.loadView('random')")
    await page.wait_for_timeout(900)
    where = await page.evaluate("""() => {
        const a = document.activeElement;
        return { id: a && a.id, tag: a && a.tagName,
                 said: (document.getElementById('view-announce') || {}).textContent };
    }""")
    if where["id"] != "main-content":
        bad(f"{engine}: focus did not move to the new view "
            f"(it is on {where['tag']} #{where['id']})")
    if not (where["said"] or "").strip():
        bad(f"{engine}: nothing was announced when the view changed")

    # 4. EVERY CONTROL A KEYBOARD REACHES SHOWS A FOCUS RING.
    #
    # **Driven with real Tab presses.** `el.focus()` from script does NOT match
    # `:focus-visible` - that is the whole point of the pseudo-class, which
    # exists to tell a keyboard from a mouse - so a check that focuses
    # programmatically measures `:focus` and reports every correctly-styled
    # control as ringless. The first version of this check did exactly that and
    # named four buttons that were fine.
    # From the top again, for the same reason.
    await page.reload(wait_until="networkidle")
    await page.wait_for_timeout(1000)
    ringless, seen = [], []
    for _ in range(14):
        await page.keyboard.press("Tab")
        got = await page.evaluate("""() => {
            const el = document.activeElement;
            if (!el || el === document.body) return null;
            const s = getComputedStyle(el);
            return {
                key: el.id || (typeof el.className === 'string' ? el.className : '') || el.tagName,
                ring: (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0)
                      || (s.boxShadow && s.boxShadow !== 'none'),
            };
        }""")
        if not got:
            continue
        if got["key"] in seen:
            continue
        seen.append(got["key"])
        if not got["ring"]:
            ringless.append(got["key"])
    if ringless:
        bad(f"{engine}: controls a keyboard reaches with no visible focus: "
            f"{ringless[:4]}")
    if len(seen) < 5:
        bad(f"{engine}: only {len(seen)} controls were reachable by Tab - "
            "the keyboard cannot get around this screen")

    note(f"{engine}: lang={lang}, skip link {'ok' if skip and skip['focused'] else 'MISSING'}, "
         f"{len(seen)} controls reachable by Tab, {len(ringless)} without a ring")


async def check_about_and_diagnostics(page, engine):
    """About names the version; Diagnostics is in Administration and works.

    Both are answers to a support message. "Which version are you on" is the
    first question of any report and an installed PWA has no address bar to
    read it from; and a diagnostics button that has moved view without its
    listener is a button that does nothing, which is the shape this app has
    now shipped twice.
    """
    await page.evaluate("app.loadView('about')")
    await page.wait_for_selector(".about-view", timeout=10000)
    about = await page.evaluate(
        """() => {
            const v = document.querySelector('.about-view');
            const stats = [...v.querySelectorAll('.tg-stat strong')].map(e => e.textContent.trim());
            return {
                text: v.textContent.length,
                stats,
                folds: v.querySelectorAll('details').length,
                // The how-to must have real instructions, not a heading.
                howto: (v.querySelector('.about-howto') || {}).textContent?.length || 0,
            };
        }""")
    if not about["stats"] or not any(s and s[0].isdigit() for s in about["stats"]):
        bad(f"{engine}: About shows no version ({about['stats']})")
    if about["howto"] < 200:
        bad(f"{engine}: About's how-to is {about['howto']} chars - not instructions")
    if about["folds"] < 2:
        bad(f"{engine}: About has {about['folds']} folds, expected how-to and privacy")

    # The log must be running and holding something.
    log = await page.evaluate(
        "() => window.applog ? window.applog.entries().length : -1")
    if log < 0:
        bad(f"{engine}: no client log, so diagnostics carry nothing about what happened")
    elif log == 0:
        bad(f"{engine}: the client log is empty - it is not recording")

    # Diagnostics, in Administration.
    # The diagnostics download went with the Administration page (HMC#557): its facts and
    # log are HMC's menu nodes now, so only the client log's presence is checked here.


async def check_one_meme_views_fit_the_screen(page, engine):
    """A picture the view exists to show must not run off the bottom of it.

    Reported as "meme shall always fit, even be less than a screen while on
    desktop". The budget in main.css is a sum of tokens, and a sum is a
    hypothesis: this measures the rendered card against the actual viewport,
    which is the only thing that settles it. `--header-h` is measured at
    runtime and the bar WRAPS on a phone, so no static reading of the CSS can
    answer this.
    """
    for view in ("random", "timeline"):
        await page.evaluate(f"app.loadView('{view}')")
        await page.wait_for_timeout(1800)

    await page.evaluate("app.loadView('random')")
    await page.wait_for_selector(".random-view .meme-card", timeout=15000)
    await page.wait_for_timeout(1200)
    got = await page.evaluate(
        """() => {
            const card = document.querySelector('.random-view .meme-card');
            const media = card && card.querySelector('img, video');
            if (!card || !media) return null;
            const c = card.getBoundingClientRect();
            const m = media.getBoundingClientRect();
            const view = document.querySelector('.random-view').getBoundingClientRect();
            return {
                cardBottom: Math.round(c.bottom), cardTop: Math.round(c.top),
                mediaW: Math.round(m.width), mediaH: Math.round(m.height),
                viewW: Math.round(view.width),
                vh: window.innerHeight, vw: window.innerWidth,
                natural: media.naturalWidth
                    ? [media.naturalWidth, media.naturalHeight] : null,
            };
        }""")
    if got is None:
        bad(f"{engine}: no meme on the random view - is one seeded?")
        return

    # It FITS: the whole card is inside the window.
    if got["cardBottom"] > got["vh"] + 1:
        bad(f"{engine}@{got['vw']}: the random meme runs {got['cardBottom'] - got['vh']}px "
            f"past the bottom of a {got['vh']}px window - it does not fit")

    # A picture is never blown up past its own pixels.
    if got["natural"] and got["mediaW"] > got["natural"][0] + 1:
        bad(f"{engine}@{got['vw']}: the picture is drawn {got['mediaW']}px wide "
            f"from {got['natural'][0]}px of image - it is being magnified")

    # And on desktop it is about a third of the window, which is the report.
    if got["vw"] >= 769:
        share = got["viewW"] / got["vw"]
        if share > 0.45:
            bad(f"{engine}@{got['vw']}: the random view is {got['viewW']}px, "
                f"{share:.0%} of the window - asked for about a third")
    note(f"{engine}@{got['vw']}: random card {got['mediaW']}x{got['mediaH']} "
         f"in {got['viewW']}px, bottom {got['cardBottom']}/{got['vh']}")


async def check_reading_preferences(page, engine):
    """The opt-in half: bigger text really gets bigger, and it takes the tap
    targets with it - text at 21px in a 44px box is text in a box that no
    longer fits it."""
    await go(page, "settings")
    await page.wait_for_timeout(800)
    if not await page.locator('[data-text-scale="130"]').count():
        bad(f"{engine}: no text-size control in settings")
        return

    before = await page.evaluate("""() => {
        const s = getComputedStyle(document.documentElement);
        return { md: s.getPropertyValue('--text-md').trim(),
                 h: s.getPropertyValue('--control-h').trim() };
    }""")
    await page.click('[data-text-scale="130"]')
    await page.wait_for_timeout(700)
    after = await page.evaluate("""() => {
        const s = getComputedStyle(document.documentElement);
        return { md: s.getPropertyValue('--text-md').trim(),
                 h: s.getPropertyValue('--control-h').trim(),
                 attr: document.documentElement.getAttribute('data-text-scale') };
    }""")
    px = lambda v: float((v or "0").replace("px", "") or 0)
    if px(after["md"]) <= px(before["md"]):
        bad(f"{engine}: 'Biggest' did not enlarge the text ({before} -> {after})")
    if px(after["h"]) <= px(before["h"]):
        bad(f"{engine}: the tap target did not grow with the text ({after})")

    # ...and it survives a reload, or it is not a preference.
    await page.reload(wait_until="networkidle")
    await page.wait_for_timeout(900)
    kept = await page.evaluate("document.documentElement.getAttribute('data-text-scale')")
    if kept != "130":
        bad(f"{engine}: the text size did not survive a reload ({kept})")

    # Put it back, so the other checks measure the normal layout.
    await page.evaluate("app.setAccessPref('hmedia_text_scale','100')")
    note(f"{engine}: text {before['md']} -> {after['md']}, control "
         f"{before['h']} -> {after['h']}, kept across a reload")


async def check_no_sideways_scroll(page, engine):
    over = await page.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth")
    if over > 1:
        bad(f"{engine}: the page scrolls sideways by {over}px")


async def check_file_pickers_stay_inside_their_panel(page, engine):
    """A "choose file" control does not stick out past the panel it is in.

    Reported (hmedia#105): "wherever we have choose file field, it gets beyond
    the border to the right". Measured against the PANEL, not the viewport,
    which is the whole reason nothing had caught it: `overflow_check.py` asks
    whether the PAGE scrolls sideways, and a control overflowing its own card
    inside a `.foldbody` that is itself inside the page usually does not move
    the document's scrollWidth at all. A page-level check is structurally
    blind to a control-level overflow.

    A file input is the one control whose intrinsic width is written by the
    browser and then by the FILENAME: "Choose file / no file selected" is
    already wide, and picking `hmeme-backup-2026-09-18-full.tar.gz` makes it
    wider. It is a flex item in `.bulk-bar` with the default `min-width: auto`,
    so it refuses to shrink below that intrinsic width and runs out of the
    box. Which is why this measures twice - at rest and with a long name
    chosen - because the resting width alone passes on a wide screen and the
    fixture would not contain the condition.
    """
    LONG = "hmeme-archive-export-2026-09-18-full-with-originals.zip"

    PROBE = """() => {
        const panelSel = '.foldbody, .settings-section, .upload-form, form.stack, .card';
        const out = [];
        for (const el of document.querySelectorAll('input[type=file]')) {
            const cs = getComputedStyle(el);
            // The upload zone's input is visually hidden ON PURPOSE (it is
            // reached through its label) - a 1px transparent box cannot stick
            // out of anything and is not what was reported.
            if (cs.display === 'none' || cs.visibility === 'hidden'
                || parseFloat(cs.opacity) === 0) continue;
            const r = el.getBoundingClientRect();
            if (r.width < 2) continue;
            let p = el.parentElement, panel = null;
            while (p && p !== document.body) {
                if (p.matches(panelSel)) { panel = p; break; }
                p = p.parentElement;
            }
            if (!panel) panel = el.closest('.settings-page') || document.body;
            const pcs = getComputedStyle(panel);
            const pr = panel.getBoundingClientRect();
            // The panel's CONTENT edge: its padding and border are the border
            // the reader sees, so sticking out into them is still sticking out.
            const inner = pr.right - (parseFloat(pcs.paddingRight) || 0)
                                   - (parseFloat(pcs.borderRightWidth) || 0);
            out.push({
                id: el.id || '(no id)',
                over: Math.round(r.right - inner),
                width: Math.round(r.width),
                panel: (panel.className || '').toString().split(' ')[0]
                       || panel.tagName.toLowerCase(),
                panelWidth: Math.round(pr.width),
                maxWidth: cs.maxWidth, minWidth: cs.minWidth,
            });
        }
        return out;
    }"""

    # The archive, restore and translation pickers left with the Administration page (HMC#557);
    # the upload view's own input is the drop zone's, hidden on purpose. The visible picker left
    # is Create's own background, so the first view that draws one is measured.
    for view in ("upload", "create"):
        await go(page, view)
        await page.wait_for_timeout(1200)
        # Every fold that holds one, opened by hand: a control inside a shut
        # `<details>` has no rectangle, and a check that measures nothing passes.
        await page.evaluate(
            "document.querySelectorAll('details')"
            ".forEach(d => { d.open = true; })")
        await page.wait_for_timeout(1500)
        if await page.evaluate(PROBE):
            break

    for stage in ("at rest", "with a long filename"):
        if stage != "at rest":
            for sel, name in (("#archive-file", LONG),
                              ("#restore-file", LONG.replace(".zip", ".tar.gz")),
                              ("#translation-file", "hmeme-translations-ru.json")):
                el = await page.query_selector(sel)
                if el is None:
                    continue
                try:
                    await el.set_input_files(
                        {"name": name, "mimeType": "application/octet-stream",
                         "buffer": b"x"})
                except Exception as e:
                    note(f"{engine}: could not set {sel}: {e}")
            await page.wait_for_timeout(500)

        found = await page.evaluate(PROBE)
        if not found:
            bad(f"{engine}: no visible file picker on upload or create "
                f"({stage}) - this check measured nothing")
            return
        note(f"{engine}: {len(found)} file picker(s) {stage}: "
             + ", ".join(f"{f['id']} +{f['over']}px in {f['panel']}"
                         f" ({f['width']}/{f['panelWidth']}px)" for f in found))
        for f in found:
            if f["over"] > 1:
                bad(f"{engine}: {f['id']} sticks {f['over']}px out of "
                    f".{f['panel']} {stage} - {f['width']}px control in a "
                    f"{f['panelWidth']}px panel (max-width {f['maxWidth']}, "
                    f"min-width {f['minWidth']})")


# THE CHECKS, BY NAME, AT MODULE SCOPE so `main()` can refuse a name that
# is not one of them. Passing `admin-sections` as `the_administration_page_is_sections`
# used to run NOTHING and print `0 problems`, which is the most convincing
# way a harness can lie: a green run naming the checks you thought you had
# asked for. An unknown name is a typo or a renamed check, and both mean
# the run proved nothing.
async def check_stream_viewer_and_pinch(page, engine):
    """THE STREAM ON A PHONE (hmedia#179). Under a `bare` skin (album) tiles
    touch, with square corners and no bar; a favourite is a mark that is not
    a control. On every skin a tap on a tile opens it full screen with the
    heart, share and details PAINTED over it (elementFromPoint), a swipe
    closes it, and a pinch steps the grid 1..5 while the page never scales.

    Pinch: Chromium gets two real touches through CDP; WebKit's `gesture*`
    events cannot be synthesised by Playwright, so they are dispatched with a
    `scale`, which is what the handler reads.
    """
    await go(page, "timeline")
    await page.wait_for_selector(".meme-card .meme-card-media", timeout=15000)
    tile = await page.evaluate("""() => {
        const g = document.getElementById('timeline-grid');
        const c = g.querySelector('.meme-card');
        const cs = getComputedStyle(c), gs = getComputedStyle(g);
        const bar = c.querySelector('.card-bottom .meme-fav');
        return { tile: g.dataset.tile, gap: gs.columnGap, radius: cs.borderTopLeftRadius,
                 barShown: !!bar && getComputedStyle(bar).display !== 'none' };
    }""")
    if tile["tile"] == "flush":
        # Memes (feed, 6.17.1): touching and square, the bar kept.
        if tile["gap"] not in ("0px", "normal") or tile["radius"] != "0px":
            bad(f"{engine}: flush tiles are not edge to edge: {tile}")
        if not tile["barShown"]:
            bad(f"{engine}: a flush tile lost its bar")
    if tile["tile"] == "bare":
        if tile["gap"] not in ("0px", "normal") or tile["radius"] != "0px":
            bad(f"{engine}: bare tiles are not edge to edge: {tile}")
        if tile["barShown"]:
            bad(f"{engine}: a bare tile still shows its bar")
        mark = await page.evaluate("""() => {
            const c = document.querySelector('#timeline-grid .meme-card.is-fav');
            if (!c) return null;
            const m = c.querySelector('.card-fav-mark');
            const r = m.getBoundingClientRect();
            const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
            return { shown: r.width > 0 && getComputedStyle(m).display !== 'none',
                     tappable: !!hit && m.contains(hit) };
        }""")
        if mark is None:
            note(f"{engine}: no favourite on screen - mark not exercised")
        elif not mark["shown"] or mark["tappable"]:
            bad(f"{engine}: the favourite mark is wrong: {mark}")
    else:
        note(f"{engine}: tile is {tile['tile']!r}, viewer and pinch only")

    async def painted():
        return await page.evaluate("""() => {
            const d = document.querySelector('dialog.viewer[open]');
            if (!d) return null;
            const out = {};
            for (const [k, sel] of [['fav', '.meme-fav'], ['share', '.meme-share'], ['info', '.card-info']]) {
                const b = d.querySelector(sel);
                const r = b && b.getBoundingClientRect();
                const hit = r && document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
                out[k] = !!hit && b.contains(hit);
            }
            const m = d.querySelector('.viewer-media img, .viewer-media video').getBoundingClientRect();
            out.full = m.width >= innerWidth - 2 || m.height >= innerHeight - 2;
            return out;
        }""")

    first = page.locator("#timeline-grid .meme-card .meme-card-media").first
    await first.click()
    await page.wait_for_timeout(500)
    got = await painted()
    if got is None:
        bad(f"{engine}: a tap on a tile opened no viewer")
    else:
        if not all(got.values()):
            bad(f"{engine}: the viewer is missing something: {got}")
        vw = await page.evaluate("[innerWidth, innerHeight]")
        await page.mouse.move(vw[0] / 2, vw[1] / 2)
        await page.mouse.down()
        await page.mouse.move(vw[0] / 2 + 20, vw[1] / 2 + 120, steps=6)
        await page.mouse.up()
        await page.wait_for_timeout(300)
        if await page.evaluate("!!document.querySelector('dialog.viewer')"):
            bad(f"{engine}: a swipe did not close the viewer")
        await first.click()
        await page.wait_for_timeout(400)
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(300)
        if await page.evaluate("!!document.querySelector('dialog.viewer')"):
            bad(f"{engine}: Escape did not close the viewer")
        # A short tap on the picture is not a swipe.
        await first.click()
        await page.wait_for_timeout(400)
        await page.mouse.click(vw[0] / 2, vw[1] / 2)
        await page.wait_for_timeout(300)
        if not await page.evaluate("!!document.querySelector('dialog.viewer[open]')"):
            bad(f"{engine}: a tap on the open picture closed the viewer")
        await page.keyboard.press("Escape")

    # In select mode a tap picks, it does not open.
    await page.evaluate("app.toggleSelectMode(true)")
    await first.click()
    await page.wait_for_timeout(300)
    if await page.evaluate("!!document.querySelector('dialog.viewer')"):
        bad(f"{engine}: a tap in select mode opened the viewer")
    await page.evaluate("app.toggleSelectMode(false)")

    # The pinch, in its own touch context.
    browser = page.context.browser
    ctx = await browser.new_context(viewport=page.viewport_size, has_touch=True,
                                    is_mobile="chromium" in engine)
    p2 = await ctx.new_page()
    try:
        await sign_in(p2)
        await p2.evaluate("app.loadView('timeline')")
        await p2.wait_for_selector(".meme-card", timeout=15000)
        await p2.evaluate("app.setGridCols(3)")
        await p2.wait_for_timeout(200)
        box = await p2.evaluate("""() => { const r = document.getElementById('timeline-grid')
            .getBoundingClientRect(); return [innerWidth / 2, Math.min(innerHeight / 2, r.top + 200)]; }""")

        async def pinch(apart):
            if "chromium" in engine:
                cdp = await ctx.new_cdp_session(p2)
                x, y = box
                # One step is a ratio of 1.3; 1.45 is one step and not two.
                d0, d1 = (100, 145) if apart else (145, 100)
                pts = lambda d: [{"x": x - d / 2, "y": y, "id": 1}, {"x": x + d / 2, "y": y, "id": 2}]
                await cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": pts(d0)})
                for k in range(1, 9):
                    await cdp.send("Input.dispatchTouchEvent",
                                   {"type": "touchMove", "touchPoints": pts(d0 + (d1 - d0) * k / 8)})
                await cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            else:
                # iOS WebKit sends `gesture*`; Playwright's Linux WebKit has
                # none, so there the two-touch path is driven instead.
                await p2.evaluate("""([apart, x, y]) => {
                    const g = document.getElementById('timeline-grid');
                    const t = g.querySelector('.meme-card') || g;
                    if ('ongesturestart' in window) {
                        const fire = (n, scale) => { const e = new Event(n, { bubbles: true, cancelable: true });
                            Object.defineProperty(e, 'clientX', { value: x });
                            Object.defineProperty(e, 'clientY', { value: y });
                            Object.defineProperty(e, 'scale', { value: scale }); t.dispatchEvent(e); };
                        fire('gesturestart', 1);
                        for (let k = 1; k <= 8; k++) fire('gesturechange', apart ? 1 + k * 0.05 : 1 - k * 0.03);
                        fire('gestureend', apart ? 1.4 : 0.76);
                        return;
                    }
                    const [d0, d1] = apart ? [100, 145] : [145, 100];
                    // `new Touch` is an illegal constructor in that WebKit, so
                    // the touches are plain points: all the handler reads.
                    const pts = (d) => [{ identifier: 1, clientX: x - d / 2, clientY: y },
                                        { identifier: 2, clientX: x + d / 2, clientY: y }];
                    const fire = (n, list) => { const e = new Event(n, { bubbles: true, cancelable: true });
                        Object.defineProperty(e, 'touches', { value: list }); t.dispatchEvent(e); };
                    fire('touchstart', pts(d0));
                    for (let k = 1; k <= 8; k++) fire('touchmove', pts(d0 + (d1 - d0) * k / 8));
                    fire('touchend', []);
                }""", [apart, box[0], box[1]])
            await p2.wait_for_timeout(300)
            return await p2.evaluate("[app.getGridCols(), (visualViewport || {scale: 1}).scale]")

        cols, scale = await pinch(True)
        if cols != 2:
            bad(f"{engine}: pinching apart from 3 gave {cols} columns, not 2")
        cols, scale2 = await pinch(False)
        if cols != 3:
            bad(f"{engine}: pinching together from 2 gave {cols} columns, not 3")
        for _ in range(4):
            cols, _s = await pinch(False)
        if cols != 5:
            bad(f"{engine}: pinching together stops at {cols}, not 5")
        if scale != 1 or scale2 != 1:
            bad(f"{engine}: the page itself scaled under a pinch ({scale}, {scale2})")
        await p2.evaluate("app.setGridCols(app.gridSizes()[0])")
    finally:
        await ctx.close()


CHECKS = (
        ("timeline", check_timeline),
        ("random", check_random_opens_at_top),
        ("video", check_video),
        ("editing", check_editing),
        ("shared-parts", check_views_share_their_parts),
        ("skins", check_skins_are_paint_only),
        ("scaled-copies", check_the_grid_asks_for_a_SCALED_copy),
        ("grouping", check_the_day_and_month_views),
        ("card-bars", check_the_card_bars_and_choosing),
        ("scrubber", check_the_scrubber),
        ("api-calls", check_the_features_that_call_the_api_actually_answer),
        ("map-message", check_the_map_says_what_actually_went_wrong),
        ("back-position", check_back_returns_you_to_where_you_were),
        ("detail-controls", check_the_detail_controls_the_operator_asked_for),
        ("detail-hierarchy", check_the_detail_view_reads_as_one_hierarchy),
        ("create-spacing", check_create_spacing),
        ("favourites", check_favourites),
        ("fav-filter-off", check_the_favourites_filter_starts_off),
        ("share", check_the_share_button),
        ("icon-ink", check_icon_buttons_have_ink),
        ("select-bar", check_the_select_bar_is_labelled),
        ("select-actions", check_the_select_actions_reach_the_server),
        ("viewer", check_stream_viewer_and_pinch),
        ("ai-no-answer", check_ai_says_no),
        ("paste", check_paste_control),
        ("upload", check_upload_zone),
        ("upload-works", check_upload_actually_uploads),
        ("sections", check_no_section_is_stuck_loading),
        ("flash", check_flash_goes_away),
        ("no-stored-credential", check_no_credential_in_storage),
        ("caption-queue", check_caption_queue),
        ("a11y", check_accessibility_basics),
        ("reading-prefs", check_reading_preferences),
        ("about+diag", check_about_and_diagnostics),
        ("fits", check_one_meme_views_fit_the_screen),
        ("sideways", check_no_sideways_scroll),
        ("pickers", check_file_pickers_stay_inside_their_panel),)
CHECK_NAMES = {name for name, _ in CHECKS}


# ---------------------------------------------------------------------------
# `walk` (hmedia#280): every screen, what is on it, what is hidden and why.
#
# Operator rule 2026-11-29 (hmkit blocks/ui.md, "Every element is a step in a
# journey"): an element with no journey is not drawn. The measurable half of that
# is a control that is IN the page and NOT visible: it is either one step of a
# journey (a fold's body, a menu, a bar that a hover or a tap opens) or dead
# weight rendered "just in case". This walk finds out which, empirically: it
# opens the root and everything a button reaches from it, and for every control
# hidden at rest it tries each visible control and each hover/tap on an item to
# see whether anything makes it visible. "NONE" is the finding.
#
#     HMEME_URL=http://127.0.0.1:8431/ python tools/ui_check.py walk
#
# Needs a scratch instance with a few invented items, signed in through
# shot_auth (the cookie), Chromium only: `checkVisibility` is the oracle and it
# is only trusted there. Prints one block per screen and a table at the end.
# `WALK_DEPTH` (default 3) bounds how many clicks from the root a screen may be;
# `WALK_ONLY=root` stops after the root. Buttons inside a form or a fold body are
# never clicked (they act, they do not navigate), and neither is anything that
# deletes, signs out or reloads: folds are opened, jobs are not run.

# Shared by the three scripts below. A control's KEY is its id, else its parent's
# kind, its own kind and its words: the viewer's heart and a card's heart are two
# controls that must not be mistaken for each other, and a state-carrying label
# ("Grouped by: day") must not be the key of a button that has an id.
WALK_JS = """
  const vis = e => e.checkVisibility({checkVisibilityCSS: true, opacityProperty: true}) &&
    (r => r.width > 0 && r.height > 0)(e.getBoundingClientRect());
  const desc = e => e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') +
    [...e.classList].slice(0, 2).map(c => '.' + c).join('');
  const text = e => (e.getAttribute('aria-label') || e.title ||
    (e.querySelector && e.querySelector('.fold-title') ? e.querySelector('.fold-title').innerText : '') ||
    e.innerText || e.value || e.placeholder || '').trim().replace(/\\s+/g, ' ').slice(0, 40);
  const kin = p => !p ? '' : p.id ? '#' + p.id : p.tagName.toLowerCase() + (p.classList[0] ? '.' + p.classList[0] : '');
  const key = e => e.id ? '#' + e.id : kin(e.parentElement) + '>' + desc(e) + '|' + text(e);
"""

WALK_SCAN = """() => {""" + WALK_JS + """
  const SEL = 'button,a[href],input:not([type=hidden]),select,textarea,summary,[role=button],[role=tab],[role=menuitem]';
  const words = t => (t.match(/\\S+/g) || []).length;
  let wv = 0, wd = 0;
  const tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n; (n = tw.nextNode());) {
    const p = n.parentElement;
    if (!p || p.closest('script,style,template,noscript,.visually-hidden')) continue;
    const k = words(n.nodeValue); if (!k) continue;
    wd += k; if (vis(p)) wv += k;
  }
  // Help text: a block of visible prose over 14 words (hmkit blocks/ui.md, "A field's
  // description is ONE SHORT SENTENCE"), listed by its first words.
  const longText = [];
  document.querySelectorAll('body *').forEach(e => {
    if (e.closest('script,style,template,button,summary,option,select,textarea,h1,h2,h3,h4,.visually-hidden,table') || !vis(e)) return;
    const own = [...e.childNodes].filter(n => n.nodeType === 3).map(n => n.nodeValue).join(' ');
    const n = words(own);
    if (n > 14) longText.push({words: n, text: own.trim().replace(/\\s+/g, ' ').slice(0, 70)});
  });
  const chain = e => {   // every cause, outermost first
    const c = []; let prev = null;
    for (let a = e; a && a !== document.body; prev = a, a = a.parentElement) {
      const st = getComputedStyle(a);
      if (a.tagName === 'DETAILS' && !a.open && !(prev && prev.tagName === 'SUMMARY'))
        c.unshift('closed fold "' + text(a.querySelector(':scope > summary') || a).slice(0, 30) + '"');
      else if (st.display === 'none')
        c.unshift((a.hidden ? '[hidden] ' : a.classList.contains('hidden') ? '.hidden ' : 'display:none ') + desc(a));
      else if (st.visibility === 'hidden' || st.opacity === '0') c.unshift('opacity/visibility ' + desc(a));
    }
    return c;
  };
  const all = [...document.querySelectorAll(SEL)].filter(e => !e.closest('template,.visually-hidden'));
  const controls = all.map(e => {
    const v = vis(e), c = v ? [] : chain(e);
    let via = '';
    if (!v) {
      const l = [...(e.labels || [])].find(vis);
      if (l) via = 'label "' + text(l) + '"';
      else {
        const ids = []; for (let a = e; a; a = a.parentElement) if (a.id) ids.push(a.id);
        const o = [...document.querySelectorAll('[aria-controls]')].find(x => vis(x) &&
          (x.getAttribute('aria-controls') || '').split(' ').some(i => ids.includes(i)));
        if (o) via = 'aria-controls "' + text(o) + '"';
      }
    }
    return {key: key(e), label: text(e), tag: desc(e), vis: v,
            why: c.join(' > ') || (v ? '' : 'zero size or clipped'), via};
  });
  const hc = document.querySelector('#main-content h1,#main-content h2');
  return {words: [wv, wd], controls, longText, height: document.documentElement.scrollHeight,
          sig: (window.app ? app.currentView : '') + '|' + (hc ? hc.innerText.trim().slice(0, 40) : '')};
}"""

# What a person can press to move: the probes. Buttons that act (inside a form or a
# fold body) or destroy are never pressed. `opens` says what pressing is expected
# to be: a fold or menu (a state to walk into) or a plain button (a setting or a
# screen change; only a screen change is walked into).
WALK_PROBES = """() => {""" + WALK_JS + """
  document.querySelectorAll('[data-walk]').forEach(e => e.removeAttribute('data-walk'));
  const out = [], kinds = new Set();
  document.querySelectorAll('button,summary,[role=tab],[role=menuitem]').forEach(e => {
    if (!vis(e) || e.closest('hm-bar,template,#noaccess-screen')) return;
    if (e.tagName === 'BUTTON' && (e.closest('form,.foldbody,details') ||
        e.classList.contains('btn-danger'))) return;
    const t = text(e);
    if (/delete|log ?out|sign out|reload|remove/i.test(t)) return;
    // one of a kind: "Select all of 1 January" and its twenty siblings are one probe
    const kind = t.replace(/\\d+|january|february|march|april|may|june|july|august|september|october|november|december/gi, '#');
    if (kinds.has(kind)) return;
    kinds.add(kind);
    e.setAttribute('data-walk', out.length);
    out.push({n: out.length, key: key(e), label: t + (e.id ? ' #' + e.id : ''),
              opens: e.tagName === 'SUMMARY' || e.hasAttribute('aria-haspopup') ||
                     e.hasAttribute('aria-expanded')});
  });
  return out;
}"""

# The thing to hover or tap for each kind of item whose controls are hidden by a
# hover-style rule: the nearest visible ancestor of a card's size. One per kind,
# so a gallery of 24 cards is one probe.
WALK_HOVERS = """() => {""" + WALK_JS + """
  document.querySelectorAll('[data-walk-h]').forEach(e => e.removeAttribute('data-walk-h'));
  const seen = new Map();
  document.querySelectorAll('button,a[href],input:not([type=hidden]),select,textarea,[role=button]').forEach(e => {
    if (vis(e) || e.closest('template,details:not([open]),.hidden,[hidden],#noaccess-screen')) return;
    let a = e.parentElement;
    while (a && a !== document.body && !(vis(a) && a.getBoundingClientRect().width >= 60 &&
        a.getBoundingClientRect().height >= 60 && a.getBoundingClientRect().height < innerHeight)) a = a.parentElement;
    if (!a || a === document.body) return;
    const d = a.tagName.toLowerCase() + (a.classList[0] ? '.' + a.classList[0] : '');
    if (seen.has(d)) return;
    a.setAttribute('data-walk-h', seen.size); seen.set(d, seen.size);
  });
  // an item is always worth opening: its viewer is a screen of its own
  const card = [...document.querySelectorAll('.meme-card')].find(e => vis(e) && e.getBoundingClientRect().height < innerHeight);
  if (card && !seen.has('article.meme-card')) { card.setAttribute('data-walk-h', seen.size); seen.set('article.meme-card', seen.size); }
  return [...seen.entries()].map(([d, n]) => ({desc: d, n}));
}"""


def _walk_row(scan, parent):
    w, c = scan["words"], scan["controls"]
    shown = sum(1 for x in c if x["vis"])
    d = ""
    if parent:
        pw, pc = parent["words"][0], sum(1 for x in parent["controls"] if x["vis"])
        d = f"  (vs {parent['name']}: {w[0] - pw:+d} words, {shown - pc:+d} controls)"
    return f"words {w[0]}/{w[1]}  controls {shown}/{len(c)}  height {scan['height']}{d}"


async def walk(page, label):
    """Breadth-first over screens and open states. Returns (nodes, lines, findings)."""
    depth_max = int(os.environ.get("WALK_DEPTH", "3"))
    only_root = os.environ.get("WALK_ONLY") == "root"
    page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))

    async def press(step):
        kind, what = step
        if kind == "ctl":
            for p in await page.evaluate(WALK_PROBES):
                if p["key"] == what:
                    await page.click(f'[data-walk="{p["n"]}"]', timeout=3000)
                    await page.wait_for_timeout(450)
                    return True
        else:
            for h in await page.evaluate(WALK_HOVERS):
                if h["desc"] == what:
                    await page.click(f'[data-walk-h="{h["n"]}"]', timeout=3000, position={"x": 12, "y": 12})
                    await page.wait_for_timeout(450)
                    return True
        return False

    async def reach(path):
        await page.goto(URL, wait_until="networkidle")
        await page.wait_for_selector("#main-app:not(.hidden)", timeout=15000)
        await page.wait_for_timeout(1200)
        for step in path:
            if not await press(step):
                return False
        return True

    def visible_keys(scan):
        return {x["key"] for x in scan["controls"] if x["vis"]}

    nodes, queue, states = [], [("root", [])], set()
    shown_on, revealed_by, screens = {}, {}, {}
    while queue and len(nodes) < 60:
        name, path = queue.pop(0)
        if only_root and path:
            continue
        try:
            if not await reach(path):
                note(f"{label}: could not re-reach {name}")
                continue
        except Exception as e:
            note(f"{label}: could not reach {name}: {str(e).splitlines()[0][:90]}")
            continue
        scan = await page.evaluate(WALK_SCAN)
        state = scan["sig"] + "|" + ",".join(sorted(visible_keys(scan)))
        if state in states:
            continue
        states.add(state)
        parent = next((n for n in nodes if n["path"] == path[:-1]), None) if path else None
        node = {"name": name, "path": path, "scan": scan, "parent": parent, "revealed": {},
                "screen": not path or screens.get(name, False)}
        nodes.append(node)
        for k in visible_keys(scan):
            shown_on.setdefault(k, name)
        hidden = {x["key"] for x in scan["controls"] if not x["vis"]}

        def learn(now, how):
            for k in visible_keys(now) & hidden:
                node["revealed"].setdefault(k, how)
                revealed_by.setdefault(k, how)

        if len(path) >= depth_max:
            continue
        # a menu or fold opened by pressing something offers only what is NEW to press;
        # a screen offers everything on it
        old = visible_keys(parent["scan"]) if parent and not node["screen"] else set()
        steps = [("ctl", p["key"], p["label"], p["opens"]) for p in await page.evaluate(WALK_PROBES)
                 if p["key"] not in old]
        # items are hovered and tapped on a screen, not inside a menu or a fold it opened
        if node["screen"]:
            steps += [("tap", h["desc"], "item " + h["desc"], True) for h in await page.evaluate(WALK_HOVERS)]
        steps = steps[:24]
        # a file chosen (an invented 1-pixel picture): what the chosen-files row offers
        files = await page.query_selector_all("input[type=file]:not([webkitdirectory]):not(details:not([open]) input)")
        for fi in files:
            try:
                await fi.set_input_files(files=[{"name": "invented.png", "mimeType": "image/png",
                    "buffer": bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")}])
                await page.wait_for_timeout(400)
                learn(await page.evaluate(WALK_SCAN), "choose a file")
            except Exception as e:
                note(f"{label}: {name} file probe: {str(e).splitlines()[0][:80]}")
        if files:
            await reach(path)
        for kind, what, lab, opens in steps:
            try:
                if kind == "tap":
                    # hover first (CSS rules), then the tap: both are ways a person gets there
                    for hv in await page.evaluate(WALK_HOVERS):
                        if hv["desc"] == what:
                            await page.hover(f'[data-walk-h="{hv["n"]}"]', timeout=3000, position={"x": 12, "y": 12})
                            await page.wait_for_timeout(250)
                            learn(await page.evaluate(WALK_SCAN), "hover " + what)
                if not await press((kind, what)):
                    continue
                now = await page.evaluate(WALK_SCAN)
                learn(now, "press " + lab)
                screen = now["sig"] != scan["sig"]
                # a screen, a fold or a menu is walked into; a toggle that only
                # changes labels is not, except one step from the root or a screen (select mode)
                if screen or opens or (len(path) <= 1 and visible_keys(now) - visible_keys(scan)):
                    # the same view with other content (an album, select mode) offers its own
                    # controls, so only a menu, a fold or a search counts as "a bit more"
                    screens[f"{name} > {lab}"] = screen or not opens
                    queue.append((f"{name} > {lab}", path + [(kind, what)]))
                if now["sig"] != scan["sig"] or visible_keys(now) != visible_keys(scan) or kind == "tap":
                    if not await reach(path):
                        break
            except Exception as e:
                note(f"{label}: {name} > {lab}: {str(e).splitlines()[0][:90]}")
                try:
                    await reach(path)
                except Exception:
                    break
    lines, findings, reported = [], [], set()
    for n in nodes:
        sc, par = n["scan"], n["parent"]
        lines.append(f"== {n['name']}\n   {_walk_row(sc, par and {**par['scan'], 'name': par['name']})}")
        known = {t["text"] for t in par["scan"]["longText"]} if par else set()
        for t in sc["longText"]:
            if t["text"] not in known:
                lines.append(f"   text over 14 words ({t['words']}): {t['text']}")
        pk = {x["key"] for x in par["scan"]["controls"] if not x["vis"]} if par else set()
        groups = {}
        for x in sc["controls"]:
            if not x["vis"]:
                groups.setdefault(x["key"], [x, 0])[1] += 1
        for key, (x, count) in groups.items():
            if key in pk and key in reported:
                continue
            how = n["revealed"].get(key) or revealed_by.get(key) or (x["via"] and "via " + x["via"])
            # a header action that another screen shows is a step of that screen
            if not how and key in shown_on:
                how = "shown on " + shown_on[key]
            if not how and x["why"].startswith("closed fold"):
                how = "open " + x["why"].split(" > ")[-1]
            if not how:
                how = "NONE"
                if key not in reported:
                    findings.append(f"{n['name']}: {count}x {x['tag']} \"{x['label']}\" [{x['why']}]")
            reported.add(key)
            lines.append(f"   hidden x{count} {x['tag']} \"{x['label']}\"  [{x['why']}]  reveal: {how}")
    return nodes, lines, findings


async def run_walk():
    width = int(os.environ.get("WALK_WIDTH", "390"))
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        ctx = await browser.new_context(viewport={"width": width, "height": 844})
        await ctx.add_cookies([shot_auth.cookie(URL)])
        page = await ctx.new_page()
        nodes, lines, findings = await walk(page, f"{width}px")
        await browser.close()
    print("\n".join(lines))
    print(f"\n--- {len(findings)} control kinds hidden without a journey ---")
    for f in findings:
        print(" ", f)
    for n in notes:
        print("  note:", n)
    return 1 if findings else 0


async def run(engine_name, launcher, only=None):
    browser = await launcher.launch()
    for label, viewport in (("phone", PHONE), ("desktop", DESK)):
        engine = f"{engine_name}/{label}"
        ctx = await browser.new_context(viewport=viewport)
        ctx.set_default_timeout(ACTION_MS)
        page = await ctx.new_page()
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        try:
            await sign_in(page)
        except Exception as e:
            bad(f"{engine}: could not sign in: {type(e).__name__}: {e}")
            await ctx.close()
            continue

        # EACH CHECK ON ITS OWN. One `try` around the lot means the first
        # failure hides every check after it - which against the previous build
        # reported the missing Correct button and then said nothing at all
        # about Memology or the upload zone. A harness that stops at the first
        # problem tells you one thing per run.
        for name, check in CHECKS:
            if only and name not in only:
                continue
            t0 = time.monotonic()
            try:
                await asyncio.wait_for(check(page, engine), CHECK_LIMIT_S)
            except asyncio.TimeoutError:
                bad(f"{engine}: {name} check passed its {CHECK_LIMIT_S:.0f}s ceiling")
                # the page may be mid-dialog; the next check starts from a fresh, started app
                try:
                    await sign_in(page)
                except Exception:
                    pass
            except Exception as e:
                # a stopped check can leave a viewer or a menu open; the next starts from a fresh,
                # started app (a bare goto raced app.js and the next check met `app` undefined)
                try:
                    await sign_in(page)
                except Exception:
                    pass
                # Playwright names the locator it waited for on a later line; without it a moved
                # control reads as the same timeout in every check.
                lines = str(e).splitlines()
                at = next((ln.strip() for ln in lines if "waiting for" in ln), "")
                bad(f"{engine}: {name} check stopped: {type(e).__name__}: "
                    f"{lines[0] if lines else ''}{' (' + at + ')' if at else ''}")
            took = time.monotonic() - t0
            print(f"  {engine}: {name} {took:.1f}s", file=sys.stderr, flush=True)
            if took > 20:
                notes.append(f"{engine}: {name} took {took:.0f}s")
        if errs:
            bad(f"{engine}: uncaught page errors: {errs[:3]}")
        await ctx.close()
    await browser.close()


async def main():
    # `--skins` runs the skin axis alone. Named checks rather than a boolean
    # so the documented verify command is the one thing it says it is, and a
    # full run still includes it - a check that only runs behind a flag is a
    # check nobody runs.
    if "walk" in sys.argv[1:]:
        return await run_walk()
    only = None
    if "--skins" in sys.argv:
        only = {"skins"}
    # Any check may be named on the command line, for the same reason `--skins`
    # exists and one more: a full run needs a populated instance (several
    # memes, a video, something waiting in the caption queue), so against a
    # scratch one it hangs
    # on a fixture that is not there - and a harness you cannot run against a
    # scratch instance is a harness that does not get run. `sections` is the one
    # that matters most here and needs no content at all.
    named = {a for a in sys.argv[1:] if not a.startswith("-")}
    unknown = named - CHECK_NAMES
    if unknown:
        print(f"no such check: {', '.join(sorted(unknown))}")
        print(f"known: walk, {', '.join(sorted(CHECK_NAMES))}")
        return 2
    if named:
        only = (only or set()) | named
    t0 = time.monotonic()
    async with async_playwright() as pw:
        for e in ENGINES:
            await run(e, getattr(pw, e), only)
    notes.append(f"full run {time.monotonic() - t0:.0f}s")
    print("\n--- notes ---")
    for n in notes:
        print(" ", n)
    print(f"\n--- {len(problems)} problems ---")
    for p in problems:
        print(" ", p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
