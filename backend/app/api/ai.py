import re
import os
from typing import Optional
from urllib.parse import quote_plus
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, text

from app import aiassist, profiles, purposes, runtime, similarity, storage
from app.database import get_db
from app.config import settings
from app.logging import get_logger
from app.models import Meme, User
from app.api.auth import get_current_active_user
from app.api.memes import visible_only
from app.rate_limiter import limiter

log = get_logger("hmedia.ai")

router = APIRouter()

# SRQ-2.11.3 requires the AI endpoints to be rate limited and they were not.
# `Limiter(default_limits=[...])` in app/rate_limiter.py is dead config -
# slowapi only applies default limits through SlowAPIMiddleware, which is not
# installed - so only the two explicitly decorated auth routes were limited.
# These routes each cost a paid third-party call, and /meme-from-db ships the
# OCR text of up to 100 memes on every one of them, so an unlimited loop here
# is both a bill and a disclosure.
AI_RATE_LIMIT = "20/minute"


# SRQ-2.11.4: every AI answer says where it came from.
#
# The two routes do fundamentally different things and used to return
# indistinguishable-looking results. /meme-from-db picks from THIS archive: the
# meme exists, you own it, it is on the timeline. /meme-from-internet returns a
# suggestion and a search link for a meme that is not here and may not exist as
# described. Presenting both as "here is your meme" invites the reader to trust
# the second as much as the first - so the origin travels with the answer,
# machine-readable, and the UI renders it in words.
SOURCE_OWN_DB = "own_db"
SOURCE_INTERNET = "internet"
# NO RESULT IS NO RESULT (2.7.0, operator).
#
# This was `random_fallback`, and the route answered an unreachable model with a
# RANDOM MEME - labelled honestly, and still wrong. A random meme is the answer
# to a question nobody asked, put where the answer to the question they did ask
# belongs; the label does not help, because what the reader sees first is a
# picture that looks like a reply. It also made a broken integration
# indistinguishable from a working one at a glance, which is how "the AI is a
# bit useless" becomes a belief instead of a bug report.
SOURCE_NO_ANSWER = "no_answer"


def _serialise_meme(meme: Meme) -> dict:
    return {
        "id": meme.id,
        "filename": meme.filename,
        "original_filename": meme.original_filename,
        "mime_type": meme.mime_type,
        "ocr_text": meme.ocr_text,
    }


async def _archive_is_empty(db: AsyncSession) -> bool:
    """Is there anything here at all?

    Kept apart from "the AI had no answer": an empty archive is a 404 - there
    is no resource - while a model that could not answer is a perfectly good
    200 carrying no meme. Conflating them would tell a household with 700
    pictures that their archive is missing whenever the AI key expires.
    """
    return (await db.execute(select(Meme).limit(1))).scalar_one_or_none() is None


async def _no_answer(why: str) -> dict:
    """No meme, and what happened instead.

    Deliberately NOT a random meme, and deliberately not an HTTP error either.
    A 500 would be a lie about whose fault it is when the model is simply
    switched off, and it would give the UI nothing to say. This is a normal
    200 carrying an honest empty answer, so the screen can print the reason
    and offer what does work.
    """
    return {"meme": None, "source": SOURCE_NO_ANSWER, "ai_response": why}


def _enabled() -> bool:
    """Is the AI switched on for this archive: HMC's `ai_enabled`, off while unset.

    One definition, so nothing asks the question a second way (hmedia#102). It was a row on the
    Administration page until 7.12.0; HMC holds it now (app/runtime.py)."""
    return runtime.ai_enabled()


async def text_provider_cfg() -> tuple:
    """(cfg, why) for the TEXT calls: the provider that answers them, or None
    and what to tell the reader.

    The provider is the purpose `text.label` (app/purposes.py): HMC's value, or the default
    while it holds none. `none` says so in its own words and is not gated by the switch; every
    other answer is gated by it: a household that has not turned AI on in this archive has not
    agreed to send its text anywhere, whatever HMC's models say. (Async because the tests, and
    the callers, have always awaited it.)
    """
    state, cfg, why = purposes.served("ai_text_label")
    if state == "off":
        return None, why
    if not _enabled():
        return None, None
    return cfg, why


