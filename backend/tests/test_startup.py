"""The application's startup path.

None of the other tests exercise it: httpx's ASGITransport does not run the
lifespan, so `main.lifespan` had an unconditional `NameError` (it used
`async_session_factory` and `create_fts_table` without importing them) while 68
tests passed. The app could not start at all. These tests run the real lifespan.
"""
import os
import pytest
from sqlalchemy import text
from httpx import AsyncClient, ASGITransport

from main import app
from app.database import create_fts_table
from app.config import settings
from conftest import test_session_factory, test_engine


async def test_lifespan_starts_and_stops():
    """TC-STARTUP-001: the app's lifespan completes. Guards the NameError.

    **The router is snapshotted and put back**, and that is not tidiness.
    `app` is a module-level singleton shared by the whole session, and the
    lifespan calls `plugin_manager.register_routes(app)` - which registers the
    Telegram plugin as loaded from `PLUGINS_DIR`, i.e. with its placeholder
    config, so `configured` is False. Those routes stay on the app for every
    test that follows.

    `test_telegram_onboarding.py` then registers its own, properly configured,
    plugin instance - but the leaked route matches first, and its closure holds
    the unconfigured `self`. So `test_onboarding_answers_an_admin` saw
    `configured: False`, passed when run alone, and failed in the full suite.
    It had been failing that way for weeks.

    The `routes` fixture in that file already does exactly this, and says why:
    a router appended to a session-scoped app leaks into every later test. The
    lifespan is the other place that appends and was the one not putting it
    back.
    """
    before = list(app.router.routes)
    try:
        async with app.router.lifespan_context(app):
            pass
    finally:
        app.router.routes[:] = before


async def test_fts_table_and_triggers_accept_an_insert(setup_database):
    """TC-STARTUP-002: a meme INSERT survives the FTS sync triggers.

    A trigger named a table that did not exist - `tag` where the table was
    `tags` - so once the FTS table existed every upload failed with
    "no such table: main.tag". It went unseen because the table was only ever
    created in the lifespan, which nothing ran.
    """
    async with test_session_factory() as session:
        assert await create_fts_table(session) is True

    async with test_session_factory() as session:
        row = await session.execute(
            text("SELECT name FROM sqlite_master WHERE name = 'memes_fts'")
        )
        assert row.first() is not None

        await session.execute(text(
            "INSERT INTO users (username, email, is_active, role) "
            "VALUES ('fts', 'fts@example.com', 1, 'user')"
        ))
        await session.execute(text(
            "INSERT INTO memes (filename, original_filename, file_size, mime_type, "
            "content_hash, ocr_text, uploader_id) "
            "VALUES ('f.jpg', 'f.jpg', 1, 'image/jpeg', 'hash1', 'hello world', 1)"
        ))
        await session.commit()

        fts = await session.execute(
            text("SELECT meme_id, ocr_text FROM memes_fts WHERE ocr_text MATCH 'hello'")
        )
        assert fts.fetchall() == [(1, "hello world")]


async def test_version_is_reported_from_the_version_file(client: AsyncClient):
    """TC-STARTUP-003: /api/version is unauthenticated and matches VERSION.

    The file is at the repo root in a checkout and at /app/VERSION in the image
    (the Dockerfile copies it in, never a --build-arg, so the running container
    and the record of it cannot drift). Both are checked, so this test is not
    one that quietly only runs in one of the two places.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (
        os.path.join(os.path.dirname(os.path.dirname(here)), "VERSION"),  # repo
        "/app/VERSION",                                                    # image
    ):
        if os.path.isfile(candidate):
            expected = open(candidate).read().strip()
            break
    else:
        raise AssertionError("no VERSION file found in either layout")

    response = await client.get("/api/version")
    assert response.status_code == 200
    assert response.json()["version"] == expected == settings.VERSION


async def test_the_frontend_directory_resolves():
    """main.py mounts the frontend as StaticFiles, and StaticFiles raises at
    CONSTRUCTION when the directory is missing.

    That is not a degraded API - it takes the whole process down before it can
    bind a port, and it is exactly what shipped: Dockerfile.backend copied only
    `backend/`, so the image could never start:

        RuntimeError: Directory '/app/../frontend/public' does not exist

    Nothing caught it because every test drives the ASGI app in-process, in a
    checkout, where `../frontend/public` is right there. This asserts the
    resolver finds a real directory, and `test_image_carries_the_frontend`
    below is the half that only passes inside the image.
    """
    import os
    from main import _frontend_dir

    found = _frontend_dir()
    assert found is not None, "no frontend directory resolved"
    assert os.path.isfile(os.path.join(found, "index.html"))


async def test_the_frontend_resolver_returns_none_when_there_is_none(monkeypatch):
    """An API-only deployment must degrade, not die.

    Reloading main.py with isdir stubbed was tried first and is too blunt - it
    breaks unrelated imports during the reload and the test then asserts about
    a half-built module. The resolver is the thing with the logic; the guard
    beside the mount is one line, and `test_image_serves_its_own_frontend`
    (docs/development.md) is what proves the whole path in the image.
    """
    import main as main_module

    monkeypatch.setattr(main_module.os.path, "isdir", lambda p: False)
    assert main_module._frontend_dir() is None


@pytest.mark.parametrize("path,expected", [
    ("/sw.js", "no-cache, no-store, must-revalidate"),
    ("/manifest.json", "no-cache, no-store, must-revalidate"),
    ("/app.js", "no-cache"),
    ("/styles/main.css", "no-cache"),
])
async def test_static_cache_headers(client: AsyncClient, path, expected):
    """These rules used to live in nginx.conf, which is no longer in the path.

    Each is load-bearing: a cached service worker is a cached APP, a cached
    manifest is a cached ICON URL (iOS holds one by URL forever), and app.js is
    not content-hashed so a long-lived copy pins a returning visitor to the
    previous build with no way to invalidate it.
    """
    response = await client.get(path)
    assert response.status_code == 200, path
    assert response.headers.get("cache-control") == expected


async def test_hashed_icons_are_immutable(client: AsyncClient):
    """The hash IS the version, so the bytes never change under a given URL."""
    import pathlib

    # Ask the app which directory it is SERVING, rather than computing one from
    # __file__. There are two layouts - `/frontend/public` in the image and
    # `../frontend/public` in a checkout - and main.py prefers the image's. So
    # a test run from a checkout against an image whose icons differ globbed
    # one directory and queried the other, and got a 404 that looked like a
    # broken route. It is a real difference, and the test should be true
    # wherever it runs.
    import main

    assert main.FRONTEND_DIR, "the app is serving no frontend at all"
    icons = pathlib.Path(main.FRONTEND_DIR) / "icons"
    hashed = sorted(p.name for p in icons.glob("*.*.png"))
    assert hashed, "no hashed icons found - iOS caches an icon by URL forever"

    for name in hashed:
        response = await client.get(f"/icons/{name}")
        assert response.status_code == 200, f"{name} is on disk but not served"
        assert "immutable" in response.headers.get("cache-control", "")

    # And the URLs the app HANDS OUT must be among them: a manifest pointing at
    # an icon that no longer exists is how a home screen keeps the old artwork.
    manifest = (await client.get("/manifest.json")).json()
    for entry in manifest["icons"]:
        assert (await client.get(entry["src"])).status_code == 200, \
            f"manifest points at {entry['src']}, which is not there"
