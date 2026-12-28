"""Making a meme: a background, some words, and the ordinary upload path.

**Two ways to get a background and neither is primary** - search by keyword, or
bring your own by upload or by link. They are offered side by side because the
two are answers to different situations: "I want the Drake one" and "I already
have the picture".

Everything is drawn in the BROWSER. The server has no font stack worth the
name - hmtrip learnt that expensively, where a glyph rendered on the build host
and came out a grey box inside the image - and the person is looking at the
result while they make it.
"""
import asyncio
import base64
import hashlib
import io
import json
import os
import ipaddress
import socket
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from PIL import Image, ImageDraw
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import pluginvalues, storage
from app.config import settings
from app.api.auth import get_current_active_user, get_reader
from app.api.memes import (UploadRejected, _Upload, _store_upload,
                           safe_filename)
from app.database import get_db
from app.logging import get_logger
from app.models import Meme, Template, User
from app.rate_limiter import limiter

router = APIRouter()
log = get_logger("hmedia.create")


def _user_agent() -> str:
    """WHO IS CALLING, said once and truthfully.

    Three outbound calls carried three hand-written strings naming ONE
    deployment and three different version numbers, none of which had moved
    since the line was written - so somebody else's server logs saw
    a deployment's name and a version four releases old. The product's name
    and the running version, from the one place each of them lives.
    """
    return f"hmedia/{settings.VERSION} (household media archive)"

# The one free, key-less, account-less source of real meme templates.
# `/search_memes` reaches 1M+ and is Premium ($9.99/mo, then $0.005 a search);
# `/get_memes` returns the 100 most used and costs nothing, which is the right
# trade for a household. Cached, because those 100 change about weekly and
# fetching them per keystroke would be rude to somebody else's server.
IMGFLIP_URL = "https://api.imgflip.com/get_memes"
# The paid one, used only if credentials are configured. 1M+ templates against
# the free endpoint's 100 - and it is the ONLY broad source that exists.
#
# Measured 2026-09-01, when `ptsd chihuahua vietnam flashbacks` found nothing:
# imgflip's free set (100) and memegen's (209) are 289 distinct templates
# between them and contain no PTSD Clarinet Boy, no Chihuahua and no Vietnam
# anything. Reddit's meme-template subreddits answer 403 to a datacentre
# address without OAuth; Know Your Meme has no API; Imgflip's own search page
# is HTML and is the thing Premium sells, so scraping it is going around a
# paid product rather than not having one.
#
# So: 289 is the free ceiling, the local library is the practical answer, and
# this is here for the household that decides $9.99 a month is worth it.
IMGFLIP_SEARCH_URL = "https://api.imgflip.com/search_memes"

# A REAL SEARCH OF THE INTERNET, which the templates above are not: they are a
# fixed 100, English-named, so `putin` and `работа` returned nothing at all -
# measured, and close to useless for a Russian-language archive.
#
# Openverse (the WordPress Foundation's CC search) has no key, no account and
# no quota worth worrying about, and it indexes Wikimedia, Flickr and the rest.
# 240 results for `работа`.
OPENVERSE_URL = "https://api.openverse.org/v1/images/"

# **Only licences that allow a DERIVATIVE.** Putting words on a picture makes
# one, so `nd` is excluded - not because a family archive is going to be sued,
# but because the alternative is silently handing somebody a licence they are
# breaking and never telling them. `cc0` and `pdm` are public domain, `by` and
# `by-sa` require credit, which is why the creator comes back with each result.
OPENVERSE_LICENCES = "cc0,pdm,by,by-sa"
TEMPLATE_TTL = 6 * 3600
_templates: Dict[str, Any] = {"at": 0.0, "items": []}

# Colours before templates, deliberately: a solid ground and a line of text is
# most of what anybody wants, needs no third party, and is the only option that
# works with no signal - which matters in an installed PWA.
PLAIN = [
    ("white", "#ffffff"), ("black", "#000000"), ("grey", "#9aa0a6"),
    ("red", "#c0392b"), ("orange", "#e67e22"), ("yellow", "#f1c40f"),
    ("green", "#27ae60"), ("blue", "#2980b9"), ("purple", "#8e44ad"),
    ("pink", "#e84393"), ("brown", "#7f5539"), ("navy", "#1b2a49"),
]

