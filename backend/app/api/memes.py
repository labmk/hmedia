import base64
import io
import os
import tempfile
import time
import re
import functools
import json
import hashlib
import shutil
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, File, Form, Query
from fastapi.responses import FileResponse
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import String, or_, select, func, type_coerce
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from PIL import Image
import pytesseract

# Registers HEIC/HEIF with Pillow, so Image.open() handles what an iPhone
# actually produces. Import-time and once: registering per call is a no-op the
# second time but the cost is paid on every upload.
try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_SUPPORTED = True
except Exception as _e:  # pragma: no cover - the package is in requirements
    HEIF_SUPPORTED = False

from pydantic import BaseModel, Field

from app import attrs as attrs_mod
from app import allocator, corrections, feed, live, media, text_lang, metrics, places, profiles, purposes, readlater, recognition, renditions, similarity, storage
from app.database import get_db
from app.config import settings
from app.models import Meme, User, Report, meme_person, DeviceDeleteRequest
from app.api.auth import get_current_active_user, get_reader
from app.logging import get_logger
from app.rate_limiter import limiter

router = APIRouter()


@router.get("/device-delete-requests")
async def device_delete_requests(
    after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    if settings.PROFILE != "photos":
        raise HTTPException(404, "Not found")
    rows = (await db.execute(select(DeviceDeleteRequest).where(
        DeviceDeleteRequest.user_id == current_user.id,
        DeviceDeleteRequest.id > after).order_by(DeviceDeleteRequest.id).limit(limit))).scalars().all()
    return {"requests": [{"id": x.id, "uri": x.uri,
                          "created": x.created_at.isoformat() + "Z"} for x in rows],
            "next": rows[-1].id if rows else after}

log = get_logger("hmedia.memes")


# WHEN THE PICTURE IS FROM, as one expression used everywhere that asks.
#
# `file_created_at` is the EXIF or post date and is NULLABLE; `uploaded_at` is
# when this archive happened to receive it, which for a bulk import is one
# afternoon for twenty years of pictures. A person means the first and the
# archive can only promise the second, so the answer is the first where there
# is one - and never NULL, which is what makes it groupable: a list ordered by
# one date and grouped by another repeats the same day every few cards.
#
# Declared once, next to nothing else, because the timeline, the histogram and
# the date window all have to agree about it. Two definitions of "when" is how
# a month heading ends up over a card from a different month.
TAKEN = func.coalesce(Meme.file_created_at, Meme.uploaded_at)


def get_exif_date(file_path: str) -> Optional[datetime]:
    """Extract creation date from EXIF data"""
    try:
        with Image.open(file_path) as img:
            exif_data = img._getexif()
            if exif_data:
                # EXIF tag 36867 is DateTimeOriginal
                if 36867 in exif_data:
                    date_str = exif_data[36867]
                    return datetime.strptime(date_str, "%Y:%m:%d %H:%M:%S")
    except Exception:
        pass
    return None


def get_exif_gps(file_path: str) -> Optional[tuple]:
    """WHERE the picture was taken, as (lat, lon), or None.

    Reported as hmedia#80: photos uploaded through the interface had no
    location at all - measured on the live deployment, 103 photos and
    ZERO with a place of any kind. The date was read from EXIF from the
    beginning and the coordinates never were.

    Tag 34853 is GPSInfo, and its sub-tags are the awkward part: 1/3 are the
    hemisphere as a letter and 2/4 are (degrees, minutes, seconds) as
    RATIONALS. So a southern or western coordinate is stored as a positive
    number plus the letter that negates it - drop the letter and a photo
    from Cape Town lands in Egypt, which is the kind of wrong that looks
    plausible on a map.

    Returns None for anything it cannot read completely. A partial
    coordinate - latitude with no longitude - is not half a location.
    """
    try:
        with Image.open(file_path) as img:
            exif_data = img._getexif()
            if not exif_data:
                return None
            gps = exif_data.get(34853)
            if not gps:
                return None

            def dms(value) -> Optional[float]:
                try:
                    d, m, sec = (float(x) for x in value)
                except (TypeError, ValueError):
                    return None
                return d + m / 60.0 + sec / 3600.0

            lat, lon = dms(gps.get(2)), dms(gps.get(4))
            if lat is None or lon is None:
                return None
            if str(gps.get(1) or "N").upper().startswith("S"):
                lat = -lat
            if str(gps.get(3) or "E").upper().startswith("W"):
                lon = -lon
            # 0,0 IS NOT A PLACE. It is what a camera with no fix writes, and
            # it is in the Gulf of Guinea - so every photo taken indoors
            # would pin to the same spot in the ocean.
            if abs(lat) < 0.0001 and abs(lon) < 0.0001:
                return None
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                return None
            return (lat, lon)
    except Exception:
        return None


def place_from_gps(file_path: str) -> Optional[dict]:
    """The bundled place key a photo's own coordinates land on.

    ONE LOOKUP, NO NETWORK. `places.sqlite` is in the image, so nothing about
    where the family has been leaves the machine - the same reason the address
    completion was deleted in 3.0.0 rather than kept behind a setting.

    A KEY, not a pair of coordinates, because that is what the field stores
    and what the map draws: a stored place always exists in the list and
    always agrees with its own pin. Past `places.NEAREST_MAX_KM` this returns
    None and the picture keeps no place at all, which is the honest answer -
    nothing rather than a wrong pin.
    """
    got = get_exif_gps(file_path)
    if not got:
        return None
    return places.nearest(got[0], got[1])


def place_attrs(coords: Optional[tuple], profile_key: Optional[str] = None) -> dict:
    """`{field: key}` for the profile's place field, from a (lat, lon), or `{}`.

    THE FIRST PLACE FIELD THE PROFILE DECLARES, and both profiles that have
    one declare exactly one (`where`, since 4.5.0 folded the paintings
    profile's two into one). Stated rather than hardcoded so a profile with a
    differently-named place field needs nothing here.

    SPLIT OUT OF `gps_attrs` (6.42.0) because a photo is no longer the
    only thing that knows where it was taken: a video carries ISO 6709 in its
    container tags (`media.capture_meta`). Both reach the same field through
    the same `places.nearest`, so a clip and a photo from one street land
    on the same key and the map cannot disagree with itself.

    THIS IS A MACHINE WRITING, so it must never land on a person's answer.
    At creation time that is structural: the upload route takes no `attrs` at
    all, so this is the only writer, and anything a person types arrives later
    as a PATCH through `attrs_mod.coerce`, which this code never runs again.
    The later writers (a twin enriched by a re-upload, the backfill) are
    merges that only fill a key that is ABSENT - see `_fill_place`.
    """
    fields = [f for f in profiles.get(profile_key).fields if f.kind == "place"]
    if not fields or not coords:
        return {}
    found = places.nearest(coords[0], coords[1])
    if not found:
        return {}
    return {fields[0].key: found["key"]}


def gps_attrs(file_path: str, profile_key: Optional[str] = None) -> dict:
    """`{field: key}` for the profile's place field off a photo's EXIF, or `{}`."""
    return place_attrs(get_exif_gps(file_path), profile_key)


def _fill_place(meme, place: Optional[dict]) -> bool:
    """Write the place keys the item does not have yet; True if it wrote any.

    ABSENT, NOT EMPTY-OR-DIFFERENT: a key that is already there - from a
    person's edit or from an earlier read of the file - is left alone, so a
    machine never writes over a person and a second pass changes nothing.
    """
    if not place:
        return False
    attrs = _attrs_of(meme)
    added = {k: v for k, v in place.items() if not attrs.get(k)}
    if not added:
        return False
    attrs.update(added)
    meme.attrs = json.dumps(attrs, ensure_ascii=False)
    return True


def _fill_point(meme, coords: Optional[tuple], place: Optional[dict]) -> bool:
    """Keep the point `place` was snapped from (hmedia#276); True if it wrote.

    Only beside the place it produced: the item must hold that key, so a point
    never sits next to a place it did not come from (a person's, a sender's
    overwrite). Absent-only, like `_fill_place`. Six decimals are about 10 cm.
    """
    if not coords or not place or meme.gps_lat is not None:
        return False
    (key, value), = place.items()
    if _attrs_of(meme).get(key) != value:
        return False
    meme.gps_lat, meme.gps_lon = round(float(coords[0]), 6), round(float(coords[1]), 6)
    meme.gps_place = value
    return True


def pin(meme, attrs: dict, key: str) -> Optional[dict]:
    """Where the map draws the item: the file's own point while the place is
    still the one it was snapped to and nobody chose another, else the
    place's (hmedia#276). None without a place."""
    value = attrs.get(key)
    if not value:
        return None
    if meme.gps_lat is not None and meme.gps_place == value and not meme.place_by_hand:
        return {"lat": meme.gps_lat, "lon": meme.gps_lon}
    return _place_point(str(value))


@functools.lru_cache(maxsize=4096)
def _place_point(key: str) -> Optional[dict]:
    """A place's own point; cached, as a map answers thousands of one city."""
    got = places.resolve(key)
    return {"lat": got["lat"], "lon": got["lon"]} if got else None


SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")


def safe_filename(original: str, ext: str) -> str:
    """Build a storage name that cannot escape UPLOAD_DIR.

    The stored name used to be f"{timestamp}_{file.filename}" with the client's
    filename pasted in raw. A filename containing "/" produced a path with a
    directory component that does not exist and the open() raised an unhandled
    FileNotFoundError - a 500 from any client that chooses its own filename.
    Only the timestamp prefix accidentally prevented it from being a traversal
    write, which is not a defence worth relying on.
    """
    stem = os.path.basename(original or "")
    if "." in stem:
        stem = stem.rsplit(".", 1)[0]
    stem = SAFE_FILENAME.sub("_", stem).strip("._-")[:60] or "upload"
    return f"{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}_{stem}.{ext}"


# Formats no browser can be relied on to display. Safari shows HEIC; Chrome and
# Firefox do not, so storing the original would give half the household a
# broken image in the archive.
TRANSCODE_TO_JPEG = {"heic", "heif"}


def transcode_to_jpeg(content: bytes) -> bytes:
    """Re-encode to JPEG, preserving orientation.

    `exif_transpose` FIRST: a phone stores the sensor's pixels plus an
    orientation tag, and re-encoding without applying it produces a sideways
    photo that no longer carries the tag explaining why.
    The EXIF goes WITH the pixels (hmedia#216). This saved the JPEG bare, so
    every HEIC lost its Apple MakerNote, and with it the content identifier
    `live.pair` matches a still to its motion: a Live Photo sent from an
    iPhone as HEIC + MOV arrived as a still and a separate video, while the
    same photo sent as JPEG paired. DateTimeOriginal and GPS went with
    it, which a JPEG upload keeps. `exif_transpose` has already reset the
    orientation tag in this EXIF, so the copy cannot rotate the picture twice.
    """
    from PIL import ImageOps

    with Image.open(io.BytesIO(content)) as img:
        img = ImageOps.exif_transpose(img)
        exif = img.getexif()
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=90, optimize=True, exif=exif.tobytes())
        return out.getvalue()


def _verify_image(content: bytes) -> None:
    """Parse enough of the file to know it is really an image. Raises if not."""
    with Image.open(io.BytesIO(content)) as img:
        img.verify()


def _dimensions(file_path: str) -> tuple:
    try:
        with Image.open(file_path) as img:
            return img.size
    except Exception:
        return (None, None)


def _write_file(file_path: str, content: bytes) -> None:
    with open(file_path, "wb") as f:
        f.write(content)


def compute_content_hash(content: bytes) -> str:
    """Compute SHA256 hash of file content for deduplication"""
    return hashlib.sha256(content).hexdigest()


