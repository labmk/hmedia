# HMedia architecture

## Context

- **HMC** installs each deployment, issues the sign-in token, holds its settings, people, home and
  model purposes, delivers `ingest`, follows its `events`, routes by `classify`, backs it up,
  draws its menu and holds each person's photo sync board.
- **People** use the web app (vanilla JavaScript PWA) and HMobile and HMDroid through `views`,
  `sync` and photo sync.
- **Telegram** delivers channel posts to a webhook; the address is worked out from `PUBLIC_URL` at
  every start.
- **Models**: picture search (CLIP or SigLIP2) and OCR (Tesseract or PP-OCRv5) run in the app from
  local files; text and picture description are asked of HMC's AI gateway (`POST /_hmc/ai/run`),
  which picks the model, holds the provider keys and meters the call. The app holds no key.

## Profiles

`PROFILE` (in the environment, permanent per deployment) decides the modules, the extra fields an
item carries and the look (`app/profiles.py`):

| Profile | Name | Modules |
|---|---|---|
| `memes` | HMeme | timeline, random, create, ai, bulk |
| `photos` | HMFoto | timeline, ai, map, bulk, people, faces, collections, corrections |

A module absent from a profile is not drawn and its routes refuse. A name that describes the
software is `hmedia`; a name that describes one deployment (its pod, hostname, data directory,
secrets) stays that deployment's.

## Building blocks

| Part | Does |
|---|---|
| `backend/main.py`, `app/api/` | HTTP surface: memes, search, ai, collections, people, faces, map, places, corrections, photo sync, routing, views, menu, v1, health |
| `app/storage.py` | Where a file is: `UPLOAD_DIR/<first 2 hex of content hash>/<filename>`; never built by hand |
| `app/media.py`, `renditions.py` | ffmpeg: one still per video for OCR, embedding and thumbnail; playable renditions |
| `app/recognition.py`, `similarity.py`, `reembed.py` | Picture vectors, one model loaded at a time, brute-force cosine search, re-embedding on a model change |
| `app/ppocr.py`, `ocr_settings.py` | Text recognition and its switch |
| `app/purposes.py`, `aiassist.py`, `hmai.py` | What each purpose is and whether it is off; the calls to HMC's gateway (`hmai.py` is the vendored client) |
| `app/faces.py`, `facescan.py`, `labels.py`, `places.py`, `place_index.py` | Faces, labels, places |
| `app/correction.py`, `corrections.py`, `inpaint.py` | Defect detection and corrected versions |
| `app/readlater.py` | After an upload answered: the words on the picture and its scaled copies, one item at a time |
| `app/jobs.py` | One background worker and the `jobs` table: imports, OCR passes, thumbnails |
| `app/dedupe.py` | The nightly duplicate check: exact pixel matches counted, merged only when chosen |
| `app/feed.py`, `classify.py` | HMC's events feed and routing scores |
| `app/sso.py`, `hmstate.py`, `runtime.py`, `settings_schema.py` | Token verification; settings, people and boards from HMC |
| `app/snapshots.py`, `portability.py`, `reset.py` | Backup snapshot, export, reset |
| `plugins/telegram/` | The bot: files every picture from approved chats, answers when addressed |
| `frontend/` | The PWA; the kit's tokens and connection light vendored byte-identical |

## Data and storage

- One data directory: `<app>.db` (SQLite in WAL), originals sharded by hash, thumbnails,
  renditions (`card` 640 px and `display` 1280 px made at upload and by the warmer; `wallpaper`
  2880 px only on first request, then kept), `models/faces`, `backups/`. Picture-search and OCR models are a read-only host
  mount (`/data/shared/hmedia-models`), not in the image.
- An item (`memes` table) carries `kind`, `attrs` (the profile's fields as JSON), `description`,
  `ocr_text`, `text_source`, `content_hash` (unique), `pixel_hash`, `embedding` with its model id,
  dates and places with whether a person set them.
- FTS5 over the text, description and fields, kept by triggers and reconciled at start; a column
  change rebuilds the table.
- `ensure_columns()` adds new nullable or defaulted columns; anything else needs a real migration
  and a backup first. Declare a column's default for the ORM and the table both.
- An accepted correction is a lossless PNG beside the original (`.corrected/`); the item's file,
  hash and uri never change.
- A device's delete sets `binned_at` and a `photo_bin` row; an hourly purge removes what expired.
  Every listing filters binned items and companions.

## Rules

- **A person's edit wins.** `text_source = human` (and the date or place a person set) is never
  overwritten; conditional SQL repeats the guard where a pass writes.
- **One visibility predicate**: `visible_only()`, `may_see()`, `may_delete()`; `can_delete` goes to
  the client so the button and the route agree.
- **One owner per setting**: AI switch, purposes, grouping, theme, home and the OCR switch are HMC's;
  a retired environment variable for one is refused at start.
- **Plugins are the app's own** (`app/pluginvalues.py`): the Telegram token and its off switch and the
  Imgflip login are rows of `plugin_values`, set by the admin in the app's menu under Plugins (a
  top-level group with `place: plugins`). A secret is sealed with the deploy secret `HMEDIA_SEAL_KEY`,
  write-only (an empty input keeps it, no page reads it back) and held unsealed in memory only; without
  the key it is refused, never stored in the clear. The values HMC held before are taken once at the
  first copy; their settings stay declared for one release, labelled as moved.
