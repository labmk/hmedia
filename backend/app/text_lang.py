"""Which language the words on a meme are in (hmedia#132): RU, EN, both, or none.

Read from `Meme.ocr_text` by script, not by a language model: Cyrillic letters
are RU, Latin letters are EN. A meme with both is `both` and is shown under
Ru, under En and under Ru/En (never hide a meme a reader
could partly read). No words at all is `""` and is shown under every choice.

A script counts only from MIN_LETTERS letters up. OCR reads stray Latin
glyphs out of Cyrillic lettering and out of noise ("l", "I", "O"), and a
threshold of one would tag most Russian memes `both`, which is the same as no
filter. Three letters still catches "LOL", "OMG" or a one-word caption.

Stored in `memes.text_lang`, kept current by an ORM `set` listener on
`ocr_text` (every write path assigns the attribute), and filled for older rows
at startup (`backfill`), so Random, the timeline and search filter in SQL.
"""
from __future__ import annotations

import re
from typing import Optional

MIN_LETTERS = 3
CHOICES = ("ru", "en")       # what a filter may ask for; absent = Ru/En, everything

_CYR = re.compile(r"[Ѐ-ӿ]")
_LAT = re.compile(r"[A-Za-z]")


def detect(text: Optional[str]) -> str:
    if not text:
        return ""
    ru = len(_CYR.findall(text)) >= MIN_LETTERS
    en = len(_LAT.findall(text)) >= MIN_LETTERS
    return "both" if ru and en else "ru" if ru else "en" if en else ""


def shown_under(choice: str) -> tuple[str, ...]:
    """The stored values a filter for `choice` shows. "" is the no-words case."""
    return (choice, "both", "")


def where(choice: Optional[str]):
    """The SQL condition for a filter, or None for Ru/En (everything). NULL is
    a row the startup backfill has not reached, shown everywhere like `""`."""
    if choice not in CHOICES:
        return None
    from sqlalchemy import or_
    from app.models import Meme
    return or_(Meme.text_lang.in_(shown_under(choice)), Meme.text_lang.is_(None))


async def backfill(db) -> int:
    """Tag every row that has words and no tag yet. Idempotent and cheap after
    the first boot: a row with no words keeps NULL, which reads as `""`."""
    from sqlalchemy import select, update
    from app.models import Meme
    rows = (await db.execute(select(Meme.id, Meme.ocr_text).where(
        Meme.text_lang.is_(None), Meme.ocr_text.isnot(None)))).all()
    for mid, text in rows:
        await db.execute(update(Meme).where(Meme.id == mid).values(text_lang=detect(text)))
    await db.commit()
    return len(rows)