# TESSERACT IS AN OpenMP PROGRAM, AND THAT IS THE WHOLE UPLOAD BUG.
#
# `tesseract` sizes its thread team from the number of cores it can see - which
# is the HOST's, never the cgroup's. This container is limited to 2 CPUs, so
# three concurrent uploads produced three processes each opening a team for
# six, and OpenMP's default wait policy makes the idle members BUSY-SPIN. They
# burn the cgroup's quota, the container is throttled, and the work the spinning
# is waiting for never gets a slice. It collapses superlinearly rather than
# degrading.
#
# Measured in this image, 6 real photos from the household's own gallery,
# --cpus 2:
#
#     default             concurrency 1:   3.0s     concurrency 3:  273.3s
#     OMP_THREAD_LIMIT=1  concurrency 1:   2.2s     concurrency 3:    1.2s
#
# 273 seconds against 1.2. One file took 272.6s on its own. That is the
# reported "upload hangs / everything Failed": at three parallel uploads - which
# is what the browser does - a batch of a hundred photos cannot finish, and
# the liveness probe that was killing the container was a SYMPTOM of this, not a
# separate fault. Note the second column: single-threaded is faster even with no
# contention at all, so the multithreading was never buying anything here.
#
# Set in CODE rather than as a Dockerfile ENV so it holds wherever this runs -
# a checkout, docker-compose, the test suite, the image - and set BEFORE the
# first subprocess, because the child inherits the environment at spawn.
# `setdefault`, so an operator who has measured something different on their own
# hardware can still override it.
os.environ.setdefault("OMP_THREAD_LIMIT", "1")


# Tesseract's own confidence, and the number is measured rather than chosen.
#
# Sparse-text mode reads the PICTURE as well as the caption, so it returns
# things like `Oey`, `pte,` and `Qe` from whatever is drawn behind the words.
# Measured on meme 706, which has a heading, a punchline and a watermark:
#
#     conf >= 0   Oey · ap · О · к · iG · pte, · Us · Qe · << · a> s · oy? · <both real lines>
#     conf >= 50  iG · oy? · <both real lines>
#     conf >= 70  <both real lines>
#
# 70 is where the noise stops and no real line has gone yet. A first attempt
# filtered on "does the line contain a run of three letters", which is the kind
# of rule that looks reasonable and keeps `Oey` and `yeevil` while being unable
# to say why.
OCR_MIN_CONFIDENCE = 70.0


def _confident_lines(img, config: str) -> List[str]:
    """Words tesseract is sure of, reassembled into the lines it found them on."""
    data = pytesseract.image_to_data(
        img, lang="eng+rus", config=config, output_type=pytesseract.Output.DICT)
    lines: dict = {}
    for i, word in enumerate(data.get("text", [])):
        word = (word or "").strip()
        if not word:
            continue
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1.0
        if conf < OCR_MIN_CONFIDENCE:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(word)
    return [" ".join(w) for w in lines.values()]


def _places_in(attrs: dict, lang: str = "en") -> dict:
    """Every place field, resolved for this reader.

    Returned BESIDE `attrs` rather than folded into it, so what is stored
    stays visibly a key: the day somebody sends `attrs` back with a resolved
    label in it, the write path refuses it and the reason is obvious.
    """
    out = {}
    for f in profiles.get(settings.PROFILE).fields:
        if f.kind != "place":
            continue
        key = attrs.get(f.key)
        if not key:
            continue
        got = places.resolve(str(key), lang)
        if got:
            out[f.key] = got
    return out


def _attrs_of(row) -> dict:
    """The profile's fields for one row, as a map.

    Returned on every serialisation rather than only where a profile has
    fields: a client that has to ask "does this deployment have attrs?" before
    reading them is a client with two code paths, and the memes profile simply
    gets an empty map.
    """
    if not getattr(row, "attrs", None):
        return {}
    try:
        got = json.loads(row.attrs)
        return got if isinstance(got, dict) else {}
    except (ValueError, TypeError):
        # A row somebody edited by hand. Not worth failing a page over.
        return {}


def _adds_nothing(ocr: str, caption: str) -> bool:
    """Is tesseract's reading just the caption again?

    A meme whose caption is also burnt into the picture - which is most of a
    Telegram channel - reads back through OCR as a near-copy of the caption.
    Storing both prints the same sentence twice in the one text box the app
    has, which looks like a bug in the box rather than a property of the meme.

    Compared on letters and digits only, folded: tesseract disagrees with a
    human about punctuation, spacing and case on almost every line, and none
    of those disagreements mean it found anything new. The test is containment
    rather than equality, because OCR routinely drops a character or two.
    """
    def fold(t: str) -> str:
        return "".join(c.lower() for c in t if c.isalnum())

    a, b = fold(ocr), fold(caption)
    if not a:
        return True
    return a in b or b in a


def extract_text_from_image(file_path: str) -> Optional[str]:
    """Read the text in a meme - which is SPARSE TEXT, not a page.

    Tesseract's default page-segmentation mode assumes a document, and a meme
    is a picture with two or three lines of text at different sizes sitting on
    top of it. Measured on meme 706, which has a large heading and a small
    punchline: the default found only `Точно не это` (12 characters), and
    **PSM 11, sparse text, found the heading as well** - `Что делает нас
    людьми?`, which is the half somebody would actually search for.

    So both are run and their confident lines are unioned. Both, not just
    sparse: PSM 11 is better at scattered text and worse at a solid block, and
    a meme that is mostly a paragraph reads better under the default. Two
    passes double the OCR cost of an upload, which is ~0.6s an image and
    already threadpooled off the event loop.

    The union is filtered by tesseract's own per-word confidence rather than by
    a guess about what a word looks like - see `OCR_MIN_CONFIDENCE`.

    "" is a picture without words; None is one that could not be read.
    """
    try:
        if settings.TESSERACT_CMD:
            pytesseract.pytesseract.tesseract_cmd = settings.TESSERACT_CMD

        with Image.open(file_path) as img:
            seen, out, failed = set(), [], 0
            for config in ("", "--psm 11"):
                try:
                    found = _confident_lines(img, config)
                except Exception as e:  # one mode failing must not lose the other
                    log.warning("ocr_mode_failed",
                                extra={"error": str(e), "config": config or "default"})
                    failed += 1
                    continue
                for line in found:
                    key = line.casefold()
                    if key not in seen:
                        seen.add(key)
                        out.append(line)
            return None if failed == 2 else "\n".join(out).strip()
    except Exception as e:
        log.warning("ocr_failed", extra={"error": str(e), "file_path": file_path})
        return None


def _read_words(file_path: str, model: str) -> Optional[str]:
    """The OCR reader HMC chose, by model id (`ai/ocr`). Tesseract is
    `extract_text_from_image` exactly as before; `ppocrv5-eslav` is RapidOCR on
    local files (`app/ppocr.py`). Looked up through the module global so the
    tests that replace `extract_text_from_image` still reach every upload."""
    if model == "ppocrv5-eslav":
        from app import ppocr
        return ppocr.read(file_path)
    return extract_text_from_image(file_path)


def compute_pixel_hash(file_path: str) -> Optional[str]:
    """SHA256 of the DECODED pixels - the same picture whatever the container.

    The file hash beside it answers "are these the same bytes"; this answers
    "are these the same picture". Measured on the live archive: 706 memes, 706
    distinct file hashes, **145 distinct pixel hashes** - the same library
    imported nine times over, each copy differing by four or five bytes of
    metadata, which a file hash cannot see and which therefore re-imported the
    whole thing every time.

    Converted to RGB first so that a palette PNG and its RGB re-save hash the
    same. It does NOT catch a lossy re-encode at a different quality - those
    are genuinely different pixels - which is why the dedupe pass reports those
    for a person to look at rather than merging them.
    """
    try:
        with Image.open(file_path) as img:
            return hashlib.sha256(img.convert("RGB").tobytes()).hexdigest()
    except Exception as e:
        log.warning("pixel_hash_failed", extra={"error": str(e), "file_path": file_path})
        return None


def create_thumbnail(file_path: str, thumbnail_path: str, size: tuple = (200, 200),
                     fmt: Optional[str] = None):
    """Create thumbnail for the meme.

    `fmt` is stated only where the path cannot say it. Pillow picks its encoder
    from the suffix, which is right for an image (a PNG thumbnail keeps its
    transparency) and impossible for a video, whose thumbnail path ends `.mp4`
    - there is no encoder of that name, so the save raised and every video
    silently had no thumbnail. JPEG cannot hold an alpha channel either, so a
    forced format converts first.

    `exif_transpose` before the resize, as `transcode_to_jpeg` and
    `renditions.build` do: the save drops the orientation tag, so a phone
    photo stored as landscape pixels plus "rotate 90" became a sideways
    thumbnail in every client (hmedia#182, ids 641 and 657 on hmfoto). A
    video still has no tag; ffmpeg has already applied the rotation.
    """
    from PIL import ImageOps

    try:
        with Image.open(file_path) as img:
            img = ImageOps.exif_transpose(img)
            img.thumbnail(size)
            if fmt:
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                img.save(thumbnail_path, format=fmt, quality=85)
            else:
                img.save(thumbnail_path)
    except Exception as e:
        log.warning("thumbnail_creation_failed", extra={"error": str(e), "file_path": file_path})


def thumb_media_type(meme) -> str:
    """What a thumbnail is served as.

    Not `meme.mime_type`, which is what the route used to send: a video meme's
    thumbnail is a JPEG, and answering `video/mp4` for it means the browser
    refuses to draw the one picture standing in for the clip.
    """
    return "image/jpeg" if media.is_video(meme) else (meme.mime_type or "image/jpeg")


def _is_animated(content: bytes) -> bool:
    """More than one frame? Used only to pick a size ceiling."""
    try:
        with Image.open(io.BytesIO(content)) as img:
            return bool(getattr(img, "is_animated", False))
    except Exception:
        return False


