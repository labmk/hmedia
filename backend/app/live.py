"""Live Photos and edited photos: one item from the parts a phone uploads (hmedia#186).

HMobile uploads every part of a photo-library asset so the phone's copy can be
deleted: the still, a Live Photo's 2-3 s motion, Photos' rendered edit and the
edit's motion, each an ordinary ingest. HMC keeps the wire `source` and the app
never sees it, so the pairing is read off the files themselves.

**A Live Photo is two files with one Apple content identifier**: the still's
MakerNote tag 0x0011 and the movie's `com.apple.quicktime.content.identifier`.
That is how Immich and PhotoPrism pair them. A rendered edit keeps the
identifier, so the four parts of an edited Live Photo all carry the same one;
`-edited` in the file name says which still a movie belongs to.

**An edit is `<base>-edited.<ext>` beside `<base>.<ext>` with the same capture
time** (best effort, the operator's word): the edit is the item, the original
hangs off it. Without a matching capture time both stay items, as before.

**The shape**: a part that belongs to another is a *companion* (`companion_of`
the primary's id, `companion_role` `motion` or `original`), and every listing,
search and detail leaves companions out (`memes.visible_only`). The primary
names its parts (`motion_id`, `original_id`), so a grid draws the LIVE mark
without a join; its routes `/motion` and `/original` serve them under the
primary's own read check. Either part may arrive first: whichever comes second
does the pairing, so the order of upload never matters. A movie whose still
never arrives stays a plain video, never an invisible one.

**Without an identifier, the file name pairs them**:
`IMG_5766.HEIC` and `IMG_5766.MOV` from one uploader, the movie short enough
to be a Live motion, both sent within a day and not a different identifier or
capture time apart. Before 6.27.1 a HEIC lost its identifier in the JPEG
transcode, so live HMfoto held such pairs as two items; `backfill` at startup
pairs what is already stored by the same rule, once, and finds nothing after.
"""
from __future__ import annotations

import io
import json
import logging
import os
import struct
import subprocess
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import attrs as attrs_mod
from app import media
from app.models import Meme

log = logging.getLogger(__name__)

MAKERNOTE = 0x927C
EXIF_IFD = 0x8769
CONTENT_ID_TAG = 0x0011
APPLE = b"Apple iOS\x00"
QT_KEY = "com.apple.quicktime.content.identifier"
MOTION, ORIGINAL = "motion", "original"
# A Live motion is 1.5-3 s; anything longer is a video of its own.
MOTION_MAX_S = 5
# Both parts of one photo leave the phone in one batch.
NAME_WINDOW = timedelta(days=1)
# An edit or a re-save may move the capture time a little, never more.
CAPTURE_SLACK_S = 10
# A still that lost its capture time (the pre-6.27.1 JPEG transcode) has only its
# upload time to go by. Its motion can follow by days: live HMfoto took 163 such
# stills on 2026-10-21 and their 163 motions on 10-23, and the one-day window left
# all of them as separate 0:03 videos. For such a still the window widens to this,
# and only while it is the one timeless still of that name.
LOST_TIME_WINDOW = timedelta(days=30)


def _from_makernote(note: bytes) -> Optional[str]:
    """Tag 0x0011 of an Apple MakerNote: `Apple iOS\\0`, 2 bytes, `MM`, then a
    big-endian IFD whose offsets count from the start of the note."""
    if not note.startswith(APPLE) or len(note) < 16:
        return None
    order = note[12:14]
    end = ">" if order == b"MM" else "<"
    try:
        (count,) = struct.unpack_from(end + "H", note, 14)
        for i in range(count):
            tag, typ, n, val = struct.unpack_from(end + "HHII", note, 16 + 12 * i)
            if tag == CONTENT_ID_TAG and typ == 2:
                raw = note[16 + 12 * i + 8:16 + 12 * i + 8 + n] if n <= 4 else note[val:val + n]
                text = raw.split(b"\x00", 1)[0].decode("ascii", "replace").strip()
                return text or None
    except struct.error:
        return None
    return None


def _still_id(path: str) -> Optional[str]:
    try:
        from PIL import Image
        try:
            import pillow_heif  # noqa: F401  (registers HEIF with Pillow)
            pillow_heif.register_heif_opener()
        except ImportError:                       # pragma: no cover
            pass
        with Image.open(path) as im:
            note = im.getexif().get_ifd(EXIF_IFD).get(MAKERNOTE)
    except Exception:
        return None
    return _from_makernote(note) if isinstance(note, bytes) else None


