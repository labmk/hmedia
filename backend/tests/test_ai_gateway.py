"""Every generative call goes to HMC's gateway, and the app holds no provider (contract 2.20).

WHAT THIS FILE IS GUARDING, in the order the bugs would arrive.

1. **A call that does not reach the gateway as asked.** The app names a purpose, a job and an
   input; HMC picks the model. A call that sent the wrong purpose, no job or a picture that is not
   the thumbnail would be metered and answered wrongly with nothing failing.

2. **A failure that is not the app's existing failure path.** `none` is a feature off, an HMC
   that cannot answer is an honest no-answer; neither is a 500.

3. **The model is HMC's and nowhere else.** The Administration AI routes and the provider keys are
   gone; the document says the app calls through the gateway, and the answer names the model HMC
   ran.

The stand-in for HMC is `tests/conftest.py` `gateway`: it records the call and answers.
"""
import json

import pytest
from fastapi import HTTPException
from httpx import AsyncClient

from app import aiassist, hmai, purposes, runtime
from tests.conftest import answer


def test_the_app_holds_no_provider_key_or_registry():
    from app.settings_schema import KEYS
    assert not {"ai_openai_key", "ai_claude_key", "ai_gemini_key"} & set(KEYS)
    assert not hasattr(aiassist, "PROVIDERS")


@pytest.mark.parametrize("key", ["ai_text_label", "ai_describe"])
def test_served_shows_the_household_value_and_off(key):
    # no value held: the default, a local Ollama
    state, info, _ = purposes.served(key)
    assert state == "ok" and info["provider"] == "local"
    assert info["model"] == purposes.PURPOSES[key]["default"]["model"]
    # a cloud backend needs no key here: HMC holds it, and answers the call if it is missing
    runtime.use({key: {"backend": "anthropic", "model": "claude-x"}})
    state, info, _ = purposes.served(key)
    assert state == "ok" and info == {"provider": "claude", "model": "claude-x"}
    runtime.use({key: {"backend": "none"}})
    state, info, why = purposes.served(key)
    assert (state, info) == ("off", None) and why == purposes.OFF_WORDS[key]


async def test_a_text_call_sends_purpose_job_and_input_to_the_gateway(gateway):
    runtime.use({"ai_enabled": True})
    from app.api import ai as ai_mod
    gateway.reply = answer("42")
    assert await ai_mod.call_ai_api("which one", "pick a meme") == "42"
    assert await ai_mod.call_ai_api("which one", "pick a meme") == "42"
    first, again = gateway.calls
    assert first["purpose"] == "text.label" and first["rung"] == "basic"
    assert first["input"] == {"system": "pick a meme", "prompt": "which one", "format": "text"}
    # the same question is the same item on HMC's meter, within the 128 characters HMC takes
    assert first["job"] == again["job"] and 0 < len(first["job"]) <= 128


async def test_a_json_answer_is_asked_for_as_json(gateway):
    runtime.use({"ai_enabled": True})
    from app.api import ai as ai_mod
    gateway.reply = answer('{"title": "x"}')
    await ai_mod.call_ai_api("a meme", "reply as JSON", fmt="json")
    assert gateway.calls[0]["input"]["format"] == "json"


async def test_folder_dates_ask_text_label_once_for_the_whole_list(gateway):
    gateway.reply = answer(json.dumps({"2019": "2019", "holidays": None}))
    got = await aiassist.read_folder_dates(["2019", "holidays"])
    assert got == {"2019": "2019", "holidays": None}
    (call,) = gateway.calls
    assert call["purpose"] == "text.label" and call["input"]["format"] == "json"
    assert json.loads(call["input"]["prompt"]) == ["2019", "holidays"]


@pytest.mark.parametrize("fail,words", [
    (hmai.Unavailable("HMC unreachable: refused"), "AI service unavailable"),
    (hmai.Unusable("the answer was empty"), "AI service unavailable"),
    (hmai.LadderEnd("no rung left"), "AI service unavailable"),
    (hmai.Refused("not allowed"), "AI service unavailable"),
    (hmai.NoModel("no_model"), "AI text features are off"),
])
async def test_a_failed_text_call_is_the_existing_no_answer(gateway, fail, words):
    runtime.use({"ai_enabled": True})
    from app.api import ai as ai_mod
    gateway.reply = fail
    with pytest.raises(HTTPException) as e:
        await ai_mod.call_ai_api("hi", "system")
    assert e.value.status_code == 503 and words in e.value.detail


async def test_the_describe_button_sends_the_thumbnail_and_names_the_model_that_answered(
        client: AsyncClient, auth_token: str, gateway):
    from tests.test_describe import upload
    runtime.use({"ai_enabled": True, "ai_describe": {"backend": "ollama", "model": "held-model"}})
    gateway.reply = answer(" a red square ", model="ollama/ran-model")
    mid = (await upload(client, auth_token)).json()["id"]
    got = await client.post(f"/api/ai/describe/{mid}",
                            headers={"Authorization": f"Bearer {auth_token}"})
    body = got.json()
    assert got.status_code == 200, got.text
    if body.get("reason") == "no_thumbnail":
        pytest.skip("no thumbnail in this environment")
    assert body["source"] == "model" and body["text"] == "a red square"
    assert body["model"] == "ollama/ran-model"      # HMC's pick, not the household's value
    (call,) = gateway.calls
    assert call["purpose"] == "vision.describe" and call["job"].startswith("describe:")
    assert isinstance(call["input"]["images"][0], bytes) and call["input"]["images"][0][:2] == b"\xff\xd8"


@pytest.mark.parametrize("fail,reason", [
    (hmai.NoModel("no_model"), "unconfigured"),         # HMC says the purpose is off
    (hmai.Unavailable("HMC unreachable: refused"), "unreachable"),
    (hmai.LadderEnd("no rung left"), "unreachable"),
])
async def test_a_describe_the_gateway_cannot_answer_says_why(
        client: AsyncClient, auth_token: str, gateway, fail, reason):
    from tests.test_describe import upload
    runtime.use({"ai_enabled": True})
    gateway.reply = fail
    mid = (await upload(client, auth_token)).json()["id"]
    got = await client.post(f"/api/ai/describe/{mid}",
                            headers={"Authorization": f"Bearer {auth_token}"})
    body = got.json()
    if body.get("reason") == "no_thumbnail":
        pytest.skip("no thumbnail in this environment")
    assert got.status_code == 200 and body["source"] == "no_answer" and body["reason"] == reason


@pytest.mark.parametrize("method,path", [
    ("get", "/api/admin/ai-config"),
    ("put", "/api/admin/ai-config"),
    ("post", "/api/admin/ai-config/test"),
])
async def test_the_administration_ai_routes_are_gone(client: AsyncClient, admin_token: str, method, path):
    """AI is set in HMC: an admin's token reaches no route that would store a model, a switch or
    a key here."""
    r = await getattr(client, method)(path, headers={"Authorization": f"Bearer {admin_token}"},
                                      **({"json": {"ai_enabled": "1"}} if method == "put" else {}))
    assert r.status_code in (404, 405), (path, r.status_code)