def _unlink_quietly(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _video_still(video_path: str) -> Optional[str]:
    """One representative frame of a video, as a JPEG on disk.

    Returns the path for the caller to consume and delete, or None if ffmpeg
    could not read the file - which is how a rejected upload is told from a
    stored one, since ffprobe is the only thing here that can say whether these
    bytes really are a video.
    """
    fd, path = tempfile.mkstemp(prefix="hmedia-still-", suffix=".jpg")
    os.close(fd)
    if media.still(video_path, path):
        return path
    _unlink_quietly(path)
    return None


class UploadRejected(Exception):
    """The file cannot be stored. Carries the reason a client should be told."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class _Upload:
    """The two fields `_store_upload` actually uses from an UploadFile.

    The archive importer has bytes and a name, not a multipart part - and
    giving it its own copy of the store-and-index logic is exactly the drift
    that put a second, silently different upload path in this app once
    already (a batch route that quietly dropped one of its form fields). One
    definition, two callers.
    """

    def __init__(self, filename: str, content: bytes, content_type: str = None):
        self.filename = filename
        self._content = content
        self.content_type = content_type

    async def read(self) -> bytes:
        return self._content


class _OnDisk:
    """A VIDEO that is already a file, hashed while it was written (HMC#259).

    HMC's ingest delivers phone videos of hundreds of megabytes over the LAN.
    Read whole, as `_Upload` and an UploadFile are, each one was that size
    again in this process's memory while the pod is held to 3 GiB, so ingest
    could only ever take a clip, and declared a ceiling it did not keep. A
    video's bytes are only ever hashed, moved into the store and handed to
    ffmpeg by path, so for a video nothing needs them in memory: `_store_upload`
    takes the hash from here and MOVES the file into place. `limit` is the
    ceiling for the path that produced it (`settings.MAX_INGEST_VIDEO_SIZE`).
    A still is never one of these; it is read and checked as before.
    """

    def __init__(self, filename: str, path: str, size: int, sha256: str,
                 limit: int, content_type: str = None):
        self.filename = filename
        self.path = path
        self.size = size
        self.sha256 = sha256
        self.limit = limit
        self.content_type = content_type


def partial_date(year: Optional[int], month: Optional[int],
                 day: Optional[int]) -> Optional[datetime]:
    """A date somebody knows only part of.

    **You may give a PREFIX of (year, month, day) and nothing else.** Year
    alone is a year; year and month is a month; all three is a day. A month
    without a year is not a date - it is a fragment that cannot be placed on a
    timeline - and neither is a day without a month, so both are refused rather
    than being quietly filled in with the current year. Guessing there would
    put memes in whatever year the import happened to run, which is the exact
    failure the field exists to fix.

    Missing lower parts default to the FIRST: 2025 is 2025-01-01, and
    2025-06 is 2025-06-01. That is a real instant the timeline can sort, and
    it errs to the start of the period rather than the middle, so a meme never
    sorts ahead of something that certainly came before it.
    """
    if year is None:
        if month is not None or day is not None:
            raise UploadRejected("A month or a day needs a year with it.")
        return None
    if day is not None and month is None:
        raise UploadRejected("A day needs a month with it.")
    try:
        return datetime(year, month or 1, day or 1, tzinfo=timezone.utc)
    except ValueError as e:
        # 31 February, and anything else the calendar refuses.
        raise UploadRejected(f"That is not a date: {e}")


async def _enrich_existing(db, meme, *, caption, favorite, tg_chat_id,
                           tg_message_id, fallback_created_at,
                           found_created_at=None, found_place=None, found_point=None) -> None:
    """Fill in what an import knows about a meme the archive already has.

    Both duplicate branches return the row that was already there, which is
    the right answer to "store this file" and the wrong one to "import this
    channel": the picture may well have arrived months ago through the bot,
    and the export is carrying the reaction, the caption and the post date
    that the copy in the archive has never had. Without this, importing an
    export the archive already half-holds silently discards exactly the half
    that made the import worth doing - and re-running it changes nothing,
    because the second run finds the same duplicates.

    Every rule here is one-way, so running the import twice is the same as
    running it once:
      - a favourite is only ever switched ON. A reaction can be retracted;
        the family's judgement that a meme is good does not evaporate with it,
        and the heart in the app is the other source.
      - the Telegram coordinates are written only when absent, never moved.
      - the date is filled only when missing, so a date somebody has since
        corrected by hand is not walked back to the post date.
      - the caption is refused outright over `text_source == "human"`. That is
        the standing rule (models.py): a machine may write over a machine,
        nothing writes over a person.
      - `found_created_at` and `found_place` are what the NEW file's own EXIF
        said (6.42.0), and they fill the same two gaps on the same terms: the
        date only when NULL, the place only for a key the item lacks. A HEIC
        stored before 6.27.1 kept no EXIF (the transcode dropped it), so the
        copy in the archive is undated for good - and the same photo sent
        again now carries it, is recognised as a twin, and was thrown away
        together with the one thing the archive was missing.
    """
    changed = False

    if favorite and not meme.is_favorite:
        meme.is_favorite = True
        changed = True

    if tg_message_id and meme.tg_message_id is None:
        meme.tg_chat_id = tg_chat_id
        meme.tg_message_id = tg_message_id
        changed = True

    # The file's own date outranks the caller's guess, as at creation.
    if (found_created_at or fallback_created_at) and meme.file_created_at is None:
        meme.file_created_at = found_created_at or fallback_created_at
        changed = True

    if _fill_place(meme, found_place):
        changed = True
    if _fill_point(meme, found_point, found_place):
        changed = True

    caption_text = (caption or "").strip()
    if caption_text and meme.text_source != "human":
        existing = (meme.ocr_text or "").strip()
        if existing and not _adds_nothing(existing, caption_text):
            meme.ocr_text = f"{caption_text}\n\n{existing}"
        else:
            meme.ocr_text = caption_text
        meme.text_source = "human"
        changed = True

    if changed:
        await db.flush()


_HEAVY = None   # (loop, asyncio.Semaphore)


async def _store_upload(*args, **kwargs):
    """`_store_upload_unbounded`, at most `settings.UPLOAD_WORKERS` at a time.

    Each upload decodes a full-size picture (a 12-48 MP phone photo, HEIC
    transcoded to JPEG, verified, hashed, sized, embedded), a few hundred MB at
    its peak. Nothing bounded how many ran at once: when the phone, or HMC
    retrying after a restart, sent ten together, hmfoto reached its 3 GiB limit
    and the kernel killed it, five times on 2026-10-21 (HMC#259). Waiting here
    costs seconds; the kill cost every upload in flight.
    """
    import asyncio
    global _HEAVY
    loop = asyncio.get_running_loop()
    # One per loop: a semaphore binds to the loop it first waits on.
    if _HEAVY is None or _HEAVY[0] is not loop:
        _HEAVY = (loop, asyncio.Semaphore(max(1, settings.UPLOAD_WORKERS)))
    with readlater.uploading():
        async with _HEAVY[1]:
            try:
                return await _store_upload_unbounded(*args, **kwargs)
            finally:
                # The decode and embedding just freed hundreds of MB that
                # glibc would otherwise keep (app/allocator.py).
                await run_in_threadpool(allocator.trim)


async def _store_upload_unbounded(
    file,
    uploader_id: int,
    db: AsyncSession,
    fallback_created_at: Optional[datetime] = None,
    source: str = "upload",
    # WHERE IN TELEGRAM, when it came from there. A reaction update names a
    # message and nothing else, so without this pair there is no way back from
    # "message 4821 got a heart" to the picture.
    tg_chat_id: Optional[int] = None,
    tg_message_id: Optional[int] = None,
    # WHAT THE POSTER WROTE UNDER IT, where the source carried a caption.
    #
    # It goes into `ocr_text` rather than beside it, because that field is
    # deliberately the ONE answer to "what does this meme say" (see the column
    # comment in models.py) - a second box would be a second thing to fill, a
    # second thing to search and a second answer.
    caption: Optional[str] = None,
    # Already a favourite when it arrives. A Telegram export carries the
    # reactions a message collected, and those are unrecoverable by any other
    # route: the bot is only ever PUSHED a reaction update, and only for
    # messages posted while it was listening, so a reaction on an older post
    # is invisible for good unless an import carries it in.
    favorite: bool = False,
    # WHAT IT IS, in the poster's own words. A Telegram caption, or a message
    # that followed the picture into the channel - both are somebody saying
    # what the thing is, which is `description` and not `ocr_text`.
    description: Optional[str] = None,
    # THE SHELF A NEW ITEM GOES ON (6.44.0): a label from the profile, given
    # by HMC's routing as a hint (contract 1.48). Applied to a new item only;
    # the routing caller labels a duplicate itself, because it must report
    # whether that changed anything.
    label: Optional[str] = None,
) -> dict:
    """Validate, store and index one uploaded file.

    THE single definition of what uploading a meme does. The batch route used
    to carry a near-verbatim copy of the whole single-upload handler, and the
    two had already drifted - the batch copy never took one of the form fields
    the single route did, so what a person chose there was silently dropped.
    Two copies of a hundred lines is one copy plus a future bug.

    Returns {"duplicate": True, ...} for a content hash already held, and
    raises UploadRejected for anything the client got wrong.

    Takes `uploader_id`, not the User object: the batch caller rolls the session
    back between files, and a rollback EXPIRES every ORM instance attached to
    that session - including the `current_user` the auth dependency loaded
    through it. Reading `current_user.id` after one is a lazy refresh, which in
    an async handler is not a slow query but a MissingGreenlet exception.
    """
    # Stage timings. A slow upload used to be reportable only as "it hangs":
    # `upload_success` carried the outcome and nothing about where the time
    # went, so the first question of every upload complaint - is it the OCR,
    # the disk, or the database - could not be answered from the log of the
    # run that was slow. `_ms` reads the elapsed wall time at each stage.
    _t0 = time.monotonic()
    _stage = {}

    def _ms(name: str) -> None:
        nonlocal _t0
        now = time.monotonic()
        _stage[name] = round((now - _t0) * 1000, 1)
        _t0 = now

    file_ext = file.filename.split(".")[-1].lower() if file.filename and "." in file.filename else ""
    if file_ext not in settings.ALLOWED_EXTENSIONS:
        log.info("upload_rejected_ext", extra={"upload_filename": file.filename, "ext": file_ext})
        raise UploadRejected(
            f"File type not allowed. Allowed types: {', '.join(settings.ALLOWED_EXTENSIONS)}"
        )

    is_video = media.is_video_ext(file_ext)
    if is_video and not media.available():
        # Named, not "unsupported file type": an operator who has just been
        # told their video was rejected needs to know it is a missing package
        # and not the file.
        raise UploadRejected(media.unavailable_reason())

    on_disk = file if is_video and isinstance(file, _OnDisk) else None
    content = None if on_disk else await file.read()
    size = on_disk.size if on_disk else len(content)
    _ms("read")

    # A video, and an animated GIF, get the larger ceiling. They are the same
    # kind of thing in two containers, and 10 MB is a generous still picture
    # and a very short clip.
    limit = settings.MAX_VIDEO_SIZE if is_video else profiles.max_file_size(settings.PROFILE)
    if on_disk:
        limit = on_disk.limit
    if not is_video and size > profiles.max_file_size(settings.PROFILE):
        if file_ext == "gif" and await run_in_threadpool(_is_animated, content):
            limit = settings.MAX_VIDEO_SIZE
    if size > limit:
        raise UploadRejected(
            f"File too large. Maximum size: {limit / (1024 * 1024):.1f}MB"
        )

    # An extension is a claim, not evidence. verify() parses the header.
    #
    # IN THE THREADPOOL, like the OCR below. verify() decodes enough of the
    # file to be meaningful work, and it ran inline in an async handler - so
    # every upload blocked the event loop, and under concurrent uploads the
    # loop could not accept() fast enough and the listen backlog overflowed.
    # The client sees a CONNECTION ERROR, not an HTTP error, which is why it
    # showed up as a bare "Network error" with nothing in the server log: the
    # request never arrived. Measured before the fix: 100 concurrent uploads of
    # new files -> 29 succeeded, 71 refused.
    # A video cannot be verified in memory - ffprobe reads a path - so it is
    # checked once it is on disk, below, and the file is removed again if it
    # turns out not to be one. An image is checked here, before anything is
    # written.
    if not is_video:
        try:
            await run_in_threadpool(_verify_image, content)
        except Exception:
            if file_ext in TRANSCODE_TO_JPEG and not HEIF_SUPPORTED:
                raise UploadRejected(
                    "HEIC images need pillow-heif, which is not installed on this server"
                )
            log.info("upload_rejected_invalid_image",
                     extra={"upload_filename": file.filename, "user_id": uploader_id})
            raise UploadRejected("File is not a valid image")
    _ms("verify")

    # Transcode AFTER verifying and BEFORE hashing: the hash must describe what
    # is actually stored, or re-uploading the same photo produces a second
    # meme with a different hash and deduplication silently stops working.
    if file_ext in TRANSCODE_TO_JPEG:
        try:
            content = await run_in_threadpool(transcode_to_jpeg, content)
            file_ext = "jpg"
        except Exception as e:
            log.warning("transcode_failed",
                        extra={"upload_filename": file.filename, "error": str(e)})
            raise UploadRejected(f"Could not convert this image: {e}")

    content_hash = on_disk.sha256 if on_disk else compute_content_hash(content)
    _ms("hash")

    result = await db.execute(select(Meme).where(Meme.content_hash == content_hash))
    existing_meme = result.scalar_one_or_none()
    if existing_meme:
        await _enrich_existing(
            db, existing_meme, caption=caption, favorite=favorite,
            tg_chat_id=tg_chat_id, tg_message_id=tg_message_id,
            fallback_created_at=fallback_created_at)
        log.info("upload_duplicate", extra={
            "existing_meme_id": existing_meme.id,
            "upload_filename": file.filename,
            "user_id": uploader_id,
        })
        return {
            "id": existing_meme.id,
            "filename": existing_meme.filename,
            "duplicate": True,
            "message": "Meme already exists (duplicate detected)",
        }

    filename = safe_filename(file.filename, file_ext)
    # The store is sharded by content hash (app/storage.py); the hash is the
    # one computed for deduplication a few lines above, so the path is free.
    file_path = storage.stored_path(settings.UPLOAD_DIR, filename, content_hash)

    storage.ensure_parent(file_path)
    # Blocking disk I/O belongs off the loop for the same reason.
    if on_disk:
        # A move, not a copy: the spool is on the store's own filesystem
        # (`ingest` writes it under UPLOAD_DIR), so this is a rename.
        await run_in_threadpool(shutil.move, on_disk.path, file_path)
    else:
        await run_in_threadpool(_write_file, file_path, content)
    _ms("write")

    # ---- what the rest of the pipeline looks at -------------------------
    #
    # For an image, the file itself. For a VIDEO, one representative still
    # taken out of it - and that is the whole trick that makes a video a
    # first-class meme rather than a blob with a filename: the OCR, the CLIP
    # embedding, the dimensions and the thumbnail are all computed from the
    # still by exactly the code that already existed. Nothing downstream needs
    # to know it is looking at a video.
    analysis_path = file_path
    still_tmp = None
    duration_s = None
    video_at, video_where = None, None
    if is_video:
        still_tmp = await run_in_threadpool(_video_still, file_path)
        if still_tmp is None:
            # It was accepted as a video and is not one, or is one ffmpeg
            # cannot read. Take the file back off the disk: a stored row whose
            # bytes nothing can decode is a broken card in the grid forever.
            await run_in_threadpool(_unlink_quietly, file_path)
            log.info("upload_rejected_undecodable_video",
                     extra={"upload_filename": file.filename, "user_id": uploader_id})
            raise UploadRejected("This does not look like a video we can read")
        if file_ext == "3gp":
            from types import SimpleNamespace
            candidate = SimpleNamespace(filename=filename, content_hash=content_hash,
                                        mime_type="video/3gpp")
            if not await run_in_threadpool(renditions.ensure, candidate, "display"):
                _unlink_quietly(file_path)
                _unlink_quietly(still_tmp)
                raise UploadRejected("Could not create a playable MP4 from this 3GP")
        analysis_path = still_tmp
        # ffprobe has already been run to find the seek point, so the duration
        # is free here - and it was being discarded.
        _, _, duration = await run_in_threadpool(media.probe, file_path)
        if duration and duration > 0:
            duration_s = int(round(duration))
        # WHEN AND WHERE IT WAS FILMED, from the container's tags: the still
        # is a bare JPEG with no EXIF, so the EXIF read below finds nothing for
        # a video and every clip was filed under its upload day (6.42.0).
        video_at, video_where = await run_in_threadpool(media.capture_meta, file_path)
        _ms("still")

    # Also threadpooled: opening a JPEG to read its dimensions parses the
    # header, and this is the second of the two synchronous decodes that used
    # to sit in the event loop.
    width, height = await run_in_threadpool(_dimensions, analysis_path)
    _ms("dimensions")

    # THE SAME PICTURE, whatever the container. The file hash above already
    # said these are not the same bytes; this asks whether they are the same
    # image, which is the question a re-import actually poses.
    #
    # **NOT COMPUTED FOR A VIDEO, deliberately.** It would be the hash of the
    # still, and two different videos routinely share a frame - a title card, a
    # black opening, the same source clip cut two ways. A pixel hash is not a
    # hint here: `admin.py`'s dedupe MERGES on it and deletes the loser, so a
    # collision destroys a meme. NULL is already a documented normal state for
    # this column, and the file hash still catches the case that matters, which
    # is the same video uploaded twice.
    pixel_hash = (None if is_video
                  else await run_in_threadpool(compute_pixel_hash, analysis_path))
    _ms("pixel_hash")

    if pixel_hash:
        twin = (await db.execute(
            select(Meme).where(Meme.pixel_hash == pixel_hash).order_by(Meme.id)
        )).scalars().first()
        if twin is not None:
            # READ BEFORE THE FILE GOES: the new copy may carry what the
            # archived one lost (see `_enrich_existing`).
            found_at = await run_in_threadpool(get_exif_date, analysis_path)
            found_point = await run_in_threadpool(get_exif_gps, analysis_path)
            found_place = place_attrs(found_point, settings.PROFILE)
            # The bytes on disk were already written; take them back out rather
            # than leaving an orphan the sweep would report later.
            for directory in (settings.UPLOAD_DIR,):
                p = storage.stored_path(directory, filename, content_hash)
                if os.path.exists(p):
                    os.remove(p)
            await _enrich_existing(
                db, twin, caption=caption, favorite=favorite,
                tg_chat_id=tg_chat_id, tg_message_id=tg_message_id,
                fallback_created_at=fallback_created_at,
                found_created_at=found_at, found_place=found_place, found_point=found_point)
            log.info("upload_duplicate_pixels", extra={
                "existing_meme_id": twin.id,
                "upload_filename": file.filename,
                "user_id": uploader_id,
            })
            return {
                "id": twin.id,
                "filename": twin.filename,
                "duplicate": True,
                "message": "Meme already exists (same picture, different file)",
            }

    # EXIF and thumbnailing are synchronous CPU work. Run inline in an async
    # handler they stall the whole event loop for every other request.
    # WHEN THE PICTURE IS FROM, in order of how much the answer is worth.
    #
    # EXIF first, because a capture date is evidence about the picture itself.
    # `fallback_created_at` is what the CALLER knows and the file does not: the
    # date a zip entry carries, the year an operator picked for a batch, the
    # moment a Telegram message was posted. Memes mostly have no EXIF at all -
    # a screenshot never does, and Telegram strips it from every photo - so
    # without a fallback the whole archive dates from whenever it was imported,
    # which makes the timeline a record of the import rather than of the memes.
    # A VIDEO's evidence is its container tags (`media.capture_meta`), read
    # above: its still has no EXIF to read.
    file_created_at = (video_at if is_video
                       else await run_in_threadpool(get_exif_date, analysis_path)) \
        or fallback_created_at
    # ...AND WHERE IT IS FROM, from the same EXIF block, on the profiles that
    # have somewhere to put it (hmedia#80). Read off `analysis_path` like the
    # date: for a video that is the extracted still, which carries no EXIF, so
    # the clip's own container tags are used instead (`video_where`, through
    # the same `places.nearest`). `or {}` because a profile with no place
    # field returns an empty map and this must stay a dict.
    gps_point = video_where if is_video else await run_in_threadpool(get_exif_gps, analysis_path)
    gps_place = place_attrs(gps_point, settings.PROFILE) or {}
    _ms("exif")
    # The thumbnail is sharded on the SAME hash as its image, so a picture and
    # its thumbnail always land in the same-named subdirectory of the two
    # trees - which is what keeps "does this meme have a thumbnail" a question
    # you can answer by looking, rather than by querying.
    #
    # A VIDEO's thumbnail is a JPEG whatever the meme's own extension says, so
    # the format is stated rather than inferred from the path - Pillow picks
    # the encoder off the suffix, and there is no encoder called `.mp4`. The
    # serving route knows to answer image/jpeg for these (`thumb_media_type`).
    thumb_path = storage.stored_path(settings.THUMBNAIL_DIR, filename, content_hash)
    storage.ensure_parent(thumb_path)
    await run_in_threadpool(create_thumbnail, analysis_path, thumb_path,
                            (200, 200), "JPEG" if is_video else None)
    _ms("thumbnail")

    # What is IN the picture, as a vector (app/recognition.py). Threadpooled
    # like the OCR beside it, and MUST NOT be able to fail the upload: with no
    # models on the host this returns None and the meme is stored exactly as it
    # was before the feature existed. A picture nobody can search for is a far
    # smaller loss than a picture that would not upload.
    #
    # The model id is stored with the vector (`Meme.embedding_model`): the
    # active model can change at any moment, and a vector filed under whichever
    # id is active when it is WRITTEN, rather than when it was MADE, is the mix
    # this column exists to prevent. `recognition.embed` returns both together.
    embedding, embedding_model = None, None
    if profiles.runs("clip", settings.PROFILE):
        got = await run_in_threadpool(recognition.embed, analysis_path)
        if got is not None:
            embedding, embedding_model = got
        _ms("embedding")

    # The still has done its work. Dropped HERE, after the last thing that
    # reads it and before any path that can return early - the duplicate-pixel
    # branch above cannot fire for a video (its pixel_hash is None) and every
    # exit below this point is a return or a raise.
    if still_tmp:
        await run_in_threadpool(_unlink_quietly, still_tmp)

    # THE CAPTION IS THE TEXT UNTIL THE PICTURE IS READ. What is printed on it is
    # read after the answer (app/readlater.py) and goes under the caption, which
    # leads because somebody chose those words and a preview shows the first line.
    caption_text = (caption or "").strip() or None

    db_meme = Meme(
        filename=filename,
        original_filename=file.filename,
        file_size=on_disk.size if on_disk else len(content),
        # The stored type, not the uploaded one - a transcoded HEIC is served
        # as the JPEG it now is, and a browser told "image/heic" would refuse
        # to render bytes it could actually display.
        #
        # The stored type, and for a video the one a BROWSER will play: a .mov
        # off an iPhone is H.264 in a QuickTime box, which plays everywhere as
        # video/mp4 and nowhere as video/quicktime. `is_video` is read back off
        # this field later (`media.is_video`), so there is no second column
        # saying the same thing and no way for the two to disagree.
        mime_type=(media.mime_for(file_ext) if is_video
                   else "image/jpeg" if file_ext in ("jpg", "jpeg")
                   else file.content_type or f"image/{file_ext}"),
        width=width,
        height=height,
        content_hash=content_hash,
        pixel_hash=pixel_hash,
        source=source,
        tg_chat_id=tg_chat_id,
        tg_message_id=tg_message_id,
        is_favorite=favorite,
        duration_s=duration_s,
        ocr_text=caption_text,
        # A caption is a person's words, and no machine writer may touch them again.
        # That guard is the whole reason this column exists: `admin.py`'s
        # duplicate merge copies the loser's OCR onto the keeper, and without
        # it the poster's own caption would be replaced by tesseract's reading
        # of the same picture the first time anybody presses "find duplicates".
        text_source="human" if caption_text else None,
        embedding=embedding,
        embedding_model=embedding_model,
        description=(description if (description or "").strip() else None),
        label=label,
        file_created_at=file_created_at,
        # WHERE THE PHOTO WAS TAKEN, when EXIF said and the profile has a
        # place field. `json.dumps` rather than the dict, because `attrs` is a
        # TEXT column holding JSON - the same shape `attrs_mod.coerce` writes.
        # None, not "{}", where there is nothing: an empty map and "never
        # asked" read the same in the interface and differently in a query.
        attrs=(json.dumps(gps_place, ensure_ascii=False) if gps_place else None),
        # The point that place was snapped from (hmedia#276), only beside it.
        gps_lat=round(float(gps_point[0]), 6) if gps_place else None,
        gps_lon=round(float(gps_point[1]), 6) if gps_place else None,
        gps_place=next(iter(gps_place.values())) if gps_place else None,
        uploader_id=uploader_id,
    )
    db.add(db_meme)
    # The words and the scaled copies follow, once this is committed.
    readlater.mark(db, db_meme, caption_text)

    # THE GUARD BELONGS ON THIS FLUSH, and it was on the next one.
    #
    # This is the flush that INSERTs the row, so this is the one that can hit
    # `UNIQUE constraint failed: memes.content_hash` when two uploads of the
    # same bytes race - the dedup check above is a SELECT and the insert is
    # separate, so another request can commit the same hash in between. The
    # handler was written for exactly that and sat on a LATER flush, where the
    # row is already in and the constraint can no longer fire. So the case it
    # was written for went out as a 500 every time.
    #
    # It stayed hidden while uploads were a handful of files at a time. A
    # channel import is three workers over a dataset full of reposts, which
    # makes the race a certainty rather than a curiosity.
    #
    # The constraint stays: it is what makes the race safe to LOSE. Losing it
    # means the other request stored the file, which is the outcome the caller
    # asked for.
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        existing = (await db.execute(
            select(Meme).where(Meme.content_hash == content_hash))).scalar_one_or_none()
        if existing is None:
            raise
        log.info("upload_duplicate_race", extra={
            "existing_meme_id": existing.id, "upload_filename": file.filename,
            "user_id": uploader_id,
        })
        return {
            "id": existing.id,
            "filename": existing.filename,
            "duplicate": True,
            "message": "Meme already exists (duplicate detected)",
        }

    # The row itself is already in (guarded above); what can still fail on the
    # flush below is a link inserted alongside it. A lost race on a link is
    # not a duplicate meme and must NOT be reported as one: looking the
    # content hash up now would find the row THIS request just inserted and
    # answer "you already had this", about a meme nobody else has ever seen.
    our_id = db_meme.id
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        existing = (await db.execute(
            select(Meme).where(Meme.content_hash == content_hash))).scalar_one_or_none()
        if existing is None or existing.id == our_id:
            raise
        log.info("upload_duplicate_race", extra={
            "existing_meme_id": existing.id, "upload_filename": file.filename,
            "user_id": uploader_id,
        })
        return {
            "id": existing.id,
            "filename": existing.filename,
            "duplicate": True,
            "message": "Meme already exists (duplicate detected)",
        }

    await db.refresh(db_meme)
    # ONE ITEM FROM A LIVE PHOTO OR AN EDIT (hmedia#186, app/live.py): this
    # part pairs with whatever already arrived, in this transaction. Never
    # able to fail the upload: unpaired, it is simply an item of its own.
    try:
        paired = await live.pair(db, db_meme, storage.meme_file(db_meme, settings.UPLOAD_DIR))
        if paired:
            log.info("upload_paired", extra={"meme_id": db_meme.id, "paired": paired})
    except Exception as _e:                           # pragma: no cover - defensive
        log.warning("pairing_failed", extra={"meme_id": db_meme.id, "error": str(_e)})
    _ms("pair")
    # The routing feed (app/feed.py), in this transaction: rolled back with it.
    feed.added(db, db_meme, await db.get(User, uploader_id))

    # A new vector, so the cached matrix is stale.
    similarity.invalidate()
    # Recognised at import: the face pass looks at it now, in the background,
    # so the upload does not wait on a model (app/facescan.py).
    from app import facescan
    facescan.wake()
    # Counted HERE, in the one definition of what storing a meme is, rather
    # than at each of the four routes that call it - the batch upload, the
    # single upload, the meme editor and the Telegram plugin. A counter
    # incremented at call sites is one a fifth caller forgets.
    metrics.counters.record("added")
    _ms("index")

    log.info("upload_success", extra={
        "meme_id": db_meme.id, "saved_filename": filename, "file_size": db_meme.file_size,
        "user_id": uploader_id,
        "stage_ms": _stage, "total_ms": round(sum(_stage.values()), 1),
    })

    return {"id": db_meme.id, "filename": db_meme.filename, "duplicate": False}



# ---- visibility -----------------------------------------------------------
#
# ONE definition, used by every route that can reach a meme. Hiding something
# from the grid and leaving it readable at /api/memes/<id>/file is not hiding
# it - and there are six routes that can reach one (list, random, get, file,
# thumbnail, search), which is exactly the shape where a rule gets applied to
# four of them and quietly contradicted by the other two.
def check_label_filter(label: Optional[str]) -> Optional[str]:
    """A `label=` filter: empty is everything, a word not among the profile's
    labels is 400 rather than an empty list, so a typo is not read as "none"."""
    if not label:
        return None
    if label not in profiles.labels():
        raise HTTPException(400, f"label must be one of {', '.join(profiles.labels()) or 'none'}")
    return label


def visible_only(query, user: User):
    """Restrict a Meme query to what this reader may see. A companion (a Live
    Photo's motion, an edit's original; app/live.py) is never an item of its
    own, for an admin too: it is reached through its primary. An item in the bin
    (app/api/photo_sync.py) is nobody's until it is restored."""
    query = query.where(Meme.companion_of.is_(None), Meme.binned_at.is_(None))
    return query if user.is_admin else query.where(Meme.is_hidden == False)  # noqa: E712


def may_see(meme: Meme, user: User) -> bool:
    return bool(meme.companion_of is None and meme.binned_at is None
                and (user.is_admin or not meme.is_hidden))


async def remove_meme(db: AsyncSession, meme: Meme, user: User, *via) -> None:
    """Delete one item: its files, its feed event and its row, with its parts
    (a Live Photo's motion, an edit's original; app/live.py), because the
    person deleted what they saw, which was one item. A part removed alone
    (HMC's undo of that one upload) is detached from its primary first."""
    for part in await live.companions(db, meme):
        remove_files(part)
        feed.removed(db, part, user, *via)
        await db.delete(part)
    if meme.companion_of is not None:
        primary = await db.get(Meme, meme.companion_of)
        if primary is not None:
            if primary.motion_id == meme.id:
                primary.motion_id = None
            if primary.original_id == meme.id:
                primary.original_id = None
    remove_files(meme)
    feed.removed(db, meme, user, *via)
    await db.delete(meme)


def remove_files(meme: Meme) -> None:
    """Every file this item owns, from every tree, in ONE definition.

    There were two copies of this list - here and in `admin.py`'s bulk verb -
    and 4.7.0 added a third tree of derived files to neither of them, so every
    deleted picture left its scaled copies on disk: invisible, for ever, two
    files per item. `app/storage.py` exists because the same thing happened to
    the sharding rule at ten call sites, one of them outside `backend/`
    entirely.

    `storage.meme_file` rather than `stored_path`, so an item still sitting in
    the old flat layout is really deleted rather than leaving its bytes
    behind. Nothing here raises: an orphaned file is a smaller problem than a
    delete that stops half way and leaves a row with no picture.
    """
    for directory in (settings.UPLOAD_DIR, settings.THUMBNAIL_DIR):
        path = storage.meme_file(meme, directory)
        if os.path.exists(path):
            try:
                os.remove(path)
            except OSError as e:
                log.warning("file_unlink_failed",
                            extra={"path": path, "error": str(e)})
    corrections.discard(meme)
    renditions.remove(meme)


def may_delete(meme: Meme, user: User) -> bool:
    """An admin may delete anything; anybody else, only what they uploaded."""
    return bool(user.is_admin or meme.uploader_id == user.id)


def may_edit(meme: Meme, user: User) -> bool:
    """Correcting is open to anybody who can see it. Deleting is not.

    Deliberately wider than `may_delete`, and the reason has held since it
    existed: *a canon only its author can correct is a canon nobody corrects* -
    the person who knows the right words is usually not the person who uploaded
    the picture. The two verbs are not the same risk either: an edit is
    recorded, reversible and visible to everyone, and a bad one is fixed by the
    next reader. A deletion is none of those.

    It is `may_see`, not `True`: a hidden meme is out of the archive for
    everybody but an admin, and being able to retag something you cannot look
    at would be a way to find out it is there.
    """
    return may_see(meme, user)


@router.post("/", response_model=dict)
async def upload_meme(
    file: UploadFile = File(...),
    # WHEN THIS MEME IS FROM, as much of it as is known. A prefix of
    # (year, month, day) - see `partial_date`. All optional: left empty, the
    # file's own date is used, and a photo that records when it was taken
    # wins over this in any case.
    year: Optional[int] = Form(None, ge=1970, le=2100),
    month: Optional[int] = Form(None, ge=1, le=12),
    day: Optional[int] = Form(None, ge=1, le=31),
    # WHAT AN IMPORT KNOWS AND A FILE DOES NOT.
    #
    # A folder picked out of a Telegram export carries none of this in the
    # files themselves - the media is named `photo_5_0.jpg` and Telegram has
    # stripped the EXIF - so it is read out of the export's own HTML by the
    # browser and sent alongside each file.
    caption: Optional[str] = Form(None, max_length=4000),
    favorite: bool = Form(False),
    tg_chat_id: Optional[int] = Form(None),
    tg_message_id: Optional[int] = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """Upload a new meme"""
    log.info("upload_start", extra={
        "upload_filename": file.filename, "content_type": file.content_type,
        "user_id": current_user.id,
    })
    try:
        picked = partial_date(year, month, day)
        stored = await _store_upload(
            file, current_user.id, db,
            fallback_created_at=picked,
            # The SOURCE is decided here, from whether the caller named a
            # Telegram message - never taken from the client as a string. A
            # field that says where a meme came from is worth nothing if the
            # thing sending it picks the answer.
            source="telegram_export" if tg_message_id else "upload",
            tg_chat_id=tg_chat_id,
            tg_message_id=tg_message_id,
            caption=caption,
            favorite=favorite,
        )
    except UploadRejected as e:
        raise HTTPException(status_code=400, detail=e.detail)

    if stored["duplicate"]:
        return {
            "id": stored["id"],
            "filename": stored["filename"],
            "message": stored["message"],
            "duplicate": True,
        }
    return {
        "id": stored["id"],
        "filename": stored["filename"],
        "message": "Meme uploaded successfully",
    }


@router.post("/batch", response_model=dict)
async def upload_memes_batch(
    files: List[UploadFile] = File(...),
    # WHEN THIS MEME IS FROM, as much of it as is known. A prefix of
    # (year, month, day) - see `partial_date`. All optional: left empty, the
    # file's own date is used, and a photo that records when it was taken
    # wins over this in any case.
    year: Optional[int] = Form(None, ge=1970, le=2100),
    month: Optional[int] = Form(None, ge=1, le=12),
    day: Optional[int] = Form(None, ge=1, le=31),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """Upload multiple memes at once (up to 100).

    One file failing does not fail the batch - each result carries its own
    status - but a file that fails must not leave a half-written row behind for
    the files after it, so each is committed on its own.
    """
    if len(files) > 100:
        raise HTTPException(status_code=400, detail="Maximum 100 files per batch")

    # Read off the User BEFORE the loop. The first rollback expires it, and
    # every later `current_user.id` would then be a lazy load inside an async
    # handler - a MissingGreenlet, not a value. Found by the test for a batch
    # containing one bad file, which is the only path that rolls back.
    uploader_id = current_user.id

    # Validated ONCE, before the loop, and a bad date fails the whole request
    # rather than every file in it: "A day needs a month with it" told a
    # hundred times over is a hundred rows of the same sentence, and the fault
    # is in the form, not in any of the files.
    try:
        picked = partial_date(year, month, day)
    except UploadRejected as e:
        raise HTTPException(status_code=400, detail=e.detail)

    results = []
    for file in files:
        try:
            stored = await _store_upload(file, uploader_id, db,
                                         fallback_created_at=picked)
            await db.commit()
            results.append({
                "id": stored["id"],
                "filename": file.filename,
                "status": "duplicate" if stored["duplicate"] else "ok",
                **({"message": stored["message"]} if stored["duplicate"] else {}),
            })
        except UploadRejected as e:
            await db.rollback()
            results.append({"filename": file.filename, "error": e.detail})
        except Exception as e:
            await db.rollback()
            log.warning("batch_upload_item_failed",
                        extra={"upload_filename": file.filename, "error": str(e)})
            results.append({"filename": file.filename, "error": str(e)})

    ok_count = sum(1 for r in results if r.get("status") in ("ok", "duplicate"))
    err_count = len(results) - ok_count

    log.info("batch_upload", extra={
        "user_id": uploader_id, "total": len(files),
        "ok": ok_count, "errors": err_count,
    })

    return {"results": results, "ok": ok_count, "errors": err_count}


CURSOR_PREFIX = "v1:"


def encode_cursor(meme_id: int) -> str:
    """An opaque handle for "carry on after this row".

    Versioned, so that a cursor which later needs to carry more than an id can
    be told from one that does not, instead of being misread; base64 so that
    nothing about it invites hand-editing it into a page number.
    """
    raw = f"{CURSOR_PREFIX}{meme_id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> int:
    pad = "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(cursor + pad).decode()
        if not raw.startswith(CURSOR_PREFIX):
            raise ValueError("wrong version")
        return int(raw[len(CURSOR_PREFIX):])
    except Exception:
        # 400, not a silent restart from the top: a cursor the server cannot
        # read means the client and the server disagree about the list, and
        # quietly serving page 1 again is an infinite scroll that never ends.
        raise HTTPException(status_code=400, detail="Invalid cursor")


TAKEN_CURSOR_PREFIX = "t1:"


def encode_taken_cursor(taken: Optional[str], meme_id: int) -> str:
    """The cursor of a `sort_by=taken` page: the last row's TAKEN and its id.

    TAKEN AS THE RAW STRING SQLite returned for that row, never a datetime
    that was parsed and printed again: see the `list_memes` docstring, where
    the same value bound back in another spelling compares wrong. JSON inside
    the base64 so a stamp can never collide with the separator.
    """
    raw = (TAKEN_CURSOR_PREFIX + json.dumps([taken, meme_id])).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_taken_cursor(cursor: str) -> tuple:
    pad = "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(cursor + pad).decode()
        if not raw.startswith(TAKEN_CURSOR_PREFIX):
            raise ValueError("wrong kind")
        taken, meme_id = json.loads(raw[len(TAKEN_CURSOR_PREFIX):])
        if not isinstance(taken, str) or not isinstance(meme_id, int):
            raise ValueError("wrong shape")
        return taken, meme_id
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid cursor")


# TAKEN as TEXT, for the keyset. The column type of the coalesce is DateTime,
# which would parse the string SQLite returns and bind a string back through a
# datetime processor - the very round trip that changes the spelling.
TAKEN_TEXT = type_coerce(TAKEN, String)


@router.get("/")
async def list_memes(
    skip: int = Query(0, ge=0),
    cursor: Optional[str] = Query(None, max_length=200),
    limit: int = Query(20, ge=1, le=100),
    # `taken` is WHEN THE PICTURE IS FROM, which is what a person means by
    # "when" and what the day and month views group on: the EXIF or post date
    # where there is one, and the upload date where there is not. Never NULL,
    # which is the property grouping needs - a list ordered by one date and
    # grouped by another repeats the same day every few cards.
    sort_by: str = Query("uploaded_at",
                         pattern="^(uploaded_at|file_created_at|taken)$"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    # The heart in the timeline bar. A tri-state on purpose: absent means
    # "everything", which is not the same question as "the ones nobody liked".
    favorite: Optional[bool] = Query(None),
    # The RU/EN button (hmedia#132): absent is Ru/En, everything.
    lang: Optional[str] = Query(None, pattern="^(ru|en)$"),
    # The Art and Food buttons (6.44.0): one label, or everything.
    label: Optional[str] = Query(None, max_length=16),
    # A WINDOW ON THE SAME TIMELINE, for the scrubber: it does not scroll a
    # list it has not loaded, it restarts the list at a month. Dates, not
    # timestamps - `2026-09` or `2026-09-11` - because that is what a strip of
    # month labels has to give.
    since: Optional[str] = Query(None, max_length=10),
    until: Optional[str] = Query(None, max_length=10),
    # AN ALBUM, in its own order (hmedia#233 step B). The other filters do not
    # apply to it: an album is shown whole, and a chapter heading counts on
    # the photos before it. Pages by offset; each photo carries `chapter`.
    collection: Optional[str] = Query(None, max_length=20),
    # ONE PERSON'S photos (docs/architecture.md): the People menu opens the
    # timeline filtered to them, with its dates and headings, not a new screen.
    person: Optional[int] = Query(None, ge=1),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_reader)
):
    """A page of the timeline, by cursor where it can be and by offset where it cannot.

    OFFSET reaches row 40,000 by reading and discarding the first 40,000, so
    page 1,000 costs a thousand times page 1. It degrades so smoothly that
    nobody reports it - they just stop scrolling. (hmedia#17, docs/operations.md, "Scaling".)

    **The keyset predicate is on `id` alone, and that is not a shortcut.** The
    obvious form - `(uploaded_at, id) < (:ts, :id)` - is broken here, measurably:
    SQLite stores what `server_default=func.now()` writes as
    `2026-08-30 16:34:36` and SQLAlchemy binds a Python datetime back as
    `2026-08-30 16:34:36.000000`, which compares as the LARGER string. So the
    cursor row satisfies `uploaded_at < :ts` and is returned again at the top of
    every page, while `uploaded_at = :ts` never matches and the id tie-breaker
    is dead code. Live data: 705 rows, none with fractional seconds, 252 tied
    timestamps - so the ties are not hypothetical either.

    `id` is safe instead because `uploaded_at` is server-generated and never
    written by hand, so it rises with the autoincrement id: ordering by
    `uploaded_at DESC, id DESC` and walking by `id` select the same rows in the
    same order. Measured on live data: 0 inversions. `test_pagination.py`
    asserts the two traversals agree, which is what would catch it if that ever
    stopped being true.

    **`sort_by=taken` has a keyset of its own (6.42.0), on (TAKEN, id)** -
    the timeline's sort, in both directions, grouped or not. The pitfall above
    is the reason the cursor carries TAKEN as the RAW STRING SQLite returned
    for the row (selected beside it as TEXT) and the predicate binds it as a
    STRING: `TAKEN < :t OR (TAKEN = :t AND id < :id)`, mirrored for `asc`. A
    row with no `file_created_at` has TAKEN = its upload stamp, so it sorts
    where it was uploaded. Everything compares as text, in the one spelling the
    database itself wrote, which is also the spelling ORDER BY sorts by - the
    cursor and the order cannot disagree. An id cursor sent here, or this one
    to `uploaded_at`, is 400. `skip` still works for a caller that sends it
    and no cursor.

    `file_created_at` is EXIF and therefore both nullable and in no relation to
    insertion order, so a cursor cannot be offered for it: that sort keeps
    OFFSET and returns `next_cursor: null`.
    """
    chapter_of: dict[int, Optional[str]] = {}
    if collection is not None:
        from app.api import collections
        page = (await collections.web_order(db, current_user, collection))[skip:skip + limit]
        chapter_of = dict(page)
        rows = {m.id: m for m in (await db.execute(
            select(Meme).where(Meme.id.in_(list(chapter_of))))).scalars()}
        memes = [rows[i] for i, _ in page if i in rows]
        next_cursor = None
    else:
        memes, next_cursor = await _timeline_page(
            db, current_user, skip, cursor, limit, sort_by, order, favorite, lang, since, until,
            person, label=check_label_filter(label))

    return {"next_cursor": next_cursor, "memes": [
        {
            "id": meme.id,
            "filename": meme.filename,
            "original_filename": meme.original_filename,
            "file_size": meme.file_size,
            "mime_type": meme.mime_type,
            # Which picture the thumbnail and views show: their URLs carry it, being immutable (hmedia#289).
            "corrected": meme.corrected_hash[:12] if meme.corrected_hash else None,
            "width": meme.width,
            "height": meme.height,
            "ocr_text": meme.ocr_text[:100] + "..." if meme.ocr_text and len(meme.ocr_text) > 100 else meme.ocr_text,
            "description": meme.description,
            "file_created_at": meme.file_created_at.isoformat() if meme.file_created_at else None,
            "uploaded_at": meme.uploaded_at.isoformat(),
            "uploader_id": meme.uploader_id,
            "is_hidden": bool(meme.is_hidden),
            "source": meme.source,
            # So the card knows to draw a <video> rather than an <img>.
            # Derived from mime_type, never stored twice (media.is_video).
            "is_video": media.is_video(meme),
            "duration_s": meme.duration_s,
        # Its parts (app/live.py): the LIVE mark and the "Original" link.
        "motion_id": meme.motion_id,
        "original_id": meme.original_id,
            "is_favorite": bool(meme.is_favorite),
            "label": meme.label,
            "attrs": _attrs_of(meme),
            "places": _places_in(_attrs_of(meme)),
            # So the card can draw a delete button without a second
            # request, and without the client deciding the rule itself.
            "can_delete": may_delete(meme, current_user),
            # The album chapter that starts at this photo; null elsewhere.
            "chapter": chapter_of.get(meme.id),
        }
        for meme in memes
    ]}


async def _timeline_page(db, current_user, skip, cursor, limit, sort_by, order,
                         favorite, lang, since, until, person=None, label=None):
    """The rows of one timeline page and the next cursor (`list_memes`)."""
    query = select(Meme)

    if person is not None:
        query = query.where(Meme.id.in_(
            select(meme_person.c.meme_id).where(meme_person.c.person_id == person)))

    if favorite is not None:
        query = query.where(Meme.is_favorite == favorite)
    if label:
        query = query.where(Meme.label == label)
    if text_lang.where(lang) is not None:
        query = query.where(text_lang.where(lang))

    if since or until:
        # Text comparison on an ISO column: SQLite stores these as strings
        # that sort correctly, and a `strftime()` over the column could not
        # use the index.
        if since:
            query = query.where(TAKEN >= since)
        if until:
            # INCLUSIVE of the whole named day or month: `until=2026-09` has
            # to include `2026-09-30 23:59`, so the bound is the next
            # character rather than the string itself. `~` sorts after every
            # digit and every dash in ASCII, which is what makes this exact
            # without having to know whether the caller named a day or a month.
            query = query.where(TAKEN <= until + "~")

    query = visible_only(query, current_user)

    # Sorting. The id is always the last term, so the order is total: without
    # it a tied timestamp can be returned in either order by two queries, and
    # a row then appears on two pages or on none.
    sort_column = TAKEN if sort_by == "taken" else getattr(Meme, sort_by)
    if order == "desc":
        query = query.order_by(sort_column.desc(), Meme.id.desc())
    else:
        query = query.order_by(sort_column.asc(), Meme.id.asc())

    keyset = sort_by == "uploaded_at" and not (since or until)
    by_taken = sort_by == "taken"
    if by_taken:
        # TAKEN beside the row, as the text SQLite hands back (see
        # `encode_taken_cursor`). The window above is a filter and composes.
        query = query.add_columns(TAKEN_TEXT.label("taken_text"))
    if cursor is not None:
        if by_taken:
            t, last_id = decode_taken_cursor(cursor)
            if order == "desc":
                query = query.where(or_(TAKEN_TEXT < t,
                                        (TAKEN_TEXT == t) & (Meme.id < last_id)))
            else:
                query = query.where(or_(TAKEN_TEXT > t,
                                        (TAKEN_TEXT == t) & (Meme.id > last_id)))
        else:
            if not keyset:
                raise HTTPException(
                    status_code=400,
                    detail="cursor is only available with sort_by=uploaded_at or taken")
            last_id = decode_cursor(cursor)
            query = query.where(Meme.id < last_id if order == "desc"
                                else Meme.id > last_id)
    else:
        query = query.offset(skip)

    query = query.limit(limit)

    result = await db.execute(query)
    if by_taken:
        got = result.all()
        memes = [row[0] for row in got]
        # A full page might be the last one; see below.
        next_cursor = (encode_taken_cursor(got[-1][1], memes[-1].id)
                       if got and len(got) == limit else None)
        return memes, next_cursor
    memes = result.scalars().all()

    # A full page might be the last one; the client then makes one more request
    # and is told so. Cheaper than the alternative, which is asking for
    # `limit + 1` rows on every page to find out.
    next_cursor = (encode_cursor(memes[-1].id)
                   if keyset and memes and len(memes) == limit else None)
    return memes, next_cursor


@router.get("/needs-text")
async def memes_needing_text(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_reader),
):
    """One meme with nothing readable on it, and how many are left.

    OCR finds nothing on a large share of a real archive - a photo, a
    wordless reaction image, a screenshot of a screenshot. **Those are
    invisible to text search forever unless somebody types something**, and
    since 2.4.0 somebody can.

    ONE AT A TIME, not a grid. The job is unbounded and nobody finishes it in
    a sitting; a screen showing one picture and a box is a two-minute habit,
    while a wall of two hundred is a chore you close.

    **`text_source` is the marker, not `ocr_text` being empty.** A meme somebody
    has looked at and decided has no words is DONE - it must not come back
    tomorrow - and after an edit its `text_source` is `human` whether they
    typed anything or not (`edit_meme` marks it on save either way, which is
    exactly the case this relies on). So "needs text" is: no words, and nobody
    has said so.

    Oldest first, so the queue is stable: newest-first would put a fresh upload
    in front of somebody working through the backlog every time one arrived.
    """
    base = (visible_only(select(Meme), current_user)
            .where(or_(Meme.ocr_text.is_(None), Meme.ocr_text == ""))
            .where(or_(Meme.text_source.is_(None), Meme.text_source != "human")))

    remaining = (await db.execute(
        select(func.count()).select_from(base.subquery()))).scalar() or 0

    meme = (await db.execute(
        base.order_by(Meme.id).limit(1)
    )).scalars().first()

    return {
        "remaining": remaining,
        "meme": None if meme is None else {
            "id": meme.id,
            "original_filename": meme.original_filename,
            "mime_type": meme.mime_type,
            "is_video": media.is_video(meme),
            "duration_s": meme.duration_s,
        # Its parts (app/live.py): the LIVE mark and the "Original" link.
        "motion_id": meme.motion_id,
        "original_id": meme.original_id,
            "width": meme.width,
            "height": meme.height,
            "uploaded_at": meme.uploaded_at.isoformat() if meme.uploaded_at else None,
            "file_created_at": (meme.file_created_at.isoformat()
                                if meme.file_created_at else None),
            "can_edit": may_edit(meme, current_user),
            # Describe shows the heart and the Art/Food shelf (8.03.0): their state.
            "is_favorite": bool(meme.is_favorite),
            "label": meme.label,
        },
    }


@router.get("/histogram")
async def meme_histogram(
    by: str = Query("month", pattern="^(day|month)$"),
    favorite: Optional[bool] = Query(None),
    lang: Optional[str] = Query(None, pattern="^(ru|en)$"),
    label: Optional[str] = Query(None, max_length=16),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_reader),
):
    """How many items fall in each day or month, oldest last.

    TWO FEATURES READ THIS and they need the same numbers, which is why it is
    one route. The day and month views draw a heading per group and want the
    count in it; the scrubber on the right edge lays its labels out in
    proportion to where the archive actually is, so that dragging through
    three years of nothing does not take three years of thumb.

    **It is built from the data and never from a range.** A strip generated by
    walking every month between the first and the last would offer months the
    archive has nothing in, and a reader who drags onto one gets an empty
    screen and no way to tell whether that is the archive or a bug. Grouping
    over the rows can only produce periods that exist.

    Grouped on `TAKEN`, like the list it labels. If this used
    `file_created_at` alone, every undated item would fall out of the strip
    while still appearing in the timeline, and the two would disagree about
    how much archive there is.

    The filters that change WHICH items are on the timeline are accepted here
    too, and for the same reason: a strip counting the whole archive over a
    timeline showing only favourites is a scrubber that lies about where
    things are.
    `year` is deliberately absent - it selects a slice this strip is one way
    of choosing.
    """
    fmt = "%Y-%m-%d" if by == "day" else "%Y-%m"
    query = select(func.strftime(fmt, TAKEN).label("k"), func.count(Meme.id))
    if favorite is not None:
        query = query.where(Meme.is_favorite == favorite)
    if label := check_label_filter(label):
        query = query.where(Meme.label == label)
    if text_lang.where(lang) is not None:
        query = query.where(text_lang.where(lang))
    rows = (await db.execute(
        visible_only(query, current_user).group_by("k").order_by("k")
    )).all()
    buckets = [{"key": k, "count": n} for k, n in rows if k]
    return {
        "by": by,
        # Newest first, like the timeline itself. Done here rather than in the
        # SQL so the two orderings cannot drift apart in a later edit.
        "buckets": list(reversed(buckets)),
        "total": sum(b["count"] for b in buckets),
    }


@router.get("/random", response_model=dict)
async def get_random_meme(
    # The heart filter, same parameter and same meaning as the list's: absent
    # is "everything", true is "favourites only" (hmedia#126).
    favorite: Optional[bool] = Query(None),
    lang: Optional[str] = Query(None, pattern="^(ru|en)$"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_reader)
):
    """Get a random meme"""
    query = visible_only(select(Meme), current_user)
    if favorite is not None:
        query = query.where(Meme.is_favorite == favorite)
    if text_lang.where(lang) is not None:
        query = query.where(text_lang.where(lang))
    result = await db.execute(query.order_by(func.random()).limit(1))
    meme = result.scalar_one_or_none()
    
    if not meme:
        return {
            "id": None,
            "filename": None,
            "original_filename": None,
            "file_size": None,
            "mime_type": None,
            "width": None,
            "height": None,
            "ocr_text": None,
            "file_created_at": None,
            "uploaded_at": None,
            "uploader_id": None,
            "message": "No memes available. Upload some memes first!"
        }
    
    return {
        "id": meme.id,
        "filename": meme.filename,
        "original_filename": meme.original_filename,
        "file_size": meme.file_size,
        "mime_type": meme.mime_type,
        # Which picture the thumbnail and views show: their URLs carry it, being immutable (hmedia#289).
        "corrected": meme.corrected_hash[:12] if meme.corrected_hash else None,
        "width": meme.width,
        "height": meme.height,
        "ocr_text": meme.ocr_text,
        "description": meme.description,
        "file_created_at": meme.file_created_at.isoformat() if meme.file_created_at else None,
        "uploaded_at": meme.uploaded_at.isoformat(),
        "uploader_id": meme.uploader_id,
        "is_hidden": bool(meme.is_hidden),
        "source": meme.source,
        "is_video": media.is_video(meme),
        "duration_s": meme.duration_s,
        # Its parts (app/live.py): the LIVE mark and the "Original" link.
        "motion_id": meme.motion_id,
        "original_id": meme.original_id,
        "is_favorite": bool(meme.is_favorite),
        "label": meme.label,
        "attrs": _attrs_of(meme),
            "places": _places_in(_attrs_of(meme)),
        # So the card can draw a delete button without a second
        # request, and without the client deciding the rule itself.
        "can_delete": may_delete(meme, current_user),
    }


@router.get("/{meme_id}", response_model=dict)
async def get_meme(
    meme_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_reader)
):
    """Get meme by ID"""
    result = await db.execute(
        select(Meme)
        .options(selectinload(Meme.uploader))
        .where(Meme.id == meme_id)
    )
    meme = result.scalar_one_or_none()

    if not meme or not may_see(meme, current_user):
        raise HTTPException(status_code=404, detail="Meme not found")

    return {
        "id": meme.id,
        "filename": meme.filename,
        "original_filename": meme.original_filename,
        "file_size": meme.file_size,
        "mime_type": meme.mime_type,
        # Which picture the thumbnail and views show: their URLs carry it, being immutable (hmedia#289).
        "corrected": meme.corrected_hash[:12] if meme.corrected_hash else None,
        "width": meme.width,
        "height": meme.height,
        "ocr_text": meme.ocr_text,
        "description": meme.description,
        "file_created_at": meme.file_created_at.isoformat() if meme.file_created_at else None,
        "uploaded_at": meme.uploaded_at.isoformat(),
        "uploader_id": meme.uploader_id,
        "uploader": {"id": meme.uploader.id, "username": meme.uploader.username} if meme.uploader else None,
        "is_hidden": bool(meme.is_hidden),
        "source": meme.source,
        "is_video": media.is_video(meme),
        "duration_s": meme.duration_s,
        # Its parts (app/live.py): the LIVE mark and the "Original" link.
        "motion_id": meme.motion_id,
        "original_id": meme.original_id,
        "is_favorite": bool(meme.is_favorite),
        "label": meme.label,
        "attrs": _attrs_of(meme),
            "places": _places_in(_attrs_of(meme)),
        # Whether the words were read off the picture or written by a person.
        # The detail screen says which, because "the OCR is wrong" and "somebody
        # decided it says this" are different things to be looking at.
        "text_source": meme.text_source,
        "can_delete": may_delete(meme, current_user),
        # Same rule as can_delete: the server decides, and the button and the
        # route that refuses it are one rule.
        "can_edit": may_edit(meme, current_user),
    }


class MemeEdit(BaseModel):
    """What a person may write over. Every field is optional: absent means
    "leave it alone", which is what makes this safe to send from a form that
    only knows about half the record."""

    # The words on the meme. `""` CLEARS it - that is a real thing to want when
    # tesseract has produced a page of noise from a photo of a wall - and
    # is distinct from omitting the field entirely.
    ocr_text: Optional[str] = Field(default=None, max_length=20000)
    # What this IS, in somebody's words. Same `""` clears rule, and the same
    # reason for being separate from `ocr_text`: they answer different
    # questions (see `Meme.description`).
    description: Optional[str] = Field(default=None, max_length=20000)
    # The heart. Same flag the channel's reactions set - see Meme.is_favorite.
    is_favorite: Optional[bool] = None
    # THE SHELF (6.44.0, app/labels.py): one of the profile's labels; "" takes
    # it off. Absent leaves it alone.
    label: Optional[str] = Field(default=None, max_length=16)
    # THE PROFILE'S OWN FIELDS. A flat map of key to value; keys the profile
    # does not declare are DROPPED rather than stored, so `attrs` stays a typed
    # thing and not a bag anybody can put anything in. Absent means leave them
    # alone; a key present with "" clears that one field.
    attrs: Optional[dict] = None


@router.patch("/{meme_id}", response_model=dict)
async def edit_meme(
    meme_id: int,
    payload: MemeEdit,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Correct what the machines wrote.

    Until 2.4.0 a meme was **immutable**: there was no route of any kind that
    changed one after upload. Tesseract's reading of it was permanent, and a
    correction thought of later had nowhere to go.

    **The text field is the OCR field.** There is no separate description: see
    `Meme.ocr_text`. Writing to it marks the text `human`, and from then on no
    machine writer may replace it - the duplicate merge in `admin.py` is the
    one that would have.
    """
    meme = (await db.execute(
        select(Meme).where(Meme.id == meme_id)
    )).scalar_one_or_none()

    if not meme or not may_see(meme, current_user):
        raise HTTPException(status_code=404, detail="Meme not found")
    if not may_edit(meme, current_user):
        raise HTTPException(status_code=403, detail="Not allowed to edit this meme")

    changed = []

    if payload.ocr_text is not None:
        text = payload.ocr_text.strip()
        if (meme.ocr_text or "") != text:
            meme.ocr_text = text or None
            changed.append("ocr_text")
        # Marked human even when the text is UNCHANGED, because a person
        # reading it and pressing save is a statement that it is right - and
        # that is exactly the case the merge guard exists to protect. Somebody
        # who checks a caption against the picture and confirms it should not
        # lose it to tesseract later.
        if meme.text_source != "human":
            meme.text_source = "human"
            changed.append("text_source")

    if payload.description is not None:
        desc = payload.description.strip()
        if (meme.description or "") != desc:
            meme.description = desc or None
            changed.append("description")

    if payload.is_favorite is not None and bool(meme.is_favorite) != payload.is_favorite:
        meme.is_favorite = payload.is_favorite
        changed.append("is_favorite")

    reads = False
    if payload.label is not None:
        from app import labels
        try:
            wanted = labels.parse(payload.label)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if labels.apply(meme, wanted):
            changed.append("label")
            reads = await labels.queue_reads(db, [wanted], current_user.id)

    if payload.attrs is not None:
        # ONE definition of what a field is, shared with the bulk route. It
        # used to be written out here and nowhere else, which is how the same
        # rule ends up in two places disagreeing - see `app/attrs.py`.
        current, _refused = attrs_mod.coerce(
            attrs_mod.load(meme.attrs), payload.attrs, settings.PROFILE,
            context={"meme_id": meme.id})
        after = attrs_mod.dump(current)
        if after != meme.attrs:
            before, meme.attrs = meme.attrs, after
            from app import metadata
            metadata.mark_by_hand(meme, attrs_before=before)
            changed.append("attrs")

    await db.commit()
    if reads:
        from app import jobs
        jobs.wake()
    await db.refresh(meme)
    result = (await db.execute(
        select(Meme)
        .options(selectinload(Meme.uploader))
        .where(Meme.id == meme_id)
    )).scalar_one()

    if changed:
        metrics.counters.record("edited")
    log.info("meme_edited", extra={
        "meme_id": meme_id, "user_id": current_user.id, "changed": changed,
    })

    return {
        "id": result.id,
        "ocr_text": result.ocr_text,
        "description": result.description,
        "text_source": result.text_source,
        "is_favorite": bool(result.is_favorite),
        "label": result.label,
        "attrs": _attrs_of(result),
        "places": _places_in(_attrs_of(result)),
        "changed": changed,
    }


@router.get("/{meme_id}/file")
async def get_meme_file(
    meme_id: int,
    original: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_reader)
):
    """Serve the stored image.

    This used to be unauthenticated ("public endpoint for serving images"), so
    the entire library could be read by anyone who could reach the port simply
    by walking meme ids. Every other route on the app authenticates; an <img>
    tag sends cookies and headers like any other request, so there is nothing
    about serving an image that needs the exemption.
    """
    result = await db.execute(select(Meme).where(Meme.id == meme_id))
    meme = result.scalar_one_or_none()

    # 404, not 403: a 403 confirms the id exists and that something is being
    # kept from this reader, which is the fact hiding is about.
    if not meme or not may_see(meme, current_user):
        raise HTTPException(status_code=404, detail="Meme not found")

    file_path = storage.meme_file(meme, settings.UPLOAD_DIR)

    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="Meme file not found")
    
    if renditions.legacy_video(meme) and not original:
        playable = await run_in_threadpool(renditions.ensure, meme, "display")
        if not playable:
            raise HTTPException(503, "Playable video is temporarily unavailable")
        return FileResponse(path=playable, media_type="video/mp4",
                            headers={"Cache-Control": "private, max-age=31536000, immutable"})
    return FileResponse(
        path=file_path,
        media_type=meme.mime_type,
        filename=meme.original_filename,
        headers={"Cache-Control": "private, max-age=31536000, immutable"}
    )


async def _part_file(db: AsyncSession, meme_id: int, user: User, role: str) -> FileResponse:
    """A part of an item (app/live.py), under the ITEM's read check: a
    companion has no route of its own (may_see refuses it by id)."""
    meme = (await db.execute(select(Meme).where(Meme.id == meme_id))).scalar_one_or_none()
    if not meme or not may_see(meme, user):
        raise HTTPException(status_code=404, detail="Meme not found")
    part_id = meme.motion_id if role == live.MOTION else meme.original_id
    part = await db.get(Meme, part_id) if part_id else None
    path = storage.meme_file(part, settings.UPLOAD_DIR) if part else None
    if part is None or part.companion_of != meme.id or not os.path.exists(path):
        raise HTTPException(status_code=404, detail="No such part")
    # FileResponse answers Range: the motion plays in a <video> and in AVPlayer.
    return FileResponse(path=path, media_type=part.mime_type, filename=part.original_filename,
                        headers={"Cache-Control": "private, max-age=31536000, immutable"})


@router.get("/{meme_id}/motion")
async def get_meme_motion(meme_id: int, db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(get_reader)):
    """A Live Photo's motion (hmedia#186): 2-3 s, played muted on long-press or hover."""
    return await _part_file(db, meme_id, current_user, live.MOTION)


@router.get("/{meme_id}/original")
async def get_meme_original(meme_id: int, db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(get_reader)):
    """An edit's original (hmedia#186): the file before Photos rendered the edit."""
    return await _part_file(db, meme_id, current_user, live.ORIGINAL)


@router.get("/{meme_id}/view")
async def get_meme_view(
    meme_id: int,
    size: str = Query("card", max_length=16),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_reader)
):
    """A scaled copy for showing - or the original, where scaling is pointless.

    ONE ROUTE, TWO OUTCOMES, AND NEITHER IS A 404. A picture that is present
    must never answer "not found" because a derived copy is missing: below the
    size floor, for a video, or when the source cannot be read, this serves
    the original exactly as `/file` does. That is what lets the client ask for
    a rendition unconditionally and never carry a fallback of its own -
    `onerror` fallbacks are how an app ends up requesting every picture twice.

    Generated ON DEMAND and kept. The nightly warmer does the archive in the
    background (`app/warm.py`); this is what makes the first view of a
    just-uploaded picture correct anyway, and what makes a swept or
    version-bumped copy come back without anybody running anything.

    `size` is a NAME from a closed set, never a number: a free `?w=` is an
    invitation to write a thousand files, each of them a decode of a 10 MB
    original. An unknown name falls back to the original rather than
    erroring - it is a client that has asked for something this build does not
    have, and a picture is still the right answer.
    """
    result = await db.execute(select(Meme).where(Meme.id == meme_id))
    meme = result.scalar_one_or_none()
    if not meme or not may_see(meme, current_user):
        raise HTTPException(status_code=404, detail="Meme not found")

    path = await run_in_threadpool(renditions.ensure, meme, size)
    if path:
        return FileResponse(
            path=path,
            media_type="video/mp4" if renditions.legacy_video(meme) else "image/jpeg",
            # IMMUTABLE, and it is true here in a way it is not for most
            # things: the size and the pipeline version are in the filename,
            # so this URL's bytes cannot change. A new size or a new quality
            # is a new file at a new path.
            headers={"Cache-Control": "private, max-age=31536000, immutable"},
        )

    if renditions.legacy_video(meme):
        raise HTTPException(503, "Playable video is temporarily unavailable")
    # The file shown: an accepted correction (hmedia#289) when there is one. A photo below the
    # rendition floor has no scaled copy, so serving the upload here showed the dust again.
    from app import corrections
    file_path = corrections.source(meme)
    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="Meme file not found")
    return FileResponse(
        path=file_path,
        media_type="image/png" if file_path.endswith(".png") and meme.corrected_hash else meme.mime_type,
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.get("/{meme_id}/thumbnail")
async def get_meme_thumbnail(
    meme_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_reader)
):
    """Get meme thumbnail"""
    result = await db.execute(select(Meme).where(Meme.id == meme_id))
    meme = result.scalar_one_or_none()
    
    if not meme or not may_see(meme, current_user):
        log.warning("thumbnail_not_found", extra={"meme_id": meme_id})
        raise HTTPException(status_code=404, detail="Meme not found")
    
    thumbnail_path = storage.meme_file(meme, settings.THUMBNAIL_DIR)

    if not os.path.exists(thumbnail_path):
        # Try to create thumbnail on the fly. It is written to where the
        # thumbnail SHOULD be, never to wherever the image happened to be
        # found: a miss here is how a flat leftover would otherwise reproduce
        # itself in the new tree.
        thumbnail_path = storage.stored_path(
            settings.THUMBNAIL_DIR, meme.filename, meme.content_hash)
        file_path = storage.meme_file(meme, settings.UPLOAD_DIR)
        if os.path.exists(file_path):
            try:
                storage.ensure_parent(thumbnail_path)
                if media.is_video(meme):
                    # PIL cannot open an mp4, so regenerating a video's
                    # thumbnail means going back through ffmpeg for a still
                    # first. Without this the on-the-fly branch simply failed
                    # and every video whose thumbnail was ever swept showed a
                    # broken box for good.
                    still = await run_in_threadpool(_video_still, file_path)
                    if still is None:
                        raise HTTPException(status_code=404,
                                            detail="Thumbnail not available")
                    try:
                        await run_in_threadpool(create_thumbnail, still,
                                                thumbnail_path, (200, 200), "JPEG")
                    finally:
                        await run_in_threadpool(_unlink_quietly, still)
                else:
                    await run_in_threadpool(create_thumbnail, file_path, thumbnail_path)
                # A damaged picture gives none, and `create_thumbnail` only logs it.
                if os.path.exists(thumbnail_path):
                    return FileResponse(
                        path=thumbnail_path,
                        media_type=thumb_media_type(meme),
                        headers={"Cache-Control": "private, max-age=31536000, immutable"}
                    )
            except Exception:
                pass
        log.warning("thumbnail_not_available", extra={"meme_id": meme_id})
        raise HTTPException(status_code=404, detail="Thumbnail not available")
    
    return FileResponse(
        path=thumbnail_path,
        media_type=thumb_media_type(meme),
        headers={"Cache-Control": "private, max-age=31536000, immutable"}
    )


@router.delete("/{meme_id}")
async def delete_meme(
    meme_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    device: bool = False,
):
    """Delete a meme. An admin may delete any; anybody else, only their own.

    Admin-only was too narrow for a household archive: the person who uploaded
    the wrong picture is the one who notices, and making them ask an admin to
    undo their own mistake is how the archive fills up with things nobody meant
    to keep. `may_delete` is the one definition, shared with the field the API
    returns to the card so the button and the check cannot disagree.
    """
    result = await db.execute(select(Meme).where(Meme.id == meme_id))
    meme = result.scalar_one_or_none()

    # Hidden-and-not-yours is a 404 for the same reason reading it is.
    if not meme or not may_see(meme, current_user):
        raise HTTPException(status_code=404, detail="Meme not found")

    if not may_delete(meme, current_user):
        raise HTTPException(status_code=403, detail="You can only delete memes you uploaded")
    
    # The devices' share of it, explicit or by the owner's board (app/api/photo_sync.py).
    from app.api.photo_sync import record_delete
    await record_delete(db, meme, current_user, explicit=device)
    # With its parts (app/live.py): the person deleted the one item they saw.
    await remove_meme(db, meme, current_user)
    similarity.invalidate()
    metrics.counters.record("deleted")

    return {"message": "Meme deleted successfully"}

class ReportCreate(BaseModel):
    # One field. A category picker asks the reporter to diagnose the problem
    # before they are allowed to describe it, and the commonest real report
    # fits none of the categories anybody would have thought to offer.
    body: str = Field(min_length=1, max_length=2000)


@router.post("/{meme_id}/report")
@limiter.limit("10/minute")
async def report_meme(
    request: Request,
    meme_id: int,
    payload: ReportCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Tell an admin about this picture.

    **Any signed-in reader may report, including about a meme they cannot
    see** - no, precisely not: `may_see` is checked, because a report route
    that accepts an id without it is a way to ask "does meme 412 exist" about
    hidden pictures, one id at a time.

    The filename is copied into the report rather than joined at read time, so
    the inbox can still name the picture after it has been deleted - which is
    the likeliest outcome of a report being acted on.
    """
    meme = (await db.execute(select(Meme).where(Meme.id == meme_id))).scalar_one_or_none()
    if not meme or not may_see(meme, current_user):
        raise HTTPException(status_code=404, detail="Meme not found")

    report = Report(
        meme_id=meme.id,
        meme_filename=meme.original_filename,
        body=payload.body.strip(),
        reporter_id=current_user.id,
        reporter_name=current_user.username,
    )
    db.add(report)
    await db.commit()
    log.info("meme_reported", extra={"meme_id": meme.id, "user_id": current_user.id})
    return {"ok": True, "message": "Thank you - an admin will look at this."}
