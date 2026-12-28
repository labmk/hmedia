"""Connecting a bot, discovering a channel, and refusing every chat until told.

Three things are asserted here that the rest of the telegram tests do not
touch, and each was a real hole:

  * **Nothing is filed until a chat is approved.** `allowed_chat_ids` empty
    used to mean "any chat", and a bot's username is public - anybody could add
    this bot to their own group and have their pictures filed into the family's
    archive.
  * **An unconfigured plugin still LOADS.** It used to raise in `setup()`,
    which kept it out of `plugin_manager.plugins` entirely, so its routes were
    never registered - and the administration page had nothing to configure the
    bot through. The onboarding wizard could not have existed.
  * **A chat is learnt by hearing from it**, never by typing an id. Approving a
    chat the bot has never heard from is refused, because an id typed by hand
    is one nobody can check.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.models import TelegramChat
from tests.conftest import test_session_factory


def _plugin_path() -> Path:
    for candidate in (
        Path("/app/plugins/telegram/main.py"),
        Path(__file__).resolve().parent.parent.parent / "plugins" / "telegram" / "main.py",
    ):
        if candidate.is_file():
            return candidate
    return Path("/nonexistent")


PLUGIN_PATH = _plugin_path()
pytestmark = pytest.mark.skipif(
    not PLUGIN_PATH.is_file(), reason=f"no telegram plugin at {PLUGIN_PATH}")


def load_module():
    """Load the plugin the way the real loader does - INCLUDING `sys.modules`.

    The plugin uses `from __future__ import annotations`, so its type hints are
    strings, and pydantic resolves them by looking the module up in
    `sys.modules`. Left out, FastAPI raises `PydanticUserError: ConnectRequest
    is not fully defined` the first time a request reaches a route with a body
    model - at request time, not at import, so the module loads perfectly and
    the route 500s. `app/plugins/__init__.py` sets it; a test harness that does
    not is testing a differently-loaded module.
    """
    import sys

    spec = importlib.util.spec_from_file_location("tg_onboarding_under_test", PLUGIN_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def channel_post(chat_id=-1001234567890, title="Memes United", kind="channel", **extra):
    return {"channel_post": {
        "message_id": 1,
        "chat": {"id": chat_id, "title": title, "type": kind},
        "date": 0,
        **extra,
    }}


def _setup(p, config):
    """`plugin.setup` as the app does it: the bot token is a plugin value (app/pluginvalues.py), so it is held
    there and never passed in the plugin's own config."""
    from app import pluginvalues
    config = dict(config)
    token = config.pop("bot_token", None)
    pluginvalues.use({pluginvalues.TOKEN: token} if token and not token.startswith("YOUR_") else {})
    p.setup(config)


def _plugin(monkeypatch, config):
    """A plugin instance pointed at the TEST database.

    The plugin opens its own sessions rather than taking one, so without this
    it writes to the real `hmeme.db` - which showed up as
    `telegram_chat_record_failed` and a test that could not see its own row.
    """
    module = load_module()
    p = module.TelegramBotPlugin()
    monkeypatch.setattr(module, "async_session_factory", test_session_factory)
    _setup(p, config)
    return p


@pytest.fixture
def plugin(monkeypatch):
    return _plugin(monkeypatch, {"bot_token": "123456789:AAtest",
                                 "webhook_secret": "s" * 32})


@pytest.fixture
def dormant(monkeypatch):
    """What a fresh deployment looks like: config.json's placeholders."""
    return _plugin(monkeypatch, {
        "bot_token": "YOUR_TELEGRAM_BOT_TOKEN",
        "webhook_secret": "CHANGE_ME_AND_REGISTER_THE_WEBHOOK_WITH_THE_SAME_VALUE"})


# ------------------------------------------------------- dormant, not absent


