"""The app's menu: hmedia's household operations, drawn by HMC (contract 2.0 §4 Menu, HMC#557).

hmedia keeps Account (each person's own settings) and its working screens; everything that was the
Administration page is here as `hm-menu/1` nodes HMC draws in Settings › Apps › hmedia
. Reason: the household is administered in one place, and an
admin page inside the app was a second door into its controls.

Every route takes the governor's token only (`auth.governor`): HMC has already checked that the
person is HMC's admin and names them in `X-HM-Actor`, which goes into the log, the feed and a job's
owner and is never authority. A refusal is 400 `{error}` with nothing written (§4 Menu
Conventions); the operations themselves stay in admin.py, i18n.py and the Telegram plugin.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import dedupe, ocr_settings, pluginvalues, profiles, purposes, readlater, recognition, warm
from app.api import admin, diagnostics, i18n
from app.api.auth import governor
from app.api.health import _db_ok
from app.config import settings
from app.database import get_db
from app.logging import get_logger
from app.models import Job, Meme, Report, Translation, User
from app.plugins import plugin_manager

router = APIRouter()
log = get_logger("hmedia.menu")

T = lambda en: {"en": en}  # noqa: E731

# A zip of a whole archive is several gigabytes (admin.start_archive_import streams it to disk);
# HMC's default upload limit is its routing setting, far smaller, so the node says its own.
IMPORT_MAX_BYTES = 16 * 1024 ** 3
TRANSLATION_MAX_BYTES = 2 * 1024 ** 2


def _node(i: str, title: str, kind: str, **k) -> dict:
    return {"id": i, "title": T(title), "kind": kind, **k}


def _form(i: str, title: str, path: str, form: list, confirm: str = "", what: str = "") -> dict:
    return _node(i, title, "form", submit={"method": "POST", "path": path}, form=form,
                 **({"confirm": {"word": confirm, "label": T(what)}} if confirm else {}))


_IDS = {"key": "ids", "type": "lines", "label": "Items", "max": 500,
        "help": "One per line: an item's number or its link (…#meme/123)."}
_ACTIONS = {"hide": "Hide", "unhide": "Show again", "owner": "Change owner", "delete": "Delete"}


def _f(key: str, label: str) -> dict:
    return {"key": key, "label": T(label)}


def _refused(e: HTTPException) -> JSONResponse:
    """An operation's 4xx as the menu's refusal: 400 `{error}`, nothing written."""
    return JSONResponse({"error": str(e.detail)}, status_code=400)


def _done(what: str, who: str, message: str) -> dict:
    log.info("menu_action", extra={"what": what, "actor": who, "result": message})
    return {"ok": True, "message": message}


async def _body(request: Request) -> dict:
    """The form's values: JSON, or the `body` part of a multipart one (a form with a file)."""
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype == "multipart/form-data":
        form = await request.form()
        raw = form.get("body")
        try:
            v = json.loads(raw) if isinstance(raw, str) and raw else {}
        except ValueError:
            v = {}
        v["_form"] = form
        return v if isinstance(v, dict) else {}
    try:
        v = await request.json()
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


async def _people(db: AsyncSession) -> list[User]:
    return list((await db.execute(
        select(User).where(User.is_system.isnot(True)).order_by(User.username))).scalars().all())


# ------------------------------------------------------------------- plugins

TOKEN_SHAPE = re.compile(r"\d+:[\w-]{30,}")


