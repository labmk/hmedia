"""Prometheus metrics (PRQ-1.3).

OpenTelemetry was rejected on 2026-08-29: this host already scrapes with
Prometheus, so four numbers in the text exposition format are answered by the
monitoring that exists. These tests pin the names, the types and the toggle.
"""
import io

import pytest
from httpx import AsyncClient
from PIL import Image

from app.config import settings
from app.metrics import counters


def image_bytes(color="red"):
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=color).save(buf, format="JPEG")
    buf.seek(0)
    return buf


@pytest.fixture(autouse=True)
def _clean_counters():
    counters.reset()
    yield
    counters.reset()


@pytest.fixture
def metrics_on():
    before = settings.METRICS_ENABLED
    settings.METRICS_ENABLED = True
    yield
    settings.METRICS_ENABLED = before


async def test_metrics_exposes_all_four(client: AsyncClient, metrics_on):
    """TC-1.3.1: the four required metrics are present, in Prometheus format."""
    resp = await client.get("/api/metrics")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    body = resp.text
    for name in ("hm_media_running", "hm_media_item_count",
                 "hm_media_users_count"):
        assert f"# HELP {name} " in body, f"{name} has no HELP line"
        assert f"# TYPE {name} " in body, f"{name} has no TYPE line"
        assert f"\n{name} " in "\n" + body, f"{name} has no sample"


async def test_counts_are_gauges_not_counters(client: AsyncClient, metrics_on):
    """Memes and users are deletable.

    A Prometheus counter may only go up; declaring a deletable population as a
    counter makes rate() read a deletion as a process restart and draw a spike.
    """
    body = (await client.get("/api/metrics")).text
    assert "# TYPE hm_media_item_count gauge" in body
    assert "# TYPE hm_media_users_count gauge" in body
    # Sign-ins and the guest switch are not here since 7.00.0: HMC signs people in.
    assert "hm_media_users_login_count" not in body and "hm_media_anon_enabled" not in body


async def test_counts_agree_with_the_database(
    client: AsyncClient, auth_token: str, metrics_on
):
    """A metric that does not match the thing it measures is worse than none."""
    before = _value(await client.get("/api/metrics"), "hm_media_item_count")

    await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("a.jpg", image_bytes("red"), "image/jpeg")},
    )
    after = _value(await client.get("/api/metrics"), "hm_media_item_count")
    assert after == before + 1


async def test_metrics_needs_no_authentication(client: AsyncClient, metrics_on):
    """Prometheus does not sign in, and a metric you can only read while
    authenticated is one you cannot see when authentication is what is broken."""
    resp = await client.get("/api/metrics")
    assert resp.status_code == 200


async def test_metrics_disabled_returns_404(client: AsyncClient):
    """TC-1.3.2. 404, not an empty 200 - an empty body is indistinguishable
    from a broken exporter."""
    before = settings.METRICS_ENABLED
    settings.METRICS_ENABLED = False
    try:
        resp = await client.get("/api/metrics")
        assert resp.status_code == 404
    finally:
        settings.METRICS_ENABLED = before


async def test_metrics_expose_no_content(client: AsyncClient, auth_token: str, metrics_on):
    """Counts, never content. A scrape endpoint is unauthenticated, so anything
    in it is public."""
    await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        files={"file": ("secret-holiday-photo.jpg", image_bytes("blue"), "image/jpeg")},
    )
    body = (await client.get("/api/metrics")).text
    assert "secret-holiday-photo" not in body
    assert "testuser" not in body


def _value(resp, name: str) -> float:
    for line in resp.text.splitlines():
        if line.startswith(f"{name} "):
            return float(line.split(" ", 1)[1])
    raise AssertionError(f"{name} not in metrics output:\n{resp.text}")


async def test_every_declared_series_is_exposed(client: AsyncClient, metrics_on):
    """Contract 1.10 §12 (HMC#62 part 5): HMC draws a panel per declared series, so a name the
    exposition lacks would be an empty panel."""
    from tests.test_mount_s4 import hc
    obs = (await client.get("/.well-known/hm-app.json")).json()["observability"]
    text = (await client.get("/" + obs["metrics"])).text
    missing = [s["name"] for s in obs["series"] if not hc.series_seen(text, s["name"])]
    assert not missing and len({s["name"] for s in obs["series"]}) == len(obs["series"])
