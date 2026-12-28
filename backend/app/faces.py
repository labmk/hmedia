"""Faces: where they are in a photo, and a vector that says whose.

docs/architecture.md is the plan; this is the engine. Two models run in
onnxruntime, the same runtime `recognition.py` uses:

- **YuNet** (MIT, 0.2 MB, OpenCV zoo) finds faces and five landmarks on a 640x640 input.
- **AuraFace** (Apache-2.0, 261 MB, fal) turns a face, aligned on those landmarks, into
  512 numbers. Their direction says whose face it is; their LENGTH, before it is
  normalised, says how much of a face there was to read (`Face.quality`).

NOT INSIGHTFACE. Immich's `buffalo_l` is licensed for non-commercial research only,
and hmedia is to be open-sourced (hmkit#62). AuraFace is the same architecture trained
on data that may be used commercially. It replaced SFace, which on a library of twenty
thousand faces took two people in ONE photo for the same person twice as often.

THE WEIGHTS ARE FETCHED AT RUNTIME, into the data volume, pinned by sha256.
Not in the image (every pull would carry them for bytes that never change with
the code) and not at build time (derived data fetched at build is the trap that
took hmtrip off the air when an upstream answered 429). A fetch that fails, or
a file whose hash is wrong, leaves faces OFF and the app exactly as it was: the
same rule `recognition.py` keeps for CLIP.

A BOX IS FRACTIONS OF THE PICTURE (x 10000, the `meme_person` encoding), never
pixels, measured on the picture as it is SHOWN, after EXIF rotation, because a
box on the sensor's orientation lands beside the face on every portrait photo.
"""
import hashlib
import os
import threading
import urllib.request
from dataclasses import dataclass
from typing import List, Optional

import numpy as np

from app.config import settings
from app.logging import get_logger

log = get_logger("hmedia.faces")

# The part before the first dash is the detector: a picture scanned with the same
# detector keeps its boxes when the embedder changes (`describe`).
MODEL_ID = "yunet-auraface-v1"
# The length of AuraFace's vector that counts as a perfectly readable face; quality
# is the length over this. Blurs, profiles, cups and statues measure 9 to 15, a
# clear face 20 to 28.
FULL_NORM = 30.0
# YuNet's own score for "this is a face". Below it, a knee or a lampshade.
MIN_SCORE = 0.8
# A face smaller than this (in pixels of the original, shorter side) is a
# crowd in the background: its vector is noise and naming it is nobody's wish.
MIN_FACE_PX = 40

_BASE = "https://github.com/opencv/opencv_zoo/raw/main/models/"
WEIGHTS = {
    "detect": ("face_detection_yunet_2023mar.onnx",
               _BASE + "face_detection_yunet/face_detection_yunet_2023mar.onnx",
               "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "embed": ("auraface_v1_glintr100.onnx",
              "https://huggingface.co/fal/AuraFace-v1/resolve/"
              "af6d057c9b0ec4071d4c49c80e3539258798b609/glintr100.onnx",
              "a7933ea5330113b01c9b60351d8f4c33003f145d8470ac5f0e52ee2effe25c60"),
}

# ArcFace's five-point template on a 112x112 crop: right eye, left eye, nose,
# right and left mouth corner, the order YuNet reports them in.
_TEMPLATE = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                      [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float64)
_SIZE = 640
_STRIDES = (8, 16, 32)


@dataclass
class Face:
    box: tuple          # x, y, w, h as fractions x 10000 of the shown picture
    landmarks: list     # ten floats, fractions x 10000, same frame
    score: float
    quality: float      # 0..1, how readable; see FULL_NORM
    embedding: np.ndarray


def model_dir() -> str:
    return os.path.join(os.path.dirname(settings.UPLOAD_DIR.rstrip("/")) or ".", "models", "faces")


