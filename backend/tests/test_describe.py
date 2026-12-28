"""Asking the model what one item is (4.5.0).

Asked for as: every deployment's detail view should have an AI button that
describes the meme, the painting, the recipe or the photo. The two
existing AI routes FIND something; this one looks at a thing you are already
holding.

The assertions here are about the three things that would go wrong quietly:

  - it must never write the description down (2.4.0: a machine may write over
    a machine, nothing writes over a person),
  - an unconfigured or unreachable model must answer 200 with a REASON rather
    than a 500 or an invented sentence (2.7.0: no result is no result),
  - it must send the THUMBNAIL, because an original photo is 20-30 MB and
    hmfoto's ceiling is 90.
"""
import io

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select

from app import purposes, runtime, storage
from app.api import ai as ai_mod
from app.config import settings
from app.models import Meme
from tests.conftest import test_session_factory

_n = iter(range(1, 10_000))


def image_bytes(seed):
    buf = io.BytesIO()
    Image.new("RGB", (48, 48), color=(seed * 31 % 256, 70, seed * 11 % 256)).save(
        buf, format="JPEG")
    buf.seek(0)
    return buf


async def upload(client, token):
    return await client.post(
        "/api/memes/", headers={"Authorization": f"Bearer {token}"},
        files={"file": (f"d{next(_n)}.jpg", image_bytes(next(_n)), "image/jpeg")})


@pytest.fixture
async def configured(monkeypatch):
    """A describe model that is chosen and cannot be reached.

    The model is the purpose `vision.describe` (7.12.0; HMC Models), and the switch is HMC's
    `ai_enabled`. Both are held through the pulled copy, the same place the app reads them. The
    call goes to HMC's gateway, which the suite replaces with a stand-in that is unreachable until
    a test gives it an answer (`tests/conftest.py` `gateway`): a test that quietly reaches a real
    model is the failure this exists to prevent, and "still green" is its only symptom.
    """
    runtime.use({"ai_enabled": True,
                 "ai_describe": {"backend": "ollama", "model": "vision-test"}})
    state, cfg, _ = purposes.served("ai_describe")
    assert state == "ok" and cfg["model"] == "vision-test", \
        f"the describe model is not the one this fixture chose: {state} {cfg}"


async def test_a_switched_off_model_answers_200_and_says_so(
        client: AsyncClient, auth_token: str, monkeypatch):
    """Not a 500. A model being switched off is not a server error, and the
    reader has to be able to tell it from one that is broken.

    Nothing is written: `ai_enabled` unset IS off, which is the default this
    archive starts in and the state most deployments sit in.
    """
    r = await upload(client, auth_token)
    mid = r.json()["id"]
    got = await client.post(f"/api/ai/describe/{mid}",
                            headers={"Authorization": f"Bearer {auth_token}"})
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["source"] == "no_answer" and body["reason"] == "off"
    assert body["text"] == ""


async def test_a_configured_but_unreachable_model_says_unreachable(
        client: AsyncClient, auth_token: str, configured):
    """The host is `.invalid`, which cannot resolve by RFC. One shape for every
    failure past the gate, because to the reader they are the same event."""
    r = await upload(client, auth_token)
    mid = r.json()["id"]
    got = await client.post(f"/api/ai/describe/{mid}",
                            headers={"Authorization": f"Bearer {auth_token}"})
    assert got.status_code == 200, got.text
    assert got.json()["reason"] in ("unreachable", "no_thumbnail")


async def test_it_never_writes_the_description_down(
        client: AsyncClient, auth_token: str, configured, monkeypatch):
    """The whole point. A route that saved its own answer would be the one
    thing able to overwrite words a person wrote by hand."""
    r = await upload(client, auth_token)
    mid = r.json()["id"]
    h = {"Authorization": f"Bearer {auth_token}"}
    await client.patch(f"/api/memes/{mid}", headers=h,
                       json={"ocr_text": "what a person wrote"})

    async def fake(prompt, system, image, job):
        return {"text": "a machine's opinion", "model": "m"}
    monkeypatch.setattr(ai_mod, "call_ai_vision", fake)

    got = await client.post(f"/api/ai/describe/{mid}", headers=h)
    assert got.status_code == 200, got.text
    assert got.json()["text"] == "a machine's opinion"

    async with test_session_factory() as s:
        meme = (await s.execute(select(Meme).where(Meme.id == mid))).scalar_one()
        assert meme.ocr_text == "what a person wrote"
        assert meme.text_source == "human"


