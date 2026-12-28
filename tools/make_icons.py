"""Build the app icons from one source image. Reproducible, and hashed.

The icons used to exist with no way to remake them: three PNGs in
`frontend/public/icons/` and nothing that said where they came from or how to
change them. So changing the app's face meant hand-editing binaries.

Run it after redrawing a source (`tools/make_brand_sources.py`):

    python3 tools/make_icons.py                # every profile that has a source
    python3 tools/make_icons.py photos         # just one

ONE IMAGE, SEVERAL DEPLOYMENTS, SEVERAL FACES. hmart is not hmeme with a
different title - a person has both on one home screen and picks between them
by the picture. So each profile gets its own set, and the URLs are recorded in
`icons/sets.json` for the server to substitute per deployment.

**The memes set keeps writing to `/icons/` with its existing hashes.** It is
installed on phones, and iOS holds a home-screen icon BY URL forever: moving
those files would not update anybody's icon, it would break it.

WHY THE FILENAMES CARRY A CONTENT HASH. **iOS caches a home-screen icon BY URL
and never lets go** - re-adding the app resurrects the old artwork. The hash IS
the version, so a new drawing is a new URL and there is nothing to invalidate;
`main.py` serves `/icons/*.<hash>.png` immutable for a year for exactly that
reason. The manifest, which contains those URLs, is `no-cache` - a cached
manifest is a cached icon URL, which is the same bug one level up. This script
rewrites the URLs in `index.html` and `manifest.json` so the three cannot
disagree.
"""
import hashlib
import json
import re
import shutil
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
ICONS = ROOT / "frontend" / "public" / "icons"
SETS = ICONS / "sets.json"

# profile -> (source image, output directory, URL prefix).
#
# `memes` is the odd one and deliberately so: it writes to the top of /icons
# with the URLs that are already on people's home screens.
# profile -> (source image, output directory, URL prefix, keep_colour)
#
# `keep_colour` exists for HMart. `flatten_to_ink` derives alpha from the
# GREYSCALE, which is right for black line art and wrong for anything with a
# hue: Kliun's green is luminance ~150, so flattening it would produce a
# triangle at 40% alpha - a washed-out smudge, which is how it came to be drawn
# black in the first place. The painting is a green triangle and that is the
# whole of it, so its source is composited as it is.
#
# Both profiles keep colour since 2026-11-20 (operator; hmkit design/webapp.md
# §3): hmeme's hair is bright green, hmfoto's blouse dark purple, the rest ink
# on white. hmeme's source is a raster face, not drawn by
# `make_brand_sources.py`; its hair was recoloured once from the black original
# (the solid ink mass under a 5px erosion, grown back over the antialiased edge)
# and that coloured PNG is the committed source.
PROFILES = {
    "memes": ("source.png", ICONS, "/icons", True),
    "photos": ("source-photos.png", ICONS / "photos", "/icons/photos", True),
}
INDEX = ROOT / "frontend" / "public" / "index.html"
MANIFEST = ROOT / "frontend" / "public" / "manifest.json"
APP_JS = ROOT / "frontend" / "public" / "app.js"
SW = ROOT / "frontend" / "public" / "sw.js"

# The icon's ground is WHITE, not the accent (changed 2026-08-31).
#
# A solid vermilion tile is the loudest thing on a home screen, and the drawing
# on it is black line art that reads better on white anyway. The accent stays
# the app's colour everywhere it means something - primary actions - which is
# the rule it was always meant to follow: one loud colour, spent on what you
# press.
#
# `accent()` is kept because the maskable icon still needs a NON-WHITE edge to
# survive a platform cropping it to a circle on a light background; nothing
# uses it today, and deleting a function whose reason may return is how the
# reason gets lost.
ICON_BG = (255, 255, 255, 255)


# The house accent, from hmkit design/tokens.css. Read, not retyped - a colour
# copied by hand into a second file is a colour that drifts.
def accent() -> tuple:
    css = (ROOT / "frontend" / "public" / "vendor" / "tokens.css").read_text()
    m = re.search(r"--accent:\s*#([0-9a-fA-F]{6})", css)
    hexv = m.group(1) if m else "ff543a"
    return tuple(int(hexv[i:i + 2], 16) for i in (0, 2, 4)) + (255,)