async def test_a_dormant_plugin_ingests_nothing(dormant):
    await dormant.handle_update(channel_post(photo=[{"file_id": "x", "file_size": 10}]))
    async with test_session_factory() as db:
        assert (await db.execute(select(TelegramChat))).scalars().all() == []


# ------------------------------------------------------------ discovery

async def test_a_chat_is_recorded_the_first_time_it_speaks(plugin):
    await plugin.handle_update(channel_post())
    async with test_session_factory() as db:
        row = (await db.execute(select(TelegramChat))).scalar_one()
    assert row.chat_id == -1001234567890
    assert row.title == "Memes United"
    assert row.kind == "channel"
    assert row.approved is False
    assert row.seen_count == 1


async def test_the_title_is_refreshed_but_the_id_is_the_identity(plugin):
    """A channel can be renamed. An admin page offering a stale name is one
    that gets the wrong chat approved."""
    await plugin.handle_update(channel_post(title="Memes United"))
    await plugin.handle_update(channel_post(title="Memes United (2026)"))
    async with test_session_factory() as db:
        rows = (await db.execute(select(TelegramChat))).scalars().all()
    assert len(rows) == 1
    assert rows[0].title == "Memes United (2026)"
    assert rows[0].seen_count == 2


# ------------------------------------------------------------- the gate

async def test_an_unapproved_chat_files_nothing(plugin, monkeypatch):
    """The security-relevant one: a bot username is public, so anybody can add
    this bot to their own group."""
    called = []

    async def never(*a, **k):
        called.append(a)
        return {"ok": True}

    monkeypatch.setattr(plugin, "_ingest", never)
    await plugin.handle_update(channel_post(photo=[{"file_id": "x", "file_size": 10}]))
    assert called == []


async def test_an_approved_chat_files(plugin, monkeypatch):
    await plugin.handle_update(channel_post())          # discovered
    async with test_session_factory() as db:
        row = (await db.execute(select(TelegramChat))).scalar_one()
        row.approved = True
        await db.commit()

    called = []

    # The stub takes `posted_at` too. It did not, and the extra argument raised
    # a TypeError that `handle_update`'s catch-all swallowed - so the test read
    # as "nothing was filed" when the truth was "the stub is out of date". That
    # catch-all is right (Telegram retries a non-2xx, so an exception here
    # means the same image redelivered), which is exactly why a stub drifting
    # from the real signature is invisible.
    # It takes `message_id` too, since 2.6.0. This stub has now drifted from
    # the real signature TWICE, in exactly the same way and with the same
    # symptom - a TypeError swallowed by `handle_update`'s catch-all, so the
    # test reads as "nothing was filed" and says nothing about the stub. The
    # catch-all is right (Telegram retries a non-2xx, so raising here means the
    # image is redelivered), which is precisely why the drift is invisible.
    # **Accept and ASSERT every argument**, so the next addition fails loudly
    # here rather than looking like a broken ingest.
    # A THIRD ARGUMENT, a third time - and this time the mechanism worked.
    # `caption` arrived in 4.8.0 and this stub failed loudly the moment it
    # did, which is what the two paragraphs above were written to buy.
    async def ingest(chat_id, image, posted_at=None, message_id=None,
                     caption=""):
        called.append((chat_id, posted_at, message_id, caption))
        return {"ok": True}

    monkeypatch.setattr(plugin, "_ingest", ingest)
    await plugin.handle_update(
        channel_post(photo=[{"file_id": "x", "file_size": 10}], date=1735689600))
    assert [c[0] for c in called] == [-1001234567890]
    # WHEN IT WAS POSTED is the only date a Telegram photo has: Telegram strips
    # EXIF from everything it re-encodes.
    assert called[0][1] is not None and called[0][1].year == 2025
    # AND WHICH MESSAGE, which is the only way back from a reaction update -
    # they name a message and carry nothing else identifying the picture.
    assert called[0][2] is not None
    # ...and the caption, which is what the poster said about it. Empty here
    # because this fixture posts none; the shape is what matters.
    assert called[0][3] == ""


