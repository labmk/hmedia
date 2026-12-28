"""Video is a meme too, and this is the part of the app that decodes one.

A meme is not always a still picture. Half of what a family posts is an
animated GIF and the other half is a six-second video with the joke in the
sound - and until 2.4.0 this app took the GIF and refused the video outright,
so a whole kind of meme could not be archived at all.

**A video is a first-class meme, which means it goes through the SAME
pipeline**: it is OCR'd, embedded for picture search, thumbnailed and
deduplicated like everything else. The way that is done is to take one
representative still out of it and hand that to the machinery that already
exists. A video that were merely stored and served would be findable only by a
tag somebody remembered to type - invisible to the search box, which is the
thing this app is for. That is the discrimination worth avoiding, and it is not
fixed by letting the file upload.

**ffmpeg is in the image for this, and it is not free** - roughly 250 MB
installed, against a backend that is otherwise about 400 MB. It is a code
dependency rather than derived data, so unlike the CLIP weights it belongs in
the image: it must be the same version the code was tested against, and it does
not change under the app's feet. There is no lighter way to get a frame out of
an H.264 stream; the alternatives were "no video" or "video nobody can find".

**And the app runs without it**, the same way it runs without the CLIP weights.
No ffmpeg means video uploads are refused with a message that names ffmpeg, and
every other thing this app does is unaffected. A dependency that takes the
whole instance down when it is missing is worse than a feature that is off.

**Feeding an uploaded file to ffmpeg is the largest attack surface in this
app**, so it is bounded on every axis available: a timeout (a malformed file
must not wedge a worker thread), `-nostdin` (it will otherwise wait forever on
a prompt nobody can answer), and an explicit protocol whitelist of `file` -
without it a crafted playlist can make ffmpeg fetch a URL, which turns an
upload box into an SSRF primitive. It runs as uid 10160 like everything else.
"""
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from app.logging import get_logger

log = get_logger("hmedia.media")

# What we accept. `mov` is what an iPhone produces and is therefore the one
# that matters most here; `mkv` is deliberately absent - it is a container for
# things a browser will not play, so accepting it means storing memes that
# cannot be watched in the app that stored them.
VIDEO_EXTENSIONS = {"mp4", "webm", "mov", "m4v", "3gp"}

VIDEO_MIME = {
    "3gp": "video/3gpp",
    "mp4": "video/mp4",
    "m4v": "video/mp4",
    # A .mov from an iPhone is H.264/AAC in a QuickTime container, which every
    # browser plays when it is served as video/mp4 and none plays when it is
    # served as video/quicktime. The bytes are not being changed; the honest
    # label is the one that makes the file work.
    "mov": "video/mp4",
    "webm": "video/webm",
}

# Timeouts. Generous enough for a 50 MB video on a busy box, bounded enough
# that a file crafted to be slow cannot hold a threadpool worker all day.
PROBE_TIMEOUT = 20
STILL_TIMEOUT = 30


def is_video_ext(ext: Optional[str]) -> bool:
    return (ext or "").lower() in VIDEO_EXTENSIONS


def is_video_mime(mime: Optional[str]) -> bool:
    return (mime or "").startswith("video/")


def is_video(meme) -> bool:
    """Whether a stored meme is a video.

    Read off `mime_type`, which is already stored - there is deliberately no
    `is_video` column. A second place recording the same fact is a second place
    for it to be wrong, and this one cannot disagree with what is served.
    """
    return is_video_mime(getattr(meme, "mime_type", None))


def mime_for(ext: str) -> str:
    return VIDEO_MIME.get((ext or "").lower(), "video/mp4")


def _bin(name: str) -> Optional[str]:
    return shutil.which(name)


def available() -> bool:
    """Both halves, not one: probing without being able to take a still would
    accept a video and then store it with no thumbnail and no searchable
    text."""
    return bool(_bin("ffmpeg") and _bin("ffprobe"))


def unavailable_reason() -> str:
    missing = [n for n in ("ffmpeg", "ffprobe") if not _bin(n)]
    return f"video support needs {' and '.join(missing)}, which is not installed"


