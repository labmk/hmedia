"""Where something is, chosen from a list rather than typed as coordinates.

WHY A LIST AND NOT TWO NUMBERS. hmtree learnt this expensively: it asked for a
free-text address and a latitude and a longitude, with a lookup button that
only appeared when a geocoder was configured - and it never was, in any
deployment. So the only route to a pin was to find a latitude yourself and
type it in, and the data said exactly how that went: **207 people, two with a
place of any kind, none with coordinates.** The map had been empty for the
whole life of the feature.

NOTHING LEAVES THE MACHINE. 34,357 places with their coordinates and localised
names ship in the image (`app/data/places.sqlite`, ~6 MB, built from GeoNames
and CLDR). There is no geocoder, no completion service and no request that
tells anybody what a person is typing about where they live or where they saw
a painting.

THE CLIENT SENDS A KEY, NEVER A LABEL AND COORDINATES. A stored place
therefore always exists in the list and always agrees with its own pin, and a
forged key is refused rather than drawn somewhere wrong. **The name is
resolved per reader**, so the same painting reads `Ереван, Армения` or
`Yerevan, Armenia` depending on who is looking - it is not stored in one
language and shown to everybody in that language.

A place the list lacks is recordable as free text, WITHOUT coordinates: no pin
rather than a wrong one.
"""
from __future__ import annotations

import os
import math
import sqlite3
import threading
import unicodedata
from functools import lru_cache
from typing import Optional

from app.logging import get_logger

log = get_logger("hmedia.places")

DB_PATH = os.path.join(os.path.dirname(__file__), "data", "places.sqlite")

# One read-only connection per thread. The file never changes, so there is
# nothing to invalidate and no writer to contend with; `check_same_thread` is
# off for the same reason and the connection is still per-thread, because
# sqlite3 objects are not safe to share even for reads.
_local = threading.local()


def _conn() -> Optional[sqlite3.Connection]:
    got = getattr(_local, "conn", None)
    if got is not None:
        return got
    if not os.path.exists(DB_PATH):
        # ABSENT IS A STATE, not a crash. A deployment whose profile has no
        # place field never needs this file, and an app that refuses to start
        # without it would be one more thing a stranger has to obtain.
        return None
    try:
        got = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, check_same_thread=False)
        got.row_factory = sqlite3.Row
        _local.conn = got
        return got
    except sqlite3.Error as e:
        log.warning("places_open_failed", extra={"error": str(e)})
        return None


def available() -> bool:
    return _conn() is not None


def fold(text: str) -> str:
    """The form a search compares on.

    NFKD, not NFD, and that distinction is not pedantry: U+0587 (`և`) has only
    a COMPATIBILITY decomposition, so under NFD the two spellings of `Երևան`
    never match and the one a phone keyboard produces finds nothing. hmtree
    found that by measuring, not by reading the standard.
    """
    s = unicodedata.normalize("NFKD", text or "").casefold()
    return "".join(c for c in s if not unicodedata.combining(c)).strip()


