"""Invented fixtures for the browser harnesses: the seed each one's docstring asks for.

Six harnesses failed after sign-in for want of data (8.02.1): albums, labels, places, Live pairs
and a Telegram export had only ever been seeded by hand, from recipes in prose. Every picture here
is a solid colour or a gradient made on the spot; nothing comes from a real archive (hmkit §7).

    python3 tools/seed.py albums     <base>   # albums_check: 6 photos, album 1 = 6,1,4,2 with chapters
    python3 tools/seed.py album-edit <base>   # album_edit_check: 6 photos, `Invented trip` = 1,2,3
    python3 tools/seed.py labels     <base>   # labels_check: 9 photos, 1-3 art, 4-6 food
    python3 tools/seed.py places     <base>   # map_zoom_check: 3 photos with GPS in two cities
    python3 tools/seed.py memes      <base>   # ui_check (PROFILE=memes): 6 pictures and a clip
    python3 tools/seed.py live       <dir>    # live_check: IMG_0001/0002 .JPG + .MOV (needs ffmpeg)
    python3 tools/seed.py telegram   <dir>    # tg_import_check: messages.html + photos/
    python3 tools/seed.py gallery    <dir> [n] # real_upload_check: n files a phone would make
    python3 tools/seed.py state      <port>   # mock-hmc plus a `home`, for map_zoom_check

The instance is an EMPTY scratch `photos` instance started with `shot_auth.py env` (ids start at 1;
the harnesses name ids). Run it where PIL and httpx are installed: the host, or the backend image,
which also has ffmpeg for `live`.

`home` is HMC's and reaches the app only through app state (app/home.py), and the vendored mock-hmc
states only its demo's keys. `state` stands between the instance and mock-hmc (`<mock>` defaults to
http://127.0.0.1:8790), adds HOME to every app-state answer and passes everything else through;
point HMEDIA_HMC_URL at it.
"""
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shot_auth  # noqa: E402

COLOURS = ["#c0392b", "#2980b9", "#27ae60", "#8e44ad", "#d35400", "#16a085",
           "#2c3e50", "#f1c40f", "#7f8c8d"]


def jpeg(colour, gps=None, size=(400, 300)):
    """A solid picture, distinct per colour (uploads are deduplicated by content)."""
    im = Image.new("RGB", size, colour)
    exif = Image.Exif()
    if gps:
        lat, lon = gps
        dms = lambda v: tuple(float(x) for x in (int(v), int(v * 60) % 60, round(v * 3600 % 60, 2)))
        exif[0x8825] = {1: "N" if lat >= 0 else "S", 2: dms(abs(lat)),
                        3: "E" if lon >= 0 else "W", 4: dms(abs(lon))}
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85, exif=exif.tobytes())
    return buf.getvalue()


class Api:
    def __init__(self, base):
        import httpx
        self.base = base.rstrip("/")
        self.c = httpx.Client(headers={"Authorization": f"Bearer {shot_auth.token()}"}, timeout=60)

    def call(self, method, path, **kw):
        r = self.c.request(method, self.base + path, **kw)
        if r.status_code >= 400:
            sys.exit(f"{method} {path}: {r.status_code} {r.text[:200]}")
        return r.json() if r.content else None

    def upload(self, name, data, **form):
        got = self.call("POST", "/api/memes/", files={"file": (name, data, "image/jpeg")},
                        data={k: str(v) for k, v in form.items()})
        return got["id"]

    def photos(self, n, gps=None):
        ids = [self.upload(f"invented_{i + 1}.jpg", jpeg(COLOURS[i], gps and gps[i]),
                           year=2024, month=6, day=1 + i)
               for i in range(n)]
        if ids != list(range(1, n + 1)):
            sys.exit(f"ids {ids}: the instance was not empty, and the harnesses name ids 1..{n}")
        return ids

    def album(self, title, items, chapters=()):
        # Right after a fresh start the album API refused the just-uploaded ids once in four runs
        # ("an id that is no item you may see"), and took them a second later.
        body = {"title": title, "items": [str(i) for i in items], "chapters": list(chapters)}
        for _ in range(10):
            r = self.c.post(self.base + "/api/hm/collections", json=body)
            if r.status_code != 400 or "no item you may see" not in r.text:
                break
            time.sleep(1)
        if r.status_code >= 400:
            sys.exit(f"POST /api/hm/collections: {r.status_code} {r.text[:200]}")
        return r.json()["id"]


