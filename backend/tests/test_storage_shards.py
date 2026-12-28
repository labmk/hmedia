"""A picture is stored in a shard, and is still found if it is not.

The store used to be one flat directory (hmedia#19). What matters about the
change is not that new files land in `a3/` - it is that nothing which could
already read a picture stopped being able to, because the migration runs
against a live app and moves 50,000 files one at a time.
"""
import io
import os

from httpx import AsyncClient
from PIL import Image

from sqlalchemy import select

from app import storage
from app.config import settings
from app.models import Meme
from tests.conftest import test_session_factory


def an_image(colour, size=(30, 20)):
    buf = io.BytesIO()
    Image.new("RGB", size, color=colour).save(buf, format="JPEG")
    return io.BytesIO(buf.getvalue())


async def _upload(client, token, name, colour):
    resp = await client.post("/api/memes/", headers={"Authorization": f"Bearer {token}"},
                             files={"file": (name, an_image(colour), "image/jpeg")})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _row(meme_id):
    """The stored name and hash, read from the database.

    Not from `GET /api/memes/<id>`: the content hash is deliberately not in
    that response, and adding it so a test could see where a file lives would
    be publishing an internal detail to make testing easier.
    """
    async with test_session_factory() as db:
        m = (await db.execute(select(Meme).where(Meme.id == meme_id))).scalar_one()
        return m.filename, m.content_hash


def test_the_shard_is_the_first_two_characters_of_the_hash():
    assert storage.shard("a3f9" + "0" * 60) == "a3"
    assert storage.stored_path("/d", "x.jpg", "a3f9") == "/d/a3/x.jpg"


def test_an_unusable_hash_still_names_a_path():
    """A row with no usable hash has bytes all the same.

    Refusing to name a path would turn a data oddity into a 500 on the one
    route that serves pictures.
    """
    for bad in (None, "", "zz", "  "):
        assert storage.shard(bad) == storage.FALLBACK_SHARD
        assert storage.stored_path("/d", "x.jpg", bad) == "/d/00/x.jpg"


def test_resolve_prefers_the_shard_and_falls_back_to_flat(tmp_path):
    d = str(tmp_path)
    h = "beef" + "0" * 60
    flat = storage.flat_path(d, "x.jpg")
    open(flat, "w").write("old")
    # Only the flat copy exists: found anyway, which is what makes the app
    # readable throughout the migration.
    assert storage.resolve(d, "x.jpg", h) == flat

    sharded = storage.stored_path(d, "x.jpg", h)
    storage.ensure_parent(sharded)
    open(sharded, "w").write("new")
    assert storage.resolve(d, "x.jpg", h) == sharded


def test_resolve_names_the_canonical_place_when_nothing_is_there(tmp_path):
    """So a logged miss points at where the file should be, not where it was."""
    d = str(tmp_path)
    h = "beef" + "0" * 60
    assert storage.resolve(d, "gone.jpg", h) == storage.stored_path(d, "gone.jpg", h)


def test_iter_files_counts_a_sharded_tree(tmp_path):
    """`os.listdir` on a sharded store returns directories and zero files.

    Which reads as "the archive is empty" on the diagnostics page - the worst
    possible way for this change to announce itself.
    """
    d = str(tmp_path)
    for h, name in (("a1", "one.jpg"), ("a1", "two.jpg"), ("ff", "three.jpg")):
        p = os.path.join(d, h, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write("x")
    assert len(list(storage.iter_files(d))) == 3
    assert len([n for n in os.listdir(d)
                if os.path.isfile(os.path.join(d, n))]) == 0


async def test_an_upload_lands_in_its_shard(client: AsyncClient, auth_token: str):
    body = await _upload(client, auth_token, "shard.jpg", (10, 120, 30))
    filename, content_hash = await _row(body["id"])
    expected = storage.stored_path(settings.UPLOAD_DIR, filename, content_hash)
    assert os.path.exists(expected), f"not at {expected}"
    assert not os.path.exists(storage.flat_path(settings.UPLOAD_DIR, filename))
    # And its thumbnail sits in the same-named shard of the other tree.
    assert os.path.exists(
        storage.stored_path(settings.THUMBNAIL_DIR, filename, content_hash))


async def test_a_meme_left_flat_is_still_served(client: AsyncClient, auth_token: str):
    """The migration state: the row is in the database, the file has not moved."""
    h = {"Authorization": f"Bearer {auth_token}"}
    body = await _upload(client, auth_token, "legacy.jpg", (200, 30, 90))
    filename, content_hash = await _row(body["id"])

    sharded = storage.stored_path(settings.UPLOAD_DIR, filename, content_hash)
    flat = storage.flat_path(settings.UPLOAD_DIR, filename)
    os.replace(sharded, flat)          # put it back the old way

    resp = await client.get(f"/api/memes/{body['id']}/file", headers=h)
    assert resp.status_code == 200, "a file left in the old layout became a 404"
    assert len(resp.content) > 0


async def test_deleting_a_flat_meme_really_removes_its_bytes(
    client: AsyncClient, auth_token: str
):
    """Otherwise a delete during the migration leaves the picture on disk."""
    h = {"Authorization": f"Bearer {auth_token}"}
    body = await _upload(client, auth_token, "doomed.jpg", (5, 5, 200))
    filename, content_hash = await _row(body["id"])

    sharded = storage.stored_path(settings.UPLOAD_DIR, filename, content_hash)
    flat = storage.flat_path(settings.UPLOAD_DIR, filename)
    os.replace(sharded, flat)

    assert (await client.delete(f"/api/memes/{body['id']}", headers=h)).status_code == 200
    assert not os.path.exists(flat)
    assert not os.path.exists(sharded)