def _plugins() -> dict:
    """What feeds and what serves this archive, set up once for the household (contract 2.12, hmkit
    blocks/plugins.md): Telegram (its token, the chats to approve) when the bot is loaded, and the
    Imgflip login. The app draws, checks and stores them; HMC holds none of these values."""
    p = "api/menu/plugins"
    kids = []
    if plugin_manager.get_plugin("telegram") is not None:
        kids.append(_node("plugins/telegram", "Telegram", "group", children=[
            _node("plugins/telegram/state", "Bot", "facts", read=f"{p}/telegram", fields=[
                _f("bot", "Bot"), _f("webhook", "Webhook"), _f("delivery", "Delivery"),
                _f("chats", "Approved chats")]),
            _node("plugins/telegram/token", "Bot token", "form", read=f"{p}/telegram/token",
                  submit={"method": "POST", "path": f"{p}/telegram/token"}, form=[
                      {"key": "token", "type": "secret", "label": "Bot token",
                       "help": "From BotFather. Use a bot of its own: only one service may receive a bot's "
                               "messages. Pictures sent to it pass through Telegram's servers. "
                               "Leave empty to keep the token."},
                      {"key": "off", "type": "bool", "label": "Switch the bot off", "default": False,
                       "help": "It neither receives nor answers; the token is kept."}]),
            _node("plugins/telegram/chats", "Chats", "resource", list=f"{p}/telegram/chats", actions=[
                {"id": "approve", "label": T("Approve"), "method": "POST",
                 "path": f"{p}/telegram/chats/{{id}}/approve"},
                {"id": "revoke", "label": T("Revoke"), "method": "POST",
                 "path": f"{p}/telegram/chats/{{id}}/revoke"}]),
        ]))
    kids.append(_node("plugins/imgflip", "Imgflip", "form", read=f"{p}/imgflip",
                      submit={"method": "POST", "path": f"{p}/imgflip"}, form=[
                          {"key": "username", "type": "string", "label": "Imgflip username", "default": "",
                           "help": "Optional, Imgflip Premium: with the password it widens meme template "
                                   "search. Empty removes the login and the free sets are used."},
                          {"key": "password", "type": "secret", "label": "Imgflip password",
                           "help": "Never shown again. Leave empty to keep the password."}]))
    return _node("plugins", "Plugins", "group", place="plugins", children=kids)


# ------------------------------------------------------------------- the menu

@router.get("")
async def menu(db: AsyncSession = Depends(get_db), _who: str = Depends(governor)):
    """`GET <menu>`: the nodes, with hmedia's own ids and routes (HMC prefixes and rewrites both)."""
    people = await _people(db)
    owners = [str(u.id) for u in people]
    sched = await dedupe.schedule(db)
    nodes = [
        # `place` (contract 2.2, only on a top-level node): HMC draws Status beside its own status
        # facts, Diagnostics inside Observability and Plugins (2.12) in the app's own card under that
        # caption; the rest has none and lands in App specifics. Reason: a second status page four
        # sections below the first (hmkit spec.md §0, 2.2).
        _node("status", "Status", "facts", place="status", read="api/menu/status", fields=[
            _f("version", "Version"), _f("health", "Health"), _f("people", "People"),
            _f("items", "Items"), _f("reports", "Open reports"), _f("jobs", "Running jobs"),
            _f("profile", "Profile"), _f("thumbnails", "Missing thumbnails"),
            _f("text", "Text recognition")],
              commands=[{"id": "thumbnails", "label": T("Create missing thumbnails"), "method": "POST",
                         "path": "api/menu/thumbnails", "form": []}]),
        # One form, the action a choice. `confirm` holds for a whole form, so Delete's word is a field
        # that `items` checks.
        _form("items", "Items", "api/menu/items", [_IDS, {
            "key": "action", "type": "enum", "label": "Action", "choices": [*_ACTIONS], "default": "hide",
            "choices_labels": _ACTIONS}, {
            "key": "owner", "type": "enum", "label": "New owner", "choices": ["", *owners], "default": "",
            "choices_labels": {"": "Not chosen", **{str(u.id): u.username for u in people}},
            "help": "Only for Change owner."}, {
            "key": "word", "type": "string", "label": "To delete, type: delete", "default": "",
            "help": "Only for Delete. The items and their files go; the feed keeps a line for each."}]),
        # One page (hmkit blocks/settings.md "No page holds only a button"): the last check, the
        # schedule, and Check, Merge and the schedule's form as commands on it.
        _node("dedupe", "Duplicates", "facts", read="api/menu/dedupe", fields=[
            _f("last", "Last check"), _f("schedule", "Schedule")], commands=[
            {"id": "check", "label": T("Check now"), "method": "POST", "path": "api/menu/dedupe/check", "form": []},
            {"id": "apply", "label": T("Merge the duplicates"), "method": "POST", "path": "api/menu/dedupe/apply",
             "form": [], "confirm": {"word": "dedupe", "label": T(
                 "Exact pixel matches only; the first copy keeps the others' text, date and "
                 "favourites, and the rest go.")}},
            {"id": "schedule", "label": T("Save the schedule"), "method": "PUT", "path": "api/menu/dedupe/schedule",
             "open": True, "form": [
                 {"key": "nightly", "type": "bool", "label": "Check every night", "default": sched["nightly"]},
                 {"key": "at", "type": "string", "label": "At (local time, HH:MM)", "default": sched["at"]},
                 {"key": "merge", "type": "bool", "label": "Merge as well", "default": sched["merge"],
                  "help": "Off: the night only counts. On: exact pixel matches are merged as Merge does."}]}]),
        _node("reports", "Reports", "resource", list="api/menu/reports", actions=[
            {"id": "resolve", "label": T("Resolve or reopen"), "method": "POST",
             "path": "api/menu/reports/{id}/resolve"}]),
        _form("import", "Import an archive", "api/menu/import", [
            {"key": "file", "type": "file", "label": "Zip archive",
             "accepts": ["application/zip", "application/x-zip-compressed"],
             "max_bytes": IMPORT_MAX_BYTES},
            {"key": "year", "type": "int", "label": "Year", "default": None,
             "help": "For pictures that carry no date of their own."},
            {"key": "ai_folders", "type": "bool", "label": "Read odd folder names with AI",
             "default": False},
        ]),
        _node("jobs", "Jobs", "resource", list="api/menu/jobs", actions=[
            {"id": "cancel", "label": T("Cancel"), "method": "POST",
             "path": "api/menu/jobs/{id}/cancel"}]),
        _node("translations", "Translations", "resource", list="api/menu/translations", create={
            "submit": {"method": "POST", "path": "api/menu/translations"}, "form": [
                {"key": "file", "type": "file", "label": "Translation file (.json)",
                 "accepts": ["application/json"], "max_bytes": TRANSLATION_MAX_BYTES,
                 "help": "Named hmedia_<language>.json; the template is api/i18n/template/en."}]}),
    ]
    nodes.append(_plugins())
    # The facts and the log are read together, so the log is the facts node's child (contract 2.10).
    nodes.append(_node("diagnostics", "Diagnostics", "facts", place="observability",
                       read="api/menu/diagnostics", fields=[
        _f("uptime", "Running since"), _f("disk", "Disk free"), _f("files", "Files"),
        _f("memory", "Memory"), _f("cpu", "CPU throttled"), _f("oom", "Out of memory"),
        _f("recognition", "Picture search"), _f("statuses", "Recent answers")], children=[
        _node("diagnostics/log", "Recent log", "log", read="api/menu/diagnostics/log")]))
    return {"children": nodes}