def albums(base):
    api = Api(base)
    api.photos(6)
    # album 1 is what albums_check walks (ALBUM=1 ORDER=6,1,4,2 CHAPTERS=Arrival,,The last day,);
    # a chapter names its POSITION in the album, 1-based, not a photo id.
    # the second exists so the row draws more than one tile.
    api.album("Invented journey", [6, 1, 4, 2], ["1: Arrival", "3: The last day"])
    api.album("Invented weekend", [3, 5])


def album_edit(base):
    api = Api(base)
    api.photos(6)
    api.album("Invented trip", [1, 2, 3], ["1: Arrival"])


def labels(base):
    api = Api(base)
    for i in api.photos(9)[:6]:
        api.call("PATCH", f"/api/memes/{i}", json={"label": "art" if i <= 3 else "food"})


def places(base):
    api = Api(base)
    # Two cities in the bundled gazetteer, two photos in one, so a pin carries a count.
    api.photos(3, gps=[(52.5200, 13.4050), (52.5205, 13.4049), (48.8566, 2.3522)])
    pts = api.call("GET", "/api/map/points").get("points") or []
    if len(pts) < 2:
        sys.exit(f"map has {len(pts)} places, expected 2: GPS was not read")
    if not api.call("GET", "/api/map/home").get("home"):
        print("warning: no home; point HMEDIA_HMC_URL at `seed.py state`", file=sys.stderr)


def memes(base):
    """ui_check's fixture: pictures and one clip, so the video checks have something to play.
    Needs ffmpeg (the backend image) and an instance whose ALLOWED_EXTENSIONS take mp4."""
    import tempfile
    api = Api(base)
    api.photos(6)
    with tempfile.TemporaryDirectory() as tmp:
        clip = Path(tmp) / "invented_clip.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "quiet", "-f", "lavfi", "-i", "testsrc=s=320x240:d=2",
                        "-pix_fmt", "yuv420p", "-c:v", "libx264", str(clip)], check=True)
        api.call("POST", "/api/memes/", files={"file": (clip.name, clip.read_bytes(), "video/mp4")})