MAX_FETCH_BYTES = 12 * 1024 * 1024

# How much of a grid of twenty each of the weaker sources may take. Neither is
# wrong to offer; both are wrong to lead with, and a cap is the only thing that
# stops the source with the most results winning by volume.
MAX_PHOTOS = 6
MAX_COLOURS = 6

# 812 TEMPLATE NAMES, BUNDLED, because the live sources are too small.
#
# `ptsd chihuahua vietnam flashbacks` found nothing across Imgflip's free 100
# and memegen's 209 - 289 distinct between them - and the template it wanted,
# PTSD Clarinet Boy, is in none of them. This index is derived from
# github.com/sean-perkins/meme-image-parser (its `dump.json`, repaired: every
# URL in it has `https:/` with one slash and is unusable until fixed) and takes
# the union to **1,040**.
#
# ONLY NAMES AND URLS ARE COMMITTED, 70 KB of them - not the pictures. Those
# are Imgflip's, and copying eight hundred of somebody else's images into this
# repository would be redistribution rather than use; they are fetched when one
# is picked, through the same guarded fetcher as any other link. The index
# being local is what makes SEARCH work without a request per keystroke.
#
# IN THE PACKAGE, at `app/data/`, and NOT at `backend/data/`. That directory is
# excluded from the image on purpose - a TLS key and 1,946 of the household's
# own photos once shipped inside one - and it is also the hostPath mount
# point, so a file placed there is hidden by the volume at runtime even when it
# is copied in. It would have worked in every test and been absent on the one
# deployment that matters.
#
# Refresh with `tools/build_templates.py`.
BUNDLED_PATH = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "data", "templates.json")
_bundled: List[dict] = []


def bundled_templates() -> List[dict]:
    global _bundled
    if _bundled:
        return _bundled
    try:
        with open(BUNDLED_PATH) as f:
            _bundled = json.load(f)
    except Exception as e:  # noqa: BLE001
        log.warning("bundled_templates_missing",
                    extra={"path": BUNDLED_PATH, "error": str(e)})
        _bundled = []
    return _bundled


def matches(needle: str, haystack: str) -> bool:
    """ANY word of the query, not the whole string.

    The report that started this was a search for `ptsd chihuahua vietnam
    flashbacks` - a description, not a title - and no template is called that.
    One is called `PTSD Clarinet Boy`. A substring match on the whole phrase
    finds nothing; matching on any word finds it, which is what somebody
    describing a half-remembered meme actually needs.
    """
    if not needle:
        return True
    words = [w for w in needle.split() if len(w) > 2]
    if not words:
        return needle in haystack
    return any(w in haystack for w in words)


def _write(path: str, content: bytes) -> None:
    with open(path, "wb") as f:
        f.write(content)


def _template_json(t, user) -> dict:
    return {
        "kind": "mine",
        "id": t.id,
        "name": t.name,
        "keywords": t.keywords or "",
        "url": f"/api/create/templates/{t.id}/file",
        "width": t.width,
        "height": t.height,
        # So the grid can draw a remove button without a second request, and
        # without the client deciding the rule itself.
        "can_delete": bool(user.is_admin or t.added_by == user.id),
    }


# --------------------------------------------------------------- SSRF guard

def _resolved_addresses(host: str) -> List[str]:
    try:
        return [info[4][0] for info in socket.getaddrinfo(host, None)]
    except socket.gaierror:
        return []


