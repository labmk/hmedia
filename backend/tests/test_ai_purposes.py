"""AI purposes (contract 1.6, spec.md §10, HMC#53): what hmedia declares, what it
accepts, and what each purpose does once HMC holds it.

No model files and no rapidocr are needed anywhere in here. The embedding
models are replaced by two fakes of different widths (512 and 768, like CLIP
and SigLIP2) and RapidOCR by a stub module, because what is under test is the
bookkeeping around the models - which id a vector carries, which rows search
reads, what `none` switches off - not the models.
"""
import asyncio
import io
import sys
import types
from pathlib import Path

import numpy as np
import pytest
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import select

from app import ppocr, purposes, recognition, reembed, runtime, similarity
from app.models import Meme

_HERE = Path(__file__).resolve().parent
for _c in (_HERE.parent.parent / "vendor", _HERE.parent / "vendor"):
    if (_c / "hmkit" / "tools" / "hmcontract.py").is_file():
        sys.path.insert(0, str(_c / "hmkit" / "tools"))
        break
import hmcontract as hc  # noqa: E402

CLIP, SIGLIP = "clip-vit-b32", "siglip2-vit-b16"


def picture(colour):
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color=colour).save(buf, format="JPEG")
    return io.BytesIO(buf.getvalue())


def hdr(token):
    return {"Authorization": f"Bearer {token}"}


def hold(**values):
    """HMC holds these values now (the pulled copy, app/runtime.py), and the registry follows, as
    main.py's `_first_copy` and `_changed` do when HMC's copy arrives."""
    runtime.use(values)
    purposes.apply_embed()


def onnx(model):
    return {"backend": "onnx", "model": model, "endpoint": None}


class FakeModel(recognition._Clip):
    """A model of `dim` dimensions that sees only "red" (axis 0) and "not red"
    (axis 1): enough for a search to have a right and a wrong answer."""

    def __init__(self, model_id, dim):
        super().__init__("/nonexistent")
        self.model_id, self.DIM = model_id, dim

    def _paths(self):
        return {"visual": __file__}

    def load(self):
        self._loaded = self._ok = True
        return True

    def _vec(self, red):
        v = np.zeros(self.DIM, np.float32)
        v[0 if red else 1] = 1.0
        return v

    def embed_image(self, path):
        with Image.open(path) as im:
            r, g, b = im.convert("RGB").getpixel((0, 0))
        return self._vec(r > 150 and g < 100)

    def embed_text(self, text):
        return self._vec(text.strip().lower() == "red")


@pytest.fixture(autouse=True)
def _reset_process_state():
    """The registry, the re-embed progress and the OCR engine are process
    state that the per-test database reset does not touch; left alone, one
    test's `none` would be the next test's starting point."""
    yield
    recognition._active = CLIP
    recognition._reindex.update(running=False, done=0, total=0, failed=0, model=None)
    recognition._text_cache.clear()
    similarity.invalidate()
    ppocr._engine, ppocr._failed = None, None


@pytest.fixture
def fakes(monkeypatch):
    monkeypatch.setattr(recognition, "MODELS", {CLIP: FakeModel(CLIP, 512),
                                                SIGLIP: FakeModel(SIGLIP, 768)})
    recognition._active = CLIP
    similarity.invalidate()


# --- what is declared -------------------------------------------------------

async def test_the_document_declares_the_purposes_as_settings(client):
    doc = (await client.get("/.well-known/hm-app.json")).json()
    assert hc.validate(doc) == []
    assert hc.settings_errors({"schema": "hm-settings/1", "settings": doc["settings"]}) == []
    by_key = {s["key"]: s for s in doc["settings"]}
    for key, purpose in (("ai_embed_image", "embed.image"), ("ai_ocr", "ocr"),
                         ("ai_text_label", "text.label"), ("ai_describe", "vision.describe")):
        s = by_key[key]
        assert (s["type"], s["layer"], s["group"], s["ref"]) == ("purpose", "instance", "ai", f"ai/{purpose}")
    assert by_key["ai_embed_image"]["choices"] == ["onnx"]
    assert by_key["ai_text_label"]["choices"] == ["ollama", "openai", "anthropic", "gemini"]
    assert by_key["ai_embed_image"]["default"] == {"backend": "onnx", "model": CLIP, "endpoint": None}
    assert by_key["ai_describe"]["choices"] == ["ollama", "openai", "anthropic", "gemini"]
    assert doc["ai"] == {"purposes": ["embed.image", "ocr", "text.label", "vision.describe"],
                         "gateway": True, "benchmark": ["embed.image", "ocr"]}
    # the household's own AI switch is a declared instance setting (7.12.0)
    assert (by_key["ai_enabled"]["type"], by_key["ai_enabled"]["default"], by_key["ai_enabled"]["group"]) \
        == ("bool", False, "ai")
    # each purpose the document names has its setting, one to one
    assert set(doc["ai"]["purposes"]) == {s["ref"][3:] for s in doc["settings"] if s["type"] == "purpose"}


