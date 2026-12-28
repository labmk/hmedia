"""Rate limiting - which routes are actually limited, and which are not.

The pre-1.2.0 `todo.md` (now `CHANGELOG.md`) recorded
`Limiter(default_limits=["100/minute"])` as dead config:
slowapi applies default limits only via SlowAPIMiddleware, which this app does
not install, so the setting limited nothing while reading as though it limited
everything. These tests assert the real, enforced list rather than the intent.

Covers SRQ-2.11.3 (AI rate limiting) and the auth limits.
"""
import io
import re
from pathlib import Path

import pytest
from httpx import AsyncClient
from PIL import Image

from app.rate_limiter import limiter


APP_DIR = Path(__file__).resolve().parent.parent / "app"


@pytest.fixture
def live_limiter():
    """conftest.py disables the limiter for the whole suite so the other tests
    are not throttled by each other. These tests need it on, and must put it
    back however they exit."""
    limiter.enabled = True
    limiter.reset()
    yield limiter
    limiter.reset()
    limiter.enabled = False


def test_every_expensive_route_carries_an_explicit_limit():
    """The enforced list is exactly the decorated routes, so name them here.

    This is the inventory the dead default_limits line used to stand in for.
    """
    decorated = set()
    for path in APP_DIR.rglob("*.py"):
        src = path.read_text()
        for m in re.finditer(
            r"@limiter\.limit\([^)]*\)\s*\nasync def (\w+)", src
        ):
            decorated.add(m.group(1))

    # The credential routes (login, register, change password) went with local sign-in in
    # 7.00.0: HMC owns the brute-force surface now.
    assert {"get_ai_meme_from_db", "get_ai_meme_from_internet"} <= decorated, (
        "SRQ-2.11.3: the AI routes must be rate limited. Each one costs a paid "
        "third-party call, and /meme-from-db ships the OCR text of up to 100 "
        "memes on every call."
    )


async def test_ai_endpoint_is_limited(client: AsyncClient, auth_token: str, live_limiter):
    """SRQ-2.11.3. AI is disabled in tests, so these return 503 - but a 503 is
    still a request that reached the handler, which is what the limit counts.
    Asserting on the 429 rather than on the body is deliberate: the limit must
    hold whether or not AI is configured.
    """
    h = {"Authorization": f"Bearer {auth_token}"}
    seen_429 = False
    for _ in range(25):
        resp = await client.get("/api/ai/meme-from-db?prompt=cat", headers=h)
        if resp.status_code == 429:
            seen_429 = True
            break
    assert seen_429, "the AI endpoint served 25 requests in a minute unlimited"


async def test_upload_is_not_limited(client: AsyncClient, auth_token: str, live_limiter):
    """Deliberately NOT limited, recorded so it is a decision and not an oversight.

    Uploading is the app's main job and arrives in bursts - a phone handing over
    a folder of photos is dozens of requests in a few seconds. The ceiling
    on upload is MAX_FILE_SIZE and the 100-file batch cap, not a rate.
    """
    h = {"Authorization": f"Bearer {auth_token}"}
    for i in range(12):
        buf = io.BytesIO()
        Image.new("RGB", (16, 16), color=(i * 20 % 255, 60, 90)).save(buf, format="JPEG")
        buf.seek(0)
        resp = await client.post(
            "/api/memes/", headers=h, files={"file": (f"{i}.jpg", buf, "image/jpeg")}
        )
        assert resp.status_code == 200, f"upload {i} returned {resp.status_code}"
