from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import Select, or_, select, text

from app.database import get_db
from app.logging import get_logger
from app.models import Meme
from app import text_lang
from app.api.auth import get_reader
from app import media, recognition, similarity
from app.api.memes import TAKEN, check_label_filter, may_delete, visible_only

router = APIRouter()
log = get_logger("hmedia.search")


def _serialise(meme: Meme, user=None, match: str = "text") -> Dict[str, Any]:
    ocr = meme.ocr_text
    return {
        "id": meme.id,
        "filename": meme.filename,
        "original_filename": meme.original_filename,
        "file_size": meme.file_size,
        "mime_type": meme.mime_type,
        # Which picture the thumbnail and views show: their URLs carry it, being immutable (hmedia#289).
        "corrected": meme.corrected_hash[:12] if meme.corrected_hash else None,
        "width": meme.width,
        "height": meme.height,
        "ocr_text": (ocr[:100] + "...") if ocr and len(ocr) > 100 else ocr,
        "description": meme.description,
        "file_created_at": meme.file_created_at.isoformat() if meme.file_created_at else None,
        "uploaded_at": meme.uploaded_at.isoformat(),
        "uploader_id": meme.uploader_id,
        "is_hidden": bool(meme.is_hidden),
        # A result may be a video, and the card has to know before it draws.
        "is_video": media.is_video(meme),
        "motion_id": meme.motion_id,  # the LIVE mark (app/live.py)
        "original_id": meme.original_id,
        "is_favorite": bool(meme.is_favorite),
        "label": meme.label,
        "can_delete": bool(user is not None and may_delete(meme, user)),
        # What matched: the words on the meme, or the picture itself. The
        # reader is told which - an answer from a model and an answer from an
        # index are different kinds of answer, and this app already labels the
        # AI's ("From the internet").
        "match": match,
    }


def _with_filters(query: Select, favorite: Optional[bool] = None,
                  since: Optional[str] = None,
                  until: Optional[str] = None,
                  lang: Optional[str] = None,
                  label: Optional[str] = None) -> Select:
    """Apply the filters that narrow a search.

    Two, since the scrubber's window became a real one in 5.6.2. It is a
    function rather than a line at each call site: there are four paths
    through this module - FTS, the LIKE fallback, the no-rows branch and the
    picture search - and the bug this was written for was a filter applied on
    one of them and silently ignored on the others, which is not a bug a
    reader can see. It returns the same rows wherever it is called or the
    search answers a different question depending on which index was
    available.
    """
    # The heart, so a filter chosen in the timeline bar survives typing into
    # the search box beside it - the two go through different routes and a
    # filter that silently drops on the way is worse than one that is absent.
    if favorite is not None:
        query = query.where(Meme.is_favorite == favorite)
    # The Art and Food buttons (6.44.0), for the same reason as the heart.
    if label:
        query = query.where(Meme.label == label)
    # The RU/EN button (hmedia#132), for the same reason as the heart.
    if text_lang.where(lang) is not None:
        query = query.where(text_lang.where(lang))

    # THE SCRUBBER'S WINDOW, for exactly the same reason, and it became load
    # bearing when the window gained a bottom (`jumpTo`, #99). While a year
    # stop only set `until`, a search that ignored it merely showed some older
    # items too. Now the timeline says "Showing 2026" in a chip above the
    # grid, so a search that dropped the window would leave that chip making a
    # claim about the rows on screen that is not true.
    #
    # Compared as TEXT against the ISO column, the way `/api/memes/` already
    # does it, and `until + "~"` is what makes a bare `2026` or `2026-09`
    # inclusive of its own last day: `~` sorts after every digit and every
    # dash, so one expression covers a year, a month and a day.
    if since:
        query = query.where(TAKEN >= since)
    if until:
        query = query.where(TAKEN <= until + "~")
    return query


def _hydrate(meme_ids: List[int]) -> Select:
    return select(Meme).where(Meme.id.in_(meme_ids))


def _like_query(q: str, skip: int, limit: int,
                favorite: Optional[bool] = None,
                since: Optional[str] = None,
                until: Optional[str] = None,
                lang: Optional[str] = None,
                label: Optional[str] = None) -> Select:
    """The substring fallback, defined once.

    This block used to be copy-pasted verbatim three times in this function -
    in the no-FTS-rows branch and in the except handler as well as here - so a
    change to search behaviour had to be made in triplicate to take effect.
    """
    pattern = q.replace("*", "%")
    if pattern == q:
        pattern = f"%{q}%"

    query = (
        select(Meme)
        .where(or_(
            Meme.ocr_text.ilike(pattern),
            # ...and the description, for the same reason the profile's fields
            # are here: a fallback that cannot find what the index finds is a
            # search whose results depend on whether FTS5 was compiled in.
            Meme.description.ilike(pattern),
            # THE PROFILE'S FIELDS, on this path too. They are in the FTS
            # index, and a fallback that cannot find what the index finds is a
            # search whose results depend on whether FTS5 happened to be
            # compiled in - which is a difference nobody can see and nobody
            # can debug. Matching the raw JSON is coarse (it can match a key
            # name) and this path is already the coarse one: it exists for
            # fragments in the middle of words.
            Meme.attrs.ilike(pattern),
        ))
    )
    return (
        _with_filters(query, favorite, since, until, lang, label)
        .group_by(Meme.id)
        .order_by(TAKEN.desc(), Meme.id.desc())
        .offset(skip)
        .limit(limit)
    )


