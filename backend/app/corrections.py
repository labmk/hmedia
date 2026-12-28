"""Photo correction, stored: findings as rows, the corrected picture as a file (hmedia#289).

`app/correction.py` is the engine (pixels in, findings and pixels out). This module is what the
app keeps of it, and its plan is retired.

**The original stays the item.** Its file, `content_hash` and uri never change, so export, Free up
space and the sync proofs keep using it untouched. An accepted correction makes a lossless PNG
beside it, at `<UPLOAD_DIR>/.corrected/<shard>/<content_hash>.png`, and `memes.corrected_hash`
names that file's sha256. A dot-directory, so `storage.iter_files` and the export skip it: the
file is derived, rebuilt from the original plus the accepted rows' masks (`compose`), and the
rows travel with the database.

**Everything is in the shown frame.** The engine runs on the EXIF-transposed picture, so boxes
and masks are in the pixels a person sees, the same frame the face boxes are fractions of. The
PNG is written transposed, with orientation 1 and the original's ICC profile.
"""
from __future__ import annotations

import hashlib
import io
import os
from typing import Iterable, Optional

import numpy as np
from PIL import Image, ImageOps

from app import correction, storage
from app.config import settings
from app.logging import get_logger

log = get_logger(__name__)

KINDS = ("dust", "scratch", "glare")
# A new finding this much inside an earlier decided one is the same defect found again: a rerun
# must not bring back what a person rejected, nor re-propose what is already corrected.
SAME_DEFECT = 0.5


def path(meme) -> str:
    return os.path.join(settings.UPLOAD_DIR, ".corrected", storage.shard(meme.content_hash),
                        f"{meme.content_hash}.png")


def source(meme) -> str:
    """The file a view of this item is made from: the corrected one when there is one."""
    if meme.corrected_hash:
        p = path(meme)
        if os.path.exists(p):
            return p
    return storage.meme_file(meme, settings.UPLOAD_DIR)


def _open(file_path: str) -> Image.Image:
    try:
        from pillow_heif import register_heif_opener
        register_heif_opener()
    except Exception:
        pass
    return Image.open(file_path)


def load(meme) -> tuple[np.ndarray, Image.Image]:
    """The original as shown: RGB pixels, and the transposed image for its metadata."""
    im = ImageOps.exif_transpose(_open(storage.meme_file(meme, settings.UPLOAD_DIR)))
    return np.asarray(im.convert("RGB")), im


def mask_png(mask: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(mask.astype(np.uint8) * 255).save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def mask_from(png: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(png)).convert("L")) > 127