def _run(argv, timeout: int) -> Optional[subprocess.CompletedProcess]:
    try:
        return subprocess.run(
            argv, capture_output=True, timeout=timeout, check=False,
            # No inherited stdin: ffmpeg prompts ("overwrite? [y/N]") and would
            # block forever on a pipe nobody is writing to.
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        log.warning("media_timeout", extra={"argv": argv[0], "timeout": timeout})
        return None
    except Exception as e:
        log.warning("media_failed", extra={"argv": argv[0], "error": str(e)})
        return None


def probe(path: str) -> Tuple[Optional[int], Optional[int], Optional[float]]:
    """(width, height, duration_seconds). Any of them may be None."""
    if not _bin("ffprobe"):
        return (None, None, None)
    proc = _run([
        "ffprobe", "-v", "error",
        "-protocol_whitelist", "file",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height",
        "-show_entries", "format=duration",
        "-of", "json", path,
    ], PROBE_TIMEOUT)
    if proc is None or proc.returncode != 0:
        return (None, None, None)
    try:
        data = json.loads(proc.stdout or b"{}")
    except ValueError:
        return (None, None, None)
    streams = data.get("streams") or [{}]
    width = streams[0].get("width")
    height = streams[0].get("height")
    duration = None
    raw = (data.get("format") or {}).get("duration")
    try:
        duration = float(raw) if raw is not None else None
    except (TypeError, ValueError):
        duration = None
    return (width, height, duration)


# WHEN AND WHERE A VIDEO WAS FILMED, read from the container's own tags.
#
# Measured on the live hmfoto, 2026-11-14: 245 of 245 videos had no capture
# date at all, so every clip was filed under the day it was UPLOADED while the
# photos beside it sat on the day they were taken. The files carry it:
# an iPhone .mov writes `com.apple.quicktime.creationdate` (the local wall
# clock WITH its offset, "2015-01-01T03:18:14+0100") and `creation_time` (the
# same instant in UTC, "2015-01-01T02:18:14.000000Z"). Nothing read either.
APPLE_DATE = "com.apple.quicktime.creationdate"
CREATION_TIME = "creation_time"
APPLE_LOCATION = "com.apple.quicktime.location.iso6709"
LOCATION_TAGS = (APPLE_LOCATION, "location", "location-eng")

# A clockless camera, or one whose battery was out, writes the container's
# epoch (1904) or the unix one (1970). Not a date anybody filmed anything on,
# and left in it would put the clip at the bottom of the timeline for good.
EARLIEST_YEAR = 1971

# ISO 6709 in decimal degrees: "+52.5200+013.4050+034.000/" - latitude,
# longitude, optional altitude, a trailing slash. The degrees-and-minutes form
# ("+5231.2+01324.3") is not what any phone writes and is not guessed at: a
# misread minute is a pin in the wrong country, and no pin is the honest answer.
_ISO6709 = re.compile(r"^\s*([+-]\d{1,2}(?:\.\d+)?)([+-]\d{1,3}(?:\.\d+)?)")


def _tag(tags: dict, name: str) -> Optional[str]:
    """A tag by name, whatever case ffprobe or the muxer used for the key."""
    for k, v in (tags or {}).items():
        if isinstance(k, str) and k.lower() == name and isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _naive(raw: str) -> Optional[datetime]:
    """An ISO 8601 stamp as a NAIVE datetime, or None if it does not parse.

    NAIVE, because that is what the column and the EXIF reader hold: a
    photo's EXIF DateTimeOriginal is the camera's local wall clock with no
    zone, and the day grouping is by that clock. So the Apple tag, which has
    the wall clock plus an offset, keeps the wall clock and drops the offset
    (a clip filmed at 23:30 in Berlin stays on its day for a reader anywhere).
    `creation_time` is UTC and is only the fallback, so it is dropped to naive
    UTC as it stands.
    """
    text = raw.strip().replace("Z", "+00:00").replace("z", "+00:00")
    # `+0100` without the colon is what Apple writes; fromisoformat takes both
    # from 3.11, and the fallback to strptime keeps an older interpreter honest.
    try:
        got = datetime.fromisoformat(text)
    except ValueError:
        try:
            got = datetime.strptime(text, "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            return None
    return got.replace(tzinfo=None)


def _plausible(when: Optional[datetime]) -> Optional[datetime]:
    if when is None or when.year < EARLIEST_YEAR:
        return None
    # A day of slack for a wall clock ahead of UTC; beyond that it is a clock
    # set wrong, and a date in the future sorts above everything real.
    if when > datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=1):
        return None
    return when


def parse_iso6709(raw: Optional[str]) -> Optional[Tuple[float, float]]:
    """(lat, lon) from an ISO 6709 string, or None.

    The same refusals as `get_exif_gps`, for the same reasons: 0,0 is what a
    camera with no fix writes (the Gulf of Guinea, for every indoor clip), and
    a coordinate outside the globe is a misread, not a place.
    """
    m = _ISO6709.match(raw or "")
    if not m:
        return None
    try:
        lat, lon = float(m.group(1)), float(m.group(2))
    except ValueError:
        return None
    if abs(lat) < 0.0001 and abs(lon) < 0.0001:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return (lat, lon)


def parse_capture_tags(tags: dict) -> Tuple[Optional[datetime], Optional[Tuple[float, float]]]:
    """(when it was filmed, where) out of a container's format tags.

    Pure, so it is tested without ffmpeg: `capture_meta` is the half that runs
    a process. Either half may be None; one never blocks the other.

    THE APPLE DATE FIRST, then `creation_time`. The Apple tag is what the phone
    meant - the local time on the wall where it was filmed. `creation_time` is
    a UTC instant, a mux time on some cameras, so a clip filmed at 00:30 would
    land on the previous day by it for anybody east of Greenwich.
    """
    when = None
    for name in (APPLE_DATE, CREATION_TIME):
        raw = _tag(tags, name)
        when = _plausible(_naive(raw)) if raw else None
        if when:
            break
    where = None
    for name in LOCATION_TAGS:
        raw = _tag(tags, name)
        where = parse_iso6709(raw) if raw else None
        if where:
            break
    return (when, where)


def capture_meta(path: str) -> Tuple[Optional[datetime], Optional[Tuple[float, float]]]:
    """`parse_capture_tags` over a file's tags; (None, None) on any failure.

    The same bounds as `probe`: file protocol only, a timeout, no stdin. Never
    raises - a clip with no readable tags is stored undated, as before.
    """
    if not _bin("ffprobe"):
        return (None, None)
    proc = _run([
        "ffprobe", "-v", "error",
        "-protocol_whitelist", "file",
        "-show_entries", "format_tags",
        "-of", "json", path,
    ], PROBE_TIMEOUT)
    if proc is None or proc.returncode != 0:
        return (None, None)
    try:
        data = json.loads(proc.stdout or b"{}")
    except ValueError:
        return (None, None)
    tags = (data.get("format") or {}).get("tags")
    return parse_capture_tags(tags if isinstance(tags, dict) else {})


def _seek_to(duration: Optional[float]) -> float:
    """Which second to take the still from.

    **Not zero.** A video very often opens on black, on a fade, or on a title
    card, and a poster frame of black is indistinguishable in a grid from a
    thumbnail that failed to generate - and it is also what the OCR and the
    CLIP embedding would then be computed from, so the meme would be
    unsearchable as well as unrecognisable.

    One second in, or the midpoint of anything shorter. A six-second meme is
    past its fade by then and has not yet reached its punchline.
    """
    if not duration or duration <= 0:
        return 0.0
    return min(1.0, duration / 2)


def still(video_path: str, out_path: str) -> bool:
    """Write one representative frame of the video to out_path as a JPEG.

    Returns False rather than raising: a video whose still cannot be taken is
    still a meme worth storing, and the caller degrades to no thumbnail and no
    embedding rather than refusing the upload.
    """
    if not _bin("ffmpeg"):
        return False
    _, _, duration = probe(video_path)
    seek = _seek_to(duration)
    proc = _run([
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-protocol_whitelist", "file",
        # BEFORE -i: seeking on the input side jumps by keyframe rather than
        # decoding every frame up to that point, which on a 50 MB file is the
        # difference between a moment and half a minute.
        "-ss", f"{seek:.3f}",
        "-i", video_path,
        "-frames:v", "1",
        # Some phone videos carry a rotation matrix rather than rotated pixels,
        # exactly like EXIF orientation on a photo. ffmpeg applies it by
        # default on decode, so the still comes out the way up it is watched.
        "-f", "image2", "-c:v", "mjpeg", "-q:v", "3",
        out_path,
    ], STILL_TIMEOUT)
    ok = proc is not None and proc.returncode == 0 and os.path.exists(out_path) \
        and os.path.getsize(out_path) > 0
    if not ok:
        log.warning("still_failed", extra={
            "video_path": video_path,
            "stderr": (proc.stderr[-500:].decode("utf-8", "replace") if proc else "timeout"),
        })
        # A zero-byte leftover is worse than nothing: it is a file that exists,
        # so every later "is there a thumbnail" check says yes.
        if os.path.exists(out_path) and os.path.getsize(out_path) == 0:
            try:
                os.unlink(out_path)
            except OSError:
                pass
    return ok