# --------------------------------------------------------------------- status

def _thumbnails() -> str:
    """The last count with its time; a newer one is made behind the page."""
    warm.recount()
    if warm.last_count is None:
        return "being counted"
    n, at = warm.last_count
    return f"{n}, counted {datetime.fromtimestamp(at):%Y-%m-%d %H:%M}"


@router.get("/status")
async def status(db: AsyncSession = Depends(get_db), _who: str = Depends(governor)):
    ok, db_status = await _db_ok(db)
    count = lambda q: db.execute(select(func.count()).select_from(q.subquery()))  # noqa: E731
    people = (await count(select(User.id).where(User.is_system.isnot(True)))).scalar() or 0
    items = (await count(select(Meme.id))).scalar() or 0
    reports = (await count(select(Report.id).where(Report.resolved == False))).scalar() or 0  # noqa: E712
    running = (await count(select(Job.id).where(Job.state.in_(("queued", "running"))))).scalar() or 0
    job = (await db.execute(select(Job).where(Job.kind == ocr_settings.JOB_KIND)
                            .order_by(Job.id.desc()).limit(1))).scalar_one_or_none()
    left = await readlater.waiting(db)
    text = (f"on, {purposes.ocr_model() or 'the built-in reader'}" if ocr_settings.enabled()
            else "off in HMC's Configuration")
    if job is not None:
        text += f"; last pass {job.state}, {job.processed or 0} of {job.total or 0}"
    if left:
        text += f"; {left} new item{'s' * (left != 1)} waiting to be read"
    return {"values": {
        "version": settings.VERSION,
        "health": "healthy" if ok else f"unhealthy: database {db_status}",
        "people": str(people),
        "items": str(items),
        "reports": str(reports),
        "jobs": str(running),
        "profile": profiles.get(settings.PROFILE).label + " (set by the deployment)",
        "thumbnails": _thumbnails(),
        "text": text,
    }}


