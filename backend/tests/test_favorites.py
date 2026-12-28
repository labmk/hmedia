"""The heart: a reaction in the Telegram channel, or a person pressing it.

The half worth testing is the reconciliation, because the platform constrains
it in a way that is easy to get wrong: **a bot cannot ask Telegram about
reactions.** There is no method for it. The Bot API only pushes
`message_reaction` / `message_reaction_count` updates to a bot that is an
administrator and has named those types in `allowed_updates` - so the two
facts, "somebody reacted to message 4821" and "meme 12 came from message 4821",
arrive independently and in either order.
"""
import io

from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select

from app import favorites
from app.models import Meme, TelegramReaction
from tests.conftest import test_session_factory


def an_image(colour=(90, 160, 40)):
    buf = io.BytesIO()
    Image.new("RGB", (24, 24), color=colour).save(buf, format="JPEG")
    return buf.getvalue()


def auth(token):
    return {"Authorization": f"Bearer {token}"}


async def upload(client, token, name="m.jpg", colour=(90, 160, 40)):
    resp = await client.post(
        "/api/memes/", headers=auth(token),
        files={"file": (name, an_image(colour), "image/jpeg")})
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


async def from_telegram(chat_id, message_id, colour=(1, 2, 3)):
    """A meme that knows where in Telegram it came from."""
    from fastapi import UploadFile

    from app.api.memes import _store_upload
    from app.models import User

    async with test_session_factory() as db:
        user = (await db.execute(
            select(User).where(User.is_system == False))).scalars().first()  # noqa: E712
        upload_file = UploadFile(filename="tg.jpg", file=io.BytesIO(an_image(colour)))
        stored = await _store_upload(upload_file, user.id, db,
                                     source="telegram",
                                     tg_chat_id=chat_id, tg_message_id=message_id)
        await db.commit()
        return stored["id"]


# ---- the flag itself ------------------------------------------------------

async def test_a_meme_starts_out_not_a_favourite(client: AsyncClient, auth_token: str):
    meme_id = await upload(client, auth_token)
    detail = await client.get(f"/api/memes/{meme_id}", headers=auth(auth_token))
    assert detail.json()["is_favorite"] is False


async def test_anybody_signed_in_can_press_the_heart(client: AsyncClient, auth_token: str):
    """The same permission as correcting the text: an edit is recorded,
    reversible and visible, and a household archive's favourites are a shared
    judgement rather than one person's."""
    meme_id = await upload(client, auth_token)
    resp = await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                              json={"is_favorite": True})
    assert resp.status_code == 200
    assert resp.json()["is_favorite"] is True
    assert "is_favorite" in resp.json()["changed"]

    off = await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                             json={"is_favorite": False})
    assert off.json()["is_favorite"] is False


async def test_the_heart_does_not_disturb_the_text(client: AsyncClient, auth_token: str):
    """A form that only knows about the heart must not blank the caption -
    absent means leave it alone."""
    meme_id = await upload(client, auth_token)
    await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                       json={"ocr_text": "не трогай"})
    await client.patch(f"/api/memes/{meme_id}", headers=auth(auth_token),
                       json={"is_favorite": True})
    detail = await client.get(f"/api/memes/{meme_id}", headers=auth(auth_token))
    assert detail.json()["ocr_text"] == "не трогай"
    assert detail.json()["is_favorite"] is True


# ---- the filter -----------------------------------------------------------

async def test_the_timeline_can_show_only_favourites(client: AsyncClient, auth_token: str):
    liked = await upload(client, auth_token, "a.jpg", (200, 0, 0))
    await upload(client, auth_token, "b.jpg", (0, 200, 0))
    await client.patch(f"/api/memes/{liked}", headers=auth(auth_token),
                       json={"is_favorite": True})

    only = await client.get("/api/memes/?favorite=true", headers=auth(auth_token))
    assert [m["id"] for m in only.json()["memes"]] == [liked]

    # Absent is not the same question as false: it means "everything".
    everything = await client.get("/api/memes/", headers=auth(auth_token))
    assert len(everything.json()["memes"]) == 2


async def test_the_filter_survives_typing_in_the_search_box(
    client: AsyncClient, auth_token: str
):
    """The timeline goes through /api/memes with no query and /api/search with
    one. A filter that silently drops on the way is worse than one that is
    absent."""
    liked = await upload(client, auth_token, "a.jpg", (200, 0, 0))
    other = await upload(client, auth_token, "b.jpg", (0, 200, 0))
    for m in (liked, other):
        await client.patch(f"/api/memes/{m}", headers=auth(auth_token),
                           json={"ocr_text": "чебурашка"})
    await client.patch(f"/api/memes/{liked}", headers=auth(auth_token),
                       json={"is_favorite": True})

    resp = await client.get("/api/search/?q=чебурашка&favorite=true",
                            headers=auth(auth_token))
    ids = [m["id"] for m in resp.json()]
    assert liked in ids and other not in ids


# ---- the reconciliation ---------------------------------------------------