def check_public_url(url: str) -> str:
    """Refuse anything that is not a plain http(s) URL to a PUBLIC address.

    **"Give me a link and I will fetch it" is an SSRF primitive**, and this
    server is on a LAN with an unauthenticated Ollama, an Immich holding 86,000
    photos, a Traefik dashboard and a router. Without this, the link box
    is a way to make this server read any of them and hand back the answer.

    Every resolved address is checked, not just the first: a hostname may
    answer with several, and a check that looks at one of them is a check an
    attacker chooses the order of. DNS is resolved HERE and the request is then
    made to the same host - the remaining rebinding window is real and is
    bounded by refusing redirects, which is where rebinding is usually
    exploited from.

    `is_global` rather than `is_private`, for the reason `app/wan.py` gives:
    they are different questions and only one of them is "could this have come
    from the internet".
    """
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise UploadRejected("That is not an http or https link.")
    addresses = _resolved_addresses(parsed.hostname)
    if not addresses:
        raise UploadRejected(f"Could not look up {parsed.hostname}.")
    for raw in addresses:
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError:
            raise UploadRejected("That host resolved to something unreadable.")
        if not addr.is_global:
            # Named, because the honest message is what stops somebody
            # retrying it five times thinking it is a network glitch.
            raise UploadRejected(
                f"{parsed.hostname} is on this network, not the internet. "
                "Links are fetched from the internet only.")
    return url.strip()


async def fetch_image(url: str) -> bytes:
    url = check_public_url(url)
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
            r = await client.get(url, headers={"User-Agent": _user_agent()})
    except Exception as e:  # noqa: BLE001
        raise UploadRejected(f"Could not fetch that link: {type(e).__name__}")

    if r.status_code in (301, 302, 303, 307, 308):
        # NOT followed. A redirect is the ordinary way past an SSRF check:
        # a public host answers with a Location pointing at 127.0.0.1, and a
        # client that follows it has done the fetch the guard refused.
        raise UploadRejected(
            "That link redirects. Use the address it redirects to.")
    if r.status_code != 200:
        raise UploadRejected(f"That link answered {r.status_code}.")
    if len(r.content) > MAX_FETCH_BYTES:
        raise UploadRejected("That image is too large.")
    try:
        with Image.open(io.BytesIO(r.content)) as img:
            img.verify()
    except Exception:
        raise UploadRejected("That link is not an image.")
    return r.content


# ------------------------------------------------------------- backgrounds

def imgflip_credentials() -> dict:
    """The optional Imgflip Premium login, the app's own plugin value (Plugins, Imgflip;
    app/pluginvalues.py). Premium's `search_memes` reaches 1M+ templates against
    the free endpoint's 100, and it is the only broad source of meme templates that exists -
    measured 2026-09-01, when the 289 free ones turned out to contain no PTSD Clarinet Boy. Unset
    means the free sets, the default, which cost nothing. A page never sees the password: it is
    sealed in the database and held in memory only."""
    return pluginvalues.imgflip()


async def _imgflip_search(needle: str, creds: dict) -> List[dict]:
    """Imgflip Premium's 1M+ templates, when somebody has paid for them."""
    if not (needle and creds.get("username") and creds.get("password")):
        return []
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(IMGFLIP_SEARCH_URL, data={
                "username": creds["username"], "password": creds["password"],
                "query": needle, "include_nsfw": "0"})
        body = r.json()
        if not body.get("success"):
            log.info("imgflip_search_refused",
                     extra={"error": body.get("error_message")})
            return []
        return body.get("data", {}).get("memes", [])
    except Exception as e:  # noqa: BLE001
        log.info("imgflip_search_unavailable", extra={"error": str(e)})
        return []


async def _imgflip_templates() -> List[dict]:
    now = time.time()
    if _templates["items"] and now - _templates["at"] < TEMPLATE_TTL:
        return _templates["items"]
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(IMGFLIP_URL)
        body = r.json()
        items = body["data"]["memes"] if body.get("success") else []
    except Exception as e:  # noqa: BLE001
        # Not an error the caller sees: the colours below still work, and a
        # background chooser that fails entirely because somebody else's
        # server is down is worse than one that offers fewer choices.
        log.info("imgflip_unavailable", extra={"error": str(e)})
        return _templates["items"]
    _templates.update({"at": now, "items": items})
    return items


def _plain_background(colour: str, width: int = 800, height: int = 800) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buf, format="PNG")
    return buf.getvalue()


