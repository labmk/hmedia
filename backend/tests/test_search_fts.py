"""Search behaviour, over the real FTS5 index.

The existing search tests only ever ran against an empty database, and the FTS
table is created in the lifespan, which the suite never ran - so every previous
search test exercised the LIKE fallback and FTS5 had no coverage at all.
"""
import io
import itertools

import pytest
from httpx import AsyncClient
from PIL import Image

from app.database import create_fts_table
from conftest import test_session_factory


_counter = itertools.count(1)


def an_image():
    """A distinct image each call - identical bytes are deduplicated by
    content hash, so reusing one image would silently make several uploads a
    single meme and the assertions below meaningless."""
    n = next(_counter)
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color=(n * 7 % 256, n * 13 % 256, n * 29 % 256)).save(buf, format="JPEG")
    buf.seek(0)
    return buf


@pytest.fixture
async def fts(setup_database):
    async with test_session_factory() as session:
        assert await create_fts_table(session) is True


async def _upload(client, token, name, ocr, monkeypatch):
    monkeypatch.setattr("app.api.memes.extract_text_from_image", lambda _p: ocr)
    response = await client.post(
        "/api/memes/",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": (name, an_image(), "image/jpeg")},
    )
    assert response.status_code == 200, response.text
    from app import readlater
    from tests.conftest import test_session_factory as factory
    await readlater.run_once(factory)     # the words are read after the answer
    return response.json()["id"]


async def test_fts_finds_a_meme_by_its_ocr_text(fts, client: AsyncClient, auth_token: str, monkeypatch):
    """TC-SEARCH-001: PRQ-2.3 / TC-2.3.2 end to end, through FTS5."""
    H = {"Authorization": f"Bearer {auth_token}"}
    await _upload(client, auth_token, "a.jpg", "this is a code review", monkeypatch)
    await _upload(client, auth_token, "b.jpg", "a photo of a cat", monkeypatch)

    hits = await client.get("/api/search/", headers=H, params={"q": "code"})
    assert hits.status_code == 200
    assert [m["original_filename"] for m in hits.json()] == ["a.jpg"]

    hits = await client.get("/api/search/", headers=H, params={"q": "cat"})
    assert [m["original_filename"] for m in hits.json()] == ["b.jpg"]


async def test_search_syntax_does_not_break_the_query(fts, client: AsyncClient, auth_token: str, monkeypatch):
    """TC-SEARCH-002: FTS5 operators typed into a search box are just text.

    Raw input went to MATCH, so a query containing `-`, `"` , `:` or the word
    OR raised OperationalError, which a bare `except` demoted to a LIKE scan.
    """
    H = {"Authorization": f"Bearer {auth_token}"}
    await _upload(client, auth_token, "c.jpg", "well-behaved code", monkeypatch)
    for query in ["well-behaved", 'a "quote', "code OR", "NOT code", "x:y", "-code", "*"]:
        response = await client.get("/api/search/", headers=H, params={"q": query})
        assert response.status_code == 200, f"{query!r} -> {response.text}"


async def test_the_favourite_filter_applies_on_the_fts_path(
        fts, client: AsyncClient, auth_token: str, monkeypatch):
    """TC-SEARCH-003/004: a filter applied on one path and ignored on the other.

    This was `category_id` and `tag`, which were accepted by the route and
    silently dropped unless FTS happened to be absent - so the same query
    answered differently depending on which index the deployment had. Both
    filters went in 5.3.0 and the shape did not: `favorite` goes through the
    same `_with_filters` on all four paths, and it is the one left to prove it.
    """
    H = {"Authorization": f"Bearer {auth_token}"}
    one = await _upload(client, auth_token, "f.jpg", "shared word", monkeypatch)
    await _upload(client, auth_token, "g.jpg", "shared word", monkeypatch)
    await client.patch(f"/api/memes/{one}", headers=H, json={"is_favorite": True})

    both = await client.get("/api/search/", headers=H, params={"q": "shared"})
    assert len(both.json()) == 2
    filtered = await client.get("/api/search/", headers=H,
                                params={"q": "shared", "favorite": "true"})
    assert [m["original_filename"] for m in filtered.json()] == ["f.jpg"]