async def call_ai_api(prompt: str, system_message: str = None, fmt: str = "text") -> str:
    """One text question, through HMC's gateway as `text.label`.

    `fmt` is `json` where the caller parses the answer as a JSON object, else `text`.

    The HTTPException shape is kept: both callers catch it and turn it into an
    honest no-answer, and `aiassist.AIUnavailable` reaching them uncaught would
    be a 500 where the archive currently says "the AI could not answer".
    """
    cfg, why = await text_provider_cfg()
    if cfg is None:
        # `none` from HMC says so in its own words; every other "no" keeps
        # the sentence it always had.
        raise HTTPException(
            status_code=503,
            detail=why or "AI integration not configured or disabled"
        )
    try:
        # The job is the question: asking it again is the same item on HMC's meter.
        return await aiassist.chat(
            system_message or "", prompt,
            aiassist.job_id("ask", system_message or "", prompt), fmt=fmt)
    except aiassist.AIOff:
        # HMC turned the purpose off between the app's copy and this call.
        raise HTTPException(status_code=503, detail=purposes.TEXT_OFF)
    except aiassist.AIUnavailable as e:
        raise HTTPException(status_code=503,
                            detail=f"AI service unavailable: {e}")


@router.get("/meme-from-db")
@limiter.limit(AI_RATE_LIMIT)
async def get_ai_meme_from_db(
    request: Request,
    prompt: str = Query(..., max_length=1000, description="Prompt to find matching meme"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """Ask the model to pick a meme from this archive.

    Everything this returns is `own_db` or `no_answer` - it cannot return
    something that is not here, which is the whole difference from the route
    below.
    """
    return await pick_from_archive(db, current_user, prompt)


ASK_CANDIDATES = 100   # what is sent off the box; also a cost ceiling
ASK_PICTURES = 12
# A row limit is not a context limit: the live 4k local model rejected a
# multilingual archive's 100 rows with 9631 input tokens (hmedia#205).
# UTF-8 bytes conservatively bound text tokens without a vendor tokenizer.
# Leave room for chat framing and the short numeric reply in that 4k window.
ASK_INPUT_BYTES = 3000


async def _ask_candidates(db: AsyncSession, user: User, prompt: str):
    """(memes, ids that are picture guesses): what the model may choose from,
    only rows this reader may see.

    Up to 2026-10-25 the candidates were any 100 rows WITH OCR TEXT, and
    nothing else. hmfoto reads no text off photos (profiles.py, `photos`),
    so its Ask answered "nothing has readable text" over 1043 photos, and
    a description was never shown to the model anywhere (hmobile#75). Now, in
    this order: items whose words match the question (the search index: text,
    description, fields; any word), the picture model's closest guesses where
    this deployment runs it, then the newest items that say anything at all.
    """
    ids: list[int] = []
    words = re.findall(r"\w{3,}", prompt)[:12]
    if words:
        try:
            rows = await db.execute(
                text("SELECT meme_id FROM memes_fts WHERE memes_fts MATCH :q "
                     "ORDER BY bm25(memes_fts) LIMIT 60"),
                {"q": " OR ".join(f'"{w}"*' for w in words)})
            ids += [r[0] for r in rows.fetchall()]
        except Exception as e:      # no FTS5: the described rows below still go
            log.info("ask_fts_unavailable", extra={"error": str(e)})
    pictured: set[int] = set()
    if profiles.runs("clip"):
        try:
            hits = await similarity.search(db, prompt, limit=ASK_PICTURES)
        except Exception as e:      # model not loaded: words alone
            log.info("ask_picture_search_unavailable", extra={"error": str(e)})
            hits = []
        pictured = {i for i, _ in hits}
        ids += [i for i, _ in hits]
    said = await db.execute(
        visible_only(select(Meme.id), user)
        .where((Meme.ocr_text.isnot(None)) | ((Meme.description.isnot(None)) & (Meme.description != "")))
        .order_by(Meme.id.desc()).limit(ASK_CANDIDATES))
    ids += [r[0] for r in said.fetchall()]
    order = list(dict.fromkeys(ids))
    if not order:
        return [], set()
    rows = (await db.execute(visible_only(select(Meme), user)
                             .where(Meme.id.in_(order)))).scalars().all()
    by_id = {m.id: m for m in rows}
    memes = [by_id[i] for i in order if i in by_id][:ASK_CANDIDATES]
    return memes, pictured & {m.id for m in memes}


async def pick_from_archive(db: AsyncSession, user: User, prompt: str) -> dict:
    """The archive half of Ask AI, shared with the views' `ask` (views.py, 1.16).

    Only what this reader may see is offered to the model (`visible_only`).
    Before 2026-10-24 the candidates were any 100 rows with text, so a hidden
    picture could be chosen and handed to a reader the item routes 404 for."""
    memes, pictured = await _ask_candidates(db, user, prompt)

    if not memes:
        # An EMPTY archive is a 404 - there is no resource. An archive whose
        # words and pictures match nothing is a 200 with no answer: the
        # resource exists and the model has nothing to work with.
        if await _archive_is_empty(db):
            raise HTTPException(status_code=404, detail="No memes found")
        return await _no_answer(
            "Nothing in the archive matches this question by its words or its pictures")

    def line(m):
        said = (m.ocr_text or "")[:200].replace("\n", " ")
        about = (m.description or "")[:200].replace("\n", " ")
        guess = ", Picture: looks like the question" if m.id in pictured else ""
        return (f"ID: {m.id}, Text: {said or '-'}, "
                f"Description: {about or '-'}{guess}")

    instructions = (
        "You are a meme selection assistant. Given a user prompt, select the most "
        "appropriate meme from the list below. Text is what is written on it, "
        "Description what a person said it shows; \"Picture: looks like the "
        "question\" is an image model's guess, not a certainty.\n"
        "Return ONLY the meme ID as a number. If no meme matches, return -1.\n\n"
        "Available memes:\n"
    )
    remaining = ASK_INPUT_BYTES - len((instructions + prompt).encode("utf-8"))
    lines, allowed_ids = [], set()
    for meme in memes:
        candidate = line(meme) + "\n"
        size = len(candidate.encode("utf-8"))
        if size > remaining:
            break
        lines.append(candidate)
        allowed_ids.add(meme.id)
        remaining -= size
    if not lines:
        return await _no_answer("This question is too long for the archive model; try a shorter question")
    system_message = instructions + "".join(lines)

    try:
        ai_response = await call_ai_api(prompt, system_message)
    except HTTPException as e:
        # AI off, unconfigured or unreachable. TC-2.11.2: a random meme,
        # labelled as a fallback, not an error page.
        return await _no_answer(f"The AI could not answer: {e.detail}")

    try:
        meme_id = int(ai_response.strip())
    except ValueError:
        return await _no_answer("The AI answered with something that was not a meme")

    if meme_id == -1:
        return await _no_answer("The AI found nothing in the archive that matches")

    # The model is asked to choose FROM A LIST and is not trusted to have.
    # Without this an id it invented, or one belonging to a meme outside the
    # candidate set, would come back labelled own_db as though it had been
    # selected on merit.
    if meme_id not in allowed_ids:
        return await _no_answer("The AI named a meme that was not among the ones it was offered")

    result = await db.execute(
        select(Meme)
        .where(Meme.id == meme_id)
    )
    meme = result.scalar_one_or_none()
    if not meme:
        return await _no_answer("The meme the AI chose is no longer here")

    return {
        "meme": _serialise_meme(meme),
        "source": SOURCE_OWN_DB,
        "ai_response": ai_response,
    }


@router.get("/meme-from-internet")
@limiter.limit(AI_RATE_LIMIT)
async def get_ai_meme_from_internet(
    request: Request,
    prompt: str = Query(..., max_length=1000, description="Prompt to find meme from internet"),
    current_user: User = Depends(get_current_active_user)
):
    """Ask the model to name a meme that exists somewhere out there.

    This never returns a stored meme. It returns a description and a search
    link, and it is always labelled `internet` so the interface can say that -
    the suggestion may not exist as described, which is a different kind of
    answer from the route above.
    """
    system_message = """You are a meme search assistant. Given a user prompt, suggest a popular meme that matches.
Return a JSON response with:
- title: meme title
- description: brief description
- search_url: URL to search for this meme (e.g., Google Images search URL)

Example response:
{"title": "Distracted Boyfriend", "description": "A man looking at another woman while his girlfriend looks on disapprovingly", "search_url": "https://www.google.com/search?q=distracted+boyfriend+meme&tbm=isch"}"""

    search_url = f"https://www.google.com/search?q={quote_plus(prompt)}&tbm=isch"

    try:
        ai_response = await call_ai_api(prompt, system_message, fmt="json")
    except HTTPException as e:
        # Still `internet`, not a fallback label: a search link IS an answer
        # from the internet, and it is not a meme from the archive.
        return {
            "meme": {
                "title": "Search for a meme",
                "description": f"Search for: {prompt}",
                "search_url": search_url,
            },
            "source": SOURCE_INTERNET,
            "ai_response": f"The AI could not answer: {e.detail}",
        }

    import json
    try:
        meme_data = json.loads(ai_response)
    except json.JSONDecodeError:
        meme_data = {
            "title": "AI Suggested Meme",
            "description": ai_response,
            "search_url": search_url,
        }

    return {
        "meme": meme_data,
        "source": SOURCE_INTERNET,
        "ai_response": ai_response,
    }


@router.get("/status")
async def ai_status(current_user: User = Depends(get_current_active_user)):
    """Is there a model behind the AI buttons, and which one.

    `provider`/`model` are the TEXT purpose's (the Ask buttons); `describe` is the picture
    description's. Both are HMC's choices behind the one switch (7.12.0), read the same way the
    buttons read them, so this answer and what a button does cannot disagree.
    """
    on = _enabled()
    cfg, _why = await text_provider_cfg()
    _state, vision, _vwhy = purposes.served("ai_describe")
    vision = vision if on else None
    return {
        "enabled": on,
        "configured": cfg is not None,
        "provider": (cfg or {}).get("provider"),
        "model": (cfg or {}).get("model"),
        "describe": {"configured": vision is not None, "model": (vision or {}).get("model")},
        # The AI purposes (contract 1.6): what is in force, whether HMC
        # holds it, and for `embed.image` how far the background re-embed is.
        "purposes": purposes.summary(),
    }


# ---- describing ONE item ------------------------------------------------
#
# Asked for as: every deployment's detail view should have an AI button that
# describes the meme, the painting, the recipe or the photo. The two
# routes above FIND something; this one looks at a thing you are already
# holding and says what it is.
#
# It is on every profile that has the `ai` module - which is all four - and it
# needs no per-profile branch beyond the words: what changes between a meme, a
# painting, a recipe and a photo is what the model should be asked for,
# and that comes out of the profile's own vocabulary rather than a table here.

DESCRIBE_RATE_LIMIT = "10/minute"

# THE THUMBNAIL, NOT THE ORIGINAL, and the reason is arithmetic. A 48 MP
# photo is 20-30 MB, base64 is a third larger again, and the hmfoto
# ceiling is 90 MB - so an original would be a 120 MB request body to a paid
# endpoint, which the model refuses and Cloudflare refuses before it. The
# thumbnail already exists, is bounded, and is the same picture.
DESCRIBE_MAX_BYTES = 4 * 1024 * 1024

# What the model is asked for, per profile, in the reader's own language. The
# prompt names the KIND rather than saying "image", because "describe this
# image" answers with a photo of a painting ("a framed canvas hanging on
# a pale wall") where what is wanted is the painting.
DESCRIBE_PROMPT = {
    "en": ("Look at this {kind} and write one or two plain sentences saying "
           "what is in it, the way somebody would describe it to a member of "
           "their family. No preamble, no markdown, no guessing at names of "
           "people. If you cannot tell what it is, say so in one sentence."),
    "ru": ("Посмотрите на {kind} и напишите одно-два простых предложения о "
           "том, что на ней, так, как описали бы это своим близким. Без "
           "вступления, без разметки, не угадывайте имён людей. Если понять "
           "не удаётся, скажите об этом одним предложением."),
    # Both profiles' German nouns are neuter (profiles.py), as `dieses` needs.
    "de": ("Sieh dir dieses {kind} an und schreib ein oder zwei einfache Sätze "
           "darüber, was darauf ist, so wie man es der Familie beschreiben "
           "würde. Keine Einleitung, kein Markdown, keine geratenen Namen von "
           "Personen. Wenn nicht zu erkennen ist, was es ist, sag das in "
           "einem Satz."),
}
DESCRIBE_SYSTEM = {
    "en": "You describe pictures briefly and factually for a family archive.",
    "ru": "Вы коротко и по делу описываете картинки для семейного архива.",
    "de": "Du beschreibst Bilder kurz und sachlich für ein Familienarchiv.",
}


async def call_ai_vision(prompt: str, system_message: str, image: bytes, job: str) -> dict:
    """One question about one picture, through HMC's gateway as `vision.describe`.

    Returns `{"text", "model"}`; the model is the one HMC ran. `aiassist.AIOff` (HMC turned the
    purpose off) and `aiassist.AIUnavailable` reach the route, which turns them into its reasons.
    """
    return await aiassist.describe_image(system_message, prompt, image, job)


@router.post("/describe/{meme_id}")
@limiter.limit(DESCRIBE_RATE_LIMIT)
async def describe_item(
    request: Request,
    meme_id: int,
    lang: str = Query("en", max_length=8),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Say what is in this one item, and NEVER write it down.

    The answer is returned for a person to accept, edit or ignore - it is not
    saved. That is the 2.4.0 rule doing its job rather than being restated: a
    machine may write over a machine and nothing writes over a person, so a
    route that filled in the text itself would be one that could quietly
    replace a description somebody wrote by hand. What it does instead is
    offer words; saving them is a PATCH the person makes, which marks the text
    as theirs.

    NO RESULT IS NO RESULT (2.7.0). An unconfigured, switched-off or
    unreachable model answers 200 with `source: no_answer` and a sentence
    saying which of the three it was - not a 500, because a model being
    switched off is not a server error, and not an invented description,
    because a plausible sentence about a picture nobody looked at is worse
    than silence.
    """
    if not profiles.has_module("ai", settings.PROFILE):
        raise HTTPException(status_code=404, detail="Not found")

    result = await db.execute(select(Meme).where(Meme.id == meme_id))
    meme = result.scalar_one_or_none()
    if not meme or meme.is_hidden:
        raise HTTPException(status_code=404, detail="Not found")

    profile = profiles.get(settings.PROFILE)
    locale = (lang or "en")[:2]
    if locale not in DESCRIBE_PROMPT:
        locale = "en"
    kind = profile.nouns[locale].acc_sg if locale == "ru" \
        else profile.nouns[locale].sg

    # Resolved ONCE, before the branches, so "off", "unconfigured" and the
    # model named in every answer all come from the same read. Two reads of a
    # setting inside one request is how a page reports a model it did not use.
    # The model is the purpose `vision.describe`'s (HMC Models), gated by the
    # archive's switch.
    state, active, _why = purposes.served("ai_describe")
    if not _enabled():
        active = None
    model_name = (active or {}).get("model")

    def no_answer(reason: str) -> dict:
        return {"source": SOURCE_NO_ANSWER, "text": "", "reason": reason,
                "model": model_name}

    # OFF and UNCONFIGURED stay two different answers. Both are HMC's now, but they
    # are still two different things to do: turn AI on, or give the purpose a model
    # and its key. Collapsing them would send half the readers to the wrong setting.
    if not _enabled():
        return no_answer("off")
    if active is None:
        return no_answer("unconfigured")

    path = storage.meme_file(meme, settings.THUMBNAIL_DIR)
    if not path or not os.path.exists(path):
        # A thumbnail that is not there yet is not a broken model, and saying
        # "unreachable" about it would send somebody to look at the wrong
        # thing. The nightly warmer (app/warm.py) makes these.
        return no_answer("no_thumbnail")
    size = os.path.getsize(path)
    if size > DESCRIBE_MAX_BYTES:
        return no_answer("too_large")

    raw = await run_in_threadpool(_read_bytes, path)

    try:
        answer = await call_ai_vision(
            DESCRIBE_PROMPT[locale].format(kind=kind),
            DESCRIBE_SYSTEM[locale], raw, aiassist.job_id("describe", meme.id))
    except aiassist.AIOff:
        # HMC's copy said on and the call found it off: the same answer as the purpose being `none`.
        return no_answer("unconfigured")
    except Exception as e:
        # Every failure past here is HMC, the model or the network: no rung left, an answer HMC
        # found unusable, a timeout, a refused call. One shape for all of them, because to the
        # reader they are the same event.
        log.warning("describe_failed", extra={"meme": meme.id,
                                              "error": str(e)[:200]})
        return no_answer("unreachable")

    text = answer["text"]
    if not text:
        return no_answer("empty")
    log.info("describe_answered", extra={"meme": meme.id, "chars": len(text)})
    # The model HMC ran, not the one the household chose for the purpose: a higher rung may have
    # answered, and the page names the one that did.
    return {"source": "model", "text": text, "reason": "",
            "model": answer["model"] or model_name}


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()
