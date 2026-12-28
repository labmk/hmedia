"""Identity is HMC's (hmedia#281): the `hm-access/1` token, the level in its `apps` claim under
this deployment's name, one `users` row per person. No token is 401, a token without an entry is
403, HMC's own token is nobody's. The cookie path is tested beside the header (spec §3)."""
from __future__ import annotations

import time

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app import runtime
from app.api import auth as auth_mod
from app.models import User
from tests import hmc
from tests import conftest as _c


async def _row(username: str) -> User | None:
    async with _c.test_session_factory() as s:
        return (await s.execute(select(User).where(User.username == username))).scalar_one_or_none()


async def test_no_token_is_401(client: AsyncClient):
    r = await client.get("/api/memes/")
    assert r.status_code == 401


@pytest.mark.parametrize("bad", ["invalidtoken123", "a.b.c",
                                 "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ0ZXN0IiwiZXhwIjoxfQ.invalid"])
async def test_a_bad_token_is_401(client: AsyncClient, bad):
    r = await client.get("/api/memes/", headers={"Authorization": f"Bearer {bad}"})
    assert r.status_code == 401


async def test_a_tampered_token_is_401(client: AsyncClient):
    head, claims, sig = hmc.token("alice", "user").split(".")
    flipped = ("A" if sig[0] != "A" else "B") + sig[1:]
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {head}.{claims}.{flipped}"})
    assert r.status_code == 401


async def test_an_expired_token_is_401(client: AsyncClient):
    long_ago = int(time.time()) - 5000
    t = hmc.token("alice", "user", iat=long_ago, exp=long_ago + 900)
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {t}"})
    assert r.status_code == 401


async def test_a_token_without_an_entry_here_is_403(client: AsyncClient):
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {hmc.token('alice', None)}"})
    assert r.status_code == 403
    assert await _row("alice") is None          # no entry, no row


async def test_a_browser_without_an_entry_signs_in_once_more_then_is_refused(client: AsyncClient):
    """The grant may be newer than the cookie's token (hmkit#540): the first refusal drops
    `hm_access`, sets the one-shot marker and says `regrant`; with the marker it is the plain 403."""
    client.cookies.set("hm_access", hmc.token("alice", None))
    r = await client.get("/api/auth/me")
    assert r.status_code == 403 and r.json()["regrant"] is True
    assert "hm_regrant=1" in r.headers.get_list("set-cookie")[0]
    client.cookies.set("hm_access", hmc.token("alice", None))
    client.cookies.set("hm_regrant", "1")
    r = await client.get("/api/auth/me")
    assert r.status_code == 403 and "regrant" not in r.json()


async def test_a_bearer_call_without_an_entry_is_a_plain_403(client: AsyncClient):
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {hmc.token('alice', None)}"})
    assert r.status_code == 403 and "regrant" not in r.json()
    assert not any("hm_regrant=1" in c for c in r.headers.get_list("set-cookie"))


async def test_an_entry_for_another_deployment_is_not_an_entry_here(client: AsyncClient):
    """hmeme and hmfoto share this image and one HMC: the level is read under `mount.APP_ID`."""
    t = hmc.token("alice", None, apps={"some-other-app": "admin"})
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {t}"})
    assert r.status_code == 403


async def test_the_hm_access_cookie_signs_in(client: AsyncClient):
    hmc.sign_in(client, "alice", "user")
    r = await client.get("/api/auth/me")
    assert r.status_code == 200 and r.json()["username"] == "alice"


async def test_the_header_wins_over_the_cookie(client: AsyncClient):
    hmc.sign_in(client, "alice", "user")
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {hmc.token('bob', 'admin')}"})
    assert r.json()["username"] == "bob"


async def test_the_governor_is_nobody(client: AsyncClient):
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {hmc.governor_token()}"})
    assert r.status_code == 403


async def test_a_first_sign_in_creates_the_row_with_the_sentinel_email(client: AsyncClient):
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {hmc.token('alice', 'user')}"})
    assert r.status_code == 200
    me = r.json()
    assert (me["username"], me["role"], me["email"]) == ("alice", "user", "alice@hmc.invalid")
    row = await _row("alice")
    assert row.hmc_sub == "alice" and row.is_active is True