_lock = threading.Lock()
_sessions = None        # (detect, embed) once loaded; False after a failed load


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_weights(fetch: bool = True) -> bool:
    """True when both files are present with the pinned hash, fetching if allowed.

    Written to a `.part` file and renamed, so a fetch cut off half way never
    leaves a file that looks complete; the hash is checked after the rename too,
    because a file put there by hand is trusted no more than a download.
    """
    d = model_dir()
    for name, url, sha in WEIGHTS.values():
        path = os.path.join(d, name)
        if os.path.exists(path) and _sha256(path) == sha:
            continue
        if not fetch:
            return False
        try:
            os.makedirs(d, exist_ok=True)
            part = path + ".part"
            with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
            if _sha256(part) != sha:
                os.remove(part)
                log.warning("faces_weights_hash", extra={"file": name})
                return False
            os.replace(part, path)
            log.info("faces_weights_fetched", extra={"file": name})
        except Exception as e:
            log.warning("faces_weights_fetch_failed",
                        extra={"file": name, "error": f"{type(e).__name__}: {e}"})
            return False
    return True


def _load():
    global _sessions
    with _lock:
        if _sessions is not None:
            return _sessions or None
        try:
            import onnxruntime as ort
            if not ensure_weights(fetch=False):
                return None     # not cached as False: the nightly fetch may fix it
            opts = ort.SessionOptions()
            opts.log_severity_level = 3
            opts.intra_op_num_threads = 1   # a rescan runs for hours beside the web
            opts.enable_cpu_mem_arena = False   # the arena keeps its peak for life
            d = model_dir()
            _sessions = tuple(
                ort.InferenceSession(os.path.join(d, WEIGHTS[k][0]), opts,
                                     providers=["CPUExecutionProvider"])
                for k in ("detect", "embed"))
            log.info("faces_loaded", extra={"model": MODEL_ID})
        except Exception as e:
            _sessions = False
            log.warning("faces_load_failed", extra={"error": f"{type(e).__name__}: {e}"})
        return _sessions or None


def loaded() -> bool:
    """Sessions are in memory now (no load is attempted)."""
    return bool(_sessions)


def available() -> bool:
    return _load() is not None


def reset() -> None:
    """Forget the loaded sessions (tests, and after a fetch makes them loadable)."""
    global _sessions
    with _lock:
        _sessions = None


def _open(path: str):
    from PIL import Image, ImageOps
    try:
        from pillow_heif import register_heif_opener
        register_heif_opener()
    except Exception:
        pass
    im = Image.open(path)
    im.draft("RGB", (_SIZE * 2, _SIZE * 2))   # JPEG decodes at a fraction: faster, same faces
    return ImageOps.exif_transpose(im).convert("RGB")


def _detect(sess, im) -> List[tuple]:
    """Faces on the picture `im`, in its pixels: (x, y, w, h, score, kps[10])."""
    W, H = im.size
    scale = _SIZE / max(W, H)
    w2, h2 = max(1, round(W * scale)), max(1, round(H * scale))
    canvas = np.zeros((_SIZE, _SIZE, 3), dtype=np.float32)
    canvas[:h2, :w2] = np.asarray(im.resize((w2, h2)), dtype=np.float32)
    blob = canvas[:, :, ::-1].transpose(2, 0, 1)[None].copy()   # BGR, NCHW, 0..255
    out = dict(zip([o.name for o in sess.get_outputs()], sess.run(None, {"input": blob})))
    found = []
    for s in _STRIDES:
        cols = _SIZE // s
        score = np.sqrt(np.clip(out[f"cls_{s}"][0, :, 0], 0, 1) * np.clip(out[f"obj_{s}"][0, :, 0], 0, 1))
        for i in np.nonzero(score >= MIN_SCORE)[0]:
            r, c = divmod(int(i), cols)
            b = out[f"bbox_{s}"][0, i]
            cx, cy = (c + b[0]) * s, (r + b[1]) * s
            bw, bh = np.exp(b[2]) * s, np.exp(b[3]) * s
            k = out[f"kps_{s}"][0, i]
            kps = [((k[2 * j] + c) * s, (k[2 * j + 1] + r) * s) for j in range(5)]
            found.append((cx - bw / 2, cy - bh / 2, bw, bh, float(score[i]), kps))
    found = _nms(found)
    inv = 1 / scale
    return [(x * inv, y * inv, w * inv, h * inv, sc, [(px * inv, py * inv) for px, py in kps])
            for x, y, w, h, sc, kps in found]