# ---------------------------------------------------------------------- items

_ID = re.compile(r"(?:#meme/)?(\d+)\s*$")


@router.post("/items")
async def items(request: Request, db: AsyncSession = Depends(get_db),
                who: str = Depends(governor)):
    """One action on the listed items (admin.bulk_meme_action): ids, never a filter, so what goes is
    what the admin listed. Delete needs its word, checked here: HMC does not know it."""
    v = await _body(request)
    action = v.get("action")
    if action not in _ACTIONS:
        return JSONResponse({"error": "action: hide, unhide, owner or delete"}, status_code=400)
    ids = []
    for line in v.get("ids") or []:
        m = _ID.search(str(line).strip())
        if not m:
            return JSONResponse({"error": f"ids: not an item: {line}"}, status_code=400)
        ids.append(int(m.group(1)))
    if not ids:
        return JSONResponse({"error": "ids: list at least one item"}, status_code=400)
    if action == "delete" and str(v.get("word") or "").strip().lower() != "delete":
        return JSONResponse({"error": "word: type delete to delete these items"}, status_code=400)
    owner = v.get("owner") if action == "owner" else None
    if action == "owner" and not owner:
        return JSONResponse({"error": "owner: choose the new owner"}, status_code=400)
    try:
        payload = admin.BulkMemeAction(ids=list(dict.fromkeys(ids)),
                                       action="assign_owner" if action == "owner" else action,
                                       owner_id=int(owner) if owner else None)
    except (ValueError, TypeError) as e:
        return JSONResponse({"error": str(e).splitlines()[0]}, status_code=400)
    try:
        r = await admin.bulk_meme_action(payload, db, await _actor(db, who))
    except HTTPException as e:
        return _refused(e)
    msg = f"{r['affected']} of {r['requested']} changed"
    if r["missing"]:
        msg += f"; not found: {', '.join(map(str, r['missing'][:20]))}"
    return _done(f"items {action}", who, msg + ".")


async def _actor(db: AsyncSession, who: str) -> User:
    """The acting person's row, or the `deleted` account when HMC names nobody hmedia knows: the
    feed and the log still say a change happened, and nothing is attributed to a guess."""
    return await admin.actor(db, who) or await admin.ensure_system_user(db)


# --------------------------------------------------------------------- dedupe

@router.get("/dedupe")
async def dedupe_facts(db: AsyncSession = Depends(get_db), _who: str = Depends(governor)):
    s, held = await dedupe.schedule(db), await dedupe.last(db)
    when = f"every night at {s['at']}" + (", merging" if s["merge"] else ", counting only")
    return {"values": {"last": f"{held['at']}: {held['line']}" if held else "never",
                       "schedule": when if s["nightly"] else "off"}}


@router.post("/dedupe/check")
async def dedupe_check(db: AsyncSession = Depends(get_db), who: str = Depends(governor)):
    r = await dedupe.run(db, await _actor(db, who), False, who)
    return _done("dedupe check", who, r["line"])


@router.post("/dedupe/apply")
async def dedupe_apply(db: AsyncSession = Depends(get_db), who: str = Depends(governor)):
    r = await dedupe.run(db, await _actor(db, who), True, who)
    return _done("dedupe apply", who, r["line"])


@router.put("/dedupe/schedule")
async def dedupe_schedule(request: Request, db: AsyncSession = Depends(get_db), who: str = Depends(governor)):
    b = await _body(request)
    try:
        s = await dedupe.set_schedule(db, b.get("nightly", True), b.get("at"), b.get("merge", False))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return _done("dedupe schedule", who, f"Every night at {s['at']}." if s["nightly"] else "No nightly check.")


# -------------------------------------------------------------------- reports

@router.get("/reports")
async def reports(db: AsyncSession = Depends(get_db), _who: str = Depends(governor)):
    r = await admin.list_reports(db, limit=200)
    return {"items": [{
        "id": str(x["id"]),
        "title": x["meme_filename"] or f"item {x['meme_id']}",
        "facts": {"state": "resolved" if x["resolved"] else "open", "report": x["body"] or "",
                  "by": x["reporter"] or "", "when": (x["created_at"] or "")[:16].replace("T", " "),
                  "item": f"#meme/{x['meme_id']}" if x["meme_id"] else "removed"},
    } for x in r["reports"]]}


