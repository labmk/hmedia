"""Rebuild `backend/data/templates.json`, the bundled index of meme templates.

    python3 tools/build_templates.py

**Names and URLs only, never the pictures.** Those are Imgflip's; copying eight
hundred of somebody else's images into this repository would be redistribution
rather than use, and the point of the index is that SEARCHING works locally -
the picture is fetched when one is chosen, through the same guarded fetcher as
any other link.

Derived from github.com/sean-perkins/meme-image-parser. Its `dump.json` has
`https:/` with a single slash on every entry, so every URL in it is unusable
until repaired - which is done here rather than at read time, because a
committed index should be committed correct.

Run it and commit the result; it is data, and derived data is not fetched at
build time (the hmtrip `:v55` lesson - a build that needs somebody else's
server up is a build that stops when they rate-limit you).
"""
import json
import re
import sys
import urllib.request
from pathlib import Path

SOURCE = ("https://raw.githubusercontent.com/sean-perkins/"
          "meme-image-parser/master/dump.json")
# In the PACKAGE. `backend/data/` is excluded from the image and is also the
# hostPath mount point, so an index written there is both absent from the
# image and shadowed by the volume - working in every test and missing on
# the one deployment that matters.
OUT = Path(__file__).resolve().parent.parent / "backend" / "app" / "data" / "templates.json"


def main() -> int:
    req = urllib.request.Request(SOURCE, headers={"User-Agent": "hmeme/2.2"})
    dump = json.load(urllib.request.urlopen(req, timeout=30))

    out, seen = [], set()
    for raw in dump:
        url = re.sub(r"^https?:/(?!/)", "https://", str(raw).strip())
        if not url.startswith("https://imgflip.com/s/meme/"):
            continue
        name = url.rsplit("/", 1)[-1].rsplit(".", 1)[0].replace("-", " ")
        key = name.lower().replace(" ", "")
        if key in seen:
            continue
        seen.add(key)
        out.append({"name": name, "url": url})

    if len(out) < 500:
        # A source that has changed shape should not silently shrink the index
        # to nothing: the failure would be a search that quietly stops finding
        # things, which is the hardest kind to notice.
        print(f"only {len(out)} templates parsed - refusing to write", file=sys.stderr)
        return 1

    out.sort(key=lambda x: x["name"])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=0,
                              separators=(",", ":")))
    print(f"{len(out)} templates -> {OUT} ({OUT.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
