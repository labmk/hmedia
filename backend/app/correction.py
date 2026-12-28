"""Photo correction: find dust, spots, scratches and glare, and correct only there (hmedia#289).

Plan and decisions: the retired photo-correction plan. This module is the engine and nothing else:
numpy and OpenCV in, findings and pixels out, no database and no files.

**Detection is classical.** A defect is what a median-blurred background does not explain:
the residual `gray - median(gray)` is large where a speck of dust sits on a flat sky and small
on texture, because the threshold is a multiple of the local residual level. Its shape names it:
a small round blob is dust or a sensor spot, a long thin line is a scratch. Glare is a
near-white, unsaturated region of bounded size with a halo brighter than its surroundings.
Detection runs on a copy at most `DETECT_SIDE` px long and maps back; the mask is then redrawn
at full resolution inside the finding's box.

**Correction never leaves its mask.** `apply` composes `original where mask == 0`, in one place,
so no inpainting method can change a pixel elsewhere. Dust and scratches use OpenCV's Telea
inpainting: diffusion from the mask's edge, which cannot invent content. Glare needs a learned
inpainter (LaMa, `app/inpaint.py`), run once per finding by the job and kept as `Finding.patch`;
without it a glare finding is proposed with no correction (`correctable` False) rather than
smeared.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

DETECT_SIDE = 2048           # detection works on at most this many px along the long side
KINDS_DEFAULT = ("dust",)    # scratches and glare are opt-in until measured on the library

# Dust and spots, in detection-scale px. A sensor spot on a 12 MP frame is 10-60 px across,
# 4-25 px at 2048; below 3 px it is noise, above 40 px it is a thing in the picture.
DUST_MIN_AREA, DUST_MAX_AREA = 6, 1300
DUST_MIN_ROUND = 0.45
MEDIAN_K = 61                # detection-scale px, about 1.5x the widest spot        # area / area of the bounding circle
RESIDUAL_ABS = 6.0           # grey levels: below this nothing is a defect, however flat
RESIDUAL_REL = 5.0           # times the local residual level (texture raises the bar)
LEVEL_MAX = 2.5              # grey levels of local residual: above this the surround is texture
EDGE_MAX = 25.0              # grey levels across 5 px of the background: an edge, not a flat
SCRATCH_MIN_LEN, SCRATCH_MAX_WIDTH = 40, 5
GLARE_MIN_FRAC, GLARE_MAX_FRAC = 0.0005, 0.03
GLARE_V, GLARE_S = 240, 40   # HSV, 0-255
GLARE_GROW, GLARE_HALO = 6, 3  # falloff: up to 6x the core's half-size, until within 3 grey levels
MARGIN = {"dust": 2, "scratch": 2, "glare": 4}


@dataclass
class Finding:
    kind: str                # dust | scratch | glare
    x: int                   # box in full-resolution px
    y: int
    w: int
    h: int
    mask: np.ndarray         # bool, h x w, the pixels a correction may change (margin included)
    confidence: float        # 0..1
    correctable: bool = True
    patch: np.ndarray | None = None   # glare: the filled box (h x w x 3), made once by the model


def _odd(n: float) -> int:
    n = int(n) | 1
    return max(3, n)


def _residual(gray: np.ndarray):
    # Wider than the largest spot, or the median takes the spot for background and eats it.
    k = MEDIAN_K
    bg = cv2.medianBlur(gray, k).astype(np.float32)
    r = gray.astype(np.float32) - bg
    # The local residual level: how much the picture itself wiggles around its median here.
    # A median of |r|, not a mean, so the spot does not raise its own bar (a mean over the
    # window hid every spot wider than 20 px); then spread by a maximum, so a speck at the edge
    # of grass is judged by the grass beside it.
    a = np.clip(np.abs(r) * 4, 0, 255).astype(np.uint8)
    level = cv2.dilate(cv2.medianBlur(a, k), np.ones((k, k), np.uint8)).astype(np.float32) / 4
    # Where the background itself has an edge, the median cuts corners and leaves a residual
    # that is no defect: a shape's corner read as dust in the first fixture. Dust sits on a
    # background that is flat across it.
    edge = cv2.morphologyEx(bg, cv2.MORPH_GRADIENT, np.ones((5, 5), np.uint8))
    edge = cv2.dilate(edge, np.ones((k, k), np.uint8))
    return r, level, edge


def _blobs(r, level, edge, sign):
    thr = np.maximum(RESIDUAL_ABS, RESIDUAL_REL * level)
    cand = ((sign * r) > thr).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(cand, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        if a < DUST_MIN_AREA:
            continue
        peak = float(np.max((sign * r)[y:y + h, x:x + w][labels[y:y + h, x:x + w] == i]))
        if float(edge[y:y + h, x:x + w].max()) > EDGE_MAX:
            continue
        # On texture a speck is invisible and the texture's own dots look like specks: only a
        # flat surround (sky, wall, skin, paper) has dust worth correcting.
        if float(level[y:y + h, x:x + w].max()) > LEVEL_MAX:
            continue
        lvl = float(np.median(level[y:y + h, x:x + w])) + 1.0
        out.append((x, y, w, h, a, peak / lvl, labels[y:y + h, x:x + w] == i))
    return out


def _glare(rgb_small):
    hsv = cv2.cvtColor(rgb_small, cv2.COLOR_RGB2HSV)
    v, s = hsv[..., 2], hsv[..., 1]
    cand = ((v >= GLARE_V) & (s <= GLARE_S)).astype(np.uint8)
    total = cand.size
    n, labels, stats, _ = cv2.connectedComponentsWithStats(cand, connectivity=8)
    out = []
    vf = v.astype(np.float32)
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        if not (GLARE_MIN_FRAC * total <= a <= GLARE_MAX_FRAC * total):
            continue
        region = (labels == i).astype(np.uint8)
        d = max(3, int(np.sqrt(a) * 0.5))
        ring1 = cv2.dilate(region, np.ones((d, d), np.uint8)) - region
        ring2 = cv2.dilate(region, np.ones((d * 3, d * 3), np.uint8)) - cv2.dilate(region, np.ones((d, d), np.uint8))
        if not ring1.any() or not ring2.any():
            continue
        halo = float(vf[ring1 > 0].mean() - vf[ring2 > 0].mean())
        # Glare falls off: the near ring is brighter than the far one. A white wall does not.
        if halo < 12:
            continue
        grown = _glare_extent(vf, region, d)
        gx, gy, gw, gh = cv2.boundingRect(grown)
        out.append((gx, gy, gw, gh, min(1.0, halo / 60.0), grown[gy:gy + gh, gx:gx + gw] > 0))
    return out


def _glare_extent(vf, region, d):
    """The glare's whole footprint: the near-white core plus its falloff. Measured part 4: a mask
    of the core alone leaves the halo as the context the fill is drawn from, and both LaMa and
    Telea then fill it near white (error against the clean scene barely moved). Grows ring by
    ring while a ring is still brighter than the background past the falloff, up to GLARE_GROW
    times the core across."""
    step = max(2, d // 2)
    k = lambda n: np.ones((2 * n + 1, 2 * n + 1), np.uint8)
    reach = int(GLARE_GROW * d)
    far = cv2.dilate(region, k(reach + 2 * step)) - cv2.dilate(region, k(reach))
    if not far.any():
        return region
    background = float(np.median(vf[far > 0]))
    grown = region
    for n in range(step, reach + 1, step):
        nxt = cv2.dilate(region, k(n))
        ring = nxt - grown
        last = ring.any() and float(vf[ring > 0].mean()) <= background + GLARE_HALO
        grown = nxt
        if last:
            # The first ring at background still has the falloff's tail on its inner side: taken
            # too, or the fill meets it as a faint bright line (measured part 4).
            break
    return grown


def find(rgb: np.ndarray, kinds=KINDS_DEFAULT) -> list[Finding]:
    """Findings on an RGB uint8 picture, boxes and masks at its own resolution."""
    H, W = rgb.shape[:2]
    scale = min(1.0, DETECT_SIDE / max(H, W))
    small = rgb if scale == 1.0 else cv2.resize(rgb, (round(W * scale), round(H * scale)), interpolation=cv2.INTER_AREA)
    found: list[tuple[str, int, int, int, int, float, np.ndarray]] = []
    if "dust" in kinds or "scratch" in kinds:
        gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
        r, level, edge = _residual(gray)
        for sign in (1, -1):
            for x, y, w, h, a, ratio, m in _blobs(r, level, edge, sign):
                long_, short = max(w, h), min(w, h)
                roundness = a / (np.pi * (long_ / 2) ** 2)
                if "dust" in kinds and a <= DUST_MAX_AREA and roundness >= DUST_MIN_ROUND and long_ <= 2 * short:
                    conf = min(1.0, (ratio / RESIDUAL_REL - 1) * 0.5 + roundness * 0.5)
                    found.append(("dust", x, y, w, h, conf, m))
                elif "scratch" in kinds and long_ >= SCRATCH_MIN_LEN and a / long_ <= SCRATCH_MAX_WIDTH:
                    conf = min(1.0, (ratio / RESIDUAL_REL - 1) * 0.5 + 0.4)
                    found.append(("scratch", x, y, w, h, conf, m))
    if "glare" in kinds:
        for x, y, w, h, conf, m in _glare(small):
            found.append(("glare", x, y, w, h, conf, m))

    out = []
    for kind, x, y, w, h, conf, m in found:
        # A spot's soft edge fades below the threshold before it fades out: the margin grows
        # with the spot, or a ring of darkening stays around the correction.
        pad = MARGIN[kind] + (int(max(w, h) / scale / 3) if kind == "dust" else 0)
        # Back to full resolution: scale the box, resize the small mask into it, add the margin.
        X0 = max(0, int(np.floor(x / scale)) - pad)
        Y0 = max(0, int(np.floor(y / scale)) - pad)
        X1 = min(W, int(np.ceil((x + w) / scale)) + pad)
        Y1 = min(H, int(np.ceil((y + h) / scale)) + pad)
        full = np.zeros((Y1 - Y0, X1 - X0), np.uint8)
        ix0, iy0 = int(np.floor(x / scale)) - X0, int(np.floor(y / scale)) - Y0
        iw = max(1, int(np.ceil((x + w) / scale)) - int(np.floor(x / scale)))
        ih = max(1, int(np.ceil((y + h) / scale)) - int(np.floor(y / scale)))
        full[iy0:iy0 + ih, ix0:ix0 + iw] = cv2.resize(m.astype(np.uint8), (iw, ih), interpolation=cv2.INTER_NEAREST)
        full = cv2.dilate(full, np.ones((2 * pad + 1, 2 * pad + 1), np.uint8))
        out.append(Finding(kind, X0, Y0, X1 - X0, Y1 - Y0, full.astype(bool), round(max(0.0, conf), 3),
                           correctable=kind != "glare"))
    out.sort(key=lambda f: -f.confidence)
    return out


def apply(rgb: np.ndarray, findings: list[Finding], inpaint_glare=None) -> np.ndarray:
    """The corrected picture. Every pixel outside the findings' masks is the original's."""
    out = rgb.copy()
    for f in findings:
        if f.kind == "glare":
            patch = f.patch if f.patch is not None else inpaint_glare(rgb, f) if inpaint_glare else None
            if patch is None:
                continue
        else:
            # Telea needs context around the hole: work on the box plus its own size.
            p = max(f.w, f.h, 8)
            X0, Y0 = max(0, f.x - p), max(0, f.y - p)
            X1, Y1 = min(rgb.shape[1], f.x + f.w + p), min(rgb.shape[0], f.y + f.h + p)
            crop = np.ascontiguousarray(rgb[Y0:Y1, X0:X1])
            hole = np.zeros(crop.shape[:2], np.uint8)
            hole[f.y - Y0:f.y - Y0 + f.h, f.x - X0:f.x - X0 + f.w] = f.mask
            fixed = cv2.inpaint(crop, hole, 3, cv2.INPAINT_TELEA)
            patch = fixed[f.y - Y0:f.y - Y0 + f.h, f.x - X0:f.x - X0 + f.w]
        # The one composite rule: only masked pixels take the patch.
        region = out[f.y:f.y + f.h, f.x:f.x + f.w]
        region[f.mask] = patch[f.mask]
    return out