@router.post("/reports/{report_id}/resolve")
async def resolve(report_id: int, db: AsyncSession = Depends(get_db),
                  who: str = Depends(governor)):
    try:
        r = await admin.resolve_report(report_id, db, await _actor(db, who))
    except HTTPException as e:
        return _refused(e)
    return _done("report resolve", who, "Resolved." if r["resolved"] else "Open again.")


# ---------------------------------------------------------------- import, jobs

@router.post("/import")
async def import_archive(request: Request, db: AsyncSession = Depends(get_db),
                         who: str = Depends(governor)):
    """A zip as HMC streams it (multipart, the values in `body`); the work is a job, listed in
    `jobs`. The person HMC names owns what it brings in, so a name hmedia has no row for is
    refused rather than filed under nobody."""
    v = await _body(request)
    upload = v.get("_form").get("file") if v.get("_form") is not None else None
    if upload is None or isinstance(upload, str):
        return JSONResponse({"error": "file: choose a file"}, status_code=400)
    person = await admin.actor(db, who)
    if person is None:
        return JSONResponse({"error": f"{who} has not opened hmedia yet; open it once, then "
                                      "import"}, status_code=400)
    year = v.get("year")
    if year in ("", None):
        year = None
    elif not isinstance(year, int) or not 1970 <= year <= 2100:
        return JSONResponse({"error": "year: between 1970 and 2100"}, status_code=400)
    try:
        r = await admin.start_archive_import(upload, year, bool(v.get("ai_folders")), db, person)
    except HTTPException as e:
        return _refused(e)
    return _done("import", who, f"Queued: {r['images']} pictures in {r['entries']} entries; "
                                "progress is under Jobs. You can close this page.")


def _job_title(j: dict) -> str:
    kind = {"archive_import": "Archive import", ocr_settings.JOB_KIND: "Text recognition"}
    return f"{kind.get(j['kind'], j['kind'])}: {j['state']}"


@router.get("/jobs")
async def job_list(db: AsyncSession = Depends(get_db), _who: str = Depends(governor)):
    r = await admin.list_jobs(db, limit=20)
    return {"items": [{
        "id": str(j["id"]),
        "title": _job_title(j),
        "facts": {"progress": f"{j['processed'] or 0} of {j['total'] or 0}",
                  "added": str(j["succeeded"] or 0), "duplicates": str(j["duplicates"] or 0),
                  "failed": str(j["failed"] or 0), "message": j["message"] or "",
                  "started": (j["started_at"] or j["created_at"] or "")[:16].replace("T", " ")},
    } for j in r["jobs"]]}


@router.post("/jobs/{job_id}/cancel")
async def job_cancel(job_id: int, db: AsyncSession = Depends(get_db),
                     who: str = Depends(governor)):
    try:
        r = await admin.cancel_job(job_id, db, await _actor(db, who))
    except HTTPException as e:
        return _refused(e)
    return _done("job cancel", who, f"Job {job_id}: {r['state']}"
                 + (", stops after the item it is on." if r["state"] == "running" else "."))


# ----------------------------------------------------------------- thumbnails

_warming: Optional[asyncio.Task] = None


async def _warm() -> None:
    try:
        await warm.run_once()
    finally:
        warm.recount(force=True)


@router.post("/thumbnails")
async def thumbnails(who: str = Depends(governor)):
    """In the background: the whole pass outlasts HMC's 30 s proxy, and the status node counts
    what is still missing."""
    global _warming
    if _warming is not None and not _warming.done():
        return JSONResponse({"error": "already running"}, status_code=400)
    _warming = asyncio.create_task(_warm())
    return _done("thumbnails", who, "Started; Status counts what is still missing.")


# --------------------------------------------------------------- translations

@router.get("/translations")
async def translations(db: AsyncSession = Depends(get_db), _who: str = Depends(governor)):
    rows = (await db.execute(select(Translation).order_by(Translation.locale))).scalars()
    return {"items": [{"id": t.locale, "title": t.locale,
                       "facts": {"file": t.filename or "", "state": "on" if t.is_active else "off"}}
                      for t in rows]}