def test_nothing_held_is_todays_behaviour():
    assert purposes.effective("ai_ocr") == {"backend": "onnx", "model": "tesseract-eng-rus", "endpoint": None}
    assert purposes.held("ai_ocr") is False
    assert purposes.ocr_model() == "tesseract-eng-rus"


def test_a_held_purpose_governs():
    hold(ai_embed_image=onnx(SIGLIP))
    assert purposes.held("ai_embed_image") and purposes.embed_model() == SIGLIP
    assert recognition.active_model() == SIGLIP


@pytest.mark.parametrize("key,value", [
    ("ai_embed_image", {"backend": "openai", "model": "x"}),                # not in choices
    ("ai_embed_image", onnx("clip-vit-b16")),                               # unknown onnx model
    ("ai_ocr", onnx("clip-vit-b32")),                                       # another purpose's model
    ("ai_ocr", "ppocrv5-eslav"),                                            # not an object
    ("ai_ocr", ["onnx"]),
    ("ai_text_label", {"backend": "onnx", "model": SIGLIP}),                # onnx is not a text backend
    ("ai_text_label", {"backend": "ollama", "endpoint": "ftp://x"}),        # not http(s)
])
def test_a_value_the_purpose_does_not_accept_is_not_obeyed(key, value):
    """HMC validates what it stores, but a bad copy must not fail every upload: the default runs."""
    hold(**{key: value})
    assert purposes.held(key) is False
    assert purposes.effective(key) == purposes.PURPOSES[key]["default"]


@pytest.mark.parametrize("key", list(purposes.KEYS))
async def test_none_is_always_accepted_and_drops_the_model(client, key):
    hold(**{key: {"backend": "none", "model": "ignored"}})
    assert purposes.effective(key) == {"backend": "none", "model": None, "endpoint": None}
    # a purpose that is off never takes the instance down
    assert (await client.get("/api/health")).status_code == 200


def test_clearing_the_value_in_hmc_returns_todays_behaviour():
    hold(ai_embed_image=onnx(SIGLIP))
    assert recognition.active_model() == SIGLIP
    hold(ai_embed_image=None)
    assert recognition.active_model() == CLIP


# --- picture search: model ids and re-embed ---------------------------------

