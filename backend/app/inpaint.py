"""The glare inpainter: LaMa (Apache-2.0) on onnxruntime, from a local file only (hmedia#289,
the retired photo-correction plan part 4).

The model is `Carve/LaMa-ONNX` `lama_fp32.onnx`, a port of big-lama with a fixed 512 x 512
input, placed once on the host by `tools/fetch_models.py --lama` at a pinned revision and sha256,
at `<models>/lama/lama_fp32.onnx`, mounted read-only like CLIP's. Never fetched at runtime: a
missing file leaves glare found but not correctable, with the reason in `unavailable()`.

It runs ONLY inside a correction job, never on a request. Measured on a server with 2 CPUs:
4.4 s per region and 0.9 GB resident. So `corrections.scan` stores the patch it makes on the
row, accept and preview use the stored patch (same pixels every time, no model), and the job
calls `release()` when it ends so the 0.9 GB is not kept by an instance that only serves.

Glare is a hole to fill, not a defect to remove: the patch is generated, which is why glare is
opt-in per run and every glare row is decided by a person (the composite rule still holds:
only masked pixels change).
"""
import os
import threading
from typing import Optional

import cv2
import numpy as np

from app.config import settings
from app.logging import get_logger

log = get_logger("hmedia.inpaint")

FILE = "lama_fp32.onnx"
SIDE = 512                   # the model's fixed input
CONTEXT = 2.0                # the crop is at least this many times the region across
HOLE_GROW = 15               # model px the hole is grown by (below)

_lock = threading.Lock()
_session = None
_failed: Optional[str] = None


def model_path() -> str:
    from app import recognition
    return os.path.join(recognition.models_root(), "lama", FILE)


def unavailable() -> Optional[str]:
    """Why glare cannot be corrected here, or None. Checks the file, never loads the model."""
    if _failed:
        return _failed
    p = model_path()
    return None if os.path.isfile(p) else f"missing model file {p}"


def _load():
    global _session, _failed
    if _session is not None or _failed is not None:
        return _session
    with _lock:
        if _session is not None or _failed is not None:
            return _session
        if unavailable():
            return None
        try:
            import onnxruntime as ort
            o = ort.SessionOptions()
            # onnxruntime sizes its pool from the host's cores, not the pod's CPU limit.
            o.intra_op_num_threads = settings.CLIP_THREADS
            _session = ort.InferenceSession(model_path(), o, providers=["CPUExecutionProvider"])
        except Exception as e:
            _failed = f"{type(e).__name__}: {e}"
            log.warning("lama_load_failed", extra={"error": _failed})
    return _session


def release() -> None:
    """Drop the session (0.9 GB) after a run. The next run loads it again in about a second."""
    global _session
    with _lock:
        _session = None
    # Freed arenas stay with the process until trimmed (app/allocator.py, the 2026-11-16 OOM).
    from app import allocator
    allocator.trim()


def crop_box(x: int, y: int, w: int, h: int, W: int, H: int) -> tuple[int, int, int, int]:
    """The square the model sees: the region with as much around it again, at least 512 px,
    kept in the frame (x0, y0, x1, y1)."""
    s = min(max(SIDE, int(CONTEXT * max(w, h))), W, H)
    cx, cy = x + w // 2, y + h // 2
    x0, y0 = min(max(0, cx - s // 2), W - s), min(max(0, cy - s // 2), H - s)
    return x0, y0, x0 + s, y0 + s


def glare(rgb: np.ndarray, f) -> Optional[np.ndarray]:
    """The filled box (f.h x f.w x 3, uint8) for one glare finding, or None without the model.
    The caller composites only f.mask's pixels of it. Blocking, seconds: a job only."""
    sess = _load()
    if sess is None:
        return None
    H, W = rgb.shape[:2]
    x0, y0, x1, y1 = crop_box(f.x, f.y, f.w, f.h, W, H)
    crop = rgb[y0:y1, x0:x1]
    hole = np.zeros(crop.shape[:2], np.uint8)
    hole[f.y - y0:f.y - y0 + f.h, f.x - x0:f.x - x0 + f.w] = f.mask
    side = crop.shape[0]
    img = cv2.resize(crop, (SIDE, SIDE), interpolation=cv2.INTER_AREA) if side != SIDE else crop
    # The model's hole is the mask grown by HOLE_GROW model px. LaMa continues whatever it sees
    # at the hole's edge, and the faint end of a glare's falloff is still there: with 1 px it
    # painted a softened glare back (error 55 grey levels against the clean invented scene),
    # with 15 px 4 and 2 (measured part 4, the retired photo-correction plan). Only f.mask's pixels
    # are composited back, so the wider hole changes nothing outside the finding.
    m = cv2.resize(hole, (SIDE, SIDE), interpolation=cv2.INTER_NEAREST) if side != SIDE else hole
    m = cv2.dilate(m, np.ones((2 * HOLE_GROW + 1, 2 * HOLE_GROW + 1), np.uint8))
    # One heavy read at a time, shared with OCR (app/ppocr.py `_run_lock`): two uploads' OCR
    # peaks once took hmfoto to its 4 GiB limit, and this is another 0.9 GB.
    from app import ppocr
    with ppocr._run_lock:
        out = sess.run(None, {
            "image": (img.astype(np.float32) / 255.0).transpose(2, 0, 1)[None],
            "mask": m.astype(np.float32)[None, None],
        })[0][0]
    fill = np.clip(out.transpose(1, 2, 0), 0, 255).astype(np.uint8)   # the model answers 0..255
    if side != SIDE:
        fill = cv2.resize(fill, (side, side), interpolation=cv2.INTER_CUBIC)
    return np.ascontiguousarray(fill[f.y - y0:f.y - y0 + f.h, f.x - x0:f.x - x0 + f.w])