@router.post("/translations")
async def translation_upload(request: Request, db: AsyncSession = Depends(get_db),
                             who: str = Depends(governor)):
    v = await _body(request)
    upload = v.get("_form").get("file") if v.get("_form") is not None else None
    if upload is None or isinstance(upload, str):
        return JSONResponse({"error": "file: choose a file"}, status_code=400)
    try:
        r = await i18n.save_translation_file(upload.filename or "", await upload.read(), db)
    except HTTPException as e:
        return _refused(e)
    return _done("translation upload", who, f"{r['message']}, {r['keys']} keys.")


# ------------------------------------------------------------------- telegram

def _bot():
    bot = plugin_manager.get_plugin("telegram")
    if bot is None:
        raise HTTPException(404, "the Telegram plugin is not loaded")
    return bot


@router.get("/plugins/telegram")
async def telegram(db: AsyncSession = Depends(get_db), _who: str = Depends(governor)):
    o = await _bot().overview(db)
    hook = o.get("webhook") or {}
    if o["configured"] and o.get("webhook") is None:
        # Could not be read is a different claim from fine (docs/architecture.md, "Rules").
        delivery = "unknown: Telegram's webhook state could not be read"
    elif hook.get("last_error_message"):
        delivery = f"failing: {hook['last_error_message']}"
    elif hook.get("pending_update_count"):
        delivery = f"{hook['pending_update_count']} waiting"
    else:
        delivery = "ok" if o["configured"] else "off"
    return {"values": {
        "bot": ("@" + o["bot_username"]) if o["bot_username"] else
               ("token set" if o["has_token"] else
                "the stored token cannot be opened: enter it again" if pluginvalues.unreadable(pluginvalues.TOKEN)
                else "switched off" if pluginvalues.get(pluginvalues.OFF) == "1"
                else "no token: set it under Bot token"),
        "webhook": o["webhook_url"] or "not set",
        "delivery": delivery,
        "chats": f"{o['approved_count']} of {len(o['chats'])}",
    }}


@router.get("/plugins/telegram/chats")
async def telegram_chats(db: AsyncSession = Depends(get_db), _who: str = Depends(governor)):
    o = await _bot().overview(db)
    return {"items": [{
        "id": str(c["chat_id"]),
        "title": c["title"] or str(c["chat_id"]),
        "facts": {"state": "approved" if c["approved"] else "not approved",
                  "kind": c["kind"] or "", "messages": str(c["seen_count"]),
                  "last seen": (c["last_seen_at"] or "")[:16].replace("T", " ")},
    } for c in o["chats"]]}


@router.post("/plugins/telegram/chats/{chat_id}/{verb}")
async def telegram_chat(chat_id: int, verb: str, db: AsyncSession = Depends(get_db),
                        who: str = Depends(governor)):
    if verb not in ("approve", "revoke"):
        raise HTTPException(404, "Not Found")
    try:
        c = await _bot().set_approved(db, chat_id, verb == "approve", who)
    except HTTPException as e:
        return _refused(e)
    return _done(f"telegram {verb}", who, f"{c['title'] or chat_id}: "
                 + ("approved." if c["approved"] else "revoked; what it filed stays."))


@router.get("/plugins/telegram/token")
async def telegram_token_values(_who: str = Depends(governor)):
    """The token form's initial values: the off switch only. A secret never has one."""
    return {"values": {"off": pluginvalues.get(pluginvalues.OFF) == "1"}}


@router.post("/plugins/telegram/token")
async def telegram_token(request: Request, db: AsyncSession = Depends(get_db),
                         who: str = Depends(governor)):
    """The bot token (sealed, write-only: an empty one keeps the stored token) and the off switch, which
    keeps it. A token the Bot API could not have issued is refused here, where it is typed, not by a bot
    that fails at every start. The bot then follows what is stored and says whether Telegram accepted it."""
    body = await _body(request)
    token = str(body.get("token") or "").strip()
    off = body.get("off") is True
    if token and not TOKEN_SHAPE.fullmatch(token):
        return _refused(HTTPException(400, "that is not a bot token: it looks like 123456789:AA... from BotFather"))
    was = pluginvalues.token()
    try:
        if token:
            await pluginvalues.put_secret(db, pluginvalues.TOKEN, token)
        if "off" in body:
            if off:
                await pluginvalues.put(db, pluginvalues.OFF, "1")
            else:
                await pluginvalues.drop(db, pluginvalues.OFF)
    except ValueError as e:
        return _refused(HTTPException(400, str(e)))
    message = "Saved."
    bot = plugin_manager.get_plugin("telegram")
    if pluginvalues.token() != was and bot is not None:
        await bot.follow_token()
        if off:
            message += " The bot is off."
        elif pluginvalues.token() and not bot.configured:
            message += " Telegram did not accept the token, so the bot stays off."
        elif bot.configured:
            message += f" The bot @{bot.bot_username} is connected."
    return _done("telegram token", who, message)