# ------------------------------------------------------------ the routes

@pytest.fixture
def routes(monkeypatch):
    """Register the plugin's own routes on the test app.

    They normally arrive in the lifespan, via `plugin_manager.register_routes`,
    and the tests drive the app through ASGITransport where the lifespan never
    runs - so without this the onboarding routes do not exist in a test at all.

    **And their absence does not look like absence.** `main.py` mounts
    StaticFiles at "/", which serves GET and HEAD only, so a POST to a path no
    API route matches is answered **405 by the static mount, not 404**. A test
    written to accept "404 or 400" therefore passed against a route that was
    never registered. The routes are snapshotted and restored, because a router
    appended to a session-scoped app leaks into every later test.
    """
    from main import app

    module = load_module()
    monkeypatch.setattr(module, "async_session_factory", test_session_factory)
    plugin = module.TelegramBotPlugin()
    _setup(plugin, {"bot_token": "123456789:AAtest", "webhook_secret": "s" * 32})

    # The menu reaches the bot by name (app/api/menu.py), as the lifespan has loaded it.
    from app.plugins import plugin_manager
    monkeypatch.setitem(plugin_manager.plugins, "telegram", plugin)

    before = list(app.router.routes)
    plugin.register_routes(app)
    # The same re-ordering the lifespan does: StaticFiles is mounted at "/" at
    # import time and matches everything, so a route appended after it is
    # unreachable - and answers 405 rather than 404, which reads like the wrong
    # verb instead of a missing route.
    from app.plugins import plugin_manager
    plugin_manager.ensure_catch_all_is_last(app)
    yield plugin
    app.router.routes[:] = before


def _gov():
    from tests import hmc
    return hmc.menu_headers()


async def test_the_bot_menu_is_the_governors_only(
    client: AsyncClient, auth_token: str, admin_token: str, routes
):
    """Onboarding is HMC's menu (HMC#557): a person's or an admin's own token is not the
    governor's, and the old onboarding route is gone."""
    for tok in (auth_token, admin_token):
        for path in ("/api/menu/plugins/telegram", "/api/menu/plugins/telegram/chats"):
            resp = await client.get(path, headers={"Authorization": f"Bearer {tok}"})
            assert resp.status_code == 403, resp.text
    gone = await client.get("/api/plugins/telegram/onboarding", headers=_gov())
    assert gone.status_code in (404, 405)


async def test_the_bot_menu_answers_the_governor(client: AsyncClient, routes):
    body = (await client.get("/api/menu/plugins/telegram", headers=_gov())).json()
    assert set(body["values"]) == {"bot", "webhook", "delivery", "chats"}
    assert body["values"]["chats"] == "0 of 0"
    # The token is never returned, not even to the governor: it has no read use.
    assert "AAtest" not in json.dumps(body)
    chats = (await client.get("/api/menu/plugins/telegram/chats", headers=_gov())).json()
    assert chats == {"items": []}


def _module_of(plugin):
    """The module the plugin's own code calls into."""
    return sys.modules[type(plugin)._hook_info.__globals__["__name__"]]


