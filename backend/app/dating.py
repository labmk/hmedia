"""Read a date out of the folders a zip was organised into.

A photo library exported by hand looks like this:

    2025/02. Февраль/IMG_0041.jpg

and that path **already says** when the pictures are from, exactly, for free
and offline. This module reads it.

**It is deliberately not a job for a language model**, which is the first thing
anybody suggests: a regular expression gets `2025/02. Февраль` right every
time, costs nothing, cannot invent a year, and answers in microseconds where a
model answers in seconds and sometimes lies. The model earns its place on the
folders this CANNOT read - `разное`, `misc pics 3` - and on what is IN the
pictures, which no parser can do.

Order of preference, most specific first: a full date in one component
(`2025-02-14`), then year + month + day assembled from separate components,
then year + month, then a bare year. Missing parts default to the first of the
period, which errs to the START so a meme never sorts ahead of something that
certainly came before it.
"""
import re
from datetime import datetime, timezone
from typing import Optional, Tuple

# Enough of both languages to read a real export. Matched on a prefix, because
# `Февраль`, `февраля` and `Feb` all mean the same month and an export written
# by a person uses whichever it feels like.
MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    "янв": 1, "фев": 2, "мар": 3, "апр": 4, "май": 5, "мая": 5, "июн": 6,
    "июл": 7, "авг": 8, "сен": 9, "окт": 10, "ноя": 11, "дек": 12,
}

# 1970 because nothing in a meme archive predates it, and 2100 because a year
# beyond that is a typo or a filename that happens to contain four digits.
YEAR = re.compile(r"(?<!\d)(19[7-9]\d|20\d\d|2100)(?!\d)")
# `2025-02-14`, `2025_02_14`, `2025.02.14` - a whole date in one component.
FULL = re.compile(r"(?<!\d)(19[7-9]\d|20\d\d)[-_.](\d{1,2})[-_.](\d{1,2})(?!\d)")
# A leading number that is a month: `02. Февраль`, `2 - February`, `02`.
LEADING_MONTH = re.compile(r"^\s*(\d{1,2})(?!\d)")


def _month_from(text: str) -> Optional[int]:
    """A month named in either language, or a leading number that could be one."""
    low = text.strip().lower()
    for prefix, number in MONTHS.items():
        if prefix in low:
            return number
    m = LEADING_MONTH.match(low)
    if m:
        n = int(m.group(1))
        if 1 <= n <= 12:
            return n
    return None


def date_from_path(path: str) -> Tuple[Optional[datetime], Optional[str]]:
    """`("2025/02. Февраль/x.jpg")` -> a date and how precise it is.

    Returns `(None, None)` when the path says nothing, which is the common case
    for a flat archive and is not a failure - it is what the year picker and,
    optionally, the model are for.

    **The FILENAME is deliberately not searched for a bare year.** A file called
    `IMG_2019.jpg` is a camera counter, not a date, and a rule that read it
    would confidently misfile a whole camera roll. Only a full date inside the
    filename (`2025-02-14_something.jpg`) is taken, because that shape is not
    something a counter produces.
    """
    parts = [p for p in re.split(r"[/\\]", path) if p.strip()]
    if not parts:
        return None, None
    folders, filename = parts[:-1], parts[-1]

    # A whole date, in any component including the filename.
    for part in parts:
        m = FULL.search(part)
        if m:
            y, mo, d = (int(x) for x in m.groups())
            try:
                return datetime(y, mo, d, tzinfo=timezone.utc), "day"
            except ValueError:
                pass  # 2025-13-40 in a filename is not a date

    year = None
    for part in folders:
        m = YEAR.search(part)
        if m:
            year = int(m.group(1))
            break
    if year is None:
        return None, None

    # The month is looked for in the components AFTER the one carrying the
    # year, because "2025" and "02. Февраль" are a hierarchy: the month lives
    # under the year, and a number in a component above it is something else.
    month = None
    seen_year = False
    for part in folders:
        if not seen_year:
            if YEAR.search(part):
                seen_year = True
            continue
        month = _month_from(part)
        if month:
            break

    if month:
        return datetime(year, month, 1, tzinfo=timezone.utc), "month"
    return datetime(year, 1, 1, tzinfo=timezone.utc), "year"