@router.get("/plugins/imgflip")
async def imgflip_values(_who: str = Depends(governor)):
    """The login form's initial values: the username only. The password is never read back."""
    return {"values": {"username": pluginvalues.get(pluginvalues.IMGFLIP_USER) or ""}}


@router.post("/plugins/imgflip")
async def imgflip(request: Request, db: AsyncSession = Depends(get_db), who: str = Depends(governor)):
    """The Imgflip login. The password is sealed and write-only (empty keeps it); an empty username
    removes the login altogether, because one half of it is no login."""
    body = await _body(request)
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    try:
        if not username:
            await pluginvalues.drop(db, pluginvalues.IMGFLIP_USER)
            await pluginvalues.drop(db, pluginvalues.IMGFLIP_PASS)
            return _done("imgflip login", who, "Login removed: the free template sets are used.")
        await pluginvalues.put(db, pluginvalues.IMGFLIP_USER, username)
        if password:
            await pluginvalues.put_secret(db, pluginvalues.IMGFLIP_PASS, password)
    except ValueError as e:
        return _refused(HTTPException(400, str(e)))
    return _done("imgflip login", who, "Saved." if pluginvalues.is_set(pluginvalues.IMGFLIP_PASS)
                 else "Saved. Add the password too: the login needs both.")


# ---------------------------------------------------------------- diagnostics

def _mb(n) -> str:
    try:
        return f"{int(n) / 1024 ** 2:,.0f} MB"
    except (TypeError, ValueError):
        return str(n)


@router.get("/diagnostics")
async def diagnostics_facts(db: AsyncSession = Depends(get_db), _who: str = Depends(governor)):
    d = await diagnostics.build(db)
    st, lim, lg = d["storage"], d["limits"], d["log"]
    files = ", ".join(f"{k} {v['files']}" for k, v in st.items()
                      if isinstance(v, dict) and "files" in v)
    disk = (f"{_mb(st['disk_free_bytes'])} of {_mb(st['disk_total_bytes'])}"
            if "disk_free_bytes" in st else st.get("disk_error", "unknown"))
    mem = (f"{_mb(lim['memory_current'])} of "
           f"{'no limit' if lim.get('memory_max') == 'max' else _mb(lim.get('memory_max'))}"
           if "memory_current" in lim else "unknown")
    rec = recognition.status()
    return {"values": {
        "uptime": d["app"]["started_at"][:16].replace("T", " ") + " UTC",
        "disk": disk,
        "files": files or "unknown",
        "memory": mem,
        "cpu": f"{lim.get('nr_throttled', '0')} of {lim.get('nr_periods', '?')} periods",
        "oom": ", ".join(lim.get("oom_events") or []) or "none",
        "recognition": "on" if rec.get("available") else f"off: {rec.get('reason') or 'not installed'}",
        "statuses": ", ".join(f"{k}: {v}" for k, v in sorted(lg["http_status_counts"].items()))
                    or "none yet",
    }}


@router.get("/diagnostics/log")
async def diagnostics_log(lines: int = Query(100, ge=1, le=500), _who: str = Depends(governor)):
    """The process's recent structured log, newest first; already free of content
    (diagnostics.py's allowlist note), one line per entry."""
    out = []
    for e in list(diagnostics.RECENT_LOG)[-lines:][::-1]:
        rest = {k: v for k, v in e.items() if k not in ("ts", "level", "logger", "msg")}
        out.append(" ".join(filter(None, (
            str(e.get("ts", "")), str(e.get("level", "")), str(e.get("msg", "")),
            json.dumps(rest, ensure_ascii=False, default=str) if rest else ""))))
    return {"lines": out}