async def test_the_menu_carries_the_webhook_state_the_node_renders(
    client: AsyncClient, routes, monkeypatch
):
    """THE KEY THE NODE READS MUST BE THE KEY THE ROUTE SENDS.

    The Telegram panel once drew `webhook.last_error_message` while the route returned no
    `webhook` key at all, so the one banner that answers "is delivery failing" could never
    appear, and each half was individually correct. **The mismatch existed only in the join**:
    `delivery` is that banner in HMC's menu (HMC#557), asserted by NAME because that is the
    whole defect.
    """
    async def fake_info(token):
        return {"url": "https://example.invalid/hook", "pending_update_count": 7,
                "last_error_message": "Wrong response from the webhook: 403 Forbidden",
                "last_error_date": 1757700000}

    # The plugin is loaded from a file path under a synthetic module name, so
    # the module object is reached through the method's own globals rather than
    # by importing anything - patching a copy in another namespace would leave
    # the real call untouched and the test green for nothing.
    mod = _module_of(routes)
    monkeypatch.setattr(mod, "_webhook_info", fake_info)
    routes._hook = (0.0, None)   # the cache must not answer for a fresh read

    values = (await client.get("/api/menu/plugins/telegram", headers=_gov())).json()["values"]
    assert values["delivery"].startswith("failing: Wrong response")

    async def waiting(token):
        return {"url": "https://example.invalid/hook", "pending_update_count": 7}

    monkeypatch.setattr(mod, "_webhook_info", waiting)
    routes._hook = (0.0, None)
    values = (await client.get("/api/menu/plugins/telegram", headers=_gov())).json()["values"]
    assert values["delivery"] == "7 waiting"


async def test_a_webhook_state_that_cannot_be_read_is_not_reported_as_healthy(
    routes, monkeypatch
):
    """`None`, never `{}`. A webhook state that could not be read is a
    different claim from "the webhook is fine", and the panel must draw
    nothing rather than an empty reassurance."""
    async def fake_info(token):
        return None

    # The plugin is loaded from a file path under a synthetic module name, so
    # the module object is reached through the method's own globals rather than
    # by importing anything - patching a copy in another namespace would leave
    # the real call untouched and the test green for nothing.
    mod = _module_of(routes)
    monkeypatch.setattr(mod, "_webhook_info", fake_info)
    routes._hook = (0.0, None)

    async with test_session_factory() as db:
        body = await routes.overview(db)
    assert body["webhook"] is None
    # And HMC's node says so in words rather than "ok" (app/api/menu.py `telegram`).
    from app.api import menu
    routes.configured = True
    routes._hook = (0.0, None)
    async with test_session_factory() as db:
        facts = await menu.telegram(db, "hmc")
    assert facts["values"]["delivery"].startswith("unknown")


async def test_the_webhook_read_is_cached(routes, monkeypatch):
    """One outbound call to Telegram per admin page load, not per poll.

    The wizard re-reads `/onboarding` every four seconds while it waits for a
    first chat to speak. Without the cache that is a request to
    api.telegram.org every four seconds, to answer a question whose answer
    changes on the timescale of a deploy.
    """
    # The plugin is loaded from a file path under a synthetic module name, so
    # the module object is reached through the method's own globals rather than
    # by importing anything - patching a copy in another namespace would leave
    # the real call untouched and the test green for nothing.
    mod = _module_of(routes)
    calls = []

    async def counted(token):
        calls.append(token)
        return {"url": "u", "pending_update_count": 0,
                "last_error_message": None, "last_error_date": None}

    monkeypatch.setattr(mod, "_webhook_info", counted)
    routes._hook = (0.0, None)
    await routes._hook_info()
    await routes._hook_info()
    assert len(calls) == 1, f"asked Telegram {len(calls)} times inside one 30s window"


async def test_a_failed_read_does_not_pin_a_stale_answer(routes, monkeypatch):
    """Only a SUCCESSFUL read refreshes the clock.

    Stamping the cache on a failure would hold `None` - or worse, the last good
    value - in place for thirty seconds past every recovery, and during a
    Telegram outage the panel would go on reporting whatever it last managed to
    read while nothing was being delivered.
    """
    # The plugin is loaded from a file path under a synthetic module name, so
    # the module object is reached through the method's own globals rather than
    # by importing anything - patching a copy in another namespace would leave
    # the real call untouched and the test green for nothing.
    mod = _module_of(routes)
    answers = [None, {"url": "u", "pending_update_count": 3,
                      "last_error_message": None, "last_error_date": None}]

    async def flaky(token):
        return answers.pop(0)

    monkeypatch.setattr(mod, "_webhook_info", flaky)
    routes._hook = (0.0, None)
    assert await routes._hook_info() is None
    assert (await routes._hook_info())["pending_update_count"] == 3