async def upload(client, token, colour, name, caption=None):
    r = await client.post("/api/memes/", headers=hdr(token),
                          files={"file": (name, picture(colour), "image/jpeg")},
                          data={"caption": caption} if caption else None)
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def rows():
    from conftest import test_session_factory
    async with test_session_factory() as db:
        got = (await db.execute(select(Meme.id, Meme.embedding, Meme.embedding_model)
                                .order_by(Meme.id))).all()
    return {r[0]: (r[2], len(r[1]) // 4 if r[1] else None, bytes(r[1]) if r[1] else None) for r in got}


async def test_rows_carry_the_model_id_they_were_made_with(client, auth_token, fakes):
    mid = await upload(client, auth_token, (230, 20, 20), "r.jpg")
    model, dim, _ = (await rows())[mid]
    assert (model, dim) == (CLIP, 512)


async def test_a_model_change_re_embeds_only_the_rows_of_the_other_id(
        client, auth_token, admin_token, fakes):
    from conftest import test_session_factory
    red = await upload(client, auth_token, (230, 20, 20), "a.jpg")
    blue = await upload(client, auth_token, (20, 20, 230), "b.jpg")
    hold(ai_embed_image=onnx(SIGLIP))
    third = await upload(client, auth_token, (250, 40, 10), "c.jpg")     # made by the new model
    before = (await rows())[third]
    assert before[0] == SIGLIP

    # until the job has run, picture search covers only rows of the active id
    async with test_session_factory() as db:
        assert [i for i, _ in await similarity.search(db, "red")] == [third]

    out = await reembed.run_once(test_session_factory)
    assert out["model"] == SIGLIP and out["total"] == 3 and out["done"] == 3 and out["failed"] == 0
    after = await rows()
    assert {after[red][:2], after[blue][:2]} == {(SIGLIP, 768)}
    assert after[third] == before, "a row already at the active id must not be touched"
    async with test_session_factory() as db:
        assert {i for i, _ in await similarity.search(db, "red")} >= {red, third}
    assert recognition.status()["reindex"]["running"] is False


async def test_the_job_also_embeds_rows_that_never_had_a_vector(client, auth_token, fakes):
    """HMC#336: 20 hmfoto rows had no vector, the job skipped them, and HMC
    refused to Measure a pool with a missing vector."""
    from conftest import test_session_factory
    kept = await upload(client, auth_token, (230, 20, 20), "a.jpg")
    bare = await upload(client, auth_token, (20, 20, 230), "b.jpg")
    before = (await rows())[kept]
    async with test_session_factory() as db:
        meme = await db.get(Meme, bare)
        meme.embedding, meme.embedding_model = None, None
        await db.commit()
    out = await reembed.run_once(test_session_factory)
    assert out == {"done": 2, "total": 2, "failed": 0, "model": CLIP}
    after = await rows()
    assert after[bare][:2] == (CLIP, 512)
    assert after[kept] == before, "a row already at the active id must not be touched"


async def test_none_stops_the_job_and_picture_search_falls_back_to_text(
        client, auth_token, admin_token, fakes):
    from conftest import test_session_factory
    mid = await upload(client, auth_token, (230, 20, 20), "a.jpg", caption="zebra crossing")
    hold(ai_embed_image={"backend": "none"})
    assert recognition.active_model() is None
    assert (await reembed.run_once(test_session_factory))["model"] is None
    assert (await rows())[mid][0] == CLIP, "off must leave the vectors alone"
    async with test_session_factory() as db:
        assert await similarity.search(db, "red") == []
    st = recognition.status()
    assert st["available"] is False and "off" in st["reason"]
    # text search still finds it
    r = await client.get("/api/search/?q=zebra", headers=hdr(auth_token))
    assert [m["id"] for m in r.json()] == [mid]


# --- OCR dispatch -----------------------------------------------------------

async def test_ocr_none_gives_no_text_and_leaves_text_source_null(
        client, auth_token, admin_token, monkeypatch):
    def boom(_p):
        raise AssertionError("an OCR reader ran with ai/ocr = none")
    monkeypatch.setattr("app.api.memes.extract_text_from_image", boom)
    monkeypatch.setattr(ppocr, "read", boom)
    hold(ai_ocr={"backend": "none"})
    mid = await upload(client, auth_token, (10, 10, 10), "n.jpg")
    from conftest import test_session_factory
    async with test_session_factory() as db:
        m = (await db.execute(select(Meme).where(Meme.id == mid))).scalar_one()
    assert m.ocr_text is None and m.text_source is None


async def test_ocr_tesseract_path_is_unchanged_and_ppocr_is_used_when_chosen(
        client, auth_token, admin_token, monkeypatch):
    monkeypatch.setattr("app.api.memes.extract_text_from_image", lambda _p: "from tesseract")
    monkeypatch.setattr(ppocr, "read", lambda _p: "из ppocr")
    from conftest import test_session_factory

    async def text_of(mid):
        from app import readlater
        await readlater.run_once(test_session_factory)
        async with test_session_factory() as db:
            return (await db.execute(select(Meme.ocr_text).where(Meme.id == mid))).scalar_one()

    assert await text_of(await upload(client, auth_token, (1, 2, 3), "t.jpg")) == "from tesseract"
    hold(ai_ocr=onnx("ppocrv5-eslav"))
    assert await text_of(await upload(client, auth_token, (4, 5, 6), "p.jpg")) == "из ppocr"


def test_ppocr_is_called_with_local_paths_only(tmp_path, monkeypatch):
    d = tmp_path / "ppocrv5-eslav"
    d.mkdir()
    for f in ppocr.FILES:
        (d / f).write_bytes(b"x")
    monkeypatch.setattr(recognition, "models_root", lambda: str(tmp_path))
    seen = {}

    class FakeRapidOCR:
        def __init__(self, params=None):
            seen["params"] = params

        def __call__(self, path):
            return types.SimpleNamespace(txts=("first line", " ", "вторая"))

    typings = types.ModuleType("rapidocr.utils.typings")
    for n in ("LangRec", "ModelType", "OCRVersion"):
        setattr(typings, n, types.SimpleNamespace(ESLAV="eslav", MOBILE="mobile", PPOCRV5="v5"))
    pkg = types.ModuleType("rapidocr")
    pkg.RapidOCR = FakeRapidOCR
    utils = types.ModuleType("rapidocr.utils")
    monkeypatch.setitem(sys.modules, "rapidocr", pkg)
    monkeypatch.setitem(sys.modules, "rapidocr.utils", utils)
    monkeypatch.setitem(sys.modules, "rapidocr.utils.typings", typings)

    assert ppocr.read("/x.jpg") == "first line\nвторая"
    p = seen["params"]
    for k in ("Det.model_path", "Rec.model_path", "Cls.model_path"):
        assert p[k].startswith(str(d)), k
    assert p["Rec.lang_type"] == "eslav" and p["Global.log_level"] == "error"


def test_ppocr_missing_files_degrade_to_no_text_and_never_construct_an_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(recognition, "models_root", lambda: str(tmp_path))
    pkg = types.ModuleType("rapidocr")
    pkg.RapidOCR = lambda **kw: pytest.fail("RapidOCR constructed without local files (it would download)")
    monkeypatch.setitem(sys.modules, "rapidocr", pkg)
    assert ppocr.read("/x.jpg") is None
    assert "missing model files" in ppocr._failed


# --- text.label -------------------------------------------------------------

async def test_text_label_none_answers_the_off_message(client, admin_token):
    from app.api import ai as ai_mod
    hold(ai_text_label={"backend": "none"})
    with pytest.raises(HTTPException) as e:
        await ai_mod.call_ai_api("hi")
    assert e.value.status_code == 503 and e.value.detail == "AI text features are off (HMC Models)"


async def test_text_label_goes_to_the_gateway_whatever_backend_is_held(client, admin_token, gateway):
    """The app does not pick or reach a model: a held `ollama`, cloud or default value all make the
    same gateway call, HMC resolves the purpose, and the app shows the household's value."""
    from app.api import ai as ai_mod
    from tests.conftest import answer
    gateway.reply = answer("ok")
    hold(ai_enabled=True, ai_text_label={"backend": "ollama", "model": "qwen3:8b", "endpoint": "http://llm.example:11434"})
    assert await ai_mod.call_ai_api("hi") == "ok"
    hold(ai_enabled=True, ai_text_label={"backend": "openai"})
    assert await ai_mod.call_ai_api("hi") == "ok"
    assert [c["purpose"] for c in gateway.calls] == ["text.label", "text.label"]
    assert all("model" not in c["input"] and "url" not in c["input"] for c in gateway.calls)


async def test_unheld_text_label_runs_the_default_behind_the_switch(client, gateway):
    """No panel provider any more (7.12.0): while HMC holds nothing the default purpose answers,
    and only once the household has switched AI on."""
    from app.api import ai as ai_mod
    from tests.conftest import answer
    with pytest.raises(HTTPException) as e:
        await ai_mod.call_ai_api("hi")
    assert e.value.detail == "AI integration not configured or disabled"
    assert gateway.calls == []
    gateway.reply = answer("ok")
    hold(ai_enabled=True)
    assert await ai_mod.call_ai_api("hi") == "ok"
    assert purposes.served("ai_text_label")[1] == {"provider": "local", "model": "qwen2.5:7b-instruct"}


# --- the core flow with every purpose off -----------------------------------

async def test_core_flow_works_with_every_purpose_none(client, auth_token, admin_token):
    hold(**{k: {"backend": "none"} for k in purposes.KEYS})
    mid = await upload(client, auth_token, (90, 90, 90), "core.jpg", caption="zebra crossing")
    r = await client.get("/api/search/?q=zebra", headers=hdr(auth_token))
    assert [m["id"] for m in r.json()] == [mid]
    assert (await client.get("/api/health")).status_code == 200
    st = (await client.get("/api/ai/status", headers=hdr(auth_token))).json()
    assert st["purposes"]["embed.image"]["backend"] == "none"
    assert st["purposes"]["embed.image"]["held"] is True


async def test_no_pass_starts_before_hmc_names_the_model(client, auth_token, fakes, monkeypatch):
    """Until the first copy the active model is a default, and a pass would replace every vector."""
    passes = []

    async def run_once():
        passes.append(recognition.active_model())
        return {"done": 0}
    monkeypatch.setattr(reembed, "run_once", run_once)
    await reembed.start()
    try:
        await asyncio.sleep(0.05)
        assert passes == []
        hold(ai_embed_image=onnx(SIGLIP))
        purposes.apply_embed()
        await asyncio.sleep(0.05)
        assert passes == [SIGLIP]
    finally:
        await reembed.stop()