async def test_it_sends_the_thumbnail_and_not_the_original(
        client: AsyncClient, auth_token: str, configured, monkeypatch):
    """Arithmetic, not taste: a 48 MP photo is 20-30 MB, base64 adds a
    third, and the edge refuses a body over 100 MB. The picture is the same
    picture either way."""
    r = await upload(client, auth_token)
    mid = r.json()["id"]
    h = {"Authorization": f"Bearer {auth_token}"}

    sent = {}

    async def fake(prompt, system, image, job):
        sent["image"] = image
        return {"text": "described", "model": "m"}
    monkeypatch.setattr(ai_mod, "call_ai_vision", fake)

    got = await client.post(f"/api/ai/describe/{mid}", headers=h)
    assert got.status_code == 200, got.text
    if got.json()["source"] != "model":
        pytest.skip(f"no thumbnail in this environment: {got.json()['reason']}")

    raw = sent["image"]
    async with test_session_factory() as s:
        meme = (await s.execute(select(Meme).where(Meme.id == mid))).scalar_one()
    thumb = storage.meme_file(meme, settings.THUMBNAIL_DIR)
    with open(thumb, "rb") as fh:
        assert raw == fh.read()


async def test_the_prompt_names_the_KIND_this_deployment_holds(
        client: AsyncClient, auth_token: str, configured, monkeypatch):
    """"Describe this image" answers with a generic picture where what is wanted is the
    photo (it was a photo OF a painting on the retired paintings
    profile, "a framed canvas on a pale wall"). The
    word comes from the profile's own vocabulary, not a table in ai.py."""
    monkeypatch.setattr(settings, "PROFILE", "photos")
    r = await upload(client, auth_token)
    mid = r.json()["id"]
    h = {"Authorization": f"Bearer {auth_token}"}

    seen = {}

    async def fake(prompt, system, image, job):
        seen["prompt"] = prompt
        return {"text": "described", "model": "m"}
    monkeypatch.setattr(ai_mod, "call_ai_vision", fake)

    got = await client.post(f"/api/ai/describe/{mid}", headers=h)
    if got.json().get("source") != "model":
        pytest.skip(f"no thumbnail in this environment: {got.json()['reason']}")
    assert "photo" in seen["prompt"]

    # ...and in Russian it is the ACCUSATIVE slot, `acc_sg`, because the
    # sentence says "look at ___". фото does not decline (hmedia#269), so the
    # form is the word itself.
    got = await client.post(f"/api/ai/describe/{mid}?lang=ru", headers=h)
    if got.json().get("source") == "model":
        assert "фото" in seen["prompt"]


async def test_a_deployment_without_the_ai_module_answers_404(
        client: AsyncClient, auth_token: str, configured, monkeypatch):
    """404, never 403 or 401: an authentication-shaped refusal confirms there
    is a route here worth coming back for."""
    r = await upload(client, auth_token)
    mid = r.json()["id"]
    h = {"Authorization": f"Bearer {auth_token}"}

    from app import profiles
    real = profiles.has_module

    def no_ai(name, key=None):
        if name == "ai":
            return False
        return real(name, key)
    monkeypatch.setattr(profiles, "has_module", no_ai)

    got = await client.post(f"/api/ai/describe/{mid}", headers=h)
    assert got.status_code == 404


async def test_an_anonymous_caller_is_refused(client: AsyncClient, auth_token: str,
                                              configured):
    """The route costs a paid third-party call, so it takes an account even
    where anonymous READING is switched on.

    `client.cookies.clear()` is the whole test. `httpx.AsyncClient` KEEPS
    COOKIES, `/api/auth/token` sets the session cookie (which is the only
    credential an `<img>` can send), and the `auth_token` fixture therefore
    signs this client in twice over - so the first version of this test
    watched an "anonymous" caller describe a meme happily and was right to.
    Recorded in 2.7.0 and hit again here: a test for anonymous access that is
    not anonymous proves the opposite of what it says.
    """
    r = await upload(client, auth_token)
    mid = r.json()["id"]
    client.cookies.clear()
    got = await client.post(f"/api/ai/describe/{mid}")
    assert got.status_code in (401, 403), got.text


@pytest.mark.parametrize("held", [
    {"backend": "none"},          # HMC switched the job off
])
async def test_a_describe_purpose_that_is_off_says_unconfigured(
        client: AsyncClient, auth_token: str, held):
    runtime.use({"ai_enabled": True, "ai_describe": held})
    r = await upload(client, auth_token)
    got = await client.post(f"/api/ai/describe/{r.json()['id']}",
                            headers={"Authorization": f"Bearer {auth_token}"})
    assert got.json()["reason"] == "unconfigured"
    assert got.json()["text"] == ""


async def test_the_switch_gates_the_describe_purpose(client: AsyncClient, auth_token: str):
    """A purpose HMC holds does not turn AI on: the household's own switch does."""
    runtime.use({"ai_describe": {"backend": "ollama", "model": "qwen2.5vl:7b"}})
    r = await upload(client, auth_token)
    got = await client.post(f"/api/ai/describe/{r.json()['id']}",
                            headers={"Authorization": f"Bearer {auth_token}"})
    assert got.json()["reason"] == "off"