def _movie_id(path: str) -> Optional[str]:
    if not media.available():
        return None
    try:
        out = subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", path],
                             capture_output=True, timeout=20, check=False).stdout
        tags = json.loads(out or b"{}").get("format", {}).get("tags", {})
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    for k, v in tags.items():
        if k.lower() == QT_KEY and str(v).strip():
            return str(v).strip()[:64]
    return None


def content_id(path: str, is_video: bool) -> Optional[str]:
    """Apple's content identifier, or None for a file that has none."""
    return (_movie_id if is_video else _still_id)(path)


def _stem(name: Optional[str]) -> str:
    return os.path.splitext(os.path.basename(name or ""))[0].lower()


def _edited(m: Meme) -> bool:
    return _stem(m.original_filename).endswith("-edited")


def _base(m: Meme) -> str:
    s = _stem(m.original_filename)
    return s[:-len("-edited")] if s.endswith("-edited") else s


def _name(m: Meme) -> str:
    """`IMG_5766` for `IMG_5766.HEIC`, `IMG_5766.MOV` and `IMG_5766.HEIC.jpg`."""
    return os.path.basename(m.original_filename or "").split(".", 1)[0].lower()


def _motion_sized(m: Meme) -> bool:
    return media.is_video(m) and (m.duration_s is None or m.duration_s <= MOTION_MAX_S)


def _same_shot(still: Meme, movie: Meme) -> bool:
    """Nothing on the two files says they are different photos."""
    if still.live_id and movie.live_id and still.live_id != movie.live_id:
        return False
    if still.file_created_at and movie.file_created_at:
        a, b = still.file_created_at, movie.file_created_at
        if (a.tzinfo is None) != (b.tzinfo is None):
            a, b = a.replace(tzinfo=None), b.replace(tzinfo=None)
        if abs((a - b).total_seconds()) > CAPTURE_SLACK_S:
            return False
    return True


def _close(a: Optional[datetime], b: Optional[datetime]) -> bool:
    return _within(a, b, NAME_WINDOW)


def _within(a: Optional[datetime], b: Optional[datetime], window: timedelta) -> bool:
    if a is None or b is None:
        return False
    a, b = a.replace(tzinfo=None), b.replace(tzinfo=None)
    return abs(a - b) <= window


def _attach(part: Meme, primary: Meme, role: str) -> None:
    part.companion_of, part.companion_role = primary.id, role
    # A PART'S FIELDS BELONG TO ITS PRIMARY (hmedia#229). An original uploaded
    # hours before its edit can already have a place; once paired it is never
    # shown again, so a field only it holds would be lost to the item. The
    # primary's own value wins; the part keeps its copy for a later detach.
    mine, theirs = attrs_mod.load(primary.attrs), attrs_mod.load(part.attrs)
    if any(k not in mine for k in theirs):
        primary.attrs = attrs_mod.dump({**theirs, **mine})
    if role == MOTION:
        primary.motion_id = part.id
        # THE CLIP'S DATE IS THE STILL'S when the still has none (gaps only, as
        # capture.py fills them). A HEIC stored before 6.27.1 lost its EXIF and its
        # clip kept its tags; pairing by name ran after capture's one-off pass,
        # so 155 hmfoto stills sat under their upload day (2026-11-15).
        if primary.file_created_at is None and part.file_created_at is not None:
            primary.file_created_at = part.file_created_at
    else:
        primary.original_id = part.id


async def _all(db: AsyncSession, q):
    return (await db.execute(q)).scalars().all()


async def _free(db: AsyncSession, q):
    return await _all(db, q.where(Meme.companion_of.is_(None)))


async def _of(uploader_id: int, rows) -> list[Meme]:
    """Only this person's. Compared here and not in the query: SQLite has no statistics, takes the
    uploader's index over the narrower one, and reads the whole library for each photo stored."""
    return [m for m in await rows if m.uploader_id == uploader_id]