async def test_the_level_is_read_on_every_request_and_sets_the_role(client: AsyncClient):
    h = lambda lv: {"Authorization": f"Bearer {hmc.token('alice', lv)}"}   # noqa: E731
    assert (await client.get("/api/auth/me", headers=h("user"))).json()["role"] == "user"
    assert (await client.get("/api/auth/me", headers=h("admin"))).json()["role"] == "admin"
    assert (await client.get("/api/auth/me", headers=h("user"))).json()["role"] == "user"
    assert (await client.get("/api/auth/me", headers=h(None))).status_code == 403


async def test_the_menu_takes_hmcs_token_only(client: AsyncClient, auth_token, admin_token):
    """No route answers an admin's own token differently from a person's (HMC#557): the household
    controls are HMC's menu, and only the governor's token reaches them."""
    from tests import hmc
    for token in (auth_token, admin_token):
        r = await client.get("/api/menu/jobs", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 403
    r = await client.get("/api/menu/jobs", headers=hmc.menu_headers())
    assert r.status_code == 200


async def test_an_old_local_account_is_linked_once_by_its_username(client: AsyncClient):
    """Governed mode and the local sign-in named accounts by the handle: that row, with its
    uploads, is the person, linked once by `hmc_sub` and found by it afterwards."""
    async with _c.test_session_factory() as s:
        s.add(User(username="Alice", email="alice@old.example", is_active=True, role="user"))
        await s.commit()
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {hmc.token('alice', 'user')}"})
    assert r.status_code == 200
    async with _c.test_session_factory() as s:
        rows = (await s.execute(select(User).where(User.hmc_sub == "alice"))).scalars().all()
        assert [(u.username, u.email) for u in rows] == [("Alice", "alice@old.example")]


async def test_a_system_row_is_never_linked_by_name(client: AsyncClient):
    """`deleted` and the guest row own things and are nobody's login, whatever a handle says."""
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {hmc.token('deleted', 'user')}"})
    assert r.status_code == 200
    me = r.json()
    sys_row = await _row("deleted")
    assert sys_row.hmc_sub is None and sys_row.is_system is True
    assert me["username"] != "deleted"          # a row of its own, `deleted2`


async def test_people_from_hmc_get_rows_before_they_sign_in(client: AsyncClient):
    async with _c.test_session_factory() as s:
        await auth_mod.sync_people(s, [
            {"handle": "carol", "display": "Carol C", "email": "c@x.test", "level": "user"},
            {"handle": "dave", "display": "", "email": None, "level": "admin"},
            {"handle": "ghost", "display": "", "email": None, "level": "off"},
        ])
    carol, dave = await _row("carol"), await _row("dave")
    assert (carol.display_name, carol.role, carol.hmc_sub) == ("Carol C", "user", "carol")
    assert dave.role == "admin"
    assert await _row("ghost") is None


async def test_me_says_the_account_is_hmcs(client: AsyncClient, auth_token):
    me = (await client.get("/api/auth/me", headers={"Authorization": f"Bearer {auth_token}"})).json()
    assert me["managed"] is True and me["governed"] is True
    assert "hashed_password" not in me and "token_epoch" not in me


async def test_there_is_no_way_to_sign_in_here(client: AsyncClient, admin_token):
    """No login, register, password or delete-account route: HMC signs people in."""
    h = {"Authorization": f"Bearer {admin_token}"}
    for method, path in (("post", "/api/auth/token"), ("post", "/api/auth/register"),
                         ("put", "/api/auth/password"), ("post", "/api/auth/me/delete"),
                         ("post", "/api/auth/logout")):
        r = await getattr(client, method)(path, headers=h, json={})
        assert r.status_code in (404, 405), (path, r.status_code)


def test_runtime_is_the_only_copy():
    runtime.use({"theme": "dark"})
    assert runtime.theme() == "dark"
