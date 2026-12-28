"""The Telegram bot's three behaviours (PRQ-3.2).

Every command handler used to be a `# TODO` returning "coming soon" and
`_handle_photo` downloaded nothing, so none of TC-3.2.1/2/3 could pass. These
tests drive the real update-routing and the real ingest path with the Telegram
transport stubbed - the network is the only thing faked, so the filing, the
deduplication and the search are the app's own.
"""
import importlib.util
import io
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.models import Meme, User
from tests.conftest import test_session_factory


def _plugin_path() -> Path:
    """Where the telegram plugin's code is.

    Two layouts, because there are two: `/app/plugins` in the image (the
    Dockerfile copies the code in, so it is versioned with the app) and
    `<repo>/plugins` in a checkout.
    """
    for candidate in (
        Path("/app/plugins/telegram/main.py"),
        Path(__file__).resolve().parent.parent.parent / "plugins" / "telegram" / "main.py",
    ):
        if candidate.is_file():
            return candidate
    return Path("/nonexistent")


PLUGIN_PATH = _plugin_path()

pytestmark = pytest.mark.skipif(
    not PLUGIN_PATH.is_file(),
    reason=f"the telegram plugin is not present at {PLUGIN_PATH}",
)


def load_plugin_module():
    spec = importlib.util.spec_from_file_location("tg_plugin_under_test", PLUGIN_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def image_bytes(color="red"):
    buf = io.BytesIO()
    Image.new("RGB", (48, 48), color=color).save(buf, format="JPEG")
    return buf.getvalue()


class Bot:
    """The plugin with its transport replaced, and a record of what it said."""

    def __init__(self, plugin, files):
        self.plugin = plugin
        self.files = files
        self.messages = []
        self.photos = []

    async def approve(self, chat_id: int, title: str = "test chat", kind: str = "group"):
        """Mark a chat as one an admin has confirmed.

        Written straight to the table rather than through the route, because
        these tests are about what the bot DOES in an approved chat; the
        approval mechanism is tested in test_telegram_onboarding.py.
        """
        from app.models import TelegramChat

        async with test_session_factory() as db:
            row = (await db.execute(
                select(TelegramChat).where(TelegramChat.chat_id == chat_id)
            )).scalar_one_or_none()
            if row is None:
                row = TelegramChat(chat_id=chat_id, title=title, kind=kind)
                db.add(row)
            row.approved = True
            await db.commit()


@pytest.fixture
async def bot(monkeypatch):
    module = load_plugin_module()
    plugin = module.TelegramBotPlugin()
    # The token is a plugin value (app/pluginvalues.py), never in the plugin's file.
    from app import pluginvalues
    pluginvalues.use({pluginvalues.TOKEN: "test-token"})
    plugin.setup({
        "webhook_secret": "test-secret",
        "bot_username": "HMemeTestBot",
    })

    files = {}
    harness = Bot(plugin, files)

    async def fake_download(file_id):
        return files.get(file_id)

    async def fake_send_message(chat_id, text):
        harness.messages.append((chat_id, text))

    async def fake_send_photo(chat_id, content, caption=""):
        harness.photos.append((chat_id, content, caption))

    monkeypatch.setattr(plugin, "download", fake_download)
    monkeypatch.setattr(plugin, "send_message", fake_send_message)
    monkeypatch.setattr(plugin, "send_photo", fake_send_photo)
    # The plugin opens its own sessions; point them at the test database.
    monkeypatch.setattr(module, "async_session_factory", test_session_factory)
    import app.api.memes  # noqa: F401  (imported lazily inside store())

    # Chat 1 is APPROVED, because that is the state these tests are about: a
    # configured bot in a channel an admin has confirmed. Approval became
    # opt-in in 1.4.0 - `allowed_chat_ids` empty used to mean "any chat", and a
    # bot username is public, so anybody could add this bot to their own group
    # and have their pictures filed into the family's archive.
    # tests/test_telegram_onboarding.py is where the gate itself is tested.
    await harness.approve(1)
    return harness


def photo_update(file_id, chat_id=1, size=1000, caption=None):
    msg = {"chat": {"id": chat_id, "type": "group"},
           "photo": [{"file_id": file_id, "file_size": size}]}
    if caption:
        msg["caption"] = caption
    return {"message": msg}


def text_update(text, chat_id=1, chat_type="group", reply_to_bot=False):
    msg = {"chat": {"id": chat_id, "type": chat_type}, "text": text}
    if reply_to_bot:
        msg["reply_to_message"] = {"from": {"is_bot": True}}
    return {"message": msg}


async def count_memes():
    from sqlalchemy import func, select
    async with test_session_factory() as s:
        return (await s.execute(select(func.count(Meme.id)))).scalar()


async def seed(bot, colour="red", ocr=None):
    """File one meme through the bot and optionally give it OCR text.

    The FTS index is built the way the lifespan builds it, not skipped: the bot
    searches through the same FTS5 path the web UI does, so a test that quietly
    fell back to a LIKE scan would be exercising the wrong branch.
    """
    from sqlalchemy import select
    from app.database import create_fts_table

    bot.files[colour] = image_bytes(colour)
    await bot.plugin.handle_update(photo_update(colour))
    await bot.plugin.flush(1)
    bot.messages.clear()

    async with test_session_factory() as s:
        if ocr:
            meme = (await s.execute(
                select(Meme).order_by(Meme.id.desc()))).scalars().first()
            meme.ocr_text = ocr
            await s.commit()
        await create_fts_table(s)
    return True


# -- 1. take anything posted ------------------------------------------------

async def test_any_posted_image_becomes_a_meme(bot):
    """TC-3.2.1. No command, no mode. Posting a meme in a meme channel already
    expresses the intent."""
    bot.files["f1"] = image_bytes("red")
    await bot.plugin.handle_update(photo_update("f1"))
    assert await count_memes() == 1


async def test_an_image_with_a_caption_is_still_filed(bot):
    """A photo WITH a caption is an image to be filed. Reading the caption as a
    command first would drop the picture."""
    bot.files["f1"] = image_bytes("blue")
    await bot.plugin.handle_update(photo_update("f1", caption="/random lol"))
    assert await count_memes() == 1


async def test_an_image_document_is_taken_too(bot):
    bot.files["d1"] = image_bytes("green")
    await bot.plugin.handle_update({"message": {
        "chat": {"id": 1, "type": "group"},
        "document": {"file_id": "d1", "mime_type": "image/png",
                     "file_name": "meme.png", "file_size": 900},
    }})
    assert await count_memes() == 1


async def test_the_same_picture_twice_is_one_meme(bot):
    """TC-3.2.4. Deduplication is by content hash, so a re-post - or the same
    image found again by a history sweep - adds nothing."""
    bot.files["f1"] = image_bytes("purple")
    bot.files["f2"] = image_bytes("purple")          # identical bytes
    await bot.plugin.handle_update(photo_update("f1"))
    await bot.plugin.handle_update(photo_update("f2"))
    assert await count_memes() == 1


async def test_a_non_image_is_ignored_silently(bot):
    """TC-3.2.6. An error message for every sticker in a busy chat is noise."""
    await bot.plugin.handle_update({"message": {
        "chat": {"id": 1, "type": "group"},
        "sticker": {"file_id": "s1"},
    }})
    await bot.plugin.handle_update({"message": {
        "chat": {"id": 1, "type": "group"},
        "document": {"file_id": "p1", "mime_type": "application/pdf",
                     "file_name": "notes.pdf", "file_size": 100},
    }})
    assert await count_memes() == 0
    assert bot.messages == []


async def test_an_oversized_file_is_reported_not_swallowed(bot):
    """getFile hands a bot at most 20 MB. That is a product limit: the person
    must be told, not met with silence."""
    await bot.plugin.handle_update(photo_update("big", size=25 * 1024 * 1024))
    assert await count_memes() == 0
    assert any("web app" in text for _, text in bot.messages)


async def test_a_burst_is_acknowledged_once(bot):
    """A channel where a bot replies to every image is a channel people mute."""
    for i, colour in enumerate(("red", "blue", "green", "yellow")):
        bot.files[f"f{i}"] = image_bytes(colour)
        await bot.plugin.handle_update(photo_update(f"f{i}"))

    assert bot.messages == []          # nothing said yet - the burst is open
    digest = await bot.plugin.flush(1)
    assert "4" in digest
    assert len(bot.messages) == 1


async def test_the_digest_counts_duplicates_separately(bot):
    bot.files["a"] = image_bytes("red")
    bot.files["b"] = image_bytes("red")
    bot.files["c"] = image_bytes("blue")
    for f in ("a", "b", "c"):
        await bot.plugin.handle_update(photo_update(f))
    digest = await bot.plugin.flush(1)
    assert "2" in digest and "already had" in digest


async def test_memes_are_attributed_to_a_service_account_that_cannot_sign_in(bot):
    """uploader_id is NOT NULL, and attributing a channel's memes to whichever
    admin deployed the bot would be a lie in the one field recording
    provenance. The account is inactive, so it is not a usable credential."""
    from sqlalchemy import select
    bot.files["f1"] = image_bytes("orange")
    await bot.plugin.handle_update(photo_update("f1"))

    async with test_session_factory() as s:
        user = (await s.execute(
            select(User).where(User.username == "telegram-bot"))).scalar_one()
        assert user.is_active is False
        assert user.role == "user"
        meme = (await s.execute(select(Meme))).scalars().first()
        assert meme.uploader_id == user.id


async def test_an_unapproved_chat_is_ignored(bot):
    """Chat 1 is approved by the fixture; chat 2 has never been confirmed.

    This replaces a test of `allowed_chat_ids`, which was a list in the config
    file where **empty meant "any chat"**. Approval is opt-in and lives in the
    database now (1.4.0): a bot username is public, so an empty list was an
    invitation to have a stranger's group filed into the family's archive.
    """
    bot.files["f1"] = image_bytes("red")
    await bot.plugin.handle_update(photo_update("f1", chat_id=2))
    assert await count_memes() == 0

    # And the same picture in the approved chat IS filed - so the assertion
    # above is about approval, not about the picture being unfilable.
    await bot.plugin.handle_update(photo_update("f1", chat_id=1))
    assert await count_memes() == 1


# -- 2. answer when addressed ----------------------------------------------

async def test_it_stays_quiet_in_a_group_it_was_not_addressed_in(bot):
    """A bot that answers every line in a family chat is answering
    conversations that were not for it."""
    await bot.plugin.handle_update(text_update("what a day"))
    assert bot.messages == [] and bot.photos == []


async def test_a_private_message_is_addressed(bot):
    await seed(bot, "red", ocr="monday standup")
    await bot.plugin.handle_update(text_update("standup", chat_type="private"))
    assert len(bot.photos) == 1


async def test_an_at_mention_is_addressed(bot):
    """And the mention is stripped before it becomes the query, or every search
    is really a search for the bot's own name."""
    await seed(bot, "red", ocr="monday standup")
    await bot.plugin.handle_update(text_update("@HMemeTestBot standup"))
    assert len(bot.photos) == 1


async def test_a_reply_to_the_bot_is_addressed(bot):
    await seed(bot, "red", ocr="monday standup")
    await bot.plugin.handle_update(text_update("standup", reply_to_bot=True))
    assert len(bot.photos) == 1


async def test_addressed_with_no_useful_query_still_answers(bot):
    """Addressed and asked for nothing in particular -> a random meme, not
    silence. Silence from a bot you spoke to directly reads as broken."""
    await seed(bot, "red")
    await bot.plugin.handle_update(text_update("/random", chat_type="private"))
    assert len(bot.photos) == 1


async def test_random_command_sends_a_meme(bot):
    """TC-3.2.2."""
    await seed(bot, "red")
    await bot.plugin.handle_update(text_update("/random"))
    assert len(bot.photos) == 1


async def test_search_finds_by_the_text_in_the_image(bot):
    """TC-3.2.3. The bot runs the SAME search as the web UI - a bot that finds
    different things from the website is a bot nobody trusts.

    Two memes, only one of which carries the words, so a pass cannot come from
    there being nothing else to send.
    """
    from sqlalchemy import select
    await seed(bot, "blue")
    await seed(bot, "red", ocr="monday morning standup")

    async with test_session_factory() as s:
        wanted = (await s.execute(
            select(Meme).where(Meme.ocr_text.isnot(None)))).scalars().first()
        wanted_name = wanted.original_filename

    await bot.plugin.handle_update(text_update("/search standup"))
    assert len(bot.photos) == 1
    assert bot.photos[0][2] == wanted_name


async def test_search_with_no_match_says_so(bot):
    """Rather than sending something unrelated, which reads as a wrong answer."""
    await seed(bot, "red", ocr="monday standup")
    await bot.plugin.handle_update(text_update("/search zzzznothing"))
    assert bot.photos == []
    assert any("matches" in text for _, text in bot.messages)


async def test_an_unknown_command_gets_help_and_is_not_ingested(bot):
    """The oldest recurring bug in bots of this shape: an unadvertised command
    falls through to the text path and is stored as content."""
    await bot.plugin.handle_update(text_update("/gaps", chat_type="private"))
    assert await count_memes() == 0
    assert any("I know:" in text for _, text in bot.messages)


async def test_command_with_a_bot_suffix_is_understood(bot):
    """In a group, Telegram writes /search@HMemeTestBot."""
    await seed(bot, "red")
    await bot.plugin.handle_update(text_update("/random@HMemeTestBot"))
    assert len(bot.photos) == 1


async def test_status_reports_the_archive_size(bot):
    await seed(bot, "red")
    await bot.plugin.handle_update(text_update("/status", chat_type="private"))
    assert any("1" in text for _, text in bot.messages)


# -- 3. dig the channel ----------------------------------------------------

async def test_import_sweeps_previously_posted_memes(bot):
    """TC-3.2.5."""
    messages = []
    for i, colour in enumerate(("red", "blue", "green")):
        bot.files[f"h{i}"] = image_bytes(colour)
        messages.append(photo_update(f"h{i}")["message"])

    result = await bot.plugin.import_history(1, messages)
    assert result["added"] == 3
    assert await count_memes() == 3


async def test_a_second_sweep_adds_nothing(bot):
    """Deduplication means an interrupted run is simply re-run."""
    messages = []
    for i, colour in enumerate(("red", "blue")):
        bot.files[f"h{i}"] = image_bytes(colour)
        messages.append(photo_update(f"h{i}")["message"])

    await bot.plugin.import_history(1, messages)
    second = await bot.plugin.import_history(1, messages)
    assert second["added"] == 0
    assert second["duplicates"] == 2
    assert await count_memes() == 2


async def test_a_sweep_skips_non_images_and_reports_them(bot):
    bot.files["h0"] = image_bytes("red")
    messages = [
        photo_update("h0")["message"],
        {"chat": {"id": 1}, "sticker": {"file_id": "s"}},
        {"chat": {"id": 1}, "text": "just talking"},
    ]
    result = await bot.plugin.import_history(1, messages)
    assert result["added"] == 1
    assert result["skipped"] == 2


async def test_a_sweep_reports_what_it_finished_with(bot):
    bot.files["h0"] = image_bytes("red")
    await bot.plugin.import_history(1, [photo_update("h0")["message"]])
    assert any("Sweep finished" in text for _, text in bot.messages)


# -- webhook authorization -------------------------------------------------

def test_the_plugin_stays_dormant_without_a_webhook_secret():
    """The webhook is a public POST route: without a secret anyone can forge an
    update and make the bot send a message to any chat they choose.

    It used to RAISE here, which kept the plugin out of
    `plugin_manager.plugins` entirely - so its routes were never registered and
    the administration page had nothing to configure the bot through. It now
    loads dormant instead: same refusal to act, without making the plugin
    unreachable by the wizard that configures it (1.4.0).
    """
    module = load_plugin_module()
    plugin = module.TelegramBotPlugin()
    plugin.setup({"bot_token": "t"})
    assert plugin.configured is False
    # Nor does a shipped placeholder count as a value: config.json ships them
    # and every one is truthy. On the first real deployment "YOUR_TELEGRAM_BOT_
    # TOKEN" made the plugin POST setMyCommands and setWebhook to
    # api.telegram.org on every start, for a bot nobody had configured.
    plugin = module.TelegramBotPlugin()
    plugin.setup({"bot_token": "YOUR_TELEGRAM_BOT_TOKEN", "webhook_secret": "anything-real"})
    assert plugin.configured is False
    plugin = module.TelegramBotPlugin()
    plugin.setup({"bot_token": "1234:real-looking-token",
                  "webhook_secret": "CHANGE_ME_AND_REGISTER_THE_WEBHOOK_WITH_THE_SAME_VALUE"})
    assert plugin.configured is False


def test_the_shipped_config_does_not_configure_anything():
    """The file in the repo must not be a working configuration. If someone
    ever pastes a real token into it, this fails and says so - the token
    belongs in PLUGIN_CONFIG_DIR, which is not in git."""
    import json

    module = load_plugin_module()
    cfg = json.loads((PLUGIN_PATH.parent / "config.json").read_text())
    plugin = module.TelegramBotPlugin()
    plugin.setup(cfg)
    assert plugin.configured is False, (
        "the committed config.json is a WORKING configuration - a real token "
        "has been pasted into a file that is in git")


# ---- reactions (2.6.0) ----------------------------------------------------

async def test_a_reaction_update_is_recorded_for_an_approved_chat(bot):
    """A reaction is not a message and arrives as its own update type. Handled
    before the message path, which would otherwise see an update with no
    `message` in it and return early - which is what happened for as long as
    the bot was not asking for these."""
    from sqlalchemy import select

    from app.models import TelegramReaction
    from tests.conftest import test_session_factory

    await bot.plugin.handle_update({
        "message_reaction_count": {
            "chat": {"id": 1, "type": "channel", "title": "memes"},
            "message_id": 4821,
            "reactions": [{"type": {"type": "emoji", "emoji": "❤"}, "total_count": 2},
                          {"type": {"type": "emoji", "emoji": "😂"}, "total_count": 1}],
        }
    })

    async with test_session_factory() as db:
        rows = (await db.execute(select(TelegramReaction))).scalars().all()
    assert len(rows) == 1
    # Both shapes reduce to ONE number: the archive's question is only "did
    # anybody react to this".
    assert rows[0].count == 3
    assert rows[0].message_id == 4821


async def test_one_persons_reaction_is_recorded_too(bot):
    """`message_reaction` names the person and carries their new reactions;
    `message_reaction_count` is the anonymous aggregate a channel sends."""
    from sqlalchemy import select

    from app.models import TelegramReaction
    from tests.conftest import test_session_factory

    await bot.plugin.handle_update({
        "message_reaction": {
            "chat": {"id": 1, "type": "supergroup", "title": "memes"},
            "message_id": 77,
            "user": {"id": 5, "username": "someone"},
            "old_reaction": [],
            "new_reaction": [{"type": "emoji", "emoji": "❤"}],
        }
    })
    async with test_session_factory() as db:
        rows = (await db.execute(select(TelegramReaction))).scalars().all()
    assert len(rows) == 1 and rows[0].count == 1


async def test_a_reaction_from_an_unapproved_chat_is_ignored(bot):
    """A bot's username is public, so anybody can add it to their own group -
    and an unapproved chat's opinions are not this family's."""
    from sqlalchemy import select

    from app.models import TelegramReaction
    from tests.conftest import test_session_factory

    await bot.plugin.handle_update({
        "message_reaction_count": {
            "chat": {"id": -100999999, "type": "channel", "title": "somebody else"},
            "message_id": 1,
            "reactions": [{"type": {"type": "emoji", "emoji": "❤"}, "total_count": 9}],
        }
    })
    async with test_session_factory() as db:
        rows = (await db.execute(select(TelegramReaction))).scalars().all()
    assert rows == []


# ---- video through the bot (2.9.2) ----------------------------------------

def video_update(file_id, chat_id=1, key="video", mime="video/mp4",
                 name=None, size=1000):
    item = {"file_id": file_id, "file_size": size, "mime_type": mime}
    if name:
        item["file_name"] = name
    return {"message": {"chat": {"id": chat_id, "type": "group"}, key: item}}


async def test_a_video_posted_in_the_channel_is_filed(bot):
    """It was not, and nothing said so.

    `_image_from` recognised a photo and an `image/*` document and nothing
    else, so a clip returned None, fell through to the text path, and the
    webhook answered 200. Confirmed on the live instance: Telegram delivered at
    12:46:44 and the archive gained nothing.
    """
    from app.api.memes import _store_upload  # noqa: F401  (import path check)

    called = []

    # A SECOND STALE STUB, and the same drift as `_ingest`'s in
    # test_telegram_onboarding.py: `caption` arrived in 4.8.0 and this one did
    # not know about it. It failed LOUDLY here - `store` is called for its
    # effect and the assertion below is that it happened - which is the
    # difference between this stub and that one, where the missing argument
    # was swallowed by a catch-all and read as "nothing was filed".
    #
    # Accept and ASSERT every argument, for the same reason: the next addition
    # should fail here saying what it is rather than looking like broken
    # ingest.
    async def fake_store(content, filename, posted_at=None, chat_id=None,
                         message_id=None, caption=""):
        called.append((filename, caption))
        return {"status": "ok", "id": 1}

    bot.plugin.store = fake_store
    bot.files["v1"] = b"not really a video, the store is stubbed"
    await bot.plugin.handle_update(video_update("v1"))
    assert called, "a video posted in the channel was ignored"
    assert called[0][0].endswith(".mp4")
    # The caption is the shape that matters; this fixture posts none.
    assert called[0][1] == ""


async def test_every_shape_telegram_uses_for_a_moving_picture(bot):
    """Four of them, and they are not interchangeable: `video` is an upload,
    `animation` is a GIF Telegram has transcoded, `video_note` is the round
    one, and a `document` is "send as file"."""
    module = load_plugin_module()

    cases = [
        ({"video": {"file_id": "a", "mime_type": "video/mp4"}}, ".mp4"),
        ({"video": {"file_id": "a", "mime_type": "video/webm"}}, ".webm"),
        ({"video": {"file_id": "a", "mime_type": "video/quicktime"}}, ".mov"),
        ({"animation": {"file_id": "a", "mime_type": "video/mp4"}}, ".mp4"),
        ({"video_note": {"file_id": "a"}}, ".mp4"),
        ({"document": {"file_id": "a", "mime_type": "video/mp4",
                       "file_name": "clip.mp4"}}, ".mp4"),
    ]
    for message, ext in cases:
        got = module.TelegramBotPlugin._image_from(message)
        assert got is not None, f"{list(message)[0]} was not recognised"
        assert got["name"].endswith(ext), f"{list(message)[0]} -> {got['name']}"


async def test_a_gif_is_taken_from_the_animation_entry(bot):
    """Telegram sets BOTH `animation` and `video` on a GIF, and only the
    animation entry carries its filename."""
    module = load_plugin_module()
    got = module.TelegramBotPlugin._image_from({
        "animation": {"file_id": "anim", "mime_type": "video/mp4",
                      "file_name": "cat.mp4"},
        "video": {"file_id": "vid", "mime_type": "video/mp4"},
    })
    assert got["file_id"] == "anim" and got["name"] == "cat.mp4"


async def test_a_message_with_no_media_is_still_not_media(bot):
    """The guard that stops this becoming "anything with a file_id"."""
    module = load_plugin_module()
    for message in ({}, {"text": "hello"},
                    {"document": {"file_id": "d", "mime_type": "application/pdf"}},
                    {"voice": {"file_id": "v", "mime_type": "audio/ogg"}}):
        assert module.TelegramBotPlugin._image_from(message) is None