def suggest(query: str, lang: str = "en", limit: int = 12) -> list[dict]:
    """Places whose name starts with what has been typed, in any language.

    MATCH IN EVERY LANGUAGE, SHOW IN ONE. A first version searched only the
    reader's language, which left an English interface unable to find
    `Ереван` - typed by somebody whose keyboard is Russian, about a city whose
    English name they may not know.
    """
    conn = _conn()
    q = fold(query)
    if conn is None or len(q) < 2:
        return []
    rows = conn.execute(
        """
        SELECT DISTINCT p.key, p.kind, p.cc, p.lat, p.lon, p.population
        FROM place_fold f JOIN place p ON p.key = f.key
        WHERE f.fold LIKE ? ESCAPE '\\'
        ORDER BY p.population DESC, p.name
        LIMIT ?
        """,
        (q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%", limit),
    ).fetchall()
    return [_render(conn, r, lang) for r in rows]


# The furthest a city may be and still be where a photo was taken.
#
# A stored place is a KEY, which means "this picture belongs to this place" -
# so past some distance the honest answer is nothing rather than the nearest
# name. 30 km is a city and its surroundings: far enough that a photo in
# the hills above a town still lands on the town, close enough that one taken
# in open country lands nowhere. **Nothing rather than a wrong pin** is the
# same rule the key design has held since 3.0.0 - a place the list lacks is
# recordable as free text, without coordinates.
NEAREST_MAX_KM = 30.0


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance. Haversine, not a flat approximation: the box
    below is flat and that is fine for a 30 km window, but the ORDERING inside
    it decides which of two towns a photo belongs to."""
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def nearest(lat: float, lon: float,
            max_km: float = NEAREST_MAX_KM) -> Optional[dict]:
    """The bundled city a coordinate belongs to, or None.

    WHAT THIS IS FOR. A photo off a phone carries GPS and the archive had
    no way to use it: 103 photos on the live deployment, zero with a
    place of any kind (hmedia#80). Reverse geocoding is a network service and
    this app does not make one - `places.sqlite` is in the image, so the
    lookup is local, offline and tells nobody where the family has been.

    Bounded by a box first so the Python loop is short, then measured
    properly. A degree of latitude is ~111 km everywhere; a degree of
    longitude shrinks with the cosine of the latitude, which is why the two
    windows are not the same number - at 60°N a degree of longitude is half
    what it is at the equator, and a square box would search twice as far east
    as north.

    THE BOX WRAPS. A photo at 179.9°E is a few kilometres from cities at
    179.9°W, and a plain BETWEEN finds none of them. Rare, and the kind of
    thing that is never found later because nobody photos the
    antimeridian while testing.
    """
    conn = _conn()
    if conn is None or lat is None or lon is None:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    dlat = max_km / 111.0
    dlon = max_km / (111.0 * max(math.cos(math.radians(lat)), 0.01))
    lo, hi = lon - dlon, lon + dlon
    if lo < -180.0 or hi > 180.0:
        sql = ("SELECT key, lat, lon, population FROM place WHERE kind='city' "
               "AND lat BETWEEN ? AND ? AND (lon >= ? OR lon <= ?)")
        args = (lat - dlat, lat + dlat,
                (lo + 360.0) if lo < -180.0 else lo,
                (hi - 360.0) if hi > 180.0 else hi)
    else:
        sql = ("SELECT key, lat, lon, population FROM place WHERE kind='city' "
               "AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?")
        args = (lat - dlat, lat + dlat, lo, hi)
    near = []
    for key, clat, clon, pop in conn.execute(sql, args):
        d = _km(lat, lon, clat, clon)
        if d <= max_km:
            near.append((d, pop or 0, key))
    if not near:
        return None
    near.sort()
    return _most_significant(near)


# How far past the nearest candidate a BIGGER place may sit and still win.
#
# Measured on the live archive, which is what these two numbers are for. The
# bundled list contains Madrid's barrios as separate cities, so a photo
# in Retiro park resolved to **"Retiro, Spain"** (0.25 km, population 126,058)
# while Madrid itself (3,255,944) sat 1.54 km away - and "Retiro" is not where
# anybody says a photo was taken. The same trap hmtrip hit from the other
# end, where a taxi from the Madrid flat reported departing "Salamanca
# District" and reduced to Salamanca, a different city entirely.
#
# So the rule is THE MOST SIGNIFICANT PLACE NEARBY, not the nearest signpost:
# within a window of `max(3x the nearest, 5 km)`, the largest population wins.
# Both numbers are the smallest that get the measured cases right and leave
# real towns alone:
#
#   Retiro park     nearest 0.25 km -> window 5 km -> Madrid (1.54 km)    ✓
#   Puerta del Sol  nearest 0.11 km -> window 5 km -> Madrid (0.11 km)    ✓
#   Nuremberg       nearest 0.24 km -> window 5 km -> Nuremberg           ✓
#   Fürth centre    Nuremberg is ~7 km away, outside the window -> Fürth  ✓
#
# The 5 km floor is what keeps a village beside a city from being renamed to
# the city at 20 km, and the 3x term is what lets a barrio lose to the city
# whose barrio it is.
SIGNIFICANT_SLACK = 3.0
SIGNIFICANT_FLOOR_KM = 5.0


def _most_significant(near: list) -> dict:
    """Pick from candidates sorted by distance: `[(km, population, key), ...]`."""
    window = max(near[0][0] * SIGNIFICANT_SLACK, SIGNIFICANT_FLOOR_KM)
    inside = [c for c in near if c[0] <= window]
    # Largest population wins; distance breaks a tie, which is what decides
    # between two places the list gives the same population (often zero).
    best = max(inside, key=lambda c: (c[1], -c[0]))
    return {"key": best[2], "km": round(best[0], 2)}


def resolve(key: str, lang: str = "en") -> Optional[dict]:
    """One place by its key, or None if the key is not real.

    None is what makes a forged key harmless: the caller stores nothing rather
    than drawing a pin somewhere invented.
    """
    conn = _conn()
    if conn is None or not key:
        return None
    row = conn.execute(
        "SELECT key, kind, cc, lat, lon, population FROM place WHERE key = ?", (key,)
    ).fetchone()
    return _render(conn, row, lang) if row else None


def _render(conn: sqlite3.Connection, row: sqlite3.Row, lang: str) -> dict:
    """A place as the reader should see it: their language, then English, then
    whatever the dataset calls it."""
    name = _name(conn, row["key"], lang)
    country = None
    if row["kind"] != "country" and row["cc"]:
        ck = f"c:{row['cc']}"
        country = _name(conn, ck, lang)
    return {
        "key": row["key"],
        "kind": row["kind"],
        "name": name,
        "country": country,
        # The label is BUILT here rather than stored, so it follows the reader
        # rather than whoever first typed it.
        "label": f"{name}, {country}" if country and country != name else name,
        "lat": row["lat"],
        "lon": row["lon"],
    }


@lru_cache(maxsize=4096)
def _name_cached(key: str, lang: str) -> Optional[str]:
    conn = _conn()
    if conn is None:
        return None
    for want in (lang, "en"):
        row = conn.execute(
            "SELECT name FROM place_name WHERE key = ? AND lang = ?", (key, want)
        ).fetchone()
        if row:
            return row["name"]
    row = conn.execute("SELECT name FROM place WHERE key = ?", (key,)).fetchone()
    return row["name"] if row else None


def _name(conn: sqlite3.Connection, key: str, lang: str) -> str:
    return _name_cached(key, lang) or key
