"""Contract 1.13 views (hmkit contract/spec.md §13, hmkit#221).

What a native client (HMobile) needs to draw this deployment's items without
code for hmedia: the one kind routing already names (`feed.kind()`: meme,
recipe, painting, photo), with typed fields, the layouts they draw in and
the actions on them.

**The document is built from the profile**, as everything else per deployment
is: one image serves four deployments, so the fields are the universal columns
plus the profile's own (`profiles.Field`), and `map` is offered only where the
profile has the `map` module and a place field to put a pin on.

- **`taken` is a date, not a datetime.** It is the EXIF date where there is one
  (`memes.TAKEN`), and EXIF carries a camera's local time with no zone: calling
  it UTC would move a photo taken at 23:30 to the next day for a reader
  east of Greenwich. `added` is the server's own clock, UTC, so it is a datetime.
- **A place is two fields**, `<key>` the label in the reader's language and
  `<key>_geo` its coordinates, both from the bundled reference (app/places.py).
  It is not in the edit form: a place is a key from that reference, and
  hm-settings/1 has no picker for one; the web view keeps that edit.
- **Scope and rights are the app's own**: `visible_only` and `may_see` for
  reading (hidden-and-not-yours is 404), and the writes call the routes the
  page calls, `edit_meme` and `delete_meme`, so `may_edit` and `may_delete`
  decide and the two cannot disagree. A refused delete is 403.
- **The detail carries `file`**, the original, which no list item names; a
  video has none (hmedia#182). A video's stream waits for a contract type that
  is a path fetched with the token: §13 `uri` is an absolute URL.
- **Random and the month histogram** (1.14, hmkit#229) are the web view's
  Random and scrubber over the whole archive: `order=random` draws like
  `memes/random`, `histogram=month` groups on `TAKEN` like `memes/histogram`,
  and `until=YYYY-MM` is the timeline's window ordered by `TAKEN`, paged by
  offset since `TAKEN` is not insertion order (memes.py `list_memes`).
- **Paging** is by the `taken` date, newest first, ties by id, with an opaque
  keyset `next` (contract 1.46 `list.order`, 6.42.0): a phone upload of an
  old camera roll used to list by when it arrived, newest upload first. The
  cursor carries the row's TAKEN as the raw string SQLite returned and the
  id (memes.py `list_memes` explains why a datetime bound back compares
  wrong), and is prefixed with its direction, so a newest `next` sent with
  `order=oldest` is 400. `until` keeps its newest-first window whatever
  `order` says, and an album keeps its own order and ignores it. A search
  (`q`) is the routing search, `routing.found`, one page of at most 50, in
  its ranking unless a direction or `until` is asked for.
- **Contract 1.16** (hmkit#244, hmobile#67-78, #86): the web's chips are
  field filters, `favorite` everywhere and the text language `lang` where
  the web offers it (the memes profile); they apply to every list, as the
  web's to its timeline, Random and scrubber. `lang` is declared but never
  carried: `text_lang.where` shows a mixed row under both languages, so a
  value on the item could contradict the filter it passed. Search by picture
  is `list.picture`, `similarity.search` as the web's opt-in button, the
  same handful. `date` is the select mode's change date through
  `bulk.set_attrs` (where the deployment has `bulk`), `report` the viewer's
  report, `describe` prepares model text for an editable form (1.17); only
  explicit form submission saves (hmobile#78), `ask` Ask AI's archive half (`ai.pick_from_archive`; the internet
  half stays in the web view), and `theme` the household theme in this
  skin's accent (skins.css).
- **Places** (1.16, hmobile#73): where the deployment draws its map, a
  read-only `place` entity is the web's Places chips, every place something
  the reader sees is at with its count (app/place_index.py), and an item's
  detail names its place as a `ref`, the list's `?place=<id>` filter. Select
  mode's "select all of a day" needs nothing here: the client groups by the
  `date` role, as the web groups by `TAKEN`.
- **Near** (1.41): `?near=<ids>` names which of the asked items are the same
  shot, from search's own vectors, so an asker (HMCrunchy's album draft)
  needs no model of its own. Vectors never leave, as with `classify`.
- **Preview** (1.43): each list item's `preview` is the 1280 px `display`
  rendition, for a client that judges one picture closely (HMCrunchy's
  scoring); a video's is its still, since `view` serves a video whole.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
from datetime import timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
import re

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from starlette.concurrency import run_in_threadpool

from app import feed, media, place_index, places, profiles, recognition, similarity, text_lang
from app import theme as theme_mod
from app.api import collections, routing
from app.api.i18n import DEFAULT_TRANSLATIONS
from app.api.memes import (TAKEN, TAKEN_TEXT, MemeEdit, _attrs_of, delete_meme, edit_meme, may_edit, pin,
                           may_see, visible_only)
from app.api.routing import _person
from app.config import settings
from app.database import get_db
from app.models import Meme, Person, User, meme_person

router = APIRouter()

ITEMS = "api/hm/items"
PLACES = "api/hm/places"
MAP = "api/hm/map"
PEOPLE = "api/hm/people"
LANGS = ("en", "ru", "de")
# profiles.Field.kind -> (item field type, edit form input type)
KINDS = {"line": ("text", "string"), "text": ("text", "string"),
         "number": ("number", "int"), "flag": ("bool", "bool")}


# How each skin's grid tiles on a phone (contract 1.15 `gallery`), from
# frontend/public/styles/skins.css: `square` where the skin crops to
# `--card-media-ratio: 1`, the columns its `--grid-cols-narrow`, first the
# default. A skin that sets neither is the web's own fallback, whole [1, 2]
# (app.js). Kitchen crops to 16/9, which the contract cannot say; whole is the
# nearer of the two. test_views checks this against skins.css so they cannot drift.
GALLERY_DEFAULT = {"tile": "whole", "columns": [1, 2]}
NEAR_MAX = 200      # ids one `near=` asks about (contract 1.41)
NEAR_SAME = 0.95    # cosine at which two pictures are the same shot (HMCrunchy's draft used it too)
# Each skin's --accent, light and dark (skins.css); a skin without its own is
# tokens.css's.
ACCENT_DEFAULT = ("#ff543a", "#ff543a")
ACCENT = {"gallery": ("#7a5c2e", "#c9a35e"), "kitchen": ("#3f6b3a", "#86b87c"),
          "album": ("#2f5d8f", "#6fa3dc")}
GALLERY = {"album": {"tile": "square", "columns": [2, 1, 3, 4, 5]}}


def _t(key: str) -> dict:
    """A UI string in every language the app ships, English always."""
    out = {lang: DEFAULT_TRANSLATIONS.get(lang, {}).get(key) for lang in LANGS}
    out = {k: v for k, v in out.items() if v}
    return out if "en" in out else {"en": key}


def _label(en: str, ru: str, de: str) -> dict:
    """One word for the phones in each of LANGS; a language left out shows as English there."""
    return {"en": en, "ru": ru, "de": de}


def _form_input(key: str, type_: str, labels: dict, *, helps: dict | None = None, **options) -> dict:
    item = {"key": key, "type": type_, "label": labels["en"], "labels": labels, **options}
    if helps:
        item.update(help=helps["en"], helps=helps)
    return item


def _lang_filter(p: profiles.Profile) -> bool:
    """The web offers its language chip on the memes profile only (app.js
    `offersLangFilter`)."""
    return p.key == "memes"


async def theme_doc(db: AsyncSession) -> dict:
    """1.16 `theme`: the household theme where HMC governs it, in this skin's
    accent; auto names no scheme and gives the light accent."""
    light, dark = ACCENT.get(profiles.get(settings.PROFILE).skin, ACCENT_DEFAULT)
    t = theme_mod.governed()
    if t in ("light", "dark"):
        return {"scheme": t, "accent": light if t == "light" else dark}
    return {"accent": light}


def _places(p: profiles.Profile) -> list:
    return [f for f in p.fields if f.kind == "place"]


def document(profile_key: Optional[str] = None, *, text_available: Optional[bool] = None) -> dict:
    """hm-views/1 for one profile; the tests check every profile against hmkit."""
    p = profiles.get(profile_key or settings.PROFILE)
    noun = {lang: n.pl[:1].upper() + n.pl[1:] for lang, n in p.nouns.items() if lang in LANGS}
    fields = [
        {"key": "name", "type": "text", "role": "title", "label": _label("Name", "Название", "Name")},
        {"key": "description", "type": "text", "role": "subtitle",
         "label": _label("Description", "Описание", "Beschreibung")},
        {"key": "picture", "type": "image", "role": "thumb", "label": _label("Picture", "Изображение", "Bild")},
        # List only, no role (contract 1.43 list.preview): the picture at 1280 px, for a client
        # that looks closely. HMCrunchy found no person in 21 of 23 photos scored from the 200 px
        # thumb (2026-11-12). A video's is its still, since `view` serves a video whole.
        {"key": "preview", "type": "image", "label": _label("Preview", "Просмотр", "Vorschau")},
        # Detail only, and no role: the full picture for the detail's hero and
        # zoom (hmedia#182). A video has none; its picture is the still.
        {"key": "file", "type": "image", "label": _label("File", "Файл", "Datei")},
        # Detail only, videos only (hmedia#185, contract 1.14): the stored
        # file, which FileResponse serves with Range, as AVPlayer asks.
        {"key": "stream", "type": "video", "label": _label("Video", "Видео", "Video")},
        # A Live Photo's motion and an edit's original (hmedia#186, app/live.py),
        # detail only; `live` marks the tile.
        {"key": "live", "type": "bool", "label": _label("Live", "Live", "Live")},
        {"key": "motion", "type": "video", "label": _label("Live motion", "Живое фото", "Live-Foto")},
        {"key": "original", "type": "image", "label": _label("Original", "Оригинал", "Original")},
        {"key": "taken", "type": "date", "role": "date", "label": _label("Date", "Дата", "Datum")},
        {"key": "added", "type": "datetime", "label": _label("Added", "Добавлено", "Hinzugefügt")},
        {"key": "favorite", "type": "bool", "label": _label("Favourite", "Избранное", "Favorit")},
        {"key": "video", "type": "bool", "label": _label("Video", "Видео", "Video")},
    ]
    filters = [{"key": "favorite"}]
    if profiles.has_module("collections", p.key):
        # An album opens as the photos in its order (hmedia#233).
        filters.append({"key": "collection", "label": _label("Albums", "Альбомы", "Alben"),
                        "path": collections.COLLECTIONS + "/choices"})
    if _lang_filter(p):
        # Declared, never carried on an item (module docstring).
        fields.append({"key": "lang", "type": "enum", "choices": list(text_lang.CHOICES),
                       "label": _label("Language", "Язык", "Sprache")})
        filters.append({"key": "lang"})
    if p.labels:
        # The Art and Food shelves (6.44.0, app/labels.py), carried on an item
        # and filtered like the language. A client that draws the filter gets
        # the toolbar's buttons; the web's own are in app.js.
        fields.append({"key": "label", "type": "enum", "choices": list(p.labels),
                       "label": _label("Label", "Метка", "Etikett")})
        filters.append({"key": "label"})
    form = [
        _form_input("description", "string", _label("Description", "Описание", "Beschreibung")),
        _form_input("favorite", "bool", _label("Favourite", "Избранное", "Favorit")),
    ]
    show_text = text_available if text_available is not None else profiles.runs("ocr", p.key)
    if show_text:
        fields.append({"key": "text", "type": "text", "label": _label("Text", "Текст", "Text")})
        form.append(_form_input("text", "string", _label("Text", "Текст", "Text"), helps=_label(
            "What is written on it; a correction is kept over the machine's",
            "Текст на изображении. Исправление сохраняется вместо распознанного текста.",
            "Text im Bild. Deine Korrektur ersetzt den automatisch erkannten Text.",
        )))
    if profiles.has_module("people", p.key):
        fields.append({"key": "people", "type": "text", "many": True,
                       "label": _label("People", "Люди", "Personen")})
    if profiles.has_module("faces", p.key):
        # The same people as refs (contract 1.44), so a client opens one person's
        # photos (`?who=<id>`) and an app such as HMCrunchy can tell the same
        # unnamed child in two photos apart from two children. Never a vector.
        fields.append({"key": "who", "type": "ref", "of": feed.PERSON, "many": True,
                       "label": _label("People", "Люди", "Personen")})
        filters.append({"key": "who"})
    geo = False
    for f in p.fields:
        label = _t(f.label_key)
        if f.kind == "place":
            fields.append({"key": f.key, "type": "text", "label": label})
            g = {"key": f"{f.key}_geo", "type": "geo", "label": label}
            if not geo:  # one field per role: the first place is the pin
                g["role"] = "geo"
                geo = True
            fields.append(g)
            if f.key == feed.place_field(p.key):
                # The place entity's item this one is at, detail only (1.16).
                fields.append({"key": "place", "type": "ref", "of": feed.PLACE, "label": label})
                filters.append({"key": "place"})
            continue
        ftype, itype = KINDS.get(f.kind, KINDS["line"])
        fields.append({"key": f.key, "type": ftype, "label": label})
        form.append({"key": f.key, "type": itype, "label": label["en"]})
    # The web's own views (contract 1.15, hmkit#241): its grid, and its map
    # where the deployment draws one. A list and a timeline the web lacks read
    # as another app; Random and the year ruler are list
    # capabilities, not layouts.
    layouts = ["gallery"]
    if geo and profiles.has_module("map", p.key):
        layouts.append("map")
    # The map's pins in one answer (contract 1.61, hmkit#498): a phone paged
    # every photo on each visit to Places to draw them (hmobile#270).
    map_index = {"map": {"path": MAP}} if "map" in layouts else {}
    entities = [{
        "kind": p.kind,
        "title": noun if "en" in noun else {"en": p.label},
        "icon": p.kind,
        # Random and the histogram behind the year ruler only where the web
        # draws them (hmedia#217): HMfoto has neither, so a native client
        # offering them would bring back what the operator removed.
        "list": {"path": ITEMS, "page": "cursor", "search": True,
                 "random": profiles.has_module("random", p.key),
                 "histogram": p.timeline_bar != "compact",
                 "order": True,
                 "filters": filters, "picture": True, "near": True,
                 "preview": "preview"},
        "detail": {"path": ITEMS + "/{id}"},
        "fields": fields,
        "layouts": layouts,
        **map_index,
        "gallery": GALLERY.get(p.skin, GALLERY_DEFAULT),
        "actions": [
            {"id": "edit", "label": _label("Edit", "Изменить", "Bearbeiten"), "method": "PATCH",
             "path": ITEMS + "/{id}", "form": form},
            # Only the person who added it, or an admin (`may_delete`): 403 otherwise.
            {"id": "delete", "label": _label("Delete in HMFoto", "Удалить в HMFoto", "In HMFoto löschen")
             if p.key == "photos" else _label("Delete", "Удалить", "Löschen"), "method": "DELETE",
             "path": ITEMS + "/{id}"},
            *([{"id": "delete_device", "label": _label("Delete in HMFoto and on device",
                                                      "Удалить в HMFoto и на устройстве",
                                                      "In HMFoto und auf dem Gerät löschen"),
                "method": "DELETE", "path": ITEMS + "/{id}?device=true"}]
              if p.key == "photos" else []),
            {"id": "report", "label": _label("Report a problem", "Сообщить о проблеме", "Problem melden"), "method": "POST",
             "path": ITEMS + "/{id}/report",
             "form": [_form_input("body", "string", _label("What is wrong", "Что не так", "Was ist das Problem?"))]},
        ] + ([{"id": "describe", "label": _label("Describe", "Описать", "Beschreiben"), "method": "PATCH",
               "path": ITEMS + "/{id}", "prepare": ITEMS + "/{id}/describe",
               "form": [_form_input("description", "string", _label("Description", "Описание", "Beschreibung"))]}]
             if profiles.has_module("ai", p.key) else []) + ([{"id": "date", "label": _label("Change date", "Изменить дату", "Datum ändern"), "method": "POST",
               "path": ITEMS + "/date", "many": True,
               "form": [_form_input("taken", "date", _label("Date", "Дата", "Datum"))]}]
             if profiles.has_module("bulk", p.key) else [])
           + (collections.photo_actions() if profiles.has_module("collections", p.key) else []),
    }]
    if feed.place_field(p.key):
        entities.append(_place_entity(noun if "en" in noun else {"en": p.label}))
    if profiles.has_module("collections", p.key):
        entities.append(collections.entity(p.kind))
    if profiles.has_module("faces", p.key):
        entities.append(_person_entity(noun if "en" in noun else {"en": p.label}))
    return {"schema": "hm-views/1", "entities": entities, "ask": {"path": "api/hm/ask"}}


def _place_entity(noun: dict) -> dict:
    """The web's Places chips (1.16, hmobile#73, app/place_index.py): every
    place something is at, how many, biggest first; a client opens one as the
    items `?place=<id>`. Read-only and one page, as the chips are one row."""
    return {
        "kind": feed.PLACE,
        "title": _label("Places", "Места", "Orte"),
        "icon": "place",
        "list": {"path": PLACES, "page": "cursor"},
        "detail": {"path": PLACES + "/{id}"},
        "fields": [
            {"key": "name", "type": "text", "role": "title", "label": _label("Place", "Место", "Ort")},
            {"key": "count", "type": "number", "role": "subtitle", "label": noun},
            {"key": "geo", "type": "geo", "role": "geo", "label": _label("Place", "Место", "Ort")},
        ],
        "layouts": ["list"],
    }


def _person_entity(noun: dict) -> dict:
    """The People menu (faces, docs/architecture.md): everybody the photos
    show, a face each, named first; a client opens one as the items
    `?who=<id>`, renames one with `rename`, as the web's name field does,
    and joins two with `merge`, the web's merge question (hmedia#272)."""
    return {
        "kind": feed.PERSON,
        "title": _label("People", "Люди", "Personen"),
        "icon": "people",
        "list": {"path": PEOPLE, "page": "cursor"},
        "detail": {"path": PEOPLE + "/{id}"},
        "fields": [
            {"key": "name", "type": "text", "role": "title", "label": _label("Name", "Имя", "Name")},
            {"key": "count", "type": "number", "role": "subtitle", "label": noun},
            {"key": "face", "type": "image", "role": "thumb", "label": _label("Face", "Лицо", "Gesicht")},
        ],
        "layouts": ["gallery"],
        "gallery": {"tile": "square", "columns": [3, 4]},
        "actions": [{"id": "rename", "label": _label("Name", "Имя", "Name"), "method": "PATCH",
                     "path": PEOPLE + "/{id}",
                     "form": [_form_input("name", "string", _label("Name", "Имя", "Name"))]},
                    {"id": "merge", "label": _label("Same person as", "Тот же человек, что", "Dieselbe Person wie"),
                     "method": "POST", "path": PEOPLE + "/{id}/merge",
                     "form": [_form_input("into", "item", _label("Person", "Человек", "Person"), of=feed.PERSON)]}],
    }