async def test_a_reaction_makes_the_meme_a_favourite(client: AsyncClient, auth_token: str):
    await upload(client, auth_token)  # so a user exists
    meme_id = await from_telegram(-100123, 4821)

    async with test_session_factory() as db:
        await favorites.record(db, -100123, 4821, 2)
        await db.commit()
        result = await favorites.apply_reactions(db)

    assert result["newly_marked"] == 1
    async with test_session_factory() as db:
        meme = (await db.execute(select(Meme).where(Meme.id == meme_id))).scalar_one()
        assert meme.is_favorite is True


async def test_a_reaction_that_arrives_BEFORE_the_picture_still_counts(
    client: AsyncClient, auth_token: str
):
    """This is why it is a reconciliation and not a hook on the update.

    A reaction can land while the picture is still being OCR'd, or on a message
    this archive copies minutes later. Marking the meme when the update arrives
    would silently drop every reaction that beat its picture - and there is
    nothing to re-run, because Telegram does not repeat the update.
    """
    await upload(client, auth_token)
    async with test_session_factory() as db:
        await favorites.record(db, -100123, 999, 1)
        await db.commit()
        first = await favorites.apply_reactions(db)
    assert first["newly_marked"] == 0          # nothing to attach it to yet

    meme_id = await from_telegram(-100123, 999, colour=(9, 9, 9))

    async with test_session_factory() as db:
        second = await favorites.apply_reactions(db)
    assert second["newly_marked"] == 1
    async with test_session_factory() as db:
        meme = (await db.execute(select(Meme).where(Meme.id == meme_id))).scalar_one()
        assert meme.is_favorite is True


async def test_a_retracted_reaction_does_not_unfavourite(
    client: AsyncClient, auth_token: str
):
    """It only ever turns the heart ON. The flag is also set by hand, and a job
    that quietly undid somebody's choice because a cousin changed their mind
    about an emoji would be the last time anybody trusted it."""
    await upload(client, auth_token)
    meme_id = await from_telegram(-100123, 77, colour=(7, 7, 7))

    async with test_session_factory() as db:
        await favorites.record(db, -100123, 77, 1)
        await db.commit()
        await favorites.apply_reactions(db)
        # ...and now everybody takes their reaction back.
        await favorites.record(db, -100123, 77, 0)
        await db.commit()
        await favorites.apply_reactions(db)

    async with test_session_factory() as db:
        meme = (await db.execute(select(Meme).where(Meme.id == meme_id))).scalar_one()
        assert meme.is_favorite is True


async def test_recording_the_same_message_twice_updates_rather_than_duplicates(
    client: AsyncClient, auth_token: str
):
    async with test_session_factory() as db:
        await favorites.record(db, -1, 5, 1)
        await db.commit()
    async with test_session_factory() as db:
        await favorites.record(db, -1, 5, 4)
        await db.commit()
    async with test_session_factory() as db:
        rows = (await db.execute(select(TelegramReaction))).scalars().all()
    assert len(rows) == 1 and rows[0].count == 4


async def test_a_reaction_on_a_message_this_archive_never_took_is_kept(
    client: AsyncClient, auth_token: str
):
    """Normal, not an error: the bot sees every message in the channel and this
    archive does not take a copy of all of them. The row costs nothing and the
    picture may yet arrive."""
    async with test_session_factory() as db:
        await favorites.record(db, -100123, 31337, 3)
        await db.commit()
        result = await favorites.apply_reactions(db)
    assert result == {"newly_marked": 0, "reactions_held": 1}


async def test_an_upload_that_is_not_from_telegram_is_never_touched(
    client: AsyncClient, auth_token: str
):
    """`tg_chat_id` is NULL for everything uploaded, created or zip-imported -
    which is most of the archive - and a reaction must not sweep those in
    because their NULLs happen to compare equal to something."""
    meme_id = await upload(client, auth_token)
    async with test_session_factory() as db:
        await favorites.record(db, -100123, 4821, 2)
        await db.commit()
        await favorites.apply_reactions(db)
    async with test_session_factory() as db:
        meme = (await db.execute(select(Meme).where(Meme.id == meme_id))).scalar_one()
        assert meme.is_favorite is False


async def test_the_random_view_can_draw_only_favourites(client: AsyncClient, auth_token: str):
    """hmedia#126: the random screen has the timeline's heart filter."""
    liked = await upload(client, auth_token, "a.jpg", (200, 0, 0))
    await upload(client, auth_token, "b.jpg", (0, 200, 0))
    await upload(client, auth_token, "c.jpg", (0, 0, 200))
    await client.patch(f"/api/memes/{liked}", headers=auth(auth_token),
                       json={"is_favorite": True})

    for _ in range(10):
        r = await client.get("/api/memes/random?favorite=true", headers=auth(auth_token))
        assert r.json()["id"] == liked


async def test_random_favourites_only_with_none_is_empty_not_an_error(
        client: AsyncClient, auth_token: str):
    await upload(client, auth_token)
    r = await client.get("/api/memes/random?favorite=true", headers=auth(auth_token))
    assert r.status_code == 200
    assert r.json()["id"] is None