async def test_an_empty_fts_result_is_not_re_run_as_a_like_scan(fts, client: AsyncClient, auth_token: str, monkeypatch):
    """TC-SEARCH-005: no results means no results.

    `if rows:` fell through to the LIKE branch whenever FTS matched nothing, so
    a genuinely empty FTS page silently became a different query - and page 2
    of a search could return a different result set from page 1.
    """
    H = {"Authorization": f"Bearer {auth_token}"}
    await _upload(client, auth_token, "h.jpg", "alpha beta", monkeypatch)
    response = await client.get("/api/search/", headers=H, params={"q": "zzzznothing"})
    assert response.status_code == 200
    assert response.json() == []


# ---------------------------------------------------------------------------
# WHAT IS WRITTEN AFTER THE ROW EXISTS still has to reach the index.
#
# These four were written for `tags` and `categories`, whose FTS columns were
# ALWAYS EMPTY: the insert trigger computed them from the join tables at the
# moment the meme row was inserted, which is before the upload writes any tag.
# Searching by a tag name through FTS had therefore never once matched, for the
# whole life of the feature, and no test looked - the tag test that existed
# checked the tag FILTER, which is a WHERE clause and not the index.
#
# 5.3.0 removed both columns and kept all four tests, against `description`:
# the DEFECT was never about tags, it is about anything written in a second
# statement, and `description` is written by an edit long after the row is
# there. Retiring the tests with the columns would have retired the invariant
# with them.
# ---------------------------------------------------------------------------

async def _rebuild_index():
    """Rebuild the index the way the lifespan does, from scratch.

    Dropped first because the tests share one database file and a virtual table
    survives `Base.metadata.drop_all` - it is not in SQLAlchemy's metadata - so
    a row from an earlier test outlives the meme it described and, with ids
    restarting at 1, comes back attached to a different meme.
    """
    from sqlalchemy import text as sql
    from app.database import create_fts_table
    from conftest import test_session_factory

    async with test_session_factory() as s:
        await s.execute(sql("DROP TABLE IF EXISTS memes_fts"))
        for trig in ("memes_ai", "memes_ad", "memes_au"):
            await s.execute(sql(f"DROP TRIGGER IF EXISTS {trig}"))
        await s.commit()
        await create_fts_table(s)


async def test_fts_finds_a_meme_by_a_description_written_afterwards(
    client: AsyncClient, auth_token: str
):
    """THE ORIGINAL DEFECT'S SHAPE, and the reason these tests outlived tags.

    A value written in a SECOND statement, after the meme row is already in,
    reaches the index only if something watches for it. That is what the
    `memes_au` trigger is, and what tags never had.
    """
    await _rebuild_index()
    h = {"Authorization": f"Bearer {auth_token}"}

    resp = await client.post(
        "/api/memes/", headers=h,
        files={"file": ("b.jpg", an_image(), "image/jpeg")},
    )
    meme_id = resp.json()["id"]
    assert (await client.get("/api/search/?q=wholesome", headers=h)).json() == []

    await client.patch(f"/api/memes/{meme_id}", headers=h,
                       json={"description": "Wholesome"})

    results = (await client.get("/api/search/?q=Wholesome", headers=h)).json()
    assert [r["id"] for r in results] == [meme_id]


async def test_clearing_a_description_removes_it_from_the_index(
    client: AsyncClient, auth_token: str
):
    """A stale index that keeps matching something removed is the same defect
    pointing the other way."""
    await _rebuild_index()
    h = {"Authorization": f"Bearer {auth_token}"}
    resp = await client.post(
        "/api/memes/", headers=h,
        files={"file": ("c.jpg", an_image(), "image/jpeg")},
    )
    meme_id = resp.json()["id"]
    # WRITTEN THROUGH THE EDIT, not with the upload. The route's `caption`
    # field lands in `ocr_text`, which is indexed by a different trigger - so
    # a test that used it would pass whether or not `description` was ever
    # indexed at all.
    await client.patch(f"/api/memes/{meme_id}", headers=h,
                       json={"description": "ephemeral"})
    assert len((await client.get("/api/search/?q=ephemeral", headers=h)).json()) == 1

    # "" CLEARS it, which is a real thing to want and is distinct from
    # omitting the field - see MemeEdit.
    await client.patch(f"/api/memes/{meme_id}", headers=h, json={"description": ""})

    assert (await client.get("/api/search/?q=ephemeral", headers=h)).json() == []