def trim(im: Image.Image) -> Image.Image:
    """Crop to the ink. The source is line art on a white field with a wide
    margin; keeping that margin means the drawing is tiny inside the icon."""
    grey = im.convert("L")
    mask = grey.point(lambda p: 255 if p < 240 else 0)
    box = mask.getbbox()
    return im.crop(box) if box else im


def square(im: Image.Image, size: int, bg: tuple, pad: float) -> Image.Image:
    """Fit the drawing into a square of `size`, centred, with `pad` margin.

    `pad` is a FRACTION of the side, not pixels, so every size gets the same
    proportions - a 12px margin is generous at 192 and invisible at 512.
    """
    canvas = Image.new("RGBA", (size, size), bg)
    inner = int(size * (1 - 2 * pad))
    # RESIZE, not `thumbnail`. `thumbnail` only ever shrinks, so a source
    # smaller than the target is pasted at its own size - a 228px drawing
    # centred in a 512px square, with the 512 and the maskable coming out
    # BYTE-IDENTICAL despite different padding, which is how it was caught.
    scale = min(inner / im.width, inner / im.height)
    art = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))),
                    Image.LANCZOS)
    canvas.paste(art, ((size - art.width) // 2, (size - art.height) // 2), art)
    return canvas


def flatten_to_ink(im: Image.Image, ink=(0, 0, 0)) -> Image.Image:
    """White -> transparent, everything else -> `ink`, keeping the antialiasing
    as alpha. The source is a black line drawing on white; pasting it as-is
    puts a white rectangle on the coloured ground."""
    grey = im.convert("L")
    alpha = grey.point(lambda p: 255 - p)
    solid = Image.new("RGBA", im.size, ink + (255,))
    solid.putalpha(alpha)
    return solid


def hashed(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:8]


PLAN = [
    ("icon-192x192", 192, 0.14),
    ("icon-512x512", 512, 0.14),
    ("apple-touch-icon", 180, 0.12),
    ("icon-maskable-512", 512, 0.22),
]

# The placeholders the served files carry. Same mechanism as `__APP_NAME__`:
# iOS reads the manifest and `apple-touch-icon` AT ADD-TO-HOME-SCREEN, so a URL
# written in by script arrives too late for the one place it is permanent.
KEYS = {"icon-192x192": "__ICON_192__", "icon-512x512": "__ICON_512__",
        "apple-touch-icon": "__ICON_APPLE__", "icon-maskable-512": "__ICON_MASKABLE__"}


def build(profile: str) -> dict:
    filename, out, prefix, keep_colour = PROFILES[profile]
    src = ROOT / "brand" / filename
    if not src.exists():
        print(f"  {profile}: no source at {src} - skipped")
        return {}

    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.png"):
        old.unlink()

    art = trim(Image.open(src).convert("RGBA"))
    if not keep_colour:
        art = flatten_to_ink(art)
    written = {}
    for name, size, pad in PLAN:
        img = square(art, size, ICON_BG, pad)
        tmp = out / f"{name}.png"
        img.save(tmp, "PNG", optimize=True)
        h = hashed(tmp)
        final = out / f"{name}.{h}.png"
        shutil.copyfile(tmp, final)
        written[KEYS[name]] = f"{prefix}/{final.name}"
        print(f"  {profile:10} {final.name}  {size}px")
    return written


def main() -> int:
    import sys
    wanted = sys.argv[1:] or list(PROFILES)
    unknown = [p for p in wanted if p not in PROFILES]
    if unknown:
        print(f"unknown profile(s): {', '.join(unknown)}")
        print(f"known: {', '.join(PROFILES)}")
        return 1

    # MERGED, not replaced. Building one profile must not drop the URLs of the
    # others - the server reads this file for every deployment, and a missing
    # entry is an icon that 404s in the service worker's precache, which
    # rejects `cache.addAll` and takes the whole offline shell down.
    sets = json.loads(SETS.read_text()) if SETS.exists() else {}
    for profile in wanted:
        got = build(profile)
        if got:
            sets[profile] = got
    SETS.write_text(json.dumps(sets, indent=2, sort_keys=True) + "\n")

    print(f"\n{SETS.relative_to(ROOT)} written for: {', '.join(sorted(sets))}")
    print("The served files carry placeholders; main.py substitutes them per")
    print("deployment. iOS keeps the icon it was INSTALLED with: delete the app")
    print("from the home screen and re-add it, or you are looking at the old one.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