def _added(dt) -> Optional[str]:
    """SQLite hands back the server's UTC clock without a zone; §13 wants one."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


def item(meme: Meme, lang: str = "en", detail: bool = False) -> dict:
    """One Item. `detail` adds what a list never draws (§13: a list item may
    carry only the fields its layouts draw), so a page of 200 does not name
    200 originals."""
    p = profiles.get(settings.PROFILE)
    attrs = _attrs_of(meme)
    taken = meme.file_created_at or meme.uploaded_at
    out = {
        "id": str(meme.id),
        # A recipe or a painting has a title of its own; a meme and a
        # photo have the name the file arrived with (routing's label).
        "name": (str(attrs["title"]).strip() if attrs.get("title") else "") or feed.label(meme),
        "description": meme.description,
        "picture": f"api/memes/{meme.id}/thumbnail?o=1",
        "preview": (f"api/memes/{meme.id}/thumbnail?o=1" if media.is_video(meme)
                    else f"api/memes/{meme.id}/view?size=display"),
        "taken": taken.date().isoformat() if taken else None,
        "added": _added(meme.uploaded_at),
        "favorite": bool(meme.is_favorite),
        "video": media.is_video(meme),
    }
    if meme.label:
        out["label"] = meme.label
    if detail and not media.is_video(meme):
        # The original, not a rendition: the detail is where somebody zooms,
        # and /file answers with the person's own read check.
        out["file"] = f"api/memes/{meme.id}/file"
    elif detail:
        out["stream"] = f"api/memes/{meme.id}/file"
    out["live"] = meme.motion_id is not None
    if detail and meme.motion_id:
        out["motion"] = f"api/memes/{meme.id}/motion"
    if detail and meme.original_id:
        out["original"] = f"api/memes/{meme.id}/original"
    if meme.ocr_text is not None:
        out["text"] = meme.ocr_text
    if profiles.has_module("people", p.key):
        # Named and shown: an unnamed face is nobody to a reader, and a hidden
        # person was hidden so that they stop appearing.
        out["people"] = sorted(x.name for x in meme.people if x.name and not x.is_hidden)
    if profiles.has_module("faces", p.key):
        out["who"] = [feed.person_uri(x.id) for x in sorted(meme.people, key=lambda x: x.id)
                      if not x.is_hidden]
    first_place = next((f.key for f in p.fields if f.kind == "place"), None)
    for f in p.fields:
        v = attrs.get(f.key)
        if f.kind == "place":
            got = places.resolve(str(v), lang) if v else None
            out[f.key] = got["label"] if got else None
            out[f"{f.key}_geo"] = {"lat": got["lat"], "lon": got["lon"]} if got else None
            if got and f.key == first_place:
                out[f"{f.key}_geo"] = pin(meme, attrs, f.key)   # the file's own point (hmedia#276)
            if detail and f.key == feed.place_field():
                out["place"] = feed.place_uri(str(v)) if got else None
        elif f.kind == "flag":
            out[f.key] = bool(v) if v is not None else None
        elif f.kind == "number":
            out[f.key] = v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
        else:
            out[f.key] = str(v) if v not in (None, "") else None
    return out


def _lang(request: Request) -> str:
    al = request.headers.get("accept-language", "")[:2].lower()
    return al if al in LANGS else "en"


def _query():
    return select(Meme).options(selectinload(Meme.people))


async def _one(db: AsyncSession, user: User, item_id: str) -> Meme:
    meme = None
    if item_id.isdigit():
        meme = (await db.execute(_query().where(Meme.id == int(item_id)))).scalar_one_or_none()
    if meme is None or not may_see(meme, user):
        raise HTTPException(404, "no such item")
    return meme


@router.get("/views")
async def views(user: User = Depends(_person), db: AsyncSession = Depends(get_db)):
    from app import ocr_settings
    return {**document(text_available=await ocr_settings.shows_text(db)), "theme": await theme_doc(db)}


MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
SEARCH_MAX = 50


async def _found(db: AsyncSession, user: User, q: str) -> list:
    """The ids a search answers, ranked: one page, so a histogram or an
    `until` over a search covers exactly what the list showed (§13)."""
    return [m.id for m in await routing.found(db, user, q, SEARCH_MAX)]


def _filtered(query, favorite: Optional[str], lang: Optional[str], place: Optional[str] = None,
              label: Optional[str] = None):
    """The 1.16 field filters, on any Meme query (validated by `items`);
    `place` is a key the reader has something at (`_place_seen`)."""
    if place is not None:
        query = query.where(place_index.at(feed.place_field(), place))
    if favorite is not None:
        query = query.where(Meme.is_favorite == True)  # noqa: E712
    if lang is not None:
        query = query.where(text_lang.where(lang))
    if label is not None:
        query = query.where(Meme.label == label)
    return query


async def _by_picture(db: AsyncSession, user: User, q: str, lang: str, n: int) -> dict:
    """`match=picture` (1.16): the web's opt-in search by picture, the same
    handful (`similarity.MAX_PICTURE_HITS`, search.py `_by_picture`)."""
    if not q or not recognition.available():
        return {"items": [], "next": None}
    ids = [mid for mid, _ in await similarity.search(db, q, limit=min(n, similarity.MAX_PICTURE_HITS))]
    got = {m.id: m for m in (await db.execute(visible_only(_query().where(Meme.id.in_(ids)), user)))
           .scalars().unique()}
    return {"items": [item(got[i], lang) for i in ids if i in got], "next": None}


async def _near(db: AsyncSession, user: User, near: str) -> dict:
    """`near=<ids>` (contract 1.41): which of the asked items are the same
    shot, from the vectors search already holds (`similarity.vectors`). The
    vectors never leave; a group is the asked ids joined by cosine >=
    `NEAR_SAME`, transitively. An id the reader may not see is in neither
    `groups` nor `missing`, so the answer says nothing about it."""
    raw = near.split(",")
    if not 1 <= len(raw) <= NEAR_MAX or "" in raw:
        raise HTTPException(400, f"near: 1 to {NEAR_MAX} ids, comma separated")
    asked = list(dict.fromkeys(int(i) for i in raw if i.isdigit()))
    seen = set((await db.execute(visible_only(select(Meme.id).where(Meme.id.in_(asked)), user))).scalars())
    asked = [i for i in asked if i in seen]
    model, matrix, ids = await similarity.vectors(db) if recognition.available() else (None, None, [])
    row = {mid: n for n, mid in enumerate(ids)}
    have = [i for i in asked if i in row]
    missing = [str(i) for i in asked if i not in row]
    if not model or not have:
        return {"model": model or None, "groups": [], "missing": missing}
    sub = matrix[[row[i] for i in have]]
    same = (sub @ sub.T) >= NEAR_SAME   # unit rows: a dot product is the cosine
    root = list(range(len(have)))
    def find(a):
        while root[a] != a:
            root[a] = root[root[a]]
            a = root[a]
        return a
    for a in range(len(have)):
        for b in range(a + 1, len(have)):
            if same[a, b]:
                root[find(b)] = find(a)
    groups: dict = {}
    for a, mid in enumerate(have):
        groups.setdefault(find(a), []).append(str(mid))
    return {"model": model, "groups": [g for g in groups.values() if len(g) > 1], "missing": missing}


ORDERS = ("random", "oldest", "newest")


# The `next` of the date list. Opaque to a client; the prefix says which way it
# walks, because a cursor is a position in ONE ordering and the same position
# read in the other would skip or repeat rows - so a `newest` cursor sent with
# `order=oldest` is refused rather than served wrongly (contract 1.46).
def _encode_after(tag: str, taken: Optional[str], item_id: int) -> str:
    raw = f"{tag}1:{json.dumps([taken, item_id])}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_after(after: str, tag: str) -> tuple:
    try:
        raw = base64.urlsafe_b64decode(after + "=" * (-len(after) % 4)).decode()
        if not raw.startswith(f"{tag}1:"):
            raise ValueError("other order")
        taken, item_id = json.loads(raw[3:])
        if not isinstance(taken, str) or not isinstance(item_id, int):
            raise ValueError("shape")
        return taken, item_id
    except Exception:
        raise HTTPException(400, "malformed after")


@router.get("/items")
async def items(request: Request, after: Optional[str] = None, limit: str = "50", q: str = "",
                order: Optional[str] = None, histogram: Optional[str] = None,
                until: Optional[str] = None, match: Optional[str] = None,
                favorite: Optional[str] = None, lang: Optional[str] = None,
                place: Optional[str] = None, collection: Optional[str] = None,
                near: Optional[str] = None, who: Optional[str] = None,
                label: Optional[str] = None,
                user: User = Depends(_person), db: AsyncSession = Depends(get_db)):
    if near is not None:
        return await _near(db, user, near)
    if order is not None and order not in ORDERS:
        raise HTTPException(400, "order: " + ", ".join(ORDERS))
    if not limit.isdigit():
        raise HTTPException(400, "malformed limit")
    if histogram is not None and histogram != "month":
        raise HTTPException(400, "histogram=month")
    if until is not None and not MONTH.match(until):
        raise HTTPException(400, "until=YYYY-MM")
    if match is not None and match != "picture":
        raise HTTPException(400, "match=picture")
    if favorite is not None and favorite != "true":
        raise HTTPException(400, "favorite=true")
    if lang is not None and (not _lang_filter(profiles.get(settings.PROFILE)) or lang not in text_lang.CHOICES):
        raise HTTPException(400, "lang: " + " or ".join(text_lang.CHOICES))
    if label is not None and label not in profiles.labels():
        raise HTTPException(400, "label: " + " or ".join(profiles.labels() or ("none",)))
    if place is not None:
        if not feed.place_field():
            raise HTTPException(400, "no place filter here")
        place = await _place_seen(db, user, place)
    if who is not None:
        who = await _person_seen(db, who)
    members = await collections.member_ids(db, collection) if collection is not None else None
    n = max(1, min(int(limit), 200))
    reader = _lang(request)
    q = q.strip()
    if match is not None:
        return await _by_picture(db, user, q, reader, n)
    def base(query):
        query = _filtered(visible_only(query, user), favorite, lang, place, label)
        if who is not None:
            query = query.where(Meme.id.in_(
                select(meme_person.c.meme_id).where(meme_person.c.person_id == who)))
        return query if members is None else query.where(Meme.id.in_(members))
    if order == "random":
        rows = (await db.execute(base(_query())
                                 .order_by(func.random()).limit(n))).scalars().unique()
        return {"items": [item(m, reader) for m in rows], "next": None}
    if histogram is not None:
        k = func.strftime("%Y-%m", TAKEN).label("k")
        query = base(select(k, func.count(Meme.id)))
        if q:
            query = query.where(Meme.id.in_(await _found(db, user, q)))
        rows = (await db.execute(query.group_by("k").order_by(k.desc()))).all()
        return {"buckets": [{"key": key, "count": c} for key, c in rows if key]}
    # A SEARCH ranks, so by default there is no date to walk on from: one page
    # in its ranking, as before. A direction or an `until` asks for the date
    # order, which the keyset below serves over the found ids. An album takes
    # this branch too and ignores `order`: it is shown in its own order.
    if q and until is None and (order is None or members is not None):
        ids = (await _found(db, user, q))[:n]
        got = {m.id: m for m in (await db.execute(base(_query()).where(Meme.id.in_(ids)))).scalars()}
        return {"items": [item(got[i], reader) for i in ids if i in got], "next": None}
    if members is not None and until is None:
        # An album reads in its own order; `after` is an offset into it.
        if after is not None and not after.isdigit():
            raise HTTPException(400, "malformed after")
        got = {m.id: m for m in (await db.execute(base(_query()))).scalars().unique()}
        shown = [got[i] for i in members if i in got]
        start = int(after or 0)
        page = shown[start:start + n]
        return {"items": [item(m, reader) for m in page],
                "next": str(start + n) if start + n < len(shown) else None}

    # THE DATE LIST: TAKEN, ties by id, a keyset in either direction.
    # `until` keeps its newest-first window (contract 1.46), so it overrides
    # `oldest`: a scrubber restarting at a month wants what is in or before it,
    # beginning with the month itself.
    tag = "o" if order == "oldest" and until is None else "n"
    query = base(select(Meme, TAKEN_TEXT.label("taken_text")).options(selectinload(Meme.people)))
    if until is not None:
        # INCLUSIVE of the whole month, as the timeline's window: `~` sorts
        # after every digit and dash (memes.py `list_memes`).
        query = query.where(TAKEN <= until + "~")
    if q:
        query = query.where(Meme.id.in_(await _found(db, user, q)))
    if after is not None:
        t, last = _decode_after(after, tag)
        query = query.where(or_(TAKEN_TEXT < t, (TAKEN_TEXT == t) & (Meme.id < last))
                            if tag == "n" else
                            or_(TAKEN_TEXT > t, (TAKEN_TEXT == t) & (Meme.id > last)))
    query = query.order_by(TAKEN.desc(), Meme.id.desc()) if tag == "n" \
        else query.order_by(TAKEN.asc(), Meme.id.asc())
    got = list((await db.execute(query.limit(n + 1))).unique().all())
    more = len(got) > n
    got = got[:n]
    return {"items": [item(row[0], reader) for row in got],
            "next": _encode_after(tag, got[-1][1], got[-1][0].id) if more else None}


async def _place_seen(db: AsyncSession, user: User, id_: str) -> str:
    """The key of a place this reader has something at; 404 otherwise (§13:
    a ref id the person cannot see)."""
    key = feed.place_key(id_)
    if not (await place_index.seen(db, user, key))[key] or not places.resolve(key):
        raise HTTPException(404, "no such place")
    return key


async def _person_seen(db: AsyncSession, id_: str) -> int:
    """A person of this deployment's People menu; 404 otherwise (§13)."""
    if not profiles.has_module("faces", settings.PROFILE):
        raise HTTPException(400, "no people filter here")
    got = await db.get(Person, int(id_)) if id_.isdigit() else None
    if got is None or got.is_hidden:
        raise HTTPException(404, "no such person")
    return got.id