def live(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
    if Path("/app/app/live.py").exists():
        sys.path.insert(0, "/app")
    from app import live as live_mod
    (out / "IMG_0001.JPG").write_bytes(live_mod.tagged_jpeg("X-1", size=(400, 300)))
    Image.new("RGB", (400, 300), "#335577").save(out / "IMG_0002.JPG")
    ff = ["ffmpeg", "-y", "-v", "quiet", "-f", "lavfi", "-i"]
    enc = ["-pix_fmt", "yuv420p", "-c:v", "libx264"]
    subprocess.run(ff + ["color=c=orange:s=400x300:d=2"] + enc +
                   ["-metadata", "com.apple.quicktime.content.identifier=X-1",
                    "-movflags", "use_metadata_tags", str(out / "IMG_0001.MOV")], check=True)
    subprocess.run(ff + ["color=c=teal:s=400x300:d=2"] + enc + [str(out / "IMG_0002.MOV")], check=True)


def gallery(out, n=50):
    """What a phone's gallery hands the picker, invented: JPEGs with an orientation tag and a
    camera date, PNGs with spaces and parentheses in their names, and HEIC (pillow_heif, in the
    backend image and on the server's host). Each picture differs, so nothing is a duplicate."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
        heic = True
    except ImportError:
        heic = False
    for i in range(int(n)):
        hue = (i * 47) % 256
        im = Image.new("HSV", (1200 + i, 900), (hue, 150, 120 + i % 100)).convert("RGB")
        kind = i % 5
        if kind == 3:
            im.save(out / f"Screenshot {i} (copy).png")
        elif kind == 4 and heic:
            im.save(out / f"IMG_{4000 + i}.HEIC", quality=80)
        else:
            exif = Image.Exif()
            exif[0x0112] = (1, 6, 3, 8)[i % 4]                       # Orientation
            exif[0x0132] = f"2024:0{1 + i % 9}:1{i % 10} 10:00:00"   # DateTime
            im.save(out / f"IMG_{4000 + i}.JPG", quality=85, exif=exif.tobytes())


# Telegram's HTML export, reduced to what tgexport.js and tg_import_check read: one
# div.message per post, the media link, `.date[title]`, `div.text` and `.reactions .reaction`.
MESSAGE = """<div class="message default clearfix" id="message{id}">
 <div class="body">
  <div class="pull_right date details" title="{day} {month} {year}, 12:0{m}:00">12:0{m}</div>
  <div class="media_wrap clearfix">
   <a class="photo_wrap clearfix pull_left" href="photos/photo_{id}@01-0{m}-2023_12-00-00.jpg">
    <img class="photo" src="photos/photo_{id}@01-0{m}-2023_12-00-00_thumb.jpg"></a>
  </div>{text}{reaction}
 </div>
</div>
"""


def telegram(out):
    """Forty posts: the first six plain (a real channel opens that way, which is why the harness
    picks captioned or reacted ones), then captions and reactions mixed, three in another month."""
    out = Path(out)
    (out / "photos").mkdir(parents=True, exist_ok=True)
    rows = []
    for n in range(1, 41):
        month, day = ("October", 8) if n % 13 else ("March", 21)
        text = f'\n  <div class="text">Invented caption {n}</div>' if n > 6 and n % 2 else ""
        reaction = ('\n  <div class="reactions"><span class="reaction">'
                    '<span class="emoji">👍</span><span class="count">2</span></span></div>'
                    if n > 6 and n % 3 == 0 else "")
        rows.append(MESSAGE.format(id=n, day=day, month=month, year=2023, m=n % 10,
                                   text=text, reaction=reaction))
        hue = (n * 37) % 360
        im = Image.new("HSV", (320, 240), (int(hue * 255 / 360), 160, 200)).convert("RGB")
        im.save(out / "photos" / f"photo_{n}@01-0{n % 10}-2023_12-00-00.jpg", quality=80)
    (out / "messages.html").write_text(
        '<!DOCTYPE html>\n<html><head><meta charset="utf-8"><title>Exported Data</title></head>\n'
        '<body><div class="page_wrap"><div class="history">\n' + "".join(rows) +
        "</div></div></body></html>\n", encoding="utf-8")


# Berlin's centre, city precision: where the `places` photos are, so the detail map draws it.
HOME = {"precision": "city", "lat": 52.52, "lon": 13.405, "radius_m": 8000,
        "country": "DE", "city": "Berlin", "timezone": "Europe/Berlin"}


def state(port, mock="http://127.0.0.1:8790"):
    import hashlib
    import urllib.error
    import urllib.request
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Overlay(BaseHTTPRequestHandler):
        def _pass(self, method):
            path = self.path
            is_state = path.split("?")[0] == "/_hmc/api/app/state"
            if is_state:   # the version is ours, not the mock's: no long poll, no If-None-Match
                path = "/_hmc/api/app/state"
            n = int(self.headers.get("Content-Length") or 0)
            req = urllib.request.Request(mock + path, data=self.rfile.read(n) if n else None, method=method)
            for k, v in self.headers.items():
                if k.lower() not in ("host", "content-length", "if-none-match", "connection"):
                    req.add_header(k, v)
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    code, headers, body = r.status, r.headers, r.read()
            except urllib.error.HTTPError as e:
                code, headers, body = e.code, e.headers, e.read()
            if is_state and code == 200:
                got = json.loads(body)
                got["settings"]["home"] = HOME
                got.pop("version", None)
                tag = hashlib.sha256(json.dumps(got, sort_keys=True).encode()).hexdigest()[:16]
                if self.headers.get("If-None-Match") == f'"{tag}"':
                    time.sleep(20)   # nothing here changes: answer a long poll late, as HMC would
                    self.send_response(304)
                    self.send_header("ETag", f'"{tag}"')
                    self.end_headers()
                    return
                body = json.dumps({"version": tag, **got}).encode()
                headers = {"Content-Type": "application/json", "ETag": f'"{tag}"'}
            self.send_response(code)
            for k, v in headers.items():
                if k.lower() not in ("content-length", "transfer-encoding", "connection", "date", "server"):
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self): self._pass("GET")
        def do_POST(self): self._pass("POST")
        def do_PUT(self): self._pass("PUT")
        def do_PATCH(self): self._pass("PATCH")
        def do_DELETE(self): self._pass("DELETE")
        def log_message(self, *a): pass

    print(f"state overlay on 127.0.0.1:{port} -> {mock}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", int(port)), Overlay).serve_forever()


RECIPES = {"memes": memes, "albums": albums, "album-edit": album_edit, "labels": labels, "places": places,
           "live": live, "telegram": telegram, "gallery": gallery, "state": state}

if __name__ == "__main__":
    if len(sys.argv) not in (3, 4) or sys.argv[1] not in RECIPES:
        sys.exit(__doc__)
    RECIPES[sys.argv[1]](*sys.argv[2:])
    print(f"seeded {sys.argv[1]}")