async def test_the_reconcile_pass_repairs_a_stale_row(client: AsyncClient, auth_token: str):
    """Startup must REPAIR a drifted row, not only insert missing ones.

    This is what makes a trigger fix reach the existing archive: without it,
    every item already stored would keep its stale index forever and only new
    uploads would be findable.
    """
    from sqlalchemy import text as sql
    from app.database import create_fts_table
    from conftest import test_session_factory

    await _rebuild_index()
    h = {"Authorization": f"Bearer {auth_token}"}
    resp = await client.post(
        "/api/memes/", headers=h,
        files={"file": ("d.jpg", an_image(), "image/jpeg")},
    )
    meme_id = resp.json()["id"]
    await client.patch(f"/api/memes/{meme_id}", headers=h,
                       json={"description": "restored"})

    # Corrupt the index by hand, the way a database that predates the fix looks.
    async with test_session_factory() as s:
        await s.execute(
            sql("UPDATE memes_fts SET description = '' WHERE meme_id = :i"),
            {"i": meme_id})
        await s.commit()
    assert (await client.get("/api/search/?q=restored", headers=h)).json() == []

    async with test_session_factory() as s:
        await create_fts_table(s)          # what the lifespan does on the next boot

    assert len((await client.get("/api/search/?q=restored", headers=h)).json()) == 1


# ---- picture search is opt-in (2.8.0) -------------------------------------

async def test_a_nonsense_query_returns_nothing(client: AsyncClient, auth_token: str,
                                                monkeypatch, fts):
    """Reported: `Абырвалгомппррььтии` came back with four memes.

    It did, because picture search was appended to every query and CLIP returns
    its nearest neighbours for any input at all. Re-measured on the live
    archive: the nonsense string scores 0.304 where `cat` scores 0.293 and
    `money` 0.258, and `qwertyuiop` beats both real Russian queries on z-score.
    **No threshold separates them** - so the answer is that guesses are asked
    for, not supplied.
    """
    await _upload(client, auth_token, "a.jpg", "one does not simply", monkeypatch)

    resp = await client.get("/api/search/?q=" + "Абырвалгомппррььтии",
                            headers={"Authorization": f"Bearer {auth_token}"})
    assert resp.status_code == 200
    assert resp.json() == []


async def test_the_words_still_answer(client: AsyncClient, auth_token: str,
                                      monkeypatch, fts):
    """The half that must not regress: a real query still finds its meme with
    no extra parameter."""
    await _upload(client, auth_token, "a.jpg", "чебурашка и крокодил", monkeypatch)
    resp = await client.get("/api/search/?q=чебурашка",
                            headers={"Authorization": f"Bearer {auth_token}"})
    assert [m["match"] for m in resp.json()] == ["text"]


async def test_pictures_are_returned_when_asked_for(client: AsyncClient, auth_token: str,
                                                    monkeypatch, fts):
    """`pictures=1` is the button on the empty state. Skipped where the CLIP
    weights are absent - they are a host mount, not part of the image, and a
    test that silently passes because the model is missing is worse than one
    that says it did not run."""
    from app import recognition

    if not recognition.available():
        import pytest
        pytest.skip("CLIP weights are not mounted in this environment")

    await _upload(client, auth_token, "a.jpg", "one does not simply", monkeypatch)
    resp = await client.get("/api/search/?q=nonsensequery&pictures=1",
                            headers={"Authorization": f"Bearer {auth_token}"})
    assert all(m["match"] == "picture" for m in resp.json())
