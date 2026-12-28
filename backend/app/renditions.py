"""Scaled copies for SHOWING: between the 200px thumbnail and the original.

WHY THIS EXISTS. Until 4.7.0 the timeline drew every picture from
`/api/memes/{id}/file` - the original. On a meme archive that is fine, because
a meme is 200 KB. On a photo archive it is not: measured on hmfoto, the
average original is **4.5 MB** and the largest are 10-18 MB, so a screenful of
cards is 30-45 MB over the wire and a full-resolution decode each. Reported as
"no thumbnails, full size photos are provided straight in the timeline" and,
in the same breath, "CPU spikes in the browser and extremely slow".

The 200px thumbnail could not be the answer either. It is 6 KB and right for a
contact sheet of 96px cells; upscaled into a card that is 390px wide on a
phone it is visibly soft, which is presumably why the original was used.

SO: TWO SIZES, MEASURED (and a third, `wallpaper`, made only when asked for). On a 5712x4284 photo from this archive:

    original                    10.4 MB
    display  1280px long edge      430 KB     24x smaller
    card      640px long edge      ~120 KB

`card` covers a grid cell at any column count on a phone or a desktop
(4-across on a 1280px window is a 300px cell, 600 device pixels at 2x);
`display` covers the one-picture views, where the picture is capped at 60vh.
Neither is the original, and the original stays one tap away.

**A SMALL ORIGINAL IS ITS OWN RENDITION.** Below `FLOOR_BYTES` nothing is
generated and the route serves the file - which is what keeps this from
costing the memes archive 2 GB of copies of pictures already 200 KB.

**THE SIZE AND A PIPELINE VERSION ARE IN THE FILENAME**, because a cached copy
is never regenerated: hmtrip learnt that when thumbnails made before rotation
existed stayed sideways for ever while fresh ones came out upright. Bump
`VERSION` whenever the pixels change and every copy is remade on demand.
"""
from __future__ import annotations

import os
import tempfile
from typing import Optional

from PIL import Image, ImageOps

from app import media, storage
from app.config import settings
from app.logging import get_logger

log = get_logger("hmedia.renditions")

# Long edge in pixels. A CLOSED SET, named rather than numeric in the URL: a
# free `?w=` is an invitation to generate a thousand sizes, each of which is a
# file on disk and a decode of the original.
SIZES = {"card": 640, "display": 1280}

# Built ON FIRST REQUEST ONLY and kept: never by the warmer, never at upload. A wallpaper wants
# about 2880 px on a phone, and a copy that size of every photo in the archive is disk nobody
# asked for; a copy of the pictures somebody shows as a wallpaper is not (HMC#673).
ON_DEMAND = {"wallpaper": 2880}

# What a wallpaper may be (contract 2.22 §11 `wallpaper`: JPEG, PNG or WebP). A HEIC original,
# however small, is never one: it gets the wallpaper copy whatever its size.
SHOWABLE = ("image/jpeg", "image/png", "image/webp")

# Bump when the PIXELS change - a different size, a different quality, a
# rotation fix. The number is in every filename, so a bump remakes everything
# on demand and never serves a stale copy.
VERSION = 1

# Below this the original IS the rendition. 600 KB is comfortably above a
# meme (a 200 KB JPEG) and comfortably below a photo (4.5 MB on hmfoto),
# so the deployment that needs this gets it and the one that does not pays
# nothing.
FLOOR_BYTES = 600 * 1024

QUALITY = 82


def legacy_video(meme) -> bool:
    return getattr(meme, "mime_type", None) == "video/3gpp"


def video_copy(meme) -> Optional[str]:
    """Keep the original/hash; publish only a complete H.264/AAC rendition.

    Unique temporary paths keep concurrent first views from sharing an output.
    A failed conversion is never served as a playable original.
    """
    dest = path_for(meme, "display")
    if os.path.exists(dest):
        return dest
    src = storage.meme_file(meme, settings.UPLOAD_DIR)
    storage.ensure_parent(dest)
    fd, tmp = tempfile.mkstemp(suffix=".mp4", dir=os.path.dirname(dest))
    os.close(fd)
    try:
        proc = media._run([
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-protocol_whitelist", "file", "-i", src,
            "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-vf", "scale=ceil(iw/2)*2:ceil(ih/2)*2",
            "-c:a", "aac", "-movflags", "+faststart", tmp,
        ], 600)
        if proc is None or proc.returncode != 0:
            return None
        os.replace(tmp, dest)
        return dest
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def wanted(meme, size: str) -> bool:
    """Whether this item should have a rendition of this size at all.

    Ordinary videos use their original bytes and poster thumbnail. Legacy
    3GP needs a playable MP4, independent of file size or display size.
    """
    if size in ON_DEMAND:
        return not media.is_video(meme) and (
            (meme.file_size or 0) > FLOOR_BYTES or meme.mime_type not in SHOWABLE)
    if size not in SIZES:
        return False
    if media.is_video(meme):
        return legacy_video(meme)
    return (meme.file_size or 0) > FLOOR_BYTES