def _person_item(row: dict) -> dict:
    return {"id": str(row["id"]), "name": row["name"], "count": row["photo_count"],
            "face": f"api/faces/{row['cover_face_id']}/crop" if row["cover_face_id"] else None}


@router.get("/people")
async def people_list(user: User = Depends(_person), db: AsyncSession = Depends(get_db)):
    """The People menu, one page, in the web's order (`api/faces.people`)."""
    if not profiles.has_module("faces", settings.PROFILE):
        raise HTTPException(404, "no people here")
    from app.api import faces as faces_api
    menu = await faces_api.people(hidden=False, current_user=user, db=db)
    return {"items": [_person_item(r) for r in menu["people"]], "next": None}


@router.get("/people/{person_id}")
async def person_one(person_id: str, user: User = Depends(_person),
                     db: AsyncSession = Depends(get_db)):
    pid = await _person_seen(db, person_id)
    from app.api import faces as faces_api
    menu = await faces_api.people(hidden=False, current_user=user, db=db)
    row = next((r for r in menu["people"] if r["id"] == pid), None)
    if row is None:
        raise HTTPException(404, "no such person")
    return _person_item(row)


@router.patch("/people/{person_id}")
async def person_rename(request: Request, person_id: str, user: User = Depends(_person),
                        db: AsyncSession = Depends(get_db)):
    pid = await _person_seen(db, person_id)
    body = await _json_object(request)
    name = body.get("name")
    if not isinstance(name, str) or len(name) > 120:
        raise HTTPException(400, "name: a string of at most 120")
    p = await db.get(Person, pid)
    p.name = name.strip()
    await db.commit()
    return await person_one(person_id, user, db)


