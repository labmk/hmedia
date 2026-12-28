"""The downloadable troubleshooting package.

Asked for after "Upload complete: 8 / 31 Error" - a report that was true,
urgent and contained nothing anyone could act on, because the failure was a
CONNECTION error: the client saw "Network error" and the server log had no
entry, since the requests never arrived.

The tests that matter most here are the ones asserting what is NOT in it. A
diagnostics file is made to be forwarded.

The package is `diagnostics.build(db)`; HMC's menu (HMC#557) draws it as one page, the facts at
`/api/menu/diagnostics` and the log at `/api/menu/diagnostics/log`, for the governor only. The
download route and its browser half went with the Administration page.
"""
import io

import pytest
from httpx import AsyncClient
from PIL import Image

from app.api import diagnostics
from tests import hmc
from tests.conftest import test_session_factory


def an_image():
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color="red").save(buf, format="JPEG")
    buf.seek(0)
    return buf


async def _build() -> dict:
    async with test_session_factory() as db:
        return await diagnostics.build(db)


async def test_the_package_has_every_section(client: AsyncClient):
    body = await _build()
    assert body["schema"] == "hmedia-diagnostics/1"
    for key in ("app", "config", "counts", "storage", "limits", "capabilities", "log"):
        assert key in body, f"missing section {key}"


async def test_the_menu_nodes_are_the_governors_only(
    client: AsyncClient, auth_token: str, admin_token: str
):
    """The log describes who did what and when, even scrubbed of content."""
    for path in ("/api/menu/diagnostics", "/api/menu/diagnostics/log"):
        for tok in (auth_token, admin_token):
            resp = await client.get(path, headers={"Authorization": f"Bearer {tok}"})
            assert resp.status_code == 403, path
        assert (await client.get(path)).status_code == 401, path
    assert (await client.post("/api/admin/diagnostics", headers=hmc.menu_headers(),
                              json={})).status_code in (404, 405)


async def test_the_facts_node_answers_the_governor(client: AsyncClient):
    resp = await client.get("/api/menu/diagnostics", headers=hmc.menu_headers())
    assert resp.status_code == 200, resp.text
    values = resp.json()["values"]
    for key in ("uptime", "disk", "files", "memory", "cpu", "oom", "recognition", "statuses"):
        assert isinstance(values[key], str) and values[key], key


async def test_it_carries_no_secrets(client: AsyncClient, admin_token: str, test_user: dict):
    """The whole point. An allowlist, not a filter - so a setting added later
    is absent until somebody adds it here deliberately."""
    import json

    from app.config import settings

    body = await _build()
    text = json.dumps(body)
    # What the menu draws from it, too.
    text += json.dumps((await client.get("/api/menu/diagnostics",
                                         headers=hmc.menu_headers())).json())

    assert settings.SECRET_KEY not in text
    assert settings.DATABASE_URL not in text          # a DSN is a credential
    assert admin_token not in text
    assert test_user["email"] not in text
    # The dialect and driver are useful and safe; the URL is not - it carries
    # the credentials for anything that is not SQLite.
    assert body["config"]["database_dialect"].startswith("sqlite")
    assert "database_url" not in body["config"]


async def test_it_carries_no_meme_content(client: AsyncClient, auth_token: str):
    """Filenames and OCR text are the user's, and a forwarded file must not
    take them along."""
    import json

    await client.post("/api/memes/",
                      headers={"Authorization": f"Bearer {auth_token}"},
                      files={"file": ("a-very-private-name.jpg", an_image(), "image/jpeg")},
                      data={"caption": "confidential-tag"})

    body = await _build()
    text = json.dumps(body)
    text += json.dumps((await client.get("/api/menu/diagnostics/log?lines=500",
                                         headers=hmc.menu_headers())).json())
    assert "a-very-private-name" not in text
    assert "confidential-tag" not in text
    # But the COUNT is there, because that is the diagnostic.
    assert body["counts"]["memes"] >= 1


async def test_it_states_the_capabilities_that_caused_a_wrong_diagnosis(client: AsyncClient):
    """HEIC support is stated because its absence was the FIRST diagnosis of
    the reported upload failure - and being able to read it off would have
    settled that in one round instead of several."""
    caps = (await _build())["capabilities"]
    assert "heif" in caps
    assert "tesseract_version" in caps or "tesseract" in caps


async def test_it_includes_the_recent_log(client: AsyncClient, auth_token: str):
    """The person who needs this has a browser, not a shell on the box.

    setup_logging() is called explicitly: the ring buffer is filled by the JSON
    formatter, and the formatter is installed in the LIFESPAN, which the test
    suite does not run (see test_startup.py). Without this the section would be
    empty here and full in production - a test asserting the opposite of the
    thing it is checking.
    """
    from app.logging import get_logger, setup_logging

    setup_logging()
    get_logger("hmedia.test").info("diagnostics_probe", extra={"marker": "xyzzy"})
    await client.get("/api/memes/", headers={"Authorization": f"Bearer {auth_token}"})
    body = await _build()
    assert body["log"]["kept"] > 0
    assert body["log"]["entries"], "the log section is empty"
    assert any(e.get("msg") == "diagnostics_probe" for e in body["log"]["entries"])


async def test_the_log_node_is_newest_first_and_bounded(client: AsyncClient):
    from app.logging import get_logger, setup_logging

    setup_logging()
    for n in range(8):
        get_logger("hmedia.test").info("diagnostics_order", extra={"n": n})
    resp = await client.get("/api/menu/diagnostics/log?lines=5", headers=hmc.menu_headers())
    assert resp.status_code == 200, resp.text
    lines = resp.json()["lines"]
    assert 0 < len(lines) <= 5
    # The request's own log lines are newer than the probes, so the probes come after them.
    seen = [ln for ln in lines if "diagnostics_order" in ln]
    assert seen, lines
    assert seen == sorted(seen, key=lambda ln: -int(ln.split('"n": ')[1].split("}")[0]))
    assert '"n": 7' in seen[0], "newest is not first"
    assert (await client.get("/api/menu/diagnostics/log?lines=0",
                             headers=hmc.menu_headers())).status_code == 422


async def test_the_log_is_bounded(client: AsyncClient):
    """A ring buffer, so it cannot grow without bound and stays forwardable."""
    from app.api.diagnostics import RECENT_LOG

    body = await _build()
    assert body["log"]["capacity"] == RECENT_LOG.maxlen
    assert body["log"]["kept"] <= RECENT_LOG.maxlen


async def test_it_reports_restart_evidence(client: AsyncClient):
    """Uptime, because the reported bug WAS a restart: the liveness probe timed
    out under load and killed the app mid-upload. An uptime shorter than the
    batch that just failed is the tell."""
    body = await _build()
    assert body["app"]["uptime_seconds"] >= 0
    assert body["app"]["started_at"]
    assert body["app"]["version"]