async def test_a_bad_token_is_refused_before_anything_is_applied(routes, monkeypatch):
    """getMe first. A token that does not work, taken as though it did, makes every later step
    fail for a reason nobody can explain - and the person debugs their channel setup while the
    fault is a typo in Plugins. The bot stays dormant and registers nothing."""
    from app import pluginvalues
    module = _module_of(routes)
    registered = []

    async def no_me(token):
        return None

    async def register():
        registered.append(1)
    monkeypatch.setattr(module, "_get_me", no_me)
    monkeypatch.setattr(routes, "_register", register)
    pluginvalues.use({pluginvalues.TOKEN: "1111:rejected"})
    await routes.follow_token()
    assert routes.configured is False and registered == []


async def test_the_stored_token_is_applied_and_its_clearing_forgets_it(routes, monkeypatch, tmp_path):
    """`follow_token` is the one place the token is applied: validated, the webhook secret made once
    and kept on disk (HMC has no key for it), the token itself never written."""
    import json
    from app import pluginvalues
    from app.config import settings
    module = _module_of(routes)
    monkeypatch.setattr(settings, "PLUGIN_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "PUBLIC_URL", "https://hmc.example/hmeme")
    registered, deleted = [], []

    async def me(token):
        return {"username": "HMemeBot"}

    async def register():
        registered.append(routes.bot_token)

    async def delete_webhook(token):
        deleted.append(token)
    monkeypatch.setattr(module, "_get_me", me)
    monkeypatch.setattr(module, "_delete_webhook", delete_webhook)
    monkeypatch.setattr(routes, "_register", register)
    photos = []

    async def photo(token, mark):
        photos.append((token, mark))
        return "aaaa:bbbb"
    monkeypatch.setattr(module, "_ensure_photo", photo)
    # a fresh deployment's shipped placeholders: the secret is made, not kept
    module.plugin_manager.plugin_configs["telegram"] = {
        "webhook_secret": "CHANGE_ME_AND_REGISTER_THE_WEBHOOK_WITH_THE_SAME_VALUE"}
    pluginvalues.use({pluginvalues.TOKEN: "2222:from-hmc"})
    await routes.follow_token()
    assert routes.configured is True and routes.bot_username == "HMemeBot"
    assert registered == ["2222:from-hmc"]
    on_disk = json.loads((tmp_path / "telegram.json").read_text())
    assert "bot_token" not in on_disk and len(on_disk["webhook_secret"]) >= 32
    assert "2222:from-hmc" not in (tmp_path / "telegram.json").read_text()
    # the bot wears the deployment's icon, set at enroll and remembered by its mark
    assert photos == [("2222:from-hmc", None)] and on_disk["photo_mark"] == "aaaa:bbbb"

    pluginvalues.use({})
    await routes.follow_token()
    assert deleted == ["2222:from-hmc"] and routes.configured is False


async def test_approving_a_chat_nobody_has_heard_from_is_refused(
    client: AsyncClient, routes
):
    """An id typed by hand is one nobody can check, and the commonest way to
    get it wrong - the -100 supergroup prefix - produces a plausible number."""
    resp = await client.post("/api/menu/plugins/telegram/chats/-100999/approve", headers=_gov())
    assert resp.status_code == 400, resp.text
    assert "has not posted anything yet" in resp.json()["error"]


async def test_a_discovered_chat_can_be_approved_and_revoked(client: AsyncClient, routes):
    await routes.handle_update(channel_post())
    h = _gov()

    items = (await client.get("/api/menu/plugins/telegram/chats", headers=h)).json()["items"]
    assert [c["id"] for c in items] == ["-1001234567890"]
    assert items[0]["facts"]["state"] == "not approved"

    ok = await client.post("/api/menu/plugins/telegram/chats/-1001234567890/approve", headers=h)
    assert ok.status_code == 200 and ok.json()["ok"] is True
    assert ok.json()["message"].endswith("approved.")
    assert (await client.get("/api/menu/plugins/telegram/chats", headers=h)).json()[
        "items"][0]["facts"]["state"] == "approved"
    assert (await client.get("/api/menu/plugins/telegram", headers=h)).json()["values"]["chats"] == "1 of 1"

    off = await client.post("/api/menu/plugins/telegram/chats/-1001234567890/revoke", headers=h)
    assert off.status_code == 200 and "revoked" in off.json()["message"]
    assert (await client.get("/api/menu/plugins/telegram/chats", headers=h)).json()[
        "items"][0]["facts"]["state"] == "not approved"


def test_a_dormant_plugin_never_calls_telegram(dormant, monkeypatch):
    """The regression that came back the moment `setup()` stopped raising.

    `start()` guarded on `bot_token`, and a placeholder is truthy - so a fresh
    deployment POSTed setMyCommands and setWebhook to api.telegram.org with
    `YOUR_TELEGRAM_BOT_TOKEN` in the URL, on every start. It was fixed once by
    raising in setup(); when the raise was removed so the plugin could load
    dormant, this guard was what had actually been preventing it and the bug
    returned. Seen in a real deploy log before this test existed.
    """
    called = []
    monkeypatch.setattr(dormant, "_register", lambda: called.append(1))
    dormant.start()
    assert called == []


def test_the_shipped_webhook_url_is_not_a_url(dormant):
    """config.json's `https://your-domain.com/...` is truthy too, and truthy is
    what every one of these bugs has been made of."""
    _setup(dormant, {"bot_token": "YOUR_TELEGRAM_BOT_TOKEN",
                   "webhook_url": "https://your-domain.com/api/plugins/telegram/webhook"})
    assert dormant.webhook_url is None


def test_the_webhook_follows_public_url_not_the_stored_address(plugin, monkeypatch):
    """HMC#54: a deployment moved under HMC kept registering the hostname it
    had when the bot was connected, and Telegram got 530 on every update."""
    from app.config import settings
    monkeypatch.setattr(settings, "PUBLIC_URL", "https://hmc.example/hmeme/")
    _setup(plugin, {"bot_token": "123456789:AAtest", "webhook_secret": "s" * 32,
                  "webhook_url": "https://old.example/api/plugins/telegram/webhook"})
    assert plugin.webhook_url == "https://hmc.example/hmeme/api/plugins/telegram/webhook"


def test_an_explicit_public_url_override_still_wins(plugin, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "PUBLIC_URL", "https://hmc.example/hmeme")
    _setup(plugin, {"bot_token": "123456789:AAtest", "webhook_secret": "s" * 32,
                  "public_url": "https://tunnel.example"})
    assert plugin.webhook_url == "https://tunnel.example/api/plugins/telegram/webhook"


def test_a_stored_address_is_used_only_without_public_url(plugin, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "PUBLIC_URL", "")
    _setup(plugin, {"bot_token": "123456789:AAtest", "webhook_secret": "s" * 32,
                  "webhook_url": "https://old.example/api/plugins/telegram/webhook"})
    assert plugin.webhook_url == "https://old.example/api/plugins/telegram/webhook"


def test_a_bot_token_never_reaches_the_log():
    """httpx logs every Bot API URL, and the token is in the path (HMC#54)."""
    import json
    import logging

    from app.logging import JSONFormatter
    token = "8805500842:" + "A" * 35
    rec = logging.LogRecord("httpx", logging.INFO, __file__, 1,
                            "HTTP Request: POST https://api.telegram.org/bot%s/getMe", (token,), None)
    rec.url = f"https://api.telegram.org/bot{token}/setWebhook"
    line = JSONFormatter().format(rec)
    assert token not in line
    assert json.loads(line)["msg"].endswith("/bot<redacted>/getMe")

async def test_a_caption_travels_with_the_picture(plugin, monkeypatch):
    """A photo WITH a caption is still an image to be filed - that much was
    already true - and the caption is what the poster SAID about it, which
    until 4.8.0 went nowhere at all."""
    from app.models import TelegramChat

    async with test_session_factory() as db:
        db.add(TelegramChat(chat_id=-1001234567890, title="t", kind="channel",
                            approved=True))
        await db.commit()

    seen = []

    async def ingest(chat_id, image, posted_at=None, message_id=None,
                     caption=""):
        seen.append(caption)
        return {"ok": True}
    monkeypatch.setattr(plugin, "_ingest", ingest)

    await plugin.handle_update(channel_post(
        photo=[{"file_id": "x", "file_size": 10}],
        caption="  the one from the wedding  "))
    assert seen == ["the one from the wedding"]


async def test_a_text_message_describes_what_was_just_posted(plugin, monkeypatch):
    """THE REPORTED CASE. A video went into the channel and a text message
    arrived ten seconds later; the log shows it suppressed and gone."""
    from app.models import Meme, TelegramChat, User

    async with test_session_factory() as db:
        db.add(TelegramChat(chat_id=-1001234567890, title="t", kind="channel",
                            approved=True))
        db.add(User(username=f"tg{id(plugin)}", email="t@t.local",
                    is_active=False, role="user"))
        await db.flush()
        meme = Meme(filename="f.jpg", original_filename="f.jpg", file_size=10,
                    mime_type="image/jpeg", content_hash="c" * 64,
                    uploader_id=1)
        db.add(meme)
        await db.commit()
        mid = meme.id

    import time as _time
    plugin._last_filed[-1001234567890] = (mid, _time.time())
    await plugin.handle_update(channel_post(text="that is uncle's old car"))

    async with test_session_factory() as db:
        got = (await db.execute(select(Meme).where(Meme.id == mid))).scalar_one()
    assert got.description == "that is uncle's old car"


async def test_a_second_message_does_not_overwrite_the_first(plugin):
    """CONSUMED, not remembered. Somebody typing two sentences would otherwise
    have the second win for no reason anybody could name."""
    from app.models import Meme, TelegramChat

    async with test_session_factory() as db:
        db.add(TelegramChat(chat_id=-1001234567890, title="t", kind="channel",
                            approved=True))
        await db.flush()
        meme = Meme(filename="g.jpg", original_filename="g.jpg", file_size=10,
                    mime_type="image/jpeg", content_hash="d" * 64,
                    uploader_id=1)
        db.add(meme)
        await db.commit()
        mid = meme.id

    import time as _time
    plugin._last_filed[-1001234567890] = (mid, _time.time())
    await plugin.handle_update(channel_post(text="first"))
    await plugin.handle_update(channel_post(text="second"))

    async with test_session_factory() as db:
        got = (await db.execute(select(Meme).where(Meme.id == mid))).scalar_one()
    assert got.description == "first"


async def test_a_late_message_attaches_to_nothing(plugin):
    """Past the window a message is ordinary conversation and belongs to
    nobody. Without this, a remark an hour later lands on a picture nobody was
    talking about."""
    from app.models import Meme, TelegramChat

    async with test_session_factory() as db:
        db.add(TelegramChat(chat_id=-1001234567890, title="t", kind="channel",
                            approved=True))
        await db.flush()
        meme = Meme(filename="h.jpg", original_filename="h.jpg", file_size=10,
                    mime_type="image/jpeg", content_hash="e" * 64,
                    uploader_id=1)
        db.add(meme)
        await db.commit()
        mid = meme.id

    import time as _time
    module = load_module()
    plugin._last_filed[-1001234567890] = (
        mid, _time.time() - module.DESCRIBE_WINDOW_S - 1)
    await plugin.handle_update(channel_post(text="much later"))

    async with test_session_factory() as db:
        got = (await db.execute(select(Meme).where(Meme.id == mid))).scalar_one()
    assert got.description is None


async def test_text_never_writes_over_a_description_that_is_there(plugin):
    """2.4.0: a machine may write over a machine and nothing writes over a
    person. By the time this runs the caption path may already have filled it
    in from the same post."""
    from app.models import Meme, TelegramChat

    async with test_session_factory() as db:
        db.add(TelegramChat(chat_id=-1001234567890, title="t", kind="channel",
                            approved=True))
        await db.flush()
        meme = Meme(filename="i.jpg", original_filename="i.jpg", file_size=10,
                    mime_type="image/jpeg", content_hash="f" * 64,
                    uploader_id=1, description="already said")
        db.add(meme)
        await db.commit()
        mid = meme.id

    import time as _time
    plugin._last_filed[-1001234567890] = (mid, _time.time())
    await plugin.handle_update(channel_post(text="something else"))

    async with test_session_factory() as db:
        got = (await db.execute(select(Meme).where(Meme.id == mid))).scalar_one()
    assert got.description == "already said"


async def test_text_from_another_chat_attaches_to_nothing(plugin):
    """PER CHAT. Two channels post independently, and a shared "last" would
    attach one channel's words to the other's picture."""
    from app.models import Meme, TelegramChat

    async with test_session_factory() as db:
        for cid in (-1001234567890, -1009999999999):
            db.add(TelegramChat(chat_id=cid, title="t", kind="channel",
                                approved=True))
        await db.flush()
        meme = Meme(filename="j.jpg", original_filename="j.jpg", file_size=10,
                    mime_type="image/jpeg", content_hash="a" * 64,
                    uploader_id=1)
        db.add(meme)
        await db.commit()
        mid = meme.id

    import time as _time
    plugin._last_filed[-1001234567890] = (mid, _time.time())
    await plugin.handle_update(channel_post(chat_id=-1009999999999,
                                            text="from the other channel"))

    async with test_session_factory() as db:
        got = (await db.execute(select(Meme).where(Meme.id == mid))).scalar_one()
    assert got.description is None


async def test_the_menu_never_shows_the_token(client: AsyncClient, routes):
    """The bot token is the plugin's value: the menu says whether one is set and never shows it, and
    the routes that took or dropped a token are gone."""
    hdr = _gov()
    values = (await client.get("/api/menu/plugins/telegram", headers=hdr)).json()["values"]
    assert "AAtest" not in json.dumps(values)
    for path in ("/api/plugins/telegram/connect", "/api/plugins/telegram/disconnect"):
        r = await client.post(path, headers=hdr, json={"token": "123456789:AAother"})
        assert r.status_code in (404, 405)
    assert routes.configured is True
    async with test_session_factory() as db:
        o = await routes.overview(db)
    assert o["has_token"] is True and "bot_token" not in o


async def test_the_bot_wears_the_deployments_icon_once_per_token_and_photo(routes, monkeypatch):
    """setMyProfilePhoto with the profile's bot.jpg as a static photo in multipart; the same token and
    photo are not sent again, and a refusal leaves no mark so the next start asks again."""
    import httpx
    module = _module_of(routes)
    seen, answer = [], {"ok": True, "result": True}

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=answer)
    real = httpx.AsyncClient
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    mark = await module._ensure_photo("3333:synthetic", None)
    body = seen[0].content
    assert seen[0].url.path.endswith("/setMyProfilePhoto") and b"attach://icon" in body
    assert b'filename="icon.jpg"' in body and module._photo() in body
    assert await module._ensure_photo("3333:synthetic", mark) == mark and len(seen) == 1
    answer["ok"] = False
    assert await module._ensure_photo("4444:other", mark) is None
