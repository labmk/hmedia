"""E2E test configuration.

Uses sync Playwright against the live server.
"""
import subprocess
import sys
import os
import pytest
from playwright.sync_api import sync_playwright, Browser, BrowserContext, Page


from tests.e2e.e2e_config import BASE_URL  # noqa: F401
BACKEND_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", ".."))


def pytest_configure(config):
    """Force asyncio strict mode for e2e so the async fixtures from the root
    tests/conftest.py are not wrapped around the sync Playwright tests."""
    try:
        plugin = config.pluginmanager.getplugin("asyncio")
        config.option.asyncio_mode = "strict"
        if plugin is not None:
            plugin._asyncio_mode = "strict"
    except Exception:
        pass


@pytest.fixture(scope="session", autouse=True)
def ensure_admin_user():
    """Ensure admin user exists in the live server's database before running e2e tests."""
    script = os.path.join(BACKEND_DIR, "_ensure_admin.py")
    subprocess.run(
        [sys.executable, script],
        cwd=BACKEND_DIR,
        # _ensure_admin.py wipes every meme and every non-admin user. It refuses
        # to run without this, so it cannot be set off by accident against a
        # real instance.
        env={**os.environ, "HMEME_ALLOW_DESTRUCTIVE_RESET": "1"},
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        yield browser
        browser.close()


@pytest.fixture(scope="function")
def context(browser: Browser):
    ctx = browser.new_context(ignore_https_errors=True)
    yield ctx
    ctx.close()


@pytest.fixture(scope="function")
def page(context: BrowserContext):
    pg = context.new_page()
    pg.set_default_timeout(10000)
    yield pg
    pg.close()


@pytest.fixture
def logged_in_page(page: Page):
    """Page with admin user already logged in"""
    page.goto(BASE_URL, wait_until="networkidle")
    page.wait_for_selector("#username", timeout=10000)
    page.fill("#username", "admin")
    page.fill("#password", "admin secure passphrase here")
    page.click("button[type=submit]")
    page.wait_for_selector("#main-app:not(.hidden)", timeout=10000)
    return page