@router.post("/people/{person_id}/merge")
async def person_merge(request: Request, person_id: str, user: User = Depends(_person),
                       db: AsyncSession = Depends(get_db)):
    """The web's merge (`api/faces.merge`): every face of `{id}` moves to
    `into`, `{id}` is gone, and the answer is `into`. 400 for itself or a
    person this menu does not show, so a client keeps its form open."""
    pid = await _person_seen(db, person_id)
    into = str((await _json_object(request)).get("into", ""))
    if into == str(pid):
        raise HTTPException(400, "into: another person")
    try:
        dst = await _person_seen(db, into)
    except HTTPException:
        raise HTTPException(400, "into: no such person")
    from app.api import faces as faces_api
    await faces_api.merge(pid, faces_api.MergeIn(into=dst), current_user=user, db=db)
    try:
        return await person_one(str(dst), user, db)
    except HTTPException:
        return Response(status_code=204)


@router.get("/map")
async def map_index(request: Request, user: User = Depends(_person),
                    db: AsyncSession = Depends(get_db)):
    """Contract 1.61 `map`: every item this reader may see that has a pin,
    `{id, geo, date, thumb}`, as `item` would draw it. The ETag is a hash of
    the answer, so a move, a date, a hide or a share changes it and nothing
    else does; If-None-Match then answers 304 and the phone keeps its copy."""
    p = profiles.get(settings.PROFILE)
    doc = document()
    if "map" not in doc["entities"][0]:
        raise HTTPException(404, "no map here")
    key = _places(p)[0].key   # the first place is the pin (`document`)
    rows = []
    # The columns a pin needs, not the items: an archive's rows as objects are most of the time.
    memes = (await db.execute(visible_only(select(
        Meme.id, Meme.attrs, Meme.gps_lat, Meme.gps_lon, Meme.gps_place, Meme.place_by_hand,
        Meme.file_created_at, Meme.uploaded_at), user).order_by(Meme.id))).all()

    def build() -> tuple[bytes, str]:
        for meme in memes:
            at = pin(meme, _attrs_of(meme), key)   # the file's own point, else the place's
            if at is None:
                continue
            row = {"id": str(meme.id), "geo": at, "thumb": f"api/memes/{meme.id}/thumbnail?o=1"}
            taken = meme.file_created_at or meme.uploaded_at
            if taken:
                row["date"] = taken.date().isoformat()
            rows.append(row)
        body = json.dumps({"items": rows}, separators=(",", ":")).encode()
        return body, '"' + hashlib.sha256(body).hexdigest()[:32] + '"'

    body, tag = await run_in_threadpool(build)
    asked = request.headers.get("if-none-match", "")
    if tag in [t.strip().removeprefix("W/") for t in asked.split(",")]:
        return Response(status_code=304, headers={"ETag": tag})
    headers = {"ETag": tag, "Vary": "Accept-Encoding"}
    if "gzip" in request.headers.get("accept-encoding", ""):
        # Two megabytes for twenty thousand pins, a tenth of it packed. The tag names the content, so
        # it is a weak one here (RFC 9110 §8.8.3.3).
        body = await run_in_threadpool(gzip.compress, body, 5)
        headers |= {"ETag": "W/" + tag, "Content-Encoding": "gzip"}
    return Response(body, media_type="application/json", headers=headers)


