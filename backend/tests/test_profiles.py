"""Phase 1: the schema can hold more than one kind, and a profile says which.

Nothing here changes what hmeme does. That is the point of the phase - the
riskiest step is the one with nothing to show for it, so it goes first and
alone, with the production archive as its test.
"""
import io
import json

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select, text

from app import profiles
from app.models import Meme
from tests.conftest import test_session_factory


def image_bytes(color="red"):
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=color).save(buf, format="JPEG")
    buf.seek(0)
    return buf


async def upload(client, token, color="red"):
    return await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": (f"{color}.jpg", image_bytes(color), "image/jpeg")},
    )


# ---------------------------------------------------------------- the registry


def test_an_unknown_profile_falls_back_and_says_so():
    """A typo in a deployment's configuration must not take an archive off the
    air - but it must not be silent either, or nobody finds out which profile
    is actually running."""
    assert profiles.get("nonsense").key == "memes"
    assert profiles.is_known("nonsense") is False
    assert profiles.is_known("memes") is True
    assert profiles.is_known(None) is True


def test_capabilities_are_asked_of_the_profile_not_of_its_name():
    """`runs()` and `has_module()` exist so that adding a profile never means
    finding every `if profile == "memes"` in the codebase - which is the shape
    that makes a registry worth having at all."""
    assert profiles.runs("ocr") is True
    assert profiles.runs("clip") is True
    assert profiles.runs("faces") is False          # memes have no faces module
    assert profiles.has_module("timeline") is True
    assert profiles.has_module("map") is False


# ---------------------------------------------------------------- the columns

async def test_every_stored_item_carries_its_kind(client: AsyncClient, auth_token: str):
    r = await upload(client, auth_token)
    assert r.status_code == 200
    async with test_session_factory() as s:
        meme = (await s.execute(
            select(Meme).where(Meme.id == r.json()["id"]))).scalar_one()
        assert meme.kind == "meme"


async def test_attrs_round_trips_as_json(client: AsyncClient, auth_token: str):
    """What only one kind has. Empty for memes, which is the honest state -
    everything a meme carries is universal and already a column."""
    r = await upload(client, auth_token, "green")
    async with test_session_factory() as s:
        meme = (await s.execute(
            select(Meme).where(Meme.id == r.json()["id"]))).scalar_one()
        assert meme.attrs is None
        meme.attrs = json.dumps({"artist": "Пиросмани", "year": 1912})
        await s.commit()
    async with test_session_factory() as s:
        meme = (await s.execute(
            select(Meme).where(Meme.id == r.json()["id"]))).scalar_one()
        assert json.loads(meme.attrs)["artist"] == "Пиросмани"


# ---------------------------------------------------------------- the outside

async def test_version_reports_the_profile(client: AsyncClient):
    """Unauthenticated with the version, and for the same reason: the sign-in
    screen is drawn before anybody has credentials, and it is the only place a
    deployment can be identified from outside."""
    body = (await client.get("/api/version")).json()
    assert body["profile"] == "memes"
    assert body["profile_known"] is True


async def test_no_hostname_is_hardcoded_in_application_code():
    """A stranger clones this and runs it on their own box.

    PUBLIC_URL used to default to one particular household's hostname, which
    every other deployment would silently inherit. No hostname, scheme or port
    belongs in application code - see hmkit blocks/deployment.md, "A
    stranger's deployment". Deployment manifests are exempt: describing THIS
    deployment is what they are for.
    """
    from pathlib import Path

    # TWO LAYOUTS, not one (found 2026-09-19 chasing hmedia#97's full-suite
    # run). In a checkout this file is `backend/tests/...`, so two levels up
    # is the repo root and `backend/app` is real. Dockerfile.tests builds
    # FROM the backend image, where `backend/` itself became `/app` (its
    # WORKDIR) - so in that image this file is `/app/tests/...`, two levels
    # up is `/`, and `root / "backend" / "app"` is `/backend/app`, which does
    # not exist. `frontend/public` (copied to a top-level `/frontend`) still
    # matched by accident, so the suite stayed green while silently never
    # scanning `backend/app` OR `plugins` in any container-built run since
    # this test and Dockerfile.tests have coexisted - the exact "green run
    # checking nothing" failure mode this file's own header warns about,
    # landing on itself. `tests_dir_parent` is `backend` in a checkout and
    # `/app` in the image; the app package sits at `tests_dir_parent/"app"`
    # in BOTH. `plugins` still differs by layout (repo-root sibling of
    # `backend/` in a checkout, inside `/app` in the image), so both
    # candidates are listed - `is_dir()` below skips whichever does not
    # apply, and no longer skips the ones that DO.
    here = Path(__file__).resolve()
    tests_dir_parent = here.parents[1]
    repo_root = tests_dir_parent.parent
    roots = [
        tests_dir_parent / "app",
        repo_root / "frontend" / "public",
        repo_root / "plugins",
        tests_dir_parent / "plugins",
    ]
    # `is_dir()` skipping a root that does not apply to this layout is exactly
    # how the original bug hid: a wrong path turned into a silent skip rather
    # than a loud failure. `plugins` genuinely needs that (its location
    # differs by layout), so the guard stays - but the app tree must be found
    # under EVERY layout, so its absence has to fail loudly instead of just
    # shrinking the sweep (hmkit blocks/testing.md, "nothing to scan over").
    scanned = [b for b in roots if b.is_dir()]
    assert tests_dir_parent / "app" in scanned, (
        f"the app tree was not scanned - this check would walk {scanned} and pass")
    offenders = []
    for base in scanned:
        for f in base.rglob("*"):
            if f.suffix not in (".py", ".js", ".css", ".html") or not f.is_file():
                continue
            text_ = f.read_text(encoding="utf-8", errors="ignore")
            for line in text_.splitlines():
                if "novak" in line and not line.lstrip().startswith(("#", "*", "//", "<!--")):
                    offenders.append(f"{f.relative_to(repo_root)}: {line.strip()[:90]}")
    assert not offenders, "a hostname is hardcoded in application code:\n" + "\n".join(offenders)
