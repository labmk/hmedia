"""The correction engine on invented pictures (hmedia#289, the retired photo-correction plan part 1).

No real photo: each fixture is a smooth gradient with low-frequency mottling, a band of fine
texture and a few hard-edged shapes, so a detector that fires on edges or texture shows it.
Defects are painted on: soft dark spots (dust), a thin light line (scratch), a soft white disc
with a halo (glare).
"""
import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from app import correction  # noqa: E402


def scene(seed, w=1600, h=1200):
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    base = np.stack([60 + 120 * xx / w, 90 + 80 * yy / h, 150 - 60 * xx / w], -1)
    mottle = cv2.GaussianBlur(rng.normal(0, 12, (h, w)).astype(np.float32), (0, 0), 25)
    img = base + mottle[..., None]
    # a band of grass-like texture: lots of small dark and light dots, which are not dust
    band = rng.normal(0, 22, (h // 4, w)).astype(np.float32)
    img[3 * h // 4:] += cv2.GaussianBlur(band, (0, 0), 1.2)[..., None]
    cv2.rectangle(img, (200, 200), (420, 380), (30, 30, 30), -1)
    cv2.circle(img, (1200, 300), 90, (210, 180, 60), -1)
    img += rng.normal(0, 1.5, img.shape)          # sensor noise
    return np.clip(img, 0, 255).astype(np.uint8)


def add_dust(img, spots):
    out = img.astype(np.float32)
    h, w = img.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    for (cx, cy, r, depth) in spots:
        out -= depth * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * (r / 2) ** 2))[..., None]
    return np.clip(out, 0, 255).astype(np.uint8)


def add_glare(img, cx, cy, r):
    out = img.astype(np.float32)
    h, w = img.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    d = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
    a = np.clip(1.4 - d / (2.2 * r), 0, 1)[..., None]
    out = out * (1 - a) + 255 * a
    return np.clip(out, 0, 255).astype(np.uint8)


DUST = [(700, 500, 14, 35), (1000, 700, 9, 25), (400, 650, 20, 30)]


def covers(findings, x, y):
    return any(f.x <= x < f.x + f.w and f.y <= y < f.y + f.h and f.mask[y - f.y, x - f.x] for f in findings)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_clean_pictures_have_no_findings(seed):
    assert correction.find(scene(seed), kinds=("dust", "scratch", "glare")) == []


@pytest.mark.parametrize("seed", [1, 2])
def test_dust_is_found_where_it_was_put_and_nowhere_else(seed):
    img = add_dust(scene(seed), DUST)
    found = correction.find(img)
    assert {f.kind for f in found} == {"dust"}
    for cx, cy, *_ in DUST:
        assert covers(found, cx, cy)
    assert len(found) == len(DUST)


def test_outside_the_masks_every_pixel_is_the_original():
    img = add_dust(scene(4), DUST)
    found = correction.find(img)
    fixed = correction.apply(img, found)
    inside = np.zeros(img.shape[:2], bool)
    for f in found:
        inside[f.y:f.y + f.h, f.x:f.x + f.w] |= f.mask
    assert np.array_equal(fixed[~inside], img[~inside])
    assert not np.array_equal(fixed[inside], img[inside])
    # and the spot is gone: what was found on the picture is not found on the correction
    assert correction.find(fixed) == []


def test_corrected_spot_is_close_to_the_clean_picture():
    clean = scene(5)
    img = add_dust(clean, DUST)
    fixed = correction.apply(img, correction.find(img))
    for cx, cy, r, _ in DUST:
        box = (slice(cy - r, cy + r), slice(cx - r, cx + r))
        before = np.abs(img[box].astype(int) - clean[box]).mean()
        after = np.abs(fixed[box].astype(int) - clean[box]).mean()
        assert after < before / 3


def test_glare_is_proposed_but_not_corrected_without_a_model():
    img = add_glare(scene(6), 900, 450, 40)
    found = correction.find(img, kinds=("dust", "glare"))
    glare = [f for f in found if f.kind == "glare"]
    assert len(glare) == 1 and covers(glare, 900, 450)
    assert glare[0].correctable is False
    g = glare[0]
    box = (slice(g.y, g.y + g.h), slice(g.x, g.x + g.w))
    assert np.array_equal(correction.apply(img, found)[box], img[box])


def test_a_scratch_is_its_own_kind_and_off_by_default():
    img = scene(7)
    cv2.line(img, (500, 520), (1050, 640), (235, 235, 235), 2)
    assert [f for f in correction.find(img) if f.kind == "scratch"] == []
    found = correction.find(img, kinds=("dust", "scratch"))
    assert any(f.kind == "scratch" for f in found)