@router.get("/places")
async def place_list(request: Request, user: User = Depends(_person),
                     db: AsyncSession = Depends(get_db)):
    """Every place, biggest first, one page (`_place_entity`)."""
    if not feed.place_field():
        raise HTTPException(404, "no places here")
    reader = _lang(request)
    got = [place_index.item(k, c, reader) for k, c in (await place_index.seen(db, user)).items()]
    got = sorted((g for g in got if g), key=lambda g: (-g["count"], g["name"]))
    return {"items": got, "next": None}


@router.get("/places/{place_id}")
async def place_one(request: Request, place_id: str, user: User = Depends(_person),
                    db: AsyncSession = Depends(get_db)):
    if not feed.place_field():
        raise HTTPException(404, "no places here")
    key = await _place_seen(db, user, place_id)
    return place_index.item(key, (await place_index.seen(db, user, key))[key], _lang(request))


@router.get("/items/{item_id}")
async def one(request: Request, item_id: str, user: User = Depends(_person),
              db: AsyncSession = Depends(get_db)):
    return item(await _one(db, user, item_id), _lang(request), detail=True)


@router.patch("/items/{item_id}")
async def edit(request: Request, item_id: str, user: User = Depends(_person),
               db: AsyncSession = Depends(get_db)):
    """The form's keys only, answered with the fresh item (§13), with §16's
    If-Match and the ETag of the rev it took (app/api/carried.py)."""
    from app.api import carried
    if (no := await carried.gone(db, request, item_id)) is not None:
        return no
    meme = await _one(db, user, item_id)
    if (no := await carried.stale(db, request, meme, item(meme, _lang(request), detail=True))) is not None:
        return no
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "a JSON object expected")
    from app import ocr_settings
    form = {x["key"]: x["type"] for x in document(
        text_available=await ocr_settings.shows_text(db))["entities"][0]["actions"][0]["form"]}
    if not isinstance(body, dict) or not body or set(body) - set(form):
        raise HTTPException(400, "only " + ", ".join(sorted(form)))
    want = {"string": str, "bool": bool, "int": int}
    own = ("description", "favorite", "text")
    for k, v in body.items():
        t = want[form[k]]
        # null clears a profile field (attrs.coerce: empty means cleared); ""
        # clears a text. The three columns take their own type only.
        if v is None and k not in own:
            continue
        if not isinstance(v, t) or (t is int and isinstance(v, bool)):
            raise HTTPException(400, f"{k}: a {form[k]}")
    attrs = {k: ("" if v is None else v) for k, v in body.items() if k not in own}
    try:
        payload = MemeEdit(description=body.get("description"), is_favorite=body.get("favorite"),
                           ocr_text=body.get("text"), attrs=attrs or None)
    except ValueError as e:
        raise HTTPException(400, str(e).splitlines()[0])
    await edit_meme(meme.id, payload, db, user)
    # Re-read over the identity map; never expire_all, which expires `user`
    # too and makes its next attribute an IO under an async session.
    fresh = (await db.execute(_query().where(Meme.id == meme.id)
                              .execution_options(populate_existing=True))).scalar_one()
    return JSONResponse(item(fresh, _lang(request), detail=True),
                        headers={"ETag": f'"{await carried.rev(db, meme.id)}"'})