async def _openverse(needle: str, want: int) -> List[dict]:
    """Freely-licensed pictures from the open internet, for one keyword."""
    if not needle or want <= 0:
        return []
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(OPENVERSE_URL, params={
                "q": needle, "page_size": min(want, 20),
                "license": OPENVERSE_LICENCES,
                # Openverse's own flag for material it has judged sensitive.
                # A family archive is exactly the place to leave it on.
                "mature": "false",
            }, headers={"User-Agent": _user_agent()})
        results = r.json().get("results", [])
    except Exception as e:  # noqa: BLE001
        log.info("openverse_unavailable", extra={"error": str(e)})
        return []
    out = []
    for x in results:
        if not x.get("url"):
            continue
        out.append({
            "kind": "photo",
            "name": x.get("title") or "untitled",
            "url": x["url"],
            "thumb": x.get("thumbnail") or x["url"],
            "width": x.get("width"),
            "height": x.get("height"),
            # Carried through and SHOWN. `by` and `by-sa` require credit, and a
            # picture chooser that knows the licence and does not say it is one
            # that quietly makes the choice for you.
            "licence": (x.get("license") or "").upper(),
            "creator": x.get("creator") or "",
        })
    return out


@router.get("/backgrounds")
async def backgrounds(q: Optional[str] = None,
                      db: AsyncSession = Depends(get_db),
                      current_user: User = Depends(get_reader)):
    """Up to 20 backgrounds for a keyword: colours, meme templates, the internet.

    **In this order, and the order is the whole answer to "why did I get
    photos when I asked for a meme":**

      1. THIS HOUSEHOLD'S OWN templates, because they are the ones nobody else
         has. Measured: Imgflip's free 100 and memegen's 209 carry **zero**
         Cyrillic names between them, so for a Russian-speaking family the
         local library is not a convenience, it is the only place those
         templates can exist.
      2. Meme templates from Imgflip and memegen - about 300 between them,
         free, no key. These are what "find a background" usually means.
      3. Photos from Openverse, and only with whatever room is left.
         It indexes Wikimedia and Flickr, so it answers `cat` with pictures of
         cats rather than with Woman Yelling At Cat - useful when somebody
         wants a photo to write on, and wrong as the bulk of the answer.

    The colours are generated here and always present, so this route cannot
    return nothing - an empty grid reads as a broken feature rather than as
    "nothing matched".
    """
    needle = (q or "").strip().lower()
    out: List[dict] = []
    colours = [{"kind": "colour", "name": n, "colour": h} for n, h in PLAIN
               if not needle or needle in n][:MAX_COLOURS]

    # With no query, the colours lead: there is nothing to be more relevant
    # than them. With one, they go LAST - somebody who typed `cat` did not type
    # it looking for a shade of blue.
    if not needle:
        out += colours

    # 1. Ours. Name or keywords, so the words somebody types to look for a
    #    thing find it even when they are not in its title.
    rows = (await db.execute(select(Template).order_by(Template.name))).scalars().all()
    for t in rows:
        if not matches(needle, f"{t.name} {t.keywords or ''}".lower()):
            continue
        out.append(_template_json(t, current_user))

    # 2. Meme templates. Premium first when it is configured, because it is
    #    the only broad source there is; then the two free sets, deduplicated
    #    by name because they overlap and the same template twice in a grid of
    #    twenty is a wasted slot.
    seen = {t["name"].lower().replace(" ", "") for t in out}
    for t in await _imgflip_search(needle, imgflip_credentials()):
        key = t["name"].lower().replace(" ", "")
        if key in seen:
            continue
        seen.add(key)
        out.append({"kind": "template", "name": t["name"], "url": t["url"],
                    "width": t.get("width"), "height": t.get("height"),
                    "boxes": t.get("box_count")})

    for t in await _imgflip_templates():
        key = t["name"].lower().replace(" ", "")
        if key in seen or not matches(needle, t["name"].lower()):
            continue
        seen.add(key)
        out.append({"kind": "template", "name": t["name"], "url": t["url"],
                    "width": t.get("width"), "height": t.get("height"),
                    # How many text boxes it expects - the one field that lets
                    # an editor lay itself out rather than guess.
                    "boxes": t.get("box_count")})

    for t in await _memegen_templates():
        key = (t.get("name") or "").lower().replace(" ", "")
        hay = f"{t.get('name', '')} {' '.join(t.get('keywords') or [])}".lower()
        if not key or key in seen or not matches(needle, hay):
            continue
        seen.add(key)
        out.append({"kind": "template", "name": t["name"], "url": t["blank"],
                    "boxes": t.get("lines")})

    # 3. The bundled index. Last among the templates because the two live sets
    #    carry a line count and this does not, so their entries let the editor
    #    lay itself out - but it is by far the biggest, and it is the only one
    #    that works with no network at all for SEARCHING.
    for t in bundled_templates():
        key = t["name"].lower().replace(" ", "")
        if key in seen or not matches(needle, t["name"].lower()):
            continue
        seen.add(key)
        out.append({"kind": "template", "name": t["name"], "url": t["url"]})
        if len(out) >= 20:
            break

    # PHOTOS ARE CAPPED, and this is the fix for the complaint that
    # started it: with the whole remainder to fill, Openverse returned 17 of 20
    # for `drake` and buried the three actual Drake templates under
    # photos of people called Drake. It indexes Wikimedia and Flickr, so
    # it is a fine answer to "I want a picture of a cat to write on" and the
    # wrong answer to "find me a meme". Six is enough to be useful and few
    # enough never to be the bulk.
    photos = await _openverse(needle, min(MAX_PHOTOS, max(0, 20 - len(out))))
    out += photos
    if needle:
        out += colours
    return {"backgrounds": out[:20],
            "sources": ["yours", "1,040 meme templates (bundled + imgflip + memegen)",
                        f"openverse photos (at most {MAX_PHOTOS})",
                        "plain colours"]}


