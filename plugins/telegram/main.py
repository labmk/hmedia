"""The Telegram bot - the partner app for a one-to-many meme channel.

The channel is where memes actually arrive (requirements §0.4), so this bot's
job is to be present and quietly do the filing, not to be a second user
interface. It does exactly three things (PRQ-3.2):

  1. **Takes anything posted.** Any image in a chat it is in becomes a meme, with
     no command and no mode. Posting a meme in a meme channel already expresses
     the intent; asking people to prefix it with /upload is asking them to stop
     using the channel the way they use it.
  2. **Answers with a meme when addressed.** Addressed means a private chat, an
     @mention, or a reply to one of its own messages - a bot that answers every
     line in a family chat is answering conversations that were not for it.
  3. **Digs the channel for what was posted before**, on an admin's word.

Everything else a bot could plausibly offer was cut. A chat is a bad place to
browse an archive.

**Threat model, stated where the integration lives:** images transit Telegram's
servers. For an app that is otherwise on-prem that is a deliberate, bounded
exception - and a meme is a much lighter thing to hand a third party than a
booking confirmation. It is still worth knowing it is happening.

**The bot token is the app's own plugin value** (contract 2.12): the admin sets it in the app's
menu under Plugins, it is stored sealed (`app/pluginvalues.py`) and held in memory only, never in
`telegram.json`. What stays on disk is the webhook secret, the chat settings and the bot username.
`follow_token()` is the one place that applies the token.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import io
import json
import os
import secrets
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, Header, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import favorites, pluginvalues, storage
from app.config import settings
from app.database import async_session_factory
from app.logging import get_logger
from app.models import Meme, TelegramChat, User
from app.plugins import PluginBase, plugin_manager

log = get_logger("hmedia.plugins.telegram")

API = "https://api.telegram.org"

# getFile hands a bot at most 20 MB. That is a product limit, not an edge case:
# a person whose file is too large must be told, not met with silence.
TELEGRAM_FILE_LIMIT = 20 * 1024 * 1024

# How long after a picture a text message still describes it.
#
# Ten minutes, and the number is a judgement about how people post rather
# than a technical limit: in the reported case the gap was ten SECONDS, and a
# window of minutes covers somebody who posts the picture, looks at it, and
# then types. Much longer and an unrelated remark an hour later would land on
# a picture nobody was talking about; much shorter and typing a sentence is a
# race against a timer.
DESCRIBE_WINDOW_S = 10 * 60

# A run of messages is answered when the chat goes quiet, once. Twenty
# per-file acknowledgements in a busy meme channel is what gets a bot muted.
BATCH_QUIET_SECONDS = 8.0

# Values that mean "nobody has filled this in yet". Checked explicitly, because
# every one of them is truthy and would otherwise read as configured.
PLACEHOLDERS = {
    "YOUR_TELEGRAM_BOT_TOKEN",
    "https://your-domain.com/api/plugins/telegram/webhook",
    "CHANGE_ME_AND_REGISTER_THE_WEBHOOK_WITH_THE_SAME_VALUE",
    "YourBotUsername",
    "",
}

COMMANDS = [
    ("start", "What this bot does"),
    ("random", "A random meme"),
    ("search", "Find a meme by the text in it"),
    ("status", "How many memes the archive holds"),
    ("import", "Admin: sweep for memes posted before the bot arrived"),
]


def _ext_for(mime: Optional[str]) -> str:
    """A filename extension for a Telegram media item that has no filename.

    `video`, `animation` and `video_note` carry a mime type and no name, and
    `_store_upload` reads the extension off the NAME - so without this they
    arrive as `telegram_video` with no extension and are refused as a
    disallowed file type, which is a confusing way to report "Telegram did not
    tell us what this is".

    Defaults to `.mp4`: it is what Telegram transcodes almost everything to,
    and a wrong guess is caught immediately afterwards by ffprobe, which reads
    the container rather than the name.
    """
    m = (mime or "").lower()
    if m == "video/webm":
        return ".webm"
    if m == "video/quicktime":
        return ".mov"
    if m.startswith("image/"):
        return {"image/png": ".png", "image/gif": ".gif",
                "image/webp": ".webp"}.get(m, ".jpg")
    return ".mp4"


def esc(text: str) -> str:
    """HTML, never Markdown, and escape everything interpolated.

    Markdown breaks on `_ * [ (`, all of which occur in real meme captions.
    HTML's surface is only `< > &` - and one unescaped `&` makes Telegram answer
    400, which loses the message with no error the user ever sees.
    """
    return html.escape(str(text), quote=False)


def _chat_json(c: TelegramChat) -> dict:
    return {
        "chat_id": c.chat_id,
        "title": c.title,
        "kind": c.kind,
        "approved": bool(c.approved),
        "approved_via": c.approved_via,
        "seen_count": c.seen_count or 0,
        "last_seen_at": c.last_seen_at.isoformat() if c.last_seen_at else None,
    }


async def _api_call(token: str, method: str, payload: Optional[dict] = None) -> Optional[dict]:
    """One place that talks to Telegram for the onboarding routes.

    Returns the `result` on success and None on any failure, because every
    caller here wants the same thing: did it work, and what did it say. The
    token is never logged - it is the whole credential.
    """
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(f"{API}/bot{token}/{method}", json=payload or {})
        body = r.json()
        return body.get("result") if body.get("ok") else None
    except Exception as e:  # noqa: BLE001
        log.warning("telegram_api_call_failed", extra={"method": method, "error": str(e)})
        return None


def _photo() -> Optional[bytes]:
    """The deployment's icon as a bot's profile photo: `bot.jpg` beside the profile's icons (the memes
    profile's at /icons, the photos profile's at /icons/photos), a 512 px JPG as Telegram takes one.
    None when not shipped."""
    sub = "photos" if settings.PROFILE == "photos" else ""
    for root in ("/frontend/public", os.path.join(os.path.dirname(__file__), "..", "..", "frontend", "public")):
        path = os.path.join(root, "icons", sub, "bot.jpg")
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                return fh.read()
    return None


async def _ensure_photo(token: str, mark: Optional[str]) -> Optional[str]:
    """The bot wears the deployment's icon: setMyProfilePhoto once per token and
    photo, `mark` being "<token sha>:<photo sha>" of the photo last set. The mark now set or kept, or
    None when the photo is missing or Telegram refused (asked again at the next start)."""
    jpg = _photo()
    if jpg is None:
        return None
    want = f"{hashlib.sha256(token.encode()).hexdigest()[:12]}:{hashlib.sha256(jpg).hexdigest()[:12]}"
    if mark == want:
        return mark
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.post(f"{API}/bot{token}/setMyProfilePhoto",
                                  data={"photo": json.dumps({"type": "static", "photo": "attach://icon"})},
                                  files={"icon": ("icon.jpg", jpg, "image/jpeg")})
        ok = r.json().get("ok")
    except Exception as e:  # noqa: BLE001
        log.warning("telegram_photo_failed", extra={"error": type(e).__name__})
        return None
    if not ok:
        log.warning("telegram_photo_refused")
        return None
    log.info("telegram_photo_set")
    return want


async def _get_me(token: str) -> Optional[dict]:
    return await _api_call(token, "getMe")


async def _webhook_info(token: str) -> Optional[dict]:
    """What Telegram thinks the webhook is - including `last_error_message`.

    Worth surfacing verbatim: when a delivery is failing, Telegram already
    knows why ("Wrong response from the webhook: 403 Forbidden", "SSL error"),
    and that sentence is more useful than anything this app could infer.
    """
    info = await _api_call(token, "getWebhookInfo")
    if not info:
        return None
    return {
        "url": info.get("url"),
        "pending_update_count": info.get("pending_update_count"),
        "last_error_message": info.get("last_error_message"),
        "last_error_date": info.get("last_error_date"),
    }


WEBHOOK_PATH = "/api/plugins/telegram/webhook"


def webhook_url_for(config: Dict[str, Any]) -> Optional[str]:
    """Where Telegram must deliver, worked out on every start, never stored.

    **The address belongs to the deployment, not to the bot.** It used to be
    written into the plugin config once, at connect time, as a snapshot of
    PUBLIC_URL - and when a deployment moved under HMC (PUBLIC_URL became
    `https://<hmc>/<app>`) the config kept the old per-app hostname, every
    start re-registered that dead hostname, and
    Telegram answered every update with "530" for days while the app looked
    healthy (HMC#54). So the stored `webhook_url` is now only a fallback for
    a deployment with no PUBLIC_URL at all; an explicit `public_url` in the
    config (the connect form's override) still wins over PUBLIC_URL.
    """
    base = (config.get("public_url") or settings.PUBLIC_URL or "").rstrip("/")
    if base:
        return base + WEBHOOK_PATH
    url = config.get("webhook_url")
    return None if url in PLACEHOLDERS else url


async def _delete_webhook(token: str) -> None:
    await _api_call(token, "deleteWebhook", {"drop_pending_updates": False})


def _persist_config(config: dict) -> None:
    """Write the plugin's config where the loader will find it next start.

    PLUGIN_CONFIG_DIR, never beside the code: the code is baked into the image
    and versioned with the app, and this file holds the webhook secret. **Never the bot
    token**: it is the plugin value, sealed in the database and held in memory only, so it is dropped here whatever the
    caller passed. Mode 0600, and written through a temporary file in the same directory so a
    crash halfway cannot leave a truncated JSON that stops the plugin loading at all.
    """
    config = {k: v for k, v in config.items() if k != "bot_token"}
    directory = settings.PLUGIN_CONFIG_DIR
    if not directory:
        log.warning("telegram_config_not_persisted", extra={"reason": "no PLUGIN_CONFIG_DIR"})
        return
    import json
    import os
    import tempfile

    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, "telegram.json")
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".telegram.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(config, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    plugin_manager.plugin_configs["telegram"] = config


class TelegramBotPlugin(PluginBase):
    def __init__(self):
        super().__init__()
        self.name = "telegram-bot"
        self.version = "0.2.0"
        self.description = "Telegram bot interface for meme management"
        self.required_api_version = "1.0"

        self.bot_token: Optional[str] = None
        self.webhook_url: Optional[str] = None
        self.webhook_secret: Optional[str] = None
        self.allowed_chat_ids: List[int] = []
        self.admin_chat_ids: List[int] = []
        self.service_username: str = "telegram-bot"
        self.bot_username: Optional[str] = None
        # False until a real token AND a webhook secret are present. Every path
        # that would talk to Telegram or file a picture checks it.
        self.configured: bool = False
        # Phase 1 files memes and says nothing. See `_muted`.
        self.silent: bool = True

        # getWebhookInfo, cached. See `_hook_info`.
        self._hook: tuple = (0.0, None)

        # chat_id -> {"added": int, "duplicates": int, "task": asyncio.Task}
        self._batches: Dict[int, Dict[str, Any]] = {}

        # chat_id -> (meme_id, when). WHAT A TEXT MESSAGE DESCRIBES.
        #
        # In a channel people post the picture and then say something about it,
        # in two messages - which is how the operator posts, and until 4.8.0
        # the second one was dropped in silence. So the last thing filed from
        # each chat is remembered and a text message that arrives soon after
        # becomes its description.
        #
        # PER CHAT, because two channels post independently and a shared
        # "last" would attach one channel's words to the other's picture.
        # IN MEMORY, because this is about two messages a few seconds apart:
        # surviving a restart would mean a sentence typed today landing on a
        # picture from before the reboot.
        self._last_filed: Dict[int, tuple] = {}

    # -- lifecycle ---------------------------------------------------------

    def setup(self, config: Dict[str, Any]) -> None:
        # The plugin's token (app/pluginvalues.py, loaded at start; None while off); the file's `bot_token` is never read here.
        self.bot_token = pluginvalues.token()
        self.webhook_url = webhook_url_for(config)
        self.webhook_secret = config.get("webhook_secret")
        self.allowed_chat_ids = [int(c) for c in config.get("allowed_chat_ids", [])]
        self.admin_chat_ids = [int(c) for c in config.get("admin_chat_ids", [])]
        self.service_username = config.get("service_username", "telegram-bot")
        # Default True: a bot that has nothing useful to say should say nothing.
        self.silent = bool(config.get("silent", True))
        username = config.get("bot_username")
        self.bot_username = None if username in PLACEHOLDERS else username

        # A PLACEHOLDER IS NOT A CONFIGURATION - and an unconfigured plugin
        # LOADS ANYWAY, dormant.
        #
        # config.json ships with "YOUR_TELEGRAM_BOT_TOKEN", which is truthy, so
        # the plugin used to load happily on a fresh deployment and then POST
        # setMyCommands and setWebhook to api.telegram.org with a bogus token
        # on every start - outbound requests from an internet-facing box to a
        # third party, announcing itself, for a bot nobody had configured.
        # Observed on the first real deploy, and fixed by raising here.
        #
        # **Raising was the wrong half of the fix.** A plugin that raises in
        # setup() is not in `plugin_manager.plugins`, so `register_routes` is
        # never called for it - which means on a fresh deployment there is no
        # `/api/plugins/telegram/*` route at all, and the administration page
        # has nothing to configure the bot THROUGH. The onboarding wizard could
        # never have existed. So it loads, registers its routes, and simply
        # refuses to act: `configured` is False, `_call` is a no-op, nothing is
        # ingested and not one packet goes to Telegram. Same outcome, without
        # making the plugin unreachable by the thing that configures it.
        self.configured = bool(
            self.bot_token and self.bot_token not in PLACEHOLDERS
            and self.webhook_secret and self.webhook_secret not in PLACEHOLDERS
        )
        if not self.configured:
            log.info("telegram_dormant", extra={
                "reason": "no bot_token" if not self.bot_token
                          or self.bot_token in PLACEHOLDERS else "no webhook_secret"})

    def register_routes(self, app) -> None:
        router = APIRouter(prefix="/api/plugins/telegram", tags=["telegram-bot"])

        @router.post("/webhook")
        async def telegram_webhook(
            update: dict,
            x_telegram_bot_api_secret_token: Optional[str] = Header(default=None),
        ):
            """Rejects anything not carrying the secret Telegram was registered
            with. compare_digest, not ==, so the check does not leak the secret
            through its own timing."""
            if not self.configured:
                # Dormant: there is no secret to compare against, so every
                # delivery is refused. Without this the `or ""` below would
                # compare against the empty string and an update carrying an
                # empty header would be accepted.
                raise HTTPException(status_code=403, detail="Bot is not configured")
            if not x_telegram_bot_api_secret_token or not hmac.compare_digest(
                x_telegram_bot_api_secret_token, self.webhook_secret or ""
            ):
                raise HTTPException(status_code=403, detail="Invalid webhook secret")
            return await self.handle_update(update)

        @router.get("/status")
        async def bot_status():
            return {
                "name": self.name,
                "version": self.version,
                "configured": self.configured,
                "webhook_set": bool(self.webhook_url),
                "commands": [c for c, _ in COMMANDS],
            }

        app.include_router(router)

    # -- HMC's menu (contract 2.0, app/api/menu.py `telegram`) -------------
    #
    # The bot's state and the chats it files from, which HMC draws in Settings › Apps › hmedia
    # (HMC#557); the app has no onboarding page and no admin route any more. They live in the
    # plugin rather than in the core because they are entirely about Telegram: an integration
    # that spreads its own vocabulary through the core is one you cannot remove later.

    async def overview(self, db) -> dict:
        """The bot, the webhook as Telegram sees it, and every chat that has spoken. NEVER the
        token, not even masked: whether one is set is the useful fact (Plugins holds it)."""
        rows = (await db.execute(
            select(TelegramChat).order_by(TelegramChat.last_seen_at.desc().nullslast())
        )).scalars().all()
        return {
            "configured": self.configured,
            "bot_username": self.bot_username,
            "webhook_url": self.webhook_url,
            # WHAT TELEGRAM THINKS, the only source for "is delivery failing" (5.1.1).
            "webhook": await self._hook_info(),
            "has_token": bool(self.bot_token and self.bot_token not in PLACEHOLDERS),
            "chats": [_chat_json(c) for c in rows],
            "approved_count": sum(1 for c in rows if c.approved),
        }

    async def set_approved(self, db, chat_id: int, on: bool, actor: str) -> dict:
        """Approve or revoke one chat. A chat the bot never heard from is refused rather than
        made: approving a number somebody typed is what the discovery step exists to prevent.
        Revoking keeps what was already filed; it is about what happens next."""
        row = (await db.execute(
            select(TelegramChat).where(TelegramChat.chat_id == chat_id)
        )).scalar_one_or_none()
        if row is None:
            raise HTTPException(
                status_code=404,
                detail="This chat has not posted anything yet. Post a message in it and it "
                       "will appear here." if on else "Unknown chat")
        row.approved = on
        row.approved_at = datetime.now(timezone.utc) if on else None
        await db.commit()
        log.info("telegram_chat_approved" if on else "telegram_chat_revoked",
                 extra={"chat_id": chat_id, "title": row.title, "actor": actor})
        return _chat_json(row)

    # -- chats: discovery and approval --------------------------------------

    async def _member_of_approved(self, user_id: int, db) -> Optional[str]:
        """Is this person in a group the archive already files from?

        A DM is a different chat with a different id, so somebody who posts in
        the family channel every day arrives in a private chat the admin has
        never seen and is refused - which reads as the bot ignoring them.
        Telegram has no call for "which chats do we share", so it is asked the
        other way round: for each approved group, is this user a member of it.

        `left` and `kicked` are memberships too, as far as the API is
        concerned, which is why the statuses are named rather than the call
        merely being checked for success. `restricted` counts only while
        `is_member` is true - a restricted-and-removed user is not in the room.

        Answered once per person: the result is written onto their private
        chat's row, so this costs one API call ever rather than one per
        message.
        """
        approved = (await db.execute(
            select(TelegramChat).where(TelegramChat.approved.is_(True),
                                       TelegramChat.kind != "private")
        )).scalars().all()
        for chat in approved:
            info = await _api_call(self.bot_token, "getChatMember",
                                   {"chat_id": chat.chat_id, "user_id": user_id})
            if not info:
                continue
            status = (info.get("status") or "").lower()
            if status in ("creator", "administrator", "member") or (
                    status == "restricted" and info.get("is_member")):
                return f"member of {chat.title or chat.chat_id}"
        return None

    async def _remember_chat(self, chat: dict, sender: Optional[dict] = None) -> bool:
        """Write down every chat that speaks, and answer "may it file here?".

        The title is refreshed on every update on purpose: a channel can be
        renamed, and an administration page offering a stale name is one that
        gets the wrong chat approved. The id never changes, so the id is the
        identity and the title is only ever a label.
        """
        chat_id = chat.get("id")
        if chat_id is None:
            return False
        now = datetime.now(timezone.utc)
        try:
            async with async_session_factory() as db:
                row = (await db.execute(
                    select(TelegramChat).where(TelegramChat.chat_id == chat_id)
                )).scalar_one_or_none()
                if row is None:
                    row = TelegramChat(chat_id=chat_id, approved=False, seen_count=0)
                    db.add(row)
                row.title = (chat.get("title") or chat.get("username")
                             or chat.get("first_name") or None)
                row.kind = chat.get("type")
                row.seen_count = (row.seen_count or 0) + 1
                row.last_seen_at = now

                # A PRIVATE CHAT INHERITS from the groups the person is in.
                # Somebody who posts in the family channel does not need a
                # second approval to send the same picture in a DM - and
                # asking for one means an admin has to notice, which for a
                # household is the difference between a working bot and one
                # that quietly ignores people. Only ever a private chat: a
                # GROUP the bot is added to is a different question, and one
                # a stranger can ask by adding it.
                if not row.approved and chat.get("type") == "private" and sender:
                    via = await self._member_of_approved(sender.get("id"), db)
                    if via:
                        row.approved = True
                        row.approved_via = via
                        row.approved_at = now
                        log.info("telegram_chat_approved_by_membership", extra={
                            "chat_id": chat_id, "user_id": sender.get("id"), "via": via})

                approved = bool(row.approved)
                await db.commit()
                return approved
        except Exception as e:  # noqa: BLE001
            # A bookkeeping failure must not swallow a meme, but it must not
            # open the gate either: unknown means no.
            log.warning("telegram_chat_record_failed",
                        extra={"chat_id": chat_id, "error": str(e)})
            return False

    # -- runtime reconfiguration --------------------------------------------

    async def follow_token(self) -> None:
        """Take the stored token (app/pluginvalues.py): at the first copy and whenever the admin saves it.

        **`getMe` before anything is applied.** A token that does not work taken as though it
        did fails later somewhere with no explanation, so the bot stays dormant and says why
        in the log (never the token). The webhook secret is generated once and kept on disk
        (nothing else holds it); the webhook address follows PUBLIC_URL (`webhook_url_for`).
        A token the admin clears (or switches off) makes the bot forget it and tell Telegram to stop delivering,
        `deleteWebhook` first while the old token still works.
        """
        token = pluginvalues.token()
        config = dict(plugin_manager.plugin_configs.get("telegram") or {})
        config.pop("bot_token", None)
        if not token or token in PLACEHOLDERS:
            if self.bot_token and self.bot_token not in PLACEHOLDERS:
                await _delete_webhook(self.bot_token)
                log.info("telegram_token_cleared")
            await self.apply_config(config)
            return
        me = await _get_me(token)
        if not me:
            log.warning("telegram_token_rejected", extra={"reason": "getMe failed"})
            await self.apply_config(config)
            return
        config["bot_username"] = me.get("username")
        mark = await _ensure_photo(token, config.get("photo_mark"))   # at enroll, and for a bot set before
        if mark:
            config["photo_mark"] = mark
        if config.get("webhook_secret") in (None, "") or config["webhook_secret"] in PLACEHOLDERS:
            config["webhook_secret"] = secrets.token_urlsafe(32)
        config.pop("webhook_url", None)
        # PERSIST FIRST, THEN APPLY: `apply_config` tells Telegram where to deliver, and if the
        # write then failed Telegram would post to an app that has forgotten the secret it
        # compares against (403 for ever). Failing the other way round leaves a file the next
        # start applies, which is recoverable.
        try:
            _persist_config(config)
        except OSError as e:
            log.warning("telegram_config_not_persisted", extra={"error": str(e)})
        await self.apply_config(config)
        log.info("telegram_connected", extra={"bot_username": me.get("username")})

    async def apply_config(self, config: Dict[str, Any]) -> None:
        """Take a new configuration without a restart, and re-register with Telegram.

        The wizard writes the token and then expects the very next posted
        message to arrive. A plugin whose configuration only takes effect at
        startup would make every step of onboarding say "now restart the app",
        which is not an onboarding flow, it is a runbook.
        """
        self.setup(config)
        if self.configured and self.webhook_url:
            await self._register()

    # -- update routing ----------------------------------------------------

    async def handle_update(self, update: dict) -> dict:
        """One update in, one `{"ok": True}` out.

        It always returns 200. Telegram retries a non-2xx delivery, so an
        exception here means the same image is redelivered - and while the
        content hash makes that harmless, a retry storm on a real bug is not.
        """
        # Dormant means dormant, checked HERE and not only at the route.
        # The webhook route already refuses when unconfigured, but a gate that
        # exists at one caller is a gate the next caller forgets: this is the
        # function every path into the bot goes through.
        if not self.configured:
            return {"ok": True}

        # A REACTION IS NOT A MESSAGE, and it arrives as its own update type.
        # Handled before the message path, which would otherwise see an update
        # with no `message` in it and return early - which is exactly what
        # happened for as long as the bot was not asking for these.
        reaction = (update.get("message_reaction")
                    or update.get("message_reaction_count"))
        if reaction:
            return await self._handle_reaction(reaction)

        message = update.get("message") or update.get("channel_post") or {}
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        if not chat_id:
            return {"ok": True}

        # RECORD FIRST, GATE SECOND, and the order is the whole onboarding
        # story: a bot cannot ask Telegram which channels it is in - there is
        # no such call - so the only way to learn a channel's id is to receive
        # something from it. Every chat is written down the moment it speaks,
        # approved or not, and the administration page offers it for
        # confirmation by title. An unapproved chat is a fact, not an error.
        approved = await self._remember_chat(chat, message.get("from"))

        # **Opt-in, and this is a change of default.** `allowed_chat_ids` empty
        # used to mean "any chat" - and a bot username is public, so anybody
        # could add this bot to their own group and have their pictures filed
        # into the family's archive. Nothing is ingested until an admin says so.
        if not approved:
            return {"ok": True}

        text = message.get("text") or message.get("caption") or ""

        try:
            # SRQ-3.2.1. Images first: a photo WITH a caption is still an image
            # to be filed, and reading the caption as a command would drop it.
            image = self._image_from(message)
            if image:
                # WHEN IT WAS POSTED is the only date this picture has.
                # Telegram strips EXIF from every photo it re-encodes, so a
                # meme filed from a channel would otherwise be dated whenever
                # the bot happened to receive it - which is the same thing
                # until you import a backlog, and then it is not.
                posted = message.get("date")
                when = (datetime.fromtimestamp(posted, tz=timezone.utc)
                        if isinstance(posted, int) else None)
                # The message id travels with it: a reaction update names a
                # message and nothing else, so this pair is the only way back
                # from "message 4821 got a heart" to the picture.
                # THE CAPTION IS THE DESCRIPTION, and until 4.8.0 it was
                # dropped on the floor. Somebody posting a meme with a line
                # under it is saying what the thing IS - which is exactly
                # `Meme.description`, and not `ocr_text`, which is what the
                # picture SAYS.
                return await self._ingest(chat_id, image, when,
                                          message_id=message.get("message_id"),
                                          caption=(message.get("caption") or "").strip())

            if text.startswith("/"):
                return await self._command(chat_id, message, text)

            # SRQ-3.2.2. Only when addressed.
            if text.strip() and self._is_addressed(message, chat):
                return await self._answer_with_meme(chat_id, self._strip_mention(text))

            # A TEXT MESSAGE DESCRIBES WHAT WAS JUST POSTED (4.8.0).
            #
            # Reported by pointing at one upload: a video went into the
            # channel at 10:53:52 and a text message arrived ten seconds
            # later, and the log shows exactly that - `telegram_silent`,
            # suppressed, gone. In a channel that is how people write: the
            # picture, then the words.
            #
            # It is deliberately NOT a general "text becomes a meme": there is
            # no such thing here, an item is a picture. It attaches, and only
            # to something filed from THIS chat WITHIN THE WINDOW - past that
            # a message is ordinary conversation and belongs to nobody.
            if text.strip():
                return await self._describe_last(chat_id, text.strip())
        except Exception as e:  # noqa: BLE001 - see docstring
            log.warning("telegram_update_failed", extra={"chat_id": chat_id, "error": str(e)})

        # SRQ-3.2.6: a sticker, a video, a voice note or a PDF is left alone,
        # and the bot says nothing about it - an error message for every
        # non-image in a busy chat is noise, and the bot is silent anyway.
        #
        # It is LOGGED, though, because "was my video imported or ignored?" is
        # a question somebody will ask, and until this line the only way to
        # answer it was to notice the absence of a row.
        if not message.get("text"):
            log.info("telegram_not_an_image", extra={
                "chat_id": chat_id,
                "kinds": [k for k in ("video", "animation", "sticker", "audio",
                                      "voice", "video_note", "document")
                          if message.get(k)] or ["unknown"],
            })
        return {"ok": True}

    async def _describe_last(self, chat_id: int, text: str) -> dict:
        """Attach a text message to the last item filed from this chat.

        THE RULES ARE ALL ABOUT NOT GUESSING:

        - it must be from THIS chat and inside `DESCRIBE_WINDOW_S`, or it is
          ordinary conversation and belongs to nobody;
        - it is CONSUMED, so a second message does not overwrite the first -
          which is what somebody typing two sentences would otherwise do, and
          the second would win for no reason anybody could name;
        - **it never writes over a description that is already there.** That
          is the 2.4.0 rule: a machine may write over a machine and nothing
          writes over a person, and by the time this runs the caption path may
          already have filled it in from the same post.
        """
        last = self._last_filed.get(chat_id)
        if not last:
            return {"ok": True}
        meme_id, when = last
        if time.time() - when > DESCRIBE_WINDOW_S:
            # Stale: drop it rather than keep it around to catch a message
            # tomorrow.
            self._last_filed.pop(chat_id, None)
            log.info("telegram_text_too_late", extra={"chat_id": chat_id,
                                                      "meme_id": meme_id})
            return {"ok": True}
        self._last_filed.pop(chat_id, None)

        from app.models import Meme

        async with async_session_factory() as db:
            meme = (await db.execute(
                select(Meme).where(Meme.id == meme_id))).scalar_one_or_none()
            if meme is None:
                return {"ok": True}
            if (meme.description or "").strip():
                log.info("telegram_text_not_applied",
                         extra={"chat_id": chat_id, "meme_id": meme_id,
                                "reason": "already described"})
                return {"ok": True}
            meme.description = text[:20000]
            await db.commit()
        log.info("telegram_text_filed", extra={"chat_id": chat_id,
                                               "meme_id": meme_id,
                                               "chars": len(text)})
        return {"ok": True}

    async def _handle_reaction(self, reaction: dict) -> dict:
        """Somebody reacted in a watched chat, so that meme is a favourite.

        TWO UPDATE SHAPES, one meaning. `message_reaction` names the person and
        carries their old and new reactions; `message_reaction_count` is the
        anonymous aggregate a CHANNEL sends, and a channel is what this
        household actually uses. Both are reduced to one number here, because
        the archive's question is only "did anybody react to this".

        The chat must be APPROVED, like everything else: a bot's username is
        public, so anybody can add it to their own group, and an unapproved
        chat's opinions are not this family's.
        """
        chat = reaction.get("chat") or {}
        chat_id = chat.get("id")
        message_id = reaction.get("message_id")
        if not chat_id or not message_id:
            return {"ok": True}

        approved = await self._remember_chat(chat, reaction.get("user"))
        if not approved:
            return {"ok": True}

        if "reactions" in reaction:
            # message_reaction_count: [{type, total_count}, ...]
            count = sum(int(r.get("total_count") or 0)
                        for r in reaction.get("reactions") or [])
        else:
            # message_reaction: this one person's reactions after the change.
            # An empty `new_reaction` is a retraction, and it is recorded as
            # the zero it is rather than ignored - `favorites.apply_reactions`
            # needs to tell "never reacted to" from "changed their mind".
            count = len(reaction.get("new_reaction") or [])

        async with async_session_factory() as db:
            await favorites.record(db, int(chat_id), int(message_id), count)
            await db.commit()

        log.info("telegram_reaction", extra={
            "chat_id": chat_id, "tg_message_id": message_id, "count": count})
        return {"ok": True}

    def _is_addressed(self, message: dict, chat: dict) -> bool:
        """A private chat, an @mention, or a reply to one of the bot's messages."""
        if chat.get("type") == "private":
            return True

        reply_to = message.get("reply_to_message") or {}
        if (reply_to.get("from") or {}).get("is_bot"):
            return True

        if self.bot_username:
            text = message.get("text") or message.get("caption") or ""
            if f"@{self.bot_username}".lower() in text.lower():
                return True
        return False

    def _strip_mention(self, text: str) -> str:
        if self.bot_username:
            text = text.replace(f"@{self.bot_username}", "")
        return text.strip()

    @staticmethod
    def _image_from(message: dict) -> Optional[dict]:
        """The file to fetch, or None if this message carries no meme.

        **VIDEO IS TAKEN TOO, since 2.9.2.** The app has stored video since
        2.4.0 and this function was never told: it recognised a photo and an
        `image/*` document and nothing else, so a clip posted in the channel
        returned None, fell through to the text path, and was **silently
        dropped**. Reported as "upload through the bot didn't happen once" -
        and the "once" is the whole tell, because nothing was said either way.

        Telegram has four shapes for a moving picture and they are not
        interchangeable: `video` is a normal upload, `animation` is a GIF (which
        Telegram has already transcoded to MP4), `video_note` is the round
        one, and a `document` carries whatever was sent with "send as file".
        Only the last has a filename, so the rest get one made from their mime
        type - `_store_upload` picks the extension out of the name, and a name
        with no extension is refused before anything looks at the bytes.
        """
        photo = message.get("photo")
        if photo:
            # Telegram sends every size; the last is the largest.
            largest = photo[-1]
            return {
                "file_id": largest.get("file_id"),
                "size": largest.get("file_size") or 0,
                "name": "telegram_photo.jpg",
            }

        # video / animation / video_note, in that order. `animation` is checked
        # before `video` because Telegram sets BOTH on a GIF, and the animation
        # entry is the one carrying its filename.
        for key, fallback in (("animation", "telegram_animation"),
                              ("video", "telegram_video"),
                              ("video_note", "telegram_video_note")):
            item = message.get(key) or {}
            if not item.get("file_id"):
                continue
            name = item.get("file_name") or f"{fallback}{_ext_for(item.get('mime_type'))}"
            return {
                "file_id": item["file_id"],
                "size": item.get("file_size") or 0,
                "name": name,
            }

        doc = message.get("document") or {}
        mime = (doc.get("mime_type") or "").lower()
        if doc.get("file_id") and (mime.startswith("image/") or mime.startswith("video/")):
            name = doc.get("file_name") or f"telegram_document{_ext_for(mime)}"
            return {
                "file_id": doc["file_id"],
                "size": doc.get("file_size") or 0,
                "name": name,
            }
        return None

    # -- 1. take anything posted -------------------------------------------

    async def _ingest(self, chat_id: int, image: dict,
                      posted_at: Optional[datetime] = None,
                      message_id: Optional[int] = None,
                      caption: str = "") -> dict:
        if image["size"] and image["size"] > TELEGRAM_FILE_LIMIT:
            # Told, not silent: getFile cannot fetch it and the person deserves
            # to know why their picture never appeared.
            await self.send_message(
                chat_id,
                f"That file is {image['size'] // (1024*1024)} MB. Telegram only "
                f"lets me fetch {TELEGRAM_FILE_LIMIT // (1024*1024)} MB - "
                "please upload it through the web app.",
            )
            return {"ok": True}

        content = await self.download(image["file_id"])
        if content is None:
            return {"ok": True}

        result = await self.store(content, image["name"], posted_at,
                                  chat_id=chat_id, message_id=message_id,
                                  caption=caption)
        self._note(chat_id, result)
        return {"ok": True}

    async def store(self, content: bytes, filename: str,
                    posted_at: Optional[datetime] = None,
                    chat_id: Optional[int] = None,
                    message_id: Optional[int] = None,
                    caption: str = "") -> dict:
        """Store one image through the app's own ingest path.

        `_store_upload` is THE definition of what uploading a meme does - OCR,
        thumbnail, EXIF, content hash, the embedding. Reimplementing any of it
        here would give the bot a second, quietly different pipeline, which is
        exactly the drift that once made the batch and single web uploads
        disagree about what they stored.
        """
        from fastapi import UploadFile
        from app.api.memes import UploadRejected, _store_upload

        async with async_session_factory() as db:
            uploader = await self._service_account(db)
            upload = UploadFile(filename=filename, file=io.BytesIO(content))
            try:
                stored = await _store_upload(upload, uploader.id, db,
                                             fallback_created_at=posted_at,
                                             source="telegram",
                                             tg_chat_id=chat_id,
                                             tg_message_id=message_id,
                                             description=caption or None)
                await db.commit()
                # WHAT WAS FILED, so a text message arriving a moment later
                # knows which item to describe. Remembered per chat, because
                # two channels post independently and a shared "last" would
                # attach one channel's words to the other's picture.
                if stored.get("id"):
                    self._last_filed[chat_id] = (stored["id"], time.time())
                return {"status": "duplicate" if stored["duplicate"] else "ok",
                        "id": stored["id"]}
            except UploadRejected as e:
                await db.rollback()
                return {"status": "rejected", "error": e.detail}

    async def _service_account(self, db) -> User:
        """The bot writes as itself, not as nobody.

        `Meme.uploader_id` is NOT NULL, and attributing a channel's memes to
        whichever admin happened to deploy the bot would be a lie in the one
        field that records provenance. The account is created inactive and has
        no credential at all: the plugin token is the only way in and it cannot name
        this row, because the bot is not an HMC person.
        """
        result = await db.execute(select(User).where(User.username == self.service_username))
        user = result.scalar_one_or_none()
        if user:
            return user

        user = User(
            username=self.service_username,
            # A fabricated address for an account nobody signs in as. It
            # keeps the old domain DELIBERATELY: it is stored on a row that
            # already exists on four deployments, `email` is unique, and
            # rewriting it would be a migration for a string nothing reads.
            email=f"{self.service_username}@hmeme.local",
            is_active=False,
            role="user",
        )
        db.add(user)
        await db.flush()
        await db.refresh(user)
        log.info("telegram_service_account_created", extra={"user_id": user.id})
        return user

    # -- batching ----------------------------------------------------------

    def _note(self, chat_id: int, result: dict) -> None:
        """Record one result and (re)arm the quiet timer.

        The end of a burst has no event, so it is detected as N seconds of
        silence. An album of twelve memes gets one reply.
        """
        batch = self._batches.setdefault(chat_id, {"added": 0, "duplicates": 0, "task": None})
        if result["status"] == "ok":
            batch["added"] += 1
        elif result["status"] == "duplicate":
            batch["duplicates"] += 1

        if batch["task"]:
            batch["task"].cancel()
        try:
            batch["task"] = asyncio.create_task(self._flush_after_quiet(chat_id))
        except RuntimeError:
            # No running loop (a synchronous test). Nothing to schedule.
            batch["task"] = None

    async def _flush_after_quiet(self, chat_id: int) -> None:
        try:
            await asyncio.sleep(BATCH_QUIET_SECONDS)
        except asyncio.CancelledError:
            return
        await self.flush(chat_id)

    async def flush(self, chat_id: int) -> Optional[str]:
        """Send the one digest for this burst. Returns the text, for tests."""
        batch = self._batches.pop(chat_id, None)
        if not batch or not (batch["added"] or batch["duplicates"]):
            return None

        bits = []
        if batch["added"]:
            bits.append(f"<b>{batch['added']}</b> filed")
        if batch["duplicates"]:
            bits.append(f"{batch['duplicates']} already had")
        text = " · ".join(bits)
        await self.send_message(chat_id, text)
        return text

    # -- 2. answer with a meme ---------------------------------------------

    async def _answer_with_meme(self, chat_id: int, query: str) -> dict:
        async with async_session_factory() as db:
            meme = await self.find(db, query)
            if not meme:
                await self.send_message(
                    chat_id,
                    f"Nothing here matches {esc(query)!r}." if query
                    else "The archive is empty.",
                )
                return {"ok": True}
            caption = esc(meme.original_filename or meme.filename)
            content = await self._read_file(meme)

        if content is None:
            await self.send_message(chat_id, "I found it, but the file is missing on disk.")
            return {"ok": True}
        await self.send_photo(chat_id, content, caption)
        return {"ok": True}

    async def find(self, db, query: str) -> Optional[Meme]:
        """The same search the web UI runs, or a random meme with no query.

        FTS5 first, substring second, exactly as `app/api/search.py` does -
        because a bot that finds different things from the website is a bot
        nobody trusts.
        """
        base = select(Meme)

        if not query:
            result = await db.execute(base.order_by(func.random()).limit(1))
            return result.scalar_one_or_none()

        from sqlalchemy import text as sql_text
        from app.api.search import _fts_expression, _like_query

        try:
            rows = await db.execute(
                sql_text("SELECT meme_id FROM memes_fts WHERE memes_fts MATCH :q "
                         "ORDER BY rank LIMIT 1"),
                {"q": _fts_expression(query)},
            )
            hit = rows.fetchone()
            if hit:
                result = await db.execute(base.where(Meme.id == hit[0]))
                found = result.scalar_one_or_none()
                if found:
                    return found
            return None
        except Exception as e:
            log.info("telegram_fts_unavailable", extra={"error": str(e)})
            result = await db.execute(_like_query(query, 0, 1))
            return result.scalars().unique().first()

    @staticmethod
    async def _read_file(meme: Meme) -> Optional[bytes]:
        import os
        # Through `storage`, like every other reader: the store is sharded by
        # content hash and a filename alone no longer says where a file is.
        # This was the tenth call site of a rule that used to be written out at
        # each one, and the only one outside `backend/` - which is exactly how
        # it would have been missed.
        path = storage.meme_file(meme, settings.UPLOAD_DIR)
        if not os.path.exists(path):
            log.warning("telegram_file_missing", extra={"meme_id": meme.id})
            return None
        with open(path, "rb") as f:
            return f.read()

    # -- 3. dig the channel ------------------------------------------------

    async def import_history(self, chat_id: int, messages: List[dict]) -> dict:
        """Sweep a set of previously-posted messages into the archive.

        **The Bot API cannot read a chat's history.** `getChatHistory` is a
        *client* method; a bot has no way to ask for what was posted before it
        arrived. Pretending otherwise is how this feature stayed a TODO. So the
        sweep is driven by messages the deployment can actually reach - a
        Telegram Desktop JSON export, or a batch forwarded to the bot - and it
        takes a list of update-shaped dicts.

        Deduplication by content hash makes a second run cost bandwidth and add
        nothing, so an interrupted run is simply re-run.
        """
        added = duplicates = skipped = failed = 0
        total = len(messages)
        await self.send_message(chat_id, f"Sweeping {total} message(s)…")

        for i, message in enumerate(messages, 1):
            image = self._image_from(message)
            if not image or (image["size"] and image["size"] > TELEGRAM_FILE_LIMIT):
                skipped += 1
                continue
            try:
                content = await self.download(image["file_id"])
                if content is None:
                    failed += 1
                    continue
                result = await self.store(content, image["name"])
                if result["status"] == "ok":
                    added += 1
                elif result["status"] == "duplicate":
                    duplicates += 1
                else:
                    failed += 1
            except Exception as e:  # noqa: BLE001
                log.warning("telegram_import_item_failed", extra={"error": str(e)})
                failed += 1

            # Telegram allows ~30 messages/second and rate-limits file fetches
            # harder than that. A sweep that gets itself throttled reports a
            # failure that is really impatience.
            await asyncio.sleep(0.05)

            if i % 50 == 0:
                await self.send_message(chat_id, f"…{i}/{total}, {added} new so far")

        summary = (f"Sweep finished: <b>{added}</b> new, {duplicates} already had, "
                   f"{skipped} not images, {failed} failed")
        await self.send_message(chat_id, summary)
        return {"added": added, "duplicates": duplicates,
                "skipped": skipped, "failed": failed}

    # -- commands ----------------------------------------------------------

    async def _command(self, chat_id: int, message: dict, raw: str) -> dict:
        parts = raw.split(" ", 1)
        # "/search@<the bot> cat" in a group.
        cmd = parts[0].split("@")[0].lower().lstrip("/")
        args = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "start":
            await self.send_message(chat_id, (
                "I file the memes posted here so you can find them again by the "
                "words inside them.\n\n"
                "Just post a picture - no command needed. Ask me for one by name "
                "with /search, or /random for pot luck."
            ))
        elif cmd == "random":
            return await self._answer_with_meme(chat_id, "")
        elif cmd == "search":
            if not args:
                await self.send_message(chat_id, "Usage: /search &lt;text&gt;")
            else:
                return await self._answer_with_meme(chat_id, args)
        elif cmd == "status":
            async with async_session_factory() as db:
                count = (await db.execute(select(func.count(Meme.id)))).scalar() or 0
            await self.send_message(chat_id, f"<b>{count}</b> memes in the archive.")
        elif cmd == "import":
            if self.admin_chat_ids and chat_id not in self.admin_chat_ids:
                await self.send_message(chat_id, "Only an admin chat can run a sweep.")
            else:
                await self.send_message(chat_id, (
                    "A bot cannot read a chat's history - Telegram does not offer "
                    "it. Export the chat from Telegram Desktop and feed the export "
                    "to <code>/import</code>, or forward the memes here and I will "
                    "file them as they arrive."
                ))
        else:
            # An unadvertised command must NOT fall through to the text path.
            # A bot that treats /gaps as ordinary text ingests it - the oldest
            # recurring bug in bots of this shape.
            await self.send_message(chat_id, self.help_text())
        return {"ok": True}

    @staticmethod
    def help_text() -> str:
        lines = "\n".join(f"/{c} - {esc(d)}" for c, d in COMMANDS)
        return f"I know:\n{lines}\n\nOr just post a picture."

    # -- Telegram transport ------------------------------------------------

    async def download(self, file_id: str) -> Optional[bytes]:
        if not self.bot_token:
            return None
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                meta = await client.get(f"{API}/bot{self.bot_token}/getFile",
                                        params={"file_id": file_id})
                meta.raise_for_status()
                path = meta.json()["result"]["file_path"]
                blob = await client.get(f"{API}/file/bot{self.bot_token}/{path}")
                blob.raise_for_status()
                return blob.content
        except Exception as e:  # noqa: BLE001
            log.warning("telegram_download_failed",
                        extra={"file_id": file_id, "error": str(e)})
            return None

    async def _hook_info(self) -> Optional[dict]:
        """What Telegram thinks the webhook is, cached for 30 seconds.

        Cached because this is read by the administration page, which the
        wizard re-polls every four seconds while it waits for a first chat to
        speak - and one outbound call to Telegram per poll, to answer a
        question whose answer changes on the timescale of a deploy, is a
        request the household does not need to make.

        `None` when the plugin is not configured (there is no token to ask
        with) and also when the call fails: a webhook state that could not be
        read is not the same claim as "the webhook is fine", and the panel
        draws nothing rather than a reassuring blank.
        """
        if not self.configured or not self.bot_token:
            return None
        now = time.monotonic()
        ts, cached = self._hook
        if cached is not None and now - ts < 30:
            return cached
        info = await _webhook_info(self.bot_token)
        # Only a successful read refreshes the clock, so a Telegram outage does
        # not pin a stale answer in place for the length of the outage.
        if info is not None:
            self._hook = (now, info)
        return info

    # THE BOT IS SILENT, and the switch is at the TRANSPORT rather than at the
    # call sites.
    #
    # It used to answer a batch with "Filed 3 item(s)" and reply to commands.
    # In a channel that is a bot talking in a room people are using for
    # something else, and the replies it would give - a meme by name, a search
    # result - are phase 2 and do not exist yet, so every word it could say
    # today is either an acknowledgement nobody asked for or an apology for a
    # feature that is not built.
    #
    # Gated here because a rule enforced at the funnel cannot be forgotten by a
    # new caller: `_note`, `flush`, `_command` and `_answer_with_meme` all end
    # up in these two methods, and a future path will too. Flipping `silent`
    # off is what phase 2 does; nothing else has to change.
    def _muted(self, what: str, chat_id: int) -> bool:
        if not self.silent:
            return False
        log.info("telegram_silent", extra={"suppressed": what, "chat_id": chat_id})
        return True

    async def send_message(self, chat_id: int, text: str) -> None:
        if self._muted("message", chat_id):
            return
        if not self.bot_token:
            return
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                await client.post(f"{API}/bot{self.bot_token}/sendMessage",
                                  json={"chat_id": chat_id, "text": text,
                                        "parse_mode": "HTML"})
        except Exception as e:  # noqa: BLE001
            log.warning("telegram_send_message_failed", extra={"error": str(e)})

    async def send_photo(self, chat_id: int, content: bytes, caption: str = "") -> None:
        if self._muted("photo", chat_id):
            return
        if not self.bot_token:
            return
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                await client.post(
                    f"{API}/bot{self.bot_token}/sendPhoto",
                    data={"chat_id": str(chat_id), "caption": caption[:1000],
                          "parse_mode": "HTML"},
                    files={"photo": ("meme.jpg", content)},
                )
        except Exception as e:  # noqa: BLE001
            log.warning("telegram_send_photo_failed", extra={"error": str(e)})

    def start(self) -> None:
        """Register the advertised commands, so the menu cannot drift from the
        handlers - both are generated from COMMANDS.

        **`configured`, not `bot_token`.** A placeholder is truthy, so this
        guard used to pass on a fresh deployment and POST setMyCommands and
        setWebhook to api.telegram.org with `YOUR_TELEGRAM_BOT_TOKEN` in the
        URL - an outbound request from an internet-facing box to a third party,
        announcing itself, for a bot nobody has configured. That was fixed once
        by raising in `setup()`; when the raise was removed in 1.4.0 so the
        plugin could load dormant, this guard was the half that had been doing
        the work all along and it came straight back. Seen in the deploy log:
        `POST /botYOUR_TELEGRAM_BOT_TOKEN/setMyCommands 404`.
        """
        if not (self.configured and self.webhook_url):
            return
        try:
            asyncio.get_running_loop().create_task(self._register())
        except RuntimeError:
            pass

    async def _register(self) -> None:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                # An advertised command the bot will not answer is worse than
                # no menu: it is a promise. While silent, the menu is CLEARED
                # rather than left stale from a previous configuration.
                await client.post(
                    f"{API}/bot{self.bot_token}/setMyCommands",
                    json={"commands": [] if self.silent else
                          [{"command": c, "description": d} for c, d in COMMANDS]},
                )
                await client.post(
                    f"{API}/bot{self.bot_token}/setWebhook",
                    json={"url": self.webhook_url,
                          "secret_token": self.webhook_secret,
                          # REACTIONS HAVE TO BE ASKED FOR. Telegram sends
                          # `message_reaction` and `message_reaction_count`
                          # only to a bot that is an ADMINISTRATOR of the chat
                          # and that names them here - they are not in the
                          # default set, and there is no method to fetch
                          # reactions on demand, so a bot that has not asked
                          # for them is permanently blind to every reaction
                          # made while it was not asking. (`app/favorites.py`.)
                          "allowed_updates": ["message", "channel_post",
                                              "message_reaction",
                                              "message_reaction_count"]},
                )
        except Exception as e:  # noqa: BLE001
            log.warning("telegram_registration_failed", extra={"error": str(e)})