@router.delete("/items/{item_id}")
async def delete(request: Request, item_id: str, user: User = Depends(_person),
                 db: AsyncSession = Depends(get_db), device: bool = False):
    from app.api import carried
    if (no := await carried.gone(db, request, item_id)) is not None:
        return no
    meme = await _one(db, user, item_id)
    if (no := await carried.stale(db, request, meme, item(meme, _lang(request), detail=True))) is not None:
        return no
    await delete_meme(meme.id, db, user, device=device)
    await db.commit()
    return Response(status_code=204, headers={"ETag": f'"{await carried.rev(db, meme.id)}"'})


async def _json_object(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "a JSON object expected")
    if not isinstance(body, dict):
        raise HTTPException(400, "a JSON object expected")
    return body


@router.post("/items/date")
async def change_date(request: Request, user: User = Depends(_person), db: AsyncSession = Depends(get_db)):
    """The `date` many action (1.16): the select mode's change date, through
    `bulk.set_attrs`, so `may_edit` per item and the bulk module decide. Every
    id is checked first: one the reader cannot see is 404 and nothing moves."""
    from app.api.bulk import BulkAttrs, set_attrs
    if not profiles.has_module("bulk"):
        raise HTTPException(404, "not found")
    body = await _json_object(request)
    ids, taken = body.get("ids"), body.get("taken")
    if set(body) != {"ids", "taken"} or not isinstance(ids, list) or not ids \
            or not all(isinstance(i, str) and i.isdigit() for i in ids) or not isinstance(taken, str):
        raise HTTPException(400, "ids (item ids) and taken (YYYY-MM-DD)")
    rows = [await _one(db, user, i) for i in ids]
    try:
        await set_attrs(BulkAttrs(ids=[m.id for m in rows], when=taken), current_user=user, db=db)
    except ValueError as e:
        raise HTTPException(400, str(e).splitlines()[0])
    fresh = (await db.execute(_query().where(Meme.id.in_([m.id for m in rows]))
                              .execution_options(populate_existing=True))).scalars().unique()
    by_id = {m.id: m for m in fresh}
    return {"items": [item(by_id[m.id], _lang(request), detail=True) for m in rows]}


