"""What the internet may reach, now that there IS an internet path.

hmeme is published through a Cloudflare Tunnel (1.3.0), and **WAN traffic
reaches the app on localhost without traversing Traefik** — so nothing is
protected by being "LAN-only" unless the app checks it itself. Two routes were
exactly that: `/api/auth/register`, which created an account for anybody who
asked, and `/api/metrics`.

The gate is the interesting half, and the way it goes wrong is not obvious: a
caller sends their own `X-Forwarded-For` and **Cloudflare appends to it rather
than replacing it**, so a gate reading the leftmost entry is opened by
`X-Forwarded-For: 127.0.0.1` from anywhere on the internet.
"""
import pytest
from httpx import AsyncClient

from app.config import settings


# A REAL routable address. Not 203.0.113.9, which is what a test like this gets
# written with by habit and which proves nothing: measured on this image's
# Python 3.11, `ipaddress.ip_address("203.0.113.9").is_global` is **False** -
# the documentation ranges are not globally routable - so the gate admits it,
# correctly, and a test asserting either outcome passes for the wrong reason.
# (`is_private` is True for it here too; hmtrip's copy of this comment says
# otherwise, which was right on an older CPython and is not on this one.)
#
# Nothing is lost by admitting a documentation address: an attacker cannot have
# one as their real source, because Cloudflare appends the address it saw.
PUBLIC = "8.8.8.8"
DOC = "203.0.113.9"


# ---------------------------------------------------------------- the version

async def test_the_shell_is_told_what_it_needs_before_anyone_signs_in(client: AsyncClient):
    """`/api/version` is unauthenticated because the page is drawn before it has
    credentials (HMC's sign-in, since 7.00.0), and it offers no registration or guest door."""
    body = (await client.get("/api/version")).json()
    assert "version" in body and "profile" in body
    assert "registration" not in body and "anon" not in body


# --------------------------------------------------------------------- metrics

async def test_metrics_answers_a_local_caller(client: AsyncClient):
    resp = await client.get("/api/metrics")
    assert resp.status_code == 200
    assert "hm_media_" in resp.text


@pytest.mark.parametrize("headers", [
    {"X-Forwarded-For": PUBLIC},
    # THE ONE THAT MATTERS. Cloudflare appends, so a request from the internet
    # arrives as "<forged>, <real>" - and a gate reading the leftmost entry
    # sees 127.0.0.1 and opens.
    {"X-Forwarded-For": f"127.0.0.1, {PUBLIC}"},
    {"X-Forwarded-For": f"192.168.1.9, {PUBLIC}"},
    # Cloudflare sets this itself, so its presence alone means WAN.
    {"CF-Connecting-IP": PUBLIC},
    {"CF-Connecting-IP": "127.0.0.1"},
])
async def test_metrics_refuses_anything_that_came_from_outside(client, headers):
    resp = await client.get("/api/metrics", headers=headers)
    assert resp.status_code == 404, f"{headers} got {resp.status_code}"


async def test_a_documentation_address_is_admitted_and_that_is_correct(
    client: AsyncClient
):
    """Written down because it is the assertion that gets made by mistake.

    203.0.113.0/24 is not globally routable, so the gate treats it as local -
    and a test that uses it to stand in for "the internet" is checking nothing.
    Real traffic cannot arrive with it as the address Cloudflare appends.
    """
    resp = await client.get("/api/metrics", headers={"X-Forwarded-For": DOC})
    assert resp.status_code == 200


async def test_an_unparseable_header_decides_nothing(client: AsyncClient):
    """A header we cannot read must not be able to close the gate either - the
    scrape has to keep working past a proxy that writes something odd."""
    resp = await client.get("/api/metrics", headers={"X-Forwarded-For": "not-an-address"})
    assert resp.status_code == 200


async def test_a_token_lets_a_deliberate_remote_scraper_in(client, monkeypatch):
    monkeypatch.setattr(settings, "METRICS_TOKEN", "s3cret-scrape-token")
    h = {"X-Forwarded-For": PUBLIC}
    assert (await client.get("/api/metrics", headers=h)).status_code == 404
    assert (await client.get("/api/metrics", headers={
        **h, "Authorization": "Bearer wrong"})).status_code == 404
    assert (await client.get("/api/metrics", headers={
        **h, "Authorization": "Bearer s3cret-scrape-token"})).status_code == 200


async def test_no_token_means_nobody_not_anybody(client: AsyncClient):
    """An unset token must not degrade into an open endpoint."""
    assert settings.METRICS_TOKEN == ""
    resp = await client.get("/api/metrics", headers={
        "X-Forwarded-For": PUBLIC, "Authorization": "Bearer "})
    assert resp.status_code == 404


# ------------------------------------------------------- everything else, still

async def test_a_picture_still_needs_a_credential_from_the_internet(client: AsyncClient):
    """The reason the cookie exists at all: an <img> cannot send an
    Authorization header, so the file route authenticates by HMC's `hm_access`
    cookie. It must still refuse a request that carries neither."""
    resp = await client.get("/api/memes/1/file", headers={"CF-Connecting-IP": PUBLIC})
    assert resp.status_code == 401
