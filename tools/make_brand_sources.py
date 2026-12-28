"""Draw the brand source images, one per deployment.

WHY THEY ARE DRAWN AND COMMITTED, NOT FETCHED. `tools/make_icons.py` turns
`brand/source*.png` into the hashed icon set; this script is what makes those
sources reproducible. hmtrip learnt the other way round at `:v55` - it
assembled a reference file from two upstream CSVs on every image build, one
host answered 429 after a day of rebuilds, and nothing could ship. Derived data
has no business being fetched at build time, so the PNGs this writes are in
git and this script exists to explain them, not to run in a Containerfile.

    python3 tools/make_brand_sources.py       # rewrites brand/source-*.png
    python3 tools/make_icons.py <profile>     # then rebuild that icon set

THE IDIOM IS FLAT BLACK ON WHITE WITH ONE FLAT COLOUR (hmkit 6.02.0). A drawing
with mid-tones blurs at 192px on a home screen beside 23 other apps; solid ink,
white and one solid colour survive it. `make_icons.py` keeps the colour
(`keep_colour`), so the source is composited as it is.
"""
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "brand"

# Draw at 4x and downsample: PIL has no antialiased polygon fill, and a hard
# edge on a diagonal is visibly stepped once the icon is scaled again.
SS = 4
BLACK = (0, 0, 0, 255)
WHITE = (255, 255, 255, 255)

# KLIUN'S GREEN, MEASURED, NOT PICKED.
#
# The first version drew the triangle black because the icon pipeline flattens
# a source to one ink - and the operator's correction was right: the painting
# is green, and a green triangle is the whole of it.
#
# Two measurements, because they disagree and it is worth saying why:
#   Wikimedia Commons digitisation  #3da68c   (mean over 21,948 samples)
#   the operator's gallery photo    #536f65   (mean over 135,120 samples)
# A museum photo under warm lighting reads duller and warmer than a
# controlled scan. The Commons value is the canonical reproduction and is also
# the one that still reads as green at 192px, where #536f65 goes grey.
KLIUN_GREEN = (0x3d, 0xa6, 0x8c, 255)

# HMfoto's one colour: the blouse is dark purple. Every HM
# icon is ink on white with one coloured part (hmkit design/webapp.md §3), and
# `make_icons.py` keeps this source's colour for that reason.
BLOUSE = (0x4a, 0x23, 0x77, 255)


def canvas(w, h):
    im = Image.new("RGBA", (w * SS, h * SS), WHITE)
    return im, ImageDraw.Draw(im)


def finish(im, w, h, path):
    im = im.resize((w, h), Image.LANCZOS).convert("RGB")
    im.save(path, "PNG", optimize=True)
    print(f"  {path.name}  {w}x{h}")


def s(pts):
    """Scale a list of points to the supersampled canvas."""
    return [(x * SS, y * SS) for x, y in pts]


# --------------------------------------------------------------------------
# photos -> HMfoto
#
# After the operator's own painting: someone holding a camera up to their
# face, long dark hair either side, one eye showing past the body. Reworked to
# black and white as asked - the painting is already flat and poster-like, so
# what it loses is the blue, not the drawing.
#
# The silhouette IS the icon: a face behind a camera, framed by hair. Detail
# below about 8px of the final 192 is spent for nothing, so there is none.
# --------------------------------------------------------------------------
def photos():
    w, h = 620, 760
    im, d = canvas(w, h)

    # LAYER ORDER IS THE DRAWING. Hair, then the head over it, then the body,
    # then the camera and the arm on top. The first attempt drew a hair shape
    # wider than the face and a camera wider than both, and the result had no
    # face in it at all - at icon size that is a black box with a lens, which
    # is a camera icon and not this painting.

    # Hair: one mass behind everything, falling well past the shoulders.
    d.polygon(s([(140, 300), (150, 170), (232, 96), (330, 78), (438, 118),
                 (486, 224), (492, 640), (424, 640), (410, 300),
                 (380, 232), (240, 232), (214, 300), (206, 640), (140, 640)]),
              fill=BLACK)

    # Neck and shoulders in the blouse colour, outlined so the hair reads against them.
    d.polygon(s([(96, 760), (128, 604), (250, 542), (372, 548), (492, 606),
                 (524, 760)]), fill=BLOUSE, outline=BLACK, width=10 * SS)

    # The face, on top of the hair.
    d.ellipse(s([(196, 132), (424, 452)]), fill=WHITE, outline=BLACK, width=9 * SS)

    # THE RAISED ARM IS WHITE, not black. Drawn as a dark line it vanished
    # into the hair it crosses - black on black is not a shape. It is skin, so
    # it is the same white as the face with an outline, and it runs OUTSIDE
    # the hair silhouette where there is something for it to be seen against.
    # It has to REACH the hand: the first vertical-camera version ended it in
    # mid-air beside the head, which reads as a separate white shape rather
    # than an arm.
    d.polygon(s([(20, 430), (66, 250), (150, 150), (214, 132), (232, 186),
                 (150, 226), (112, 300), (96, 448)]),
              fill=WHITE, outline=BLACK, width=9 * SS)

    # THE CAMERA IS HELD VERTICALLY - portrait, taller than wide, as in the
    # painting. The first version drew it landscape across the eyes, which is
    # how a camera is usually pictured and is not how she is holding it.
    # 158 wide, 214 tall. A WHITE OUTLINE, because the camera is black and so
    # is the hair behind it - black on black is not a shape, the same fault the
    # arm had. The outline is what makes it read as an object held in front of
    # a face rather than a hole in the hair.
    d.rounded_rectangle(s([(172, 158), (330, 372)]), radius=16 * SS,
                        fill=BLACK, outline=WHITE, width=7 * SS)
    # The prism hump is on the SHORT edge, which is the left side once the
    # body is turned on its end - the detail that says "turned", not "tall".
    d.rounded_rectangle(s([(148, 198), (178, 266)]), radius=8 * SS,
                        fill=BLACK, outline=WHITE, width=6 * SS)
    # The lens, centred across the width and set above the middle.
    cx, cy, r = 251, 250, 58
    d.ellipse(s([(cx - r, cy - r), (cx + r, cy + r)]), fill=WHITE)
    d.ellipse(s([(cx - 38, cy - 38), (cx + 38, cy + 38)]), fill=BLACK)
    d.ellipse(s([(cx - 17, cy - 17), (cx + 17, cy + 17)]), fill=WHITE)
    # Shutter button, now on the TOP edge of a body stood on its end.
    d.ellipse(s([(292, 172), (316, 196)]), fill=WHITE)

    # The hand grips the top of the upended body.
    d.rounded_rectangle(s([(166, 108), (300, 172)]), radius=28 * SS,
                        fill=WHITE, outline=BLACK, width=9 * SS)
    # Fingers: three short gaps from the lower edge only, so the hand keeps a
    # continuous back. Full-height lines read as a striped bar.
    for fx in (206, 238, 270):
        d.line(s([(fx, 140), (fx, 168)]), fill=BLACK, width=8 * SS)

    # The eye the camera does not cover, and the mouth.
    d.ellipse(s([(356, 268), (398, 292)]), fill=BLACK)
    # Clear of the camera's lower edge - it overlapped it at first, which put
    # a mouth on the camera body.
    d.rounded_rectangle(s([(296, 392), (376, 416)]), radius=12 * SS, fill=BLACK)

    finish(im, w, h, OUT / "source-photos.png")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    photos()
    print("\nNow rebuild each icon set with tools/make_icons.py <profile>.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