@router.post("/items/{item_id}/report")
async def report(request: Request, item_id: str, user: User = Depends(_person),
                 db: AsyncSession = Depends(get_db)):
    """The viewer's Report a problem (1.16 item action): `memes.report_meme`,
    its rate limit and its `may_see`; the item back, unchanged."""
    from app.api.memes import ReportCreate, report_meme
    meme = await _one(db, user, item_id)
    body = await _json_object(request)
    if set(body) != {"body"} or not isinstance(body["body"], str) or not body["body"].strip():
        raise HTTPException(400, "body: what is wrong")
    try:
        payload = ReportCreate(body=body["body"])
    except ValueError as e:
        raise HTTPException(400, str(e).splitlines()[0])
    await report_meme(request=request, meme_id=meme.id, payload=payload, db=db, current_user=user)
    return item(await _one(db, user, item_id), _lang(request), detail=True)


# Why describe refused, in the reader's language: `ai.describe_item`'s reasons.
NO_DESCRIPTION = {
    "off": ("AI is switched off in Administration.", "ИИ выключен в Администрировании.",
                     "Die KI ist im Admin-Bereich ausgeschaltet."),
    "unconfigured": ("No AI provider is configured.", "Провайдер ИИ не настроен.",
                     "Es ist kein KI-Anbieter eingerichtet."),
    "no_thumbnail": ("The picture has no thumbnail yet; try again later.",
                     "У изображения ещё нет миниатюры; попробуйте позже.",
                     "Das Bild hat noch kein Vorschaubild; versuch es später erneut."),
    "too_large": ("The thumbnail is too large to send.", "Миниатюра слишком велика для отправки.",
                     "Das Vorschaubild ist zu groß zum Senden."),
    "unreachable": ("The AI model could not be reached.", "Модель ИИ недоступна.",
                     "Das KI-Modell war nicht erreichbar."),
    "empty": ("The AI model gave no description.", "Модель ИИ не дала описания.",
                     "Das KI-Modell gab keine Beschreibung."),
}