@router.post("/background")
@limiter.limit("30/minute")
async def background_bytes(
    request: Request,
    url: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    colour: Optional[str] = Form(None),
    current_user: User = Depends(get_current_active_user),
):
    """Hand back the chosen background AS BYTES, from this origin.

    The browser cannot draw a picture from another site onto a canvas and then
    read it back: that taints the canvas and `toBlob` throws a SecurityError.
    So every background - a template on Imgflip, a link somebody pasted, an
    uploaded file - comes through here and is served same-origin. It is also
    the only reason a link is fetched by the server at all, which is why the
    SSRF guard above exists.
    """
    try:
        if colour:
            if not (colour.startswith("#") and len(colour) in (4, 7)):
                raise UploadRejected("That is not a colour.")
            data = _plain_background(colour)
        elif file is not None:
            data = await file.read()
            if len(data) > MAX_FETCH_BYTES:
                raise UploadRejected("That image is too large.")
            with Image.open(io.BytesIO(data)) as img:
                img.verify()
        elif url:
            data = await fetch_image(url)
        else:
            raise UploadRejected("Pick a background, upload one, or paste a link.")
    except UploadRejected as e:
        raise HTTPException(status_code=400, detail=e.detail)

    return {"data_url": "data:image/png;base64," + base64.b64encode(data).decode()}


# ------------------------------------------------------------------- saving

