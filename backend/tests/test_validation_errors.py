"""What a rejected form tells the person filling it in.

Reported as "cannot create a new user", and there were two faults behind it,
neither of them in the creation logic:

  1. A 422 body carried `detail` as a LIST of objects. Every client that does
     `new Error(body.detail)` - which is what this app's own `api.js` did -
     renders `[object Object]`. So the rule was checked, was sent, and was
     never once readable by the person it was refusing.

  2. The same body echoed the submitted value back in `input`. On a credential
     form that value is the SECRET, so fixing (1) naively would have printed
     it on screen.

The account forms are gone (HMC creates people, 7.00.0) and so is the AI panel, the last form
that took a secret (7.12.0: HMC holds it); the handler is the app's and stays, so these pin it on
a person's route with a body that can be refused, a new person (`POST /api/people/`; the admin
bulk verb they used went to HMC's menu, HMC#557). The submitted value is a name over the limit,
which stands in for a secret.
"""
import pytest
from httpx import AsyncClient

from app.config import settings

URL = "/api/people/"
SECRET = "s3cret-" + "x" * 250     # over the field's limit on purpose: it must be REJECTED and not echoed


@pytest.fixture(autouse=True)
def photos(monkeypatch):
    """People are a photos-profile thing; the form is only there."""
    monkeypatch.setattr(settings, "PROFILE", "photos")


def h(token):
    return {"Authorization": f"Bearer {token}"}


async def test_a_rejected_value_comes_back_as_a_sentence(client: AsyncClient, auth_token: str):
    resp = await client.post(URL, headers=h(auth_token), json={"name": SECRET})
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert isinstance(detail, str), "a list of objects renders as [object Object]"
    assert "name" in detail


async def test_the_body_does_not_echo_the_secret(client: AsyncClient, auth_token: str):
    """The one thing on this form that must never travel back."""
    resp = await client.post(URL, headers=h(auth_token), json={"name": SECRET})
    assert SECRET not in resp.text


async def test_the_field_is_named_when_several_are_wrong(client: AsyncClient, auth_token: str):
    """A form with two faults must say which two, or the second one is a
    surprise after the first is fixed."""
    resp = await client.post(URL, headers=h(auth_token),
                            json={"name": "", "federated_uri": "https://x/" + "y" * 600})
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert "name" in detail and "federated_uri" in detail


async def test_problems_are_also_machine_readable(client: AsyncClient, auth_token: str):
    """`detail` is for a person; `problems` is for a form that wants to mark
    the offending field. Neither carries the value."""
    resp = await client.post(URL, headers=h(auth_token), json={"name": SECRET})
    problems = resp.json()["problems"]
    assert [p["field"] for p in problems] == ["name"]
    assert all(set(p) == {"field", "message"} for p in problems)


async def test_a_valid_value_still_saves(client: AsyncClient, auth_token: str):
    """The guard against fixing the message and breaking the path."""
    resp = await client.post(URL, headers=h(auth_token), json={"name": "Somebody"})
    assert resp.status_code == 200, resp.text