def _fts_expression(q: str) -> str:
    """Turn free text into an FTS5 MATCH expression.

    The previous version did `q.replace('*', '*')` - a no-op described in a
    comment as converting wildcards - and passed the raw string to MATCH, so any
    input containing FTS5 syntax (a bare `-`, an unbalanced quote, AND/OR/NOT,
    a colon) raised OperationalError. That was caught by a bare `except` and
    quietly demoted to a substring scan, which is why FTS5 appeared to work.

    Each word becomes a quoted prefix term, which is what a search box means.
    """
    words = [w.strip('"').replace('"', '') for w in q.split()]
    words = [w for w in words if w]
    if not words:
        return '""'
    return " ".join(f'"{w}"*' for w in words)


@router.get("/", response_model=List[dict])
async def search_memes(
    q: str = Query(..., min_length=1, max_length=200, description="Search query"),
    favorite: Optional[bool] = Query(None, description="Only what the channel or a person liked"),
    lang: Optional[str] = Query(None, pattern="^(ru|en)$", description="Words in Russian or English; none = all"),
    label: Optional[str] = Query(None, max_length=16, description="Only items with this label (art, food)"),
    # PICTURE SEARCH IS OPT-IN (2.8.0). It used to be appended to every search
    # automatically, which meant a query that means nothing still came back
    # with a handful of memes - see `_by_picture` for why no threshold can fix
    # that, measured twice.
    pictures: bool = Query(False, description="Also search by what the picture looks like"),
    # THE SAME WINDOW `/api/memes/` TAKES, named the same way. A bare year
    # (`2026`), a month (`2026-09`) or a day - the bound is a prefix and the
    # comparison is textual, so one parameter covers all three.
    since: Optional[str] = Query(None, max_length=10),
    until: Optional[str] = Query(None, max_length=10),
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_reader),
):
    """Search over the words on an item, what it is said to be, and its fields.

    FTS5 when it is available, substring matching when it is not. It does NOT
    fall back merely because FTS5 returned nothing: an empty result is an
    answer, and re-running the query as a LIKE scan meant page 2 of an FTS
    search could return an entirely different result set from page 1.
    """
    label = check_label_filter(label)
    try:
        rows = await db.execute(
            text(
                # NEWEST FIRST, by the date the timeline shows (TAKEN: when it
                # was taken, else when it came in), the id breaking ties so
                # pages never overlap. It was bm25 rank, which read as no order
                # at all in a list of photos (operator, hmtree#94).
                "SELECT f.meme_id FROM memes_fts f JOIN memes m ON m.id = f.meme_id "
                "WHERE memes_fts MATCH :query "
                "ORDER BY COALESCE(m.file_created_at, m.uploaded_at) DESC, m.id DESC "
                "LIMIT :limit OFFSET :skip"
            ),
            {"query": _fts_expression(q), "limit": limit, "skip": skip},
        )
        meme_ids = [row[0] for row in rows.fetchall()]
    except Exception as e:
        log.info("fts_search_unavailable", extra={"error": str(e)})
        result = await db.execute(visible_only(
            _like_query(q, skip, limit, favorite, since, until, lang, label), current_user))
        out = [_serialise(m, current_user) for m in result.scalars().unique().all()]
        if not pictures:
            return out
        return out + await _by_picture(db, q, current_user, limit,
                                       exclude={m["id"] for m in out},
                                       favorite=favorite,
                                       since=since, until=until, lang=lang, label=label)

    if not meme_ids:
        # No words matched. The picture still might - and this is the case the
        # feature exists for, since a meme's subject is rarely written on it.
        return await _by_picture(db, q, current_user, limit, exclude=set(),
                                 favorite=favorite, since=since, until=until, lang=lang, label=label)

    # visible_only on the word paths too: a hidden item is out of the archive
    # for everyone but an admin (memes.may_see), and only the picture path
    # applied it, so its words and id reached any reader through search.
    result = await db.execute(visible_only(
        _with_filters(_hydrate(meme_ids), favorite, since, until, lang, label), current_user))
    by_id = {m.id: m for m in result.scalars().unique().all()}
    # Keep the order the FTS query returned: newest first.
    out = [_serialise(by_id[mid], current_user) for mid in meme_ids if mid in by_id]
    return out + await _by_picture(db, q, current_user, limit,
                                   exclude={m["id"] for m in out},
                                   favorite=favorite, since=since, until=until, lang=lang, label=label)


async def _by_picture(db: AsyncSession, q: str, user, limit: int, exclude: set,
                      favorite=None, since=None, until=None, lang=None, label=None) -> List[dict]:
    """What the words did not find, the picture might.

    APPENDED, never blended into the ranking. The two scores are not
    comparable - bm25 is a text relevance and CLIP a cosine - and interleaving
    them would be arithmetic on units that do not share a scale. Text first
    because it is exact: a meme whose OCR literally says "cat" is a better
    answer than one that merely looks like a cat, and the reader can tell which
    is which because each result says how it matched.
    """
    if not recognition.available():
        return []
    # A HANDFUL, not `limit`. The model cannot tell a meaningless query from a
    # real one (the measurements are in similarity.search), so the protection
    # is quantity and labelling rather than a threshold: six labelled guesses
    # read as guesses, forty read as the library coming back in a new order.
    hits = await similarity.search(db, q, limit=similarity.MAX_PICTURE_HITS)
    ids = [mid for mid, _ in hits if mid not in exclude]
    if not ids:
        return []

    rows = (await db.execute(
        visible_only(_with_filters(_hydrate(ids), favorite, since, until, lang, label), user)
    )).scalars().unique().all()
    by_id = {m.id: m for m in rows}
    return [_serialise(by_id[mid], user, match="picture") for mid in ids if mid in by_id]
