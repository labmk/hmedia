"""A rate-limited caller must be told something they can act on.

slowapi's stock handler answers `{"error": "Rate limit exceeded: 5 per 1
minute"}` - a different key from every other error this API returns, and this
app's client reads `detail`. So a person who hit a limit twice in
a minute was shown **"HTTP 429"**, which is the same non-answer as the
`[object Object]` this codebase already fixed once, in a second costume.
"""
import pytest
from httpx import AsyncClient

from app.rate_limiter import limiter


@pytest.fixture
def limits_on():
    """The suite disables rate limiting globally (conftest). These tests are
    about what happens when it fires, so they turn it back on and put it back."""
    before = limiter.enabled
    limiter.enabled = True
    limiter.reset()
    yield
    limiter.enabled = before
    limiter.reset()


async def test_a_429_speaks_in_the_shape_every_other_error_uses(
    client: AsyncClient, auth_token: str, limits_on
):
    h = {"Authorization": f"Bearer {auth_token}"}

    last = None
    for _ in range(30):
        # A limited route that costs nothing here: AI is off in tests (503), but the request
        # still reaches the handler, which is what the limit counts.
        last = await client.get("/api/ai/meme-from-db?prompt=cat", headers=h)
        if last.status_code == 429:
            break

    assert last.status_code == 429, "the limit never fired"
    body = last.json()
    assert isinstance(body.get("detail"), str) and body["detail"], (
        "a client that reads `detail` - which is every other error here - would "
        "fall through to rendering the bare status")
    assert "429" not in body["detail"]
    assert "try again" in body["detail"].lower()
    assert last.headers.get("Retry-After") == "60"
