"""Picture recognition, and the fact that the app does not need it.

The weights are 606 MB on the host, not in the image and not in git, so most
runs of this suite have no models at all. That is the important case: every
path here must degrade to a no-op, because a feature that takes the whole
instance down when its model is missing is worse than no feature.
"""
import io

import numpy as np
import pytest
from httpx import AsyncClient
from PIL import Image

from app import recognition, similarity


def an_image(colour=(40, 90, 160)):
    buf = io.BytesIO()
    Image.new("RGB", (120, 90), color=colour).save(buf, format="JPEG")
    return io.BytesIO(buf.getvalue())


def test_status_does_not_load_the_models():
    """`/api/health` calls this every 30 seconds from the liveness probe.

    An earlier version called `load()`, so the first probe pulled 606 MB into
    RSS on every instance - including ones that never search a picture.
    Measured: 745 MB at idle before this, 73 MB after.
    """
    before = recognition._clip._loaded
    st = recognition.status()
    assert set(st) >= {"available", "loaded", "model_dir", "missing", "dim"}
    assert recognition._clip._loaded == before, "status() loaded the models"


def test_the_dimension_is_fixed():
    """The stored BLOB is parsed as this many float32s. If the model ever
    changes shape, every existing embedding becomes garbage that still
    deserialises - so the number is asserted rather than inferred."""
    assert recognition.DIM == 512


def test_embedding_without_models_is_a_no_op(tmp_path, monkeypatch):
    """The whole degradation contract, in one test."""
    monkeypatch.setattr(recognition._clip, "dir", str(tmp_path / "nothing"))
    monkeypatch.setattr(recognition._clip, "_loaded", False)
    monkeypatch.setattr(recognition._clip, "_ok", False)

    assert recognition.available() is False
    assert recognition.embed_image("/does/not/matter.jpg") is None
    assert recognition.embed_text("a cat") is None
    st = recognition.status()
    assert st["available"] is False
    assert "missing model files" in st["reason"]


async def test_an_upload_still_works_without_models(
    client: AsyncClient, auth_token: str
):
    """The one that matters. No models on this host, and a meme must still
    store, thumbnail, OCR and be listed."""
    resp = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("plain.jpg", an_image(), "image/jpeg")},
    )
    assert resp.status_code == 200, resp.text


async def test_search_does_not_claim_a_match_it_cannot_make(
    client: AsyncClient, auth_token: str
):
    """True either way, which is the point: with no models every result must be
    a text match, and with models a picture match is allowed but never
    mislabelled. The first version asserted `match == "text"` unconditionally
    and failed the moment the weights were mounted - a test that only holds in
    the environment it was written in."""
    h = {"Authorization": f"Bearer {auth_token}"}
    await client.post("/api/memes/", headers=h,
                      files={"file": ("s.jpg", an_image(), "image/jpeg")})
    resp = await client.get("/api/search/?q=anything", headers=h)
    assert resp.status_code == 200
    kinds = {r["match"] for r in resp.json()}
    assert kinds <= {"text", "picture"}
    if not recognition.available():
        assert kinds <= {"text"}, "a picture match with no models loaded"


def test_vectors_are_normalised_at_creation():
    """Unit length is what turns cosine similarity into a plain dot product -
    one matrix multiply for the whole library rather than a per-row division.
    Normalising at read time would mean every consumer had to remember."""
    v = recognition._normalise(np.array([3.0, 4.0], dtype=np.float32))
    assert abs(float(np.linalg.norm(v)) - 1.0) < 1e-6
    # And a zero vector must not divide by zero.
    z = recognition._normalise(np.zeros(4, dtype=np.float32))
    assert not np.isnan(z).any()


def test_the_blob_round_trips():
    v = recognition._normalise(np.arange(recognition.DIM, dtype=np.float32))
    blob = v.astype(np.float32).tobytes()
    assert len(blob) == recognition.DIM * 4
    assert np.allclose(recognition.to_vector(blob), v)


async def test_similarity_is_empty_with_no_vectors(client: AsyncClient, auth_token: str):
    """THE TEST SESSION, not the app's. `async_session_factory` connects to the
    real database; conftest overrides `get_db` for the app but cannot redirect
    a factory imported directly, so a test using it asks a different database
    from the one it just wrote to."""
    from conftest import test_session_factory

    similarity.invalidate()
    async with test_session_factory() as db:
        assert await similarity.search(db, "a cat") == []


async def test_search_reports_how_each_result_matched(client: AsyncClient, auth_token: str):
    """`match` is not decoration: a result found by what the picture looks like
    can be wrong in ways a text match cannot, and the reader is told which."""
    h = {"Authorization": f"Bearer {auth_token}"}
    await client.post("/api/memes/", headers=h,
                      files={"file": ("m.jpg", an_image(), "image/jpeg")})
    rows = (await client.get("/api/search/?q=test", headers=h)).json()
    for r in rows:
        assert r["match"] in ("text", "picture")


@pytest.mark.skipif(not recognition.available(),
                    reason="the CLIP weights are not on this host")
async def test_a_real_embedding_is_unit_length_and_stored(
    client: AsyncClient, auth_token: str
):
    """Only runs where the models are mounted - the deployed pod and a host
    that has run tools/fetch_models.py."""
    from sqlalchemy import select
    from conftest import test_session_factory
    from app.models import Meme

    resp = await client.post(
        "/api/memes/", headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("real.jpg", an_image((10, 200, 30)), "image/jpeg")})
    mid = resp.json()["id"]

    async with test_session_factory() as db:
        meme = (await db.execute(select(Meme).where(Meme.id == mid))).scalar_one()
        assert meme.embedding is not None, "the models are here but nothing was stored"
        v = recognition.to_vector(meme.embedding)
        assert len(v) == recognition.DIM
        assert abs(float(np.linalg.norm(v)) - 1.0) < 1e-3


def test_photos_scored_at_once_encode_a_prompt_once(monkeypatch):
    """A backup sends several photos together and all are scored against the same prompts. Each
    used to encode every prompt itself, on two cores, and the first files waited half a minute."""
    import threading
    import time

    calls = []

    class Slow:
        def embed_text(self, text):
            calls.append(text)
            time.sleep(0.05)
            return np.ones(4, np.float32)

    monkeypatch.setitem(recognition.MODELS, "slow", Slow())
    monkeypatch.setattr(recognition, "_active", "slow")
    monkeypatch.setattr(recognition, "_text_cache", {})
    threads = [threading.Thread(target=recognition.embed_text, args=("A Plate",)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls == ["a plate"]

    monkeypatch.setattr(Slow, "unload", lambda self: None, raising=False)
    recognition.configure("slow")      # settings re-applied, same model: nothing to encode again
    recognition.embed_text("a plate")
    assert calls == ["a plate"]