async def pair(db: AsyncSession, meme: Meme, path: str) -> Optional[str]:
    """Pair a freshly stored meme with the parts already here; what happened, or None.

    Never able to fail the upload: the caller logs and goes on."""
    video = media.is_video(meme)
    meme.live_id = content_id(path, video)
    done = None
    if meme.live_id:
        same = select(Meme).where(Meme.live_id == meme.live_id, Meme.id != meme.id)
        # A still may itself be a part (an edit's original keeps its own
        # motion); a movie must still be free.
        for other in await _of(meme.uploader_id, _all(db, same)):
            if _edited(other) != _edited(meme) or media.is_video(other) == video:
                continue
            if other.companion_role == MOTION or (not video and other.companion_of is not None):
                continue
            still, movie = (other, meme) if video else (meme, other)
            if still.motion_id is None:
                _attach(movie, still, MOTION)
                done = "motion"
                break
    if done is None and meme.companion_of is None and (not video or _motion_sized(meme)) \
            and (video or meme.motion_id is None) and _name(meme):
        # No identifier to go by: the file name, within a day (see the top).
        since = datetime.now(timezone.utc) - NAME_WINDOW
        q = select(Meme).where(Meme.id != meme.id, Meme.uploaded_at >= since.replace(tzinfo=None))
        q = q.where(Meme.mime_type.notlike("video/%"), Meme.motion_id.is_(None)) if video \
            else q.where(Meme.mime_type.like("video/%"))
        for other in sorted(await _of(meme.uploader_id, _free(db, q)), key=lambda o: abs(o.id - meme.id)):
            if media.is_video(other) == video or _name(other) != _name(meme):
                continue
            still, movie = (other, meme) if video else (meme, other)
            if still.motion_id is None and _motion_sized(movie) and _same_shot(still, movie):
                _attach(movie, still, MOTION)
                done = "motion"
                break
    if not video and meme.file_created_at is not None:
        # An edit and its original: same base name, same capture time.
        q = select(Meme).where(Meme.id != meme.id, Meme.file_created_at == meme.file_created_at)
        for other in await _of(meme.uploader_id, _free(db, q)):
            if media.is_video(other) or _base(other) != _base(meme) or _edited(other) == _edited(meme):
                continue
            edit, orig = (meme, other) if _edited(meme) else (other, meme)
            if edit.original_id is None:
                _attach(orig, edit, ORIGINAL)
                done = (done + "+original") if done else "original"
                break
    return done


async def backfill(db: AsyncSession) -> int:
    """Pair the stills and motions already stored as two items, by file name.

    The same rule as `pair`'s fallback, over what is free: the nearest upload
    on either side wins, and a part paired once is never offered again."""
    rows = await _free(db, select(Meme).where(Meme.motion_id.is_(None) | Meme.mime_type.like("video/%")))
    stills, movies = {}, {}
    for m in rows:
        key = (m.uploader_id, _name(m))
        if not key[1]:
            continue
        if media.is_video(m):
            if _motion_sized(m):
                movies.setdefault(key, []).append(m)
        else:
            stills.setdefault(key, []).append(m)
    n = 0
    for key, ss in stills.items():
        left = movies.get(key, [])
        timeless = [st for st in ss if st.file_created_at is None]
        for still in ss:
            fit = [mv for mv in left if _close(still.uploaded_at, mv.uploaded_at) and _same_shot(still, mv)]
            if not fit and timeless == [still]:
                fit = [mv for mv in left if _within(still.uploaded_at, mv.uploaded_at, LOST_TIME_WINDOW)]
            if not fit:
                continue
            movie = min(fit, key=lambda mv: abs(mv.id - still.id))
            left.remove(movie)
            _attach(movie, still, MOTION)
            n += 1
    if n:
        await db.commit()
    return n


async def companions(db: AsyncSession, meme: Meme) -> list[Meme]:
    """Every part hanging off `meme`, and theirs (an original's motion), for a delete."""
    out, todo = [], [meme.id]
    while todo:
        rows = (await db.execute(select(Meme).where(Meme.companion_of.in_(todo)))).scalars().all()
        out += rows
        todo = [r.id for r in rows]
    return out


def makernote(content_id_: str) -> bytes:
    """An Apple MakerNote carrying only tag 0x0011: for tests and tools, never real data."""
    text = content_id_.encode("ascii") + b"\x00"
    head = APPLE + b"\x00\x01MM" + struct.pack(">H", 1)
    if len(text) <= 4:   # TIFF: a value of four bytes or fewer sits in the entry itself
        return head + struct.pack(">HHI", CONTENT_ID_TAG, 2, len(text)) + text.ljust(4, b"\x00") + bytes(4)
    entry = struct.pack(">HHII", CONTENT_ID_TAG, 2, len(text), 16 + 12 + 4)
    return head + entry + bytes(4) + text


def tagged_jpeg(content_id_: str, *, colour: str = "white", size=(64, 48), when: Optional[str] = None) -> bytes:
    """A small JPEG whose MakerNote holds `content_id_` (and DateTimeOriginal `when`)."""
    from PIL import Image
    exif = Image.Exif()
    sub = exif.get_ifd(EXIF_IFD)
    sub[MAKERNOTE] = makernote(content_id_)
    if when:
        sub[0x9003] = when
    buf = io.BytesIO()
    Image.new("RGB", size, colour).save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()