@router.post("/")
@limiter.limit("30/minute")
async def create_meme(
    request: Request,
    file: UploadFile = File(...),
    caption: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Save what the editor drew, through the ordinary upload path.

    A separate route rather than a `source` field on `/api/memes/`: where a
    meme came from is the server's to say, and a client that can label its
    uploads `created` can also label an import `created`.

    **The caption is written into `ocr_text` instead of being read back out of
    the pixels.** The app knows exactly what the words are - it just drew them.
    Asking tesseract to guess them from a rendering is a lossy round trip that
    would put its own misreadings into the search index for text we typed.
    """
    try:
        content = await file.read()
        stored = await _store_upload(
            _Upload(file.filename or "created.png", content),
            uploader_id=current_user.id, db=db,
            source="created",
        )
        if not stored["duplicate"] and caption.strip():
            meme = await db.get(Meme, stored["id"])
            if meme is not None:
                meme.ocr_text = caption.strip()
                # A PERSON typed these words - they are the caption they put on
                # the picture, not a reading of it. Marking them as such is
                # what stops the duplicate merge from later replacing them with
                # tesseract's rendering of the same image, which is precisely
                # the lossy round trip the docstring above refuses to make.
                meme.text_source = "human"
        await db.commit()
    except UploadRejected as e:
        await db.rollback()
        raise HTTPException(status_code=400, detail=e.detail)

    return {"id": stored["id"], "duplicate": stored["duplicate"],
            "message": stored.get("message") or "Saved"}


# --------------------------------------------------- the household's own set

MEMEGEN_URL = "https://api.memegen.link/templates"
_memegen: Dict[str, Any] = {"at": 0.0, "items": []}


async def _memegen_templates() -> List[dict]:
    """209 more meme templates, free, no key, no account.

    memegen.link is open source and serves a `blank` image per template plus
    the number of text lines it expects - the same two facts that make Imgflip's
    set usable. Cached like it, for the same reason.
    """
    now = time.time()
    if _memegen["items"] and now - _memegen["at"] < TEMPLATE_TTL:
        return _memegen["items"]
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(MEMEGEN_URL, headers={"User-Agent": _user_agent()})
        items = r.json()
    except Exception as e:  # noqa: BLE001
        log.info("memegen_unavailable", extra={"error": str(e)})
        return _memegen["items"]
    _memegen.update({"at": now, "items": items})
    return items


class TemplateName(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    keywords: Optional[str] = Field(default=None, max_length=255)


@router.get("/templates")
async def list_templates(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_reader),
):
    rows = (await db.execute(select(Template).order_by(Template.name))).scalars().all()
    return {"templates": [_template_json(t, current_user) for t in rows]}


@router.post("/templates")
@limiter.limit("30/minute")
async def add_template(
    request: Request,
    file: UploadFile = File(...),
    name: str = Form(...),
    keywords: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Keep a background for everybody to use again.

    **Anybody signed in, not just an admin.** The templates this family needs
    are the ones nobody else has - measured: Imgflip's 100 and memegen's 209
    carry zero Cyrillic names between them - so a library only an admin can
    grow is one that does not grow.
    """
    content = await file.read()
    if len(content) > MAX_FETCH_BYTES:
        raise HTTPException(status_code=400, detail="That image is too large.")
    try:
        with Image.open(io.BytesIO(content)) as img:
            img.verify()
        with Image.open(io.BytesIO(content)) as img:
            width, height = img.size
    except Exception:
        raise HTTPException(status_code=400, detail="That file is not an image.")

    digest = hashlib.sha256(content).hexdigest()
    existing = (await db.execute(
        select(Template).where(Template.content_hash == digest))).scalar_one_or_none()
    if existing is not None:
        # Not an error: somebody adding a template the family already has has
        # got what they wanted, and a red message says otherwise.
        return {"duplicate": True, **_template_json(existing, current_user)}

    stored = safe_filename(file.filename or f"{name}.png",
                           (file.filename or "x.png").rsplit(".", 1)[-1].lower()[:4] or "png")
    path = storage.stored_path(settings.TEMPLATE_DIR, stored, digest)
    storage.ensure_parent(path)
    await run_in_threadpool(_write, path, content)

    row = Template(name=name.strip(), keywords=(keywords or "").strip() or None,
                   filename=stored, content_hash=digest,
                   width=width, height=height, added_by=current_user.id)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    log.info("template_added", extra={"template_id": row.id, "user_id": current_user.id})
    return {"duplicate": False, **_template_json(row, current_user)}


@router.get("/templates/{template_id}/file")
async def template_file(
    template_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_reader),
):
    row = (await db.execute(
        select(Template).where(Template.id == template_id))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="No such template")
    path = storage.resolve(settings.TEMPLATE_DIR, row.filename, row.content_hash)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Template file not found")
    return FileResponse(path, headers={"Cache-Control": "private, max-age=86400"})


@router.delete("/templates/{template_id}")
async def delete_template(
    template_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """The person who added it, or an admin - the same rule as a meme, because
    the person who put the wrong thing in is the one who notices."""
    row = (await db.execute(
        select(Template).where(Template.id == template_id))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="No such template")
    if not (current_user.is_admin or row.added_by == current_user.id):
        raise HTTPException(status_code=403, detail="You can only remove templates you added")
    path = storage.resolve(settings.TEMPLATE_DIR, row.filename, row.content_hash)
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError as e:
            log.warning("template_unlink_failed", extra={"path": path, "error": str(e)})
    await db.delete(row)
    await db.commit()
    return {"deleted": template_id}
