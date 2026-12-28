"""`admin.benchmark` (hmkit contract 1.50, spec.md §10; hmedia#231).

HMC asks for one timed job of a purpose this app runs in process, on the model configured now,
and reads the watts itself. The models are not in the test image, so the readers are replaced:
what is checked is the contract (who may call, which purposes, the body) and that the job runs
on the shipped invented samples with one warm-up.
"""
from __future__ import annotations

import shutil

import pytest

from app import benchmark, recognition
from tests import hmc
from tests.test_admin_backup import _g, _h, managed  # noqa: F401
from tests.test_mount_s4 import _mint, hmc_identity  # noqa: F401

URL = "/api/admin/hmc/benchmark"


@pytest.fixture
def readers(monkeypatch):
    seen = []
    monkeypatch.setattr(recognition, "embed", lambda path: seen.append(("embed", path)) or (b"\0" * 8, "clip-vit-b32"))
    import app.api.memes as memes
    monkeypatch.setattr(memes, "_read_words", lambda path, model: seen.append(("ocr", path, model)) or "Kestrel")
    return seen


async def test_declared_for_the_in_process_purposes(client):
    doc = (await client.get("/.well-known/hm-app.json")).json()
    assert doc["admin"]["benchmark"] == "api/admin/hmc/benchmark"
    assert doc["ai"]["benchmark"] == ["embed.image", "ocr"]
    assert set(doc["ai"]["benchmark"]) <= set(doc["ai"]["purposes"])


async def test_both_purposes_time_one_job_after_a_warm_up(client, admin_token, readers):
    for purpose, model in (("embed.image", "clip-vit-b32"), ("ocr", "tesseract-eng-rus")):
        r = await client.post(URL, headers=_g(), json={"purpose": purpose})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body == {"purpose": purpose, "backend": "onnx", "model": model,
                        "s_per_job": body["s_per_job"], "jobs": 1} and body["s_per_job"] > 0
    assert [s[0] for s in readers] == ["embed", "embed", "ocr", "ocr"]
    assert all(str(benchmark.SAMPLES) in s[1] for s in readers)       # never a household picture


async def test_refusals(client, admin_token, auth_token, readers):
    assert (await client.post(URL, json={"purpose": "ocr"})).status_code in (401, 403)   # CSRF guard first
    # A person's token, and an admin's own: only the governor's (HMC#557).
    assert (await client.post(URL, headers=_h(auth_token), json={"purpose": "ocr"})).status_code == 403
    assert (await client.post(URL, headers=_h(admin_token), json={"purpose": "ocr"})).status_code == 403
    assert (await client.post(URL, headers=hmc.menu_headers(),
                              content=b'{"purpose": "ocr"}')).status_code == 415
    assert (await client.post(URL, headers=_g(), json={"purpose": "text.label"})).status_code == 404
    assert (await client.post(URL, headers=_g(), json={})).status_code == 400
    assert not readers


async def test_an_off_purpose_is_409_not_a_figure(client, admin_token, readers):
    from app import runtime
    runtime.use({"ai_ocr": {"backend": "none"}})
    r = await client.post(URL, headers=_g(), json={"purpose": "ocr"})
    assert r.status_code == 409 and r.json() == {"error": "purpose is off"}


async def test_the_governor_runs_it(client, admin_user, readers, managed):  # noqa: F811
    r = await client.post(URL, headers=_h(_mint(managed, "hmc")), json={"purpose": "embed.image"})
    assert r.status_code == 200 and r.json()["model"] == "clip-vit-b32"


@pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract not installed here")
def test_the_ocr_sample_reads_in_both_scripts():
    from app.api.memes import extract_text_from_image
    text = extract_text_from_image(str(benchmark.SAMPLES / "ocr.png"))
    assert "Kestrel" in text and "Счёт" in text
