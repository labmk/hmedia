# Developing HMedia

## Setup

HMedia refuses to start without HMC, so a development instance runs against the vendored mock-hmc:

```sh
cd backend && pip install -r requirements.txt
eval "$(python ../tools/shot_auth.py env)"     # HMEDIA_HMC_JWKS and HMEDIA_HMC_AUD for a scratch key
# start vendor/hmkit/tools/mock-hmc, set HMEDIA_HMC_URL and an app key it accepts (hma_ + 43 chars)
uvicorn main:app
```

`tools/live_gate.sh` does this end to end and runs contract-check and mount-check, at the root
and mounted. Tesseract needs the `eng` and `rus` packs, HEIC needs libheif, video needs ffmpeg.

## Tests

```sh
cd backend && python3 -m pytest -q -p no:cacheprovider -n auto
```

A test stays when it checks what a person sees or does, a contract or security boundary, or a path
in daily use. Native action forms return translated fields and help for every profile,
with English text alongside the translations.

## Browser harnesses

The characteristic failure is rendering nothing while answering 200, so `tools/*_check.py` drive
Chromium and WebKit against a scratch instance. Each script's docstring says what it asserts.

- **Sign in**: `tools/shot_auth.py cookie` gives the browser an `hm_access` cookie signed with the
  scratch key; the token lives 15 minutes, so mint one per context.
- **Seed**: `tools/seed.py <recipe>` makes the invented data each harness needs on an empty scratch
  instance (`albums`, `album-edit`, `labels`, `places`, `memes`, `gallery`, `live`, `telegram`;
  `state` stands in front of mock-hmc to add a `home`). Every picture is a colour made on the spot.
- `ui_check.py` measures the screens, comparing views with each other (`walk`, `pickers`,
  `detail-hierarchy`, `--skins`); `render_check.py`, `image_check.py`, `overflow_check.py` check
  what is painted; `albums_check.py`, `album_edit_check.py`, `corrections_check.py`,
  `labels_check.py`, `map_zoom_check.py`, `live_check.py`, `create_check.py`, `upload_check.py`,
  `tg_import_check.py` drive one feature each.
- Point a new harness at the previous image first: a check that passes on both checks nothing.

## One-off tools

`fetch_models.py` (model files), `shard_store.py` (flat store into hash shards), `backfill_*.py`
(places, durations, embeddings, pixel hashes for items stored before a feature),
`make_icons.py` and `make_brand_sources.py` (icons), `build_worldmap.py` (the map outline),
`build_templates.py` (meme templates).

## Languages

Interface strings are JSON per language; locale-check runs in CI. The AI description prompt is
English or Russian.

## CI

`.github/workflows/ci.yml`: deploy-check, locale-check, the suite in the pinned runtime, the HMC
gate live (standalone and mounted), then on main the image
the app's image, tagged `v<VERSION without dots>`. One image serves every profile.

## Release

Move `VERSION` on every change (`vendor/hmkit/tools/version-check`), add one line to
`CHANGELOG.md`. Every deployment (HMeme, HMfoto) is updated through HMC to the same tag.