@router.post("/items/{item_id}/describe")
async def describe(request: Request, item_id: str, user: User = Depends(_person),
                   db: AsyncSession = Depends(get_db)):
    """Prepare a description proposal without writing content (contract §13).

    Existing human text stays in the input, including edits made while the
    model was answering. Only the ordinary PATCH after explicit submission
    saves. Cached clients calling the old no-form action cannot cause a write.
    """
    from app.api import ai
    meme = await _one(db, user, item_id)
    if not may_edit(meme, user):
        raise HTTPException(403, "not yours to edit")
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "an empty JSON object expected")
    if body != {}:
        raise HTTPException(400, "an empty JSON object expected")
    lang = _lang(request)
    got = await ai.describe_item(request=request, meme_id=meme.id, lang=lang,
                                 current_user=user, db=db)
    if got["source"] != "model" or not got.get("text", "").strip():
        msg = NO_DESCRIPTION.get(got["reason"], NO_DESCRIPTION["empty"])
        raise HTTPException(503, msg[LANGS.index(lang)])
    # Refresh visibility, edit rights and text after the slow model call. No
    # response may hide a concurrent person's description behind the proposal.
    fresh = (await db.execute(_query().where(Meme.id == meme.id)
                              .execution_options(populate_existing=True))).scalar_one_or_none()
    if fresh is None or not may_see(fresh, user):
        raise HTTPException(404, "no such item")
    if not may_edit(fresh, user):
        raise HTTPException(403, "not yours to edit")
    current = fresh.description or ""
    return {"values": {"description": current if current.strip() else got["text"]},
            "proposals": {"description": got["text"]}}



@router.post("/ask")
async def ask(request: Request, user: User = Depends(_person), db: AsyncSession = Depends(get_db)):
    """1.16 `ask`: Ask AI's archive half (`ai.pick_from_archive`, the reader's
    own scope). The model's pick is a ref; no pick is an answer saying why.
    503 when the model cannot be reached, which the web shows the same way."""
    from app.api.ai import SOURCE_OWN_DB, pick_from_archive
    body = await _json_object(request)
    q = body.get("q")
    if not isinstance(q, str) or not q.strip() or len(q) > 1000:
        raise HTTPException(400, "q: a question")
    lang = body.get("lang") if body.get("lang") in LANGS else "en"
    try:
        got = await pick_from_archive(db, user, q.strip())
    except HTTPException as e:
        if e.status_code == 404:   # an empty archive
            return {"answer": _label("There is nothing here yet.", "Пока здесь ничего нет.",
                                     "Hier ist noch nichts.")[lang], "refs": []}
        raise
    if got.get("source") != SOURCE_OWN_DB or not got.get("meme"):
        why = got.get("ai_response") or ""
        if why.startswith("The AI could not answer"):
            raise HTTPException(503, why)
        return {"answer": why or _label("Nothing matched.", "Ничего не нашлось.", "Nichts gefunden.")[lang], "refs": []}
    from app import mount
    return {"answer": _label("From the archive:", "Из архива:", "Aus dem Archiv:")[lang],
            "refs": [f"hm://{mount.APP_ID}/{feed.kind()}/{got['meme']['id']}"]}