def _nms(found, iou=0.3):
    found = sorted(found, key=lambda f: -f[4])
    keep = []
    for f in found:
        if all(_iou(f, k) < iou for k in keep):
            keep.append(f)
    return keep


def _iou(a, b):
    ax2, ay2, bx2, by2 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    iw = max(0.0, min(ax2, bx2) - max(a[0], b[0]))
    ih = max(0.0, min(ay2, by2) - max(a[1], b[1]))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def _similarity(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """2x3 similarity transform taking `src` points onto `dst` (Umeyama)."""
    n = src.shape[0]
    ms, md = src.mean(0), dst.mean(0)
    s0, d0 = src - ms, dst - md
    cov = d0.T @ s0 / n
    U, S, Vt = np.linalg.svd(cov)
    D = np.eye(2)
    if np.linalg.det(U) * np.linalg.det(Vt) < 0:
        D[1, 1] = -1
    R = U @ D @ Vt
    c = np.trace(np.diag(S) @ D) / (s0 ** 2).sum() * n
    t = md - c * R @ ms
    return np.hstack([c * R, t[:, None]])


def _align(im, kps) -> np.ndarray:
    """The 112x112 crop the embedder was trained on, as RGB floats NCHW."""
    from PIL import Image
    # PIL's AFFINE maps OUTPUT pixels to INPUT pixels, so the transform wanted
    # is template -> photo, not the other way round.
    m = _similarity(_TEMPLATE, np.array(kps, dtype=np.float64))
    crop = im.transform((112, 112), Image.AFFINE, tuple(m.reshape(-1)), resample=Image.BILINEAR)
    return np.asarray(crop, dtype=np.float32).transpose(2, 0, 1)[None].copy()


def _embed(sess, im, kps) -> Optional[tuple]:
    """(unit vector, quality) of the face with these landmarks, or None for no vector."""
    crop = (_align(im, kps) - 127.5) / 127.5
    v = sess.run(None, {sess.get_inputs()[0].name: crop})[0][0]
    n = float(np.linalg.norm(v))
    if not n:
        return None
    return (v / n).astype(np.float32), round(min(1.0, n / FULL_NORM), 3)


def _frac(v: float, whole: float) -> int:
    return max(0, min(10000, round(v / whole * 10000)))


def analyse(path: str) -> Optional[List[Face]]:
    """Faces in the picture at `path`; [] when there are none, None when faces are off."""
    sess = _load()
    if sess is None:
        return None
    det, emb = sess
    im = _open(path)
    W, H = im.size
    faces = []
    for x, y, w, h, score, kps in _detect(det, im):
        if min(w, h) < MIN_FACE_PX:
            continue
        got = _embed(emb, im, kps)
        if got is None:
            continue
        x0, y0 = max(0.0, x), max(0.0, y)
        box = (_frac(x0, W), _frac(y0, H), _frac(min(w, W - x0), W), _frac(min(h, H - y0), H))
        faces.append(Face(box=box, score=round(score, 3), quality=got[1],
                          landmarks=[_frac(p, W if i % 2 == 0 else H)
                                     for i, p in enumerate(c for pt in kps for c in pt)],
                          embedding=got[0]))
    return faces


def describe(path: str, landmarks: List[list]) -> Optional[List[Optional[tuple]]]:
    """(vector, quality) for faces already found, from their stored landmarks.

    A new embedder over a library the same detector has been through: nothing is
    looked for again, so every box, and every decision a person made on it, stays.
    """
    sess = _load()
    if sess is None:
        return None
    im = _open(path)
    W, H = im.size
    out = []
    for lm in landmarks:
        kps = [(lm[2 * j] * W / 10000, lm[2 * j + 1] * H / 10000) for j in range(5)]
        out.append(_embed(sess[1], im, kps))
    return out


def to_blob(v: np.ndarray) -> bytes:
    # Half precision: a cosine moves in the fourth decimal, and every pass reads them all.
    return np.asarray(v, dtype=np.float16).tobytes()


def from_blob(b: bytes) -> np.ndarray:
    return np.frombuffer(b, dtype=np.float16).astype(np.float32)