- **An upload waits for nothing that can follow** (`app/readlater.py`): it stores the item, its thumbnail and
  its vector (HMC scores an item right after delivery) and answers. `memes.read_later` queues the text and the
  scaled copies in the same transaction; a try is counted before the work, three at most.
- **One model resident**: vectors are stored with their model id and search reads only the active
  one; a change re-embeds one item at a time, and no pass starts before HMC's first copy names the model.
- Tesseract runs with `OMP_THREAD_LIMIT=1`: it sizes threads from the host's cores and spins
  against the container's quota.
- The session cookie's `Secure` flag is decided per request: an `<img>` sends only the cookie, and
  a Secure cookie is dropped over plain HTTP.
- The Telegram bot is silent in chats; the Telegram plugin's Bot node is where it reports delivery.

## Photo sync

- The board is HMC's, read from app state at the moment of acting; the app keeps no copy.
- Board entries are written at delete time from the owner's board then; turning an option on never
  replays old deletes. Bin moves, restores, purge and receipt undo record nothing in `deletes`.
- Albums from a device are the caller's own only, admins included; a create by an existing
  `source` answers `existing`.
- `versions` is written only by `recompose`, which every accept, reject and revert passes through.

## Interfaces

- Contract level in `app/contract.py`. Declares `settings`, `admin` (backup, reset, benchmark),
  `ingest` (hints, `taken`, `place`, `overwrite`; `favorite` on photos), `resolve` (with `thumb`),
  `search`, `events`, `classify`, `views`, `sync`, `menu`, `observability`, `widgets`,
  `wallpaper`, the AI purposes.
- Widgets and wallpaper (`app/api/widgets.py`): an on-this-day and a favourite card, with role
  `photo` on every profile; favourites and albums as wallpaper sources;
  `api/hm/picture/<id>?w=&h=` answers the smallest copy covering the size, and never a HEIC.
- `classify`: one item or the whole library in id order; the source issues a model-bound basis per
  rule that HMC reuses unchanged; an unembedded library is `409 no_vectors`.
- Photo sync (contract §17): `api/hm/photo-sync/` deletes, bin, restore, albums, versions.
- The carried copy (contract §16, `app/api/carried.py`): every photo and album the person may see,
  for a phone to use offline. One revision log for both; a photo's rows are written by SQLite
  triggers on the columns its item shows, on who is in it and on a person's name, so no write path
  has to remember the log. Each photo carries its thumbnail (class `thumbnails`, carried) and its
  original (class `originals`, kept once viewed); the display rendition stays a network read. A
  photo hidden or binned comes to a reader as a `revoked` tombstone; `scope` follows the role and
  the albums' hidden photos. A photo edit or delete takes `If-Match` and answers its `ETag`.
- `/api/v1`: read-only, a bearer token, signed image URLs.
- Access: the `apps` claim on every request; HMC's own token alone reaches `api/menu`, `events`,
  `classify` and the admin routes; `X-HM-Actor` is logged, never authority.
- `api/menu/status` shows the last count of missing thumbnails and its time; `warm.recount` makes the next
  one in the background from the files on disk, never from the database.
- `/api/metrics`: private callers only, every address the request carries checked, or
  `METRICS_TOKEN`.

## Quality rules

- The app authenticates every route itself: the WAN path does not pass the LAN proxy.
- Faces and names are for signed-in people only; other apps get person ids and names.
- A face the machine placed is never evidence by itself: the nightly review judges every face
  against each person's looks again. What a person assigned, rejected or merged is never moved.
- A hidden part (an edit's original, a Live Photo's clip) holds no machine faces: its primary does.
- The face numbers in `facescan.py` belong to one embedder. Check a change on a real library with
  two facts that need no labels: two faces in one photo are two people, and nobody is in a photo
  taken before they were born.
- Picture search is a matrix multiply; an approximate index buys nothing below roughly half a
  million items.
- No real picture in a fixture: the harness data is coloured squares made on the spot.