def leaf(meme, size: str) -> str:
    """`card-v1-<name>.jpg`.

    The original's own extension is dropped rather than kept, because what is
    written here is always a JPEG whatever the source was - and
    `card-v1-photo.png.jpg` invites somebody to read the middle extension and
    believe it. `os.path.splitext` only, so a name with dots in it keeps
    them."""
    stem = os.path.splitext(meme.filename)[0]
    if legacy_video(meme) and size not in ON_DEMAND:
        return f"play-v1-{stem}.mp4"
    return f"{size}-v{VERSION}-{stem}.jpg"


def path_for(meme, size: str) -> str:
    """Where the copy lives. Sharded on the SAME content hash as the original,
    so a picture and its renditions land in the same-named subdirectory of
    every tree - which is what keeps "does this have one" answerable by
    looking."""
    return storage.stored_path(settings.RENDITION_DIR, leaf(meme, size),
                               meme.content_hash)


def build(src: str, dest: str, edge: int) -> bool:
    """One scaled JPEG, written beside and renamed.

    `exif_transpose` FIRST: a phone stores the sensor's pixels plus an
    orientation tag, a browser honours that tag on an ORIGINAL and has nothing
    to honour on a re-encoded copy - so a rendition made without it is
    sideways while the original is upright, which reads as a rotation bug and
    is a cache bug.

    Written to a temporary name and renamed, because a half-written file at
    the final path is one the next request serves as a truncated picture.
    """
    try:
        storage.ensure_parent(dest)
        tmp = dest + ".part"
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            im.thumbnail((edge, edge), Image.LANCZOS)
            im.save(tmp, "JPEG", quality=QUALITY, optimize=True)
        os.replace(tmp, dest)
        return True
    except Exception as e:                       # pragma: no cover - I/O
        log.warning("rendition_failed", extra={"dest": dest, "error": str(e)})
        try:
            if os.path.exists(dest + ".part"):
                os.unlink(dest + ".part")
        except OSError:
            pass
        return False


def ensure(meme, size: str) -> Optional[str]:
    """The path to serve, or None to serve the original instead.

    None is not a failure and must never become a 404: an item below the
    floor, a video, an unreadable source - in every case there is a perfectly
    good original, and a picture that is present must not answer "not found"
    because a derived copy is missing.
    """
    if not wanted(meme, size):
        return None
    if legacy_video(meme):
        return video_copy(meme)
    dest = path_for(meme, size)
    if os.path.exists(dest):
        return dest
    # The corrected picture when one is accepted (app/corrections.py): accept and revert remove
    # these copies, so the next view rebuilds them from whichever file is shown.
    from app import corrections
    src = corrections.source(meme)
    if not src or not os.path.exists(src):
        return None
    return dest if build(src, dest, {**SIZES, **ON_DEMAND}[size]) else None


def missing_for(meme) -> list:
    """Which sizes this item wants and does not have. Used by the warmer and
    by the administration screen's count."""
    return [s for s in SIZES
            if wanted(meme, s) and not os.path.exists(path_for(meme, s))]


def remove(meme) -> int:
    """Delete every scaled copy of one item. Returns how many files went.

    THE ONE PLACE THAT KNOWS THESE FILES EXIST, and that is the point. The
    two delete paths - a person deleting one item and the admin bulk verb -
    each carried their own list of directories, so 4.7.0 added a third tree
    and left **every deleted item's renditions on disk**: two files per
    picture, invisible, for ever. `app/storage.py` exists because the same
    thing happened to the sharding rule at ten call sites.

    It never raises. A file that will not unlink is an orphan, which is a
    smaller problem than a delete that fails half way through and leaves a row
    with no bytes behind it.
    """
    gone = 0
    for size in (*SIZES, *ON_DEMAND):
        path = path_for(meme, size)
        if os.path.exists(path):
            try:
                os.unlink(path)
                gone += 1
            except OSError as e:                     # pragma: no cover - I/O
                log.warning("rendition_unlink_failed",
                            extra={"path": path, "error": str(e)})
    return gone
