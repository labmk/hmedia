"""Build the world outline the map view draws.

WHY WE DRAW OUR OWN. The map exists to answer "where have we been", and every
ready-made answer costs something this archive will not pay: a tile service
means the family's browser tells somebody else which places they are looking
at, once per pan; a map library means ~800 KB of runtime and a CDN in the CSP.
hmtree pays the library cost because it needs pan, zoom and clustering over
hundreds of people. This view needs a world with some dots on it.

So: **country outlines as SVG paths, from Natural Earth 110m, which is PUBLIC
DOMAIN** - Natural Earth states no permission is needed for any use. Source
file `ne_110m_admin_0_countries.geojson`; the output is committed, and this
script is why it can be rebuilt.

    python3 tools/build_worldmap.py path/to/ne_110m_admin_0_countries.geojson

DERIVED DATA IS COMMITTED, NEVER FETCHED AT BUILD TIME. hmtrip learnt that at
`:v55`: it assembled a reference file from two upstream CSVs on every image
build, one host answered 429 after a day of rebuilds, and nothing could ship.

THE PROJECTION IS EQUIRECTANGULAR, and that is a decision rather than an
oversight. `x = lon + 180, y = 90 - lat` is four characters of client code, no
library, and every coordinate in `places.sqlite` lands on it with the same two
lines. It stretches the far north, which matters for a world atlas and does
not for a scatter of dots over Europe.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "frontend" / "public" / "vendor" / "world.json"

# Tuned by measuring the output rather than guessed - see the print at the end.
TOLERANCE = 0.35
# A ring smaller than this is a rock. Dropping them is most of the saving,
# because Natural Earth carries a great many.
MIN_AREA = 0.8
DECIMALS = 2                      # ~1 km at the equator, far finer than a pin


def perpendicular_distance(pt, a, b):
    (x, y), (x1, y1), (x2, y2) = pt, a, b
    dx, dy = x2 - x1, y2 - y1
    if dx == 0 and dy == 0:
        return ((x - x1) ** 2 + (y - y1) ** 2) ** 0.5
    t = ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return ((x - (x1 + t * dx)) ** 2 + (y - (y1 + t * dy)) ** 2) ** 0.5


def simplify(points, tol):
    """Douglas-Peucker, ITERATIVE.

    Iterative rather than recursive on purpose: a Natural Earth ring carries
    thousands of points and the recursive form hits Python's stack limit on
    exactly the coastlines worth keeping.
    """
    if len(points) < 3:
        return points
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        lo, hi = stack.pop()
        worst, worst_i = 0.0, None
        for i in range(lo + 1, hi):
            d = perpendicular_distance(points[i], points[lo], points[hi])
            if d > worst:
                worst, worst_i = d, i
        if worst_i is not None and worst > tol:
            keep[worst_i] = True
            stack.append((lo, worst_i))
            stack.append((worst_i, hi))
    return [p for p, k in zip(points, keep) if k]


def area(ring):
    """Shoelace, absolute. Only used to decide whether a ring is a rock."""
    total = 0.0
    for i in range(len(ring)):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % len(ring)]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2


def rings_of(geom):
    kind, coords = geom["type"], geom["coordinates"]
    if kind == "Polygon":
        return [coords[0]]                      # outer ring only; no lakes
    if kind == "MultiPolygon":
        return [poly[0] for poly in coords]
    return []


def to_path(ring):
    """SVG path in the 360x180 equirectangular space."""
    out = []
    for lon, lat in ring:
        x = round(lon + 180, DECIMALS)
        y = round(90 - lat, DECIMALS)
        # `%g` trims `12.0` to `12` - same number, ~8% of the file.
        out.append(f"{x:g},{y:g}")
    return "M" + "L".join(out) + "Z"


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: build_worldmap.py <ne_110m_admin_0_countries.geojson>")
        return 1
    data = json.loads(Path(sys.argv[1]).read_text())

    paths, dropped = [], 0
    for feature in data["features"]:
        for ring in rings_of(feature["geometry"]):
            if area(ring) < MIN_AREA:
                dropped += 1
                continue
            small = simplify([tuple(p[:2]) for p in ring], TOLERANCE)
            if len(small) >= 4:
                paths.append(to_path(small))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({
        "source": "Natural Earth 110m admin_0 countries (public domain)",
        "projection": "equirectangular, x = lon + 180, y = 90 - lat",
        "viewBox": "0 0 360 180",
        "paths": paths,
    }, separators=(",", ":")) + "\n")

    size = OUT.stat().st_size
    print(f"{len(paths)} rings ({dropped} rocks dropped) -> "
          f"{OUT.relative_to(ROOT)}  {size // 1024} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