def patch_png(patch: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(patch).save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def finding(row) -> correction.Finding:
    """A stored row back as the engine's finding, its glare patch included."""
    patch = np.asarray(Image.open(io.BytesIO(row.patch)).convert("RGB")) if row.patch else None
    return correction.Finding(row.kind, row.x, row.y, row.w, row.h, mask_from(row.mask),
                              row.confidence, correctable=row.correctable, patch=patch)


def overlaps_face(box: tuple[int, int, int, int], W: int, H: int, faces: Iterable) -> bool:
    """Whether a box in px touches a face box (fractions of the shown picture x 10000)."""
    x, y, w, h = box
    for f in faces:
        fx, fy = f.x * W / 10000, f.y * H / 10000
        fw, fh = f.w * W / 10000, f.h * H / 10000
        if x < fx + fw and fx < x + w and y < fy + fh and fy < y + h:
            return True
    return False


def _inside(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    """How much of box a lies in box b, 0..1."""
    ix = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    return ix * iy / max(1, a[2] * a[3])


def around(box: tuple[int, int, int, int], W: int, H: int, side: int = 0) -> tuple[int, int, int, int]:
    """A square around a box, at least `side` and three times the box across, kept in the frame:
    what the OCR check looks at and what the review screen shows (x0, y0, x1, y1)."""
    x, y, w, h = box
    s = min(max(side, 3 * max(w, h)), W, H)
    cx, cy = x + w // 2, y + h // 2
    x0, y0 = min(max(0, cx - s // 2), W - s), min(max(0, cy - s // 2), H - s)
    return x0, y0, x0 + s, y0 + s


def text_near(rgb: np.ndarray, box: tuple[int, int, int, int]) -> bool:
    """Text in the region plus a margin (plan: never auto-accepted). Inpainting a "spot" that is
    a full stop or the dot of an i changes what the picture says, and a person decides that."""
    H, W = rgb.shape[:2]
    x0, y0, x1, y1 = around(box, W, H, side=96)
    from app import ppocr
    return ppocr.has_text(np.ascontiguousarray(rgb[y0:y1, x0:x1]))


def scan(meme, kinds, faces, decided) -> tuple[list[dict], tuple[int, int]]:
    """New findings on one item, as row values. `decided` are boxes of rows already accepted or
    rejected; a finding mostly inside one is dropped. Blocking: run in a thread."""
    rgb, _ = load(meme)
    H, W = rgb.shape[:2]
    out = []
    for f in correction.find(rgb, kinds):
        box = (f.x, f.y, f.w, f.h)
        if any(_inside(box, d) >= SAME_DEFECT for d in decided):
            continue
        patch = None
        if f.kind == "glare":
            # Made here, once, in the job: seconds per region (app/inpaint.py). None without the
            # model, and the row stays found-but-not-correctable.
            from app import inpaint
            fill = inpaint.glare(rgb, f)
            if fill is not None:
                patch, f.correctable = patch_png(fill), True
        out.append(dict(kind=f.kind, x=f.x, y=f.y, w=f.w, h=f.h, mask=mask_png(f.mask),
                        patch=patch, confidence=f.confidence, correctable=f.correctable,
                        review=overlaps_face(box, W, H, faces) or text_near(rgb, box)))
    return out, (W, H)


PREVIEW_SIDE, PREVIEW_MAX = 160, 640


def preview(meme, row, after: bool) -> bytes:
    """Before or after one finding, cropped around it, as PNG for the review screen's split
    slider. The after side is the engine's own `apply` on the whole picture, then cropped, so it
    is exactly what accepting this row alone would write. Blocking: run in a thread."""
    rgb, _ = load(meme)
    H, W = rgb.shape[:2]
    if after and row.correctable:
        rgb = correction.apply(rgb, [finding(row)])
    x0, y0, x1, y1 = around((row.x, row.y, row.w, row.h), W, H, side=PREVIEW_SIDE)
    im = Image.fromarray(np.ascontiguousarray(rgb[y0:y1, x0:x1]))
    if im.width > PREVIEW_MAX:
        im = im.resize((PREVIEW_MAX, PREVIEW_MAX), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def thumbnail(meme) -> None:
    """The 200 px thumbnail again, from the file now shown (corrected or original): it is made
    once at upload and served immutable, so accept and revert rebuild it here. Blocking."""
    from app.api.memes import create_thumbnail
    dest = storage.meme_file(meme, settings.THUMBNAIL_DIR)
    if not os.path.exists(dest):
        dest = storage.stored_path(settings.THUMBNAIL_DIR, meme.filename, meme.content_hash)
        storage.ensure_parent(dest)
    create_thumbnail(source(meme), dest)


def compose(meme, accepted) -> Optional[str]:
    """Write the corrected picture from the original and the accepted rows; its sha256, or None
    (and no file) when nothing is accepted. Blocking: run in a thread.

    Rebuilt whole every time rather than patched, so the file is always exactly
    `apply(original, accepted)` and a revert of one row cannot leave another's pixels behind.
    """
    dest = path(meme)
    findings = [finding(r) for r in accepted if r.correctable]
    if not findings:
        discard(meme)
        return None
    rgb, im = load(meme)
    fixed = correction.apply(rgb, findings)
    exif = im.getexif()
    exif[0x0112] = 1                       # the pixels are already the shown frame
    buf = io.BytesIO()
    save = dict(format="PNG", exif=exif.tobytes())
    if im.info.get("icc_profile"):
        save["icc_profile"] = im.info["icc_profile"]
    Image.fromarray(fixed).save(buf, **save)
    data = buf.getvalue()
    storage.ensure_parent(dest)
    tmp = dest + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, dest)
    return hashlib.sha256(data).hexdigest()


def discard(meme) -> None:
    """Remove the corrected file. Never raises: an orphan is smaller than a half-done delete."""
    try:
        os.remove(path(meme))
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("file_unlink_failed", extra={"path": path(meme), "error": str(e)})
