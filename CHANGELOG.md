# hmedia — changelog

One section per release, newest first; majors 7 and earlier are in the `the archive` repo.

## Native forms (8.15.1)

- Show photo, album and people form fields and help in the household language.

## Documentation (8.15.0)

- Choose HMFoto or HMeme and check recognition and search requirements.

## What others can do (8.14.9)

- `CONTRIBUTING.md` says what anyone can do with the project and how a change gets in.

## Neutral documentation (8.14.8)

- The documentation says in neutral words what the app is and does.

## The AI declaration (8.14.7)

- `AI-DECLARATION.md` says what a human does and what AI does: requirements, development, testing.

## Sources and licences are named (8.14.6)

- About names GeoNames, Unicode CLDR and Natural Earth, the sources of places and maps.
- `THIRD-PARTY.md` lists every package, program, font, model and data set of others, with its licence; the image carries it.

## German on the phone (8.14.5)

- HMFoto and HMeme on the phone are fully German: Places, People, Edit, Favourite, Report a problem and the rest were English.
- Describe writes its proposal in German for a German reader, and says in German why there is none.

## Documents for a first-time reader (8.14.4)

- The README says what HMedia is, shows a picture, and tells how to install it from HMC's App Store.
- The user guide has one heading per task. Security and contributing notes are added.
- House server names and addresses are out of the docs, comments and tests.
- The finished photo-correction plan is removed.

## The app's name is in the header (8.14.3)

- HMFoto and HMeme show their name at the top left: beside the views on a wide window, on its own line on a phone.
- The photo app is written HMFoto everywhere, as on the phones.

## Photos without words are read once (8.14.2)

- Putting a photo on Food no longer reads every wordless Food photo again; before, that took up to half an hour each time.
- A restart no longer starts indexing the whole library with the default picture model before HMC names the right one.
- A photo sent while the picture model loads gets its search data at once.
- A damaged photo has no thumbnail instead of an error.

## Faces on hidden parts no longer count (8.14.1)

- The original under an edited photo and the clip of a Live Photo no longer add faces to a person.
- A part that becomes a photo of its own again is read for faces as new.

## People hold their own faces (8.14.0)

- A stronger face model tells people apart: two people in one photo are mistaken for one half as often.
- Every night each face is judged again, so a stranger who got into a person leaves; before, each one drew in more.
- A person is known by several looks, so a child at one and at six stays one person.
- A face between two people, such as sisters, waits instead of being guessed. Nobody is in one photo twice.
- Blurs, far profiles and objects no longer make or shape a person.
- Merging two people holds, and a face rejected for two people is left alone.
- Names and corrections stay. The first start fetches 261 MB and reads the known faces again, which takes hours.

## Diagnostics is one page in HMC's menu (8.13.4)

- Diagnostics opens to its facts, with the recent log below them.
- At a stop, background work finishes its current query instead of leaving the database locked.

## The first photos after a restart are scored at once (8.13.3)

- The first files of a backup waited up to 36 s while each encoded the same rule texts; now that is done once.
- The general texts are prepared at startup.

## A phone backup is not slowed by reading text (8.13.2)

- Reading the words on new pictures waits until uploads pause, so a backup gets the whole processor.
- Joining the parts of a Live Photo no longer reads through the whole library for each file.

## A new photo is scored without reading the whole library (8.13.1)

- With automatic rules on, each upload waited while every stored picture was read; now only the new one is.
- Text in videos is read again; since 8.13.0 the reader was handed the clip instead of a still from it.

## An upload no longer waits for text recognition (8.13.0)

- A photo or video is stored and answered first; the words on it are read right after, one item at a time.
- Many photos sent at once arrive two to three times faster; searching their text works a little later.
- The queue survives a restart. Status shows how many items wait to be read.

## The picture models report nothing (8.12.1)

- The library that runs the picture models no longer sends usage events to its maker. No picture was in them.

## A meme for the Photo widget (8.12.0)

- HMeme's two picture cards carry the photo role, so the iPhone's Photo widget offers them.

## Status and the map answer at once, and Items is one form (8.11.0)

- Status shows the last count of missing thumbnails with its time; a new count runs behind the page.
- The map's pins are read faster and sent compressed, about a tenth of the size.
- Items is one form in HMC: hide, show again, change owner or delete is a choice; delete asks for its word.

## HMFoto's cards say they are photos (8.10.2)

- On this day and favourite name their role, so the phone's Photo widget can find them.
- HMeme's cards carry none: the phone does not offer memes as photos.
- The household's home may carry its region (contract 2.28), and the map keeps drawing it.
- Declares contract 2.29.

## The old plugin settings are gone (8.10.1)

- HMC's settings no longer show the three "moved to Plugins" entries: Telegram token, Imgflip name and password.
- **Operator:** an install older than 8.07.0 updates to 8.10.0 first, or enters them again under Plugins.

## Photos offline on the phone (8.10.0)

- Contract 2.25: every photo is carried to the phones, not only albums.
- Each photo carries its thumbnail and its original as two storage classes.
- Defaults: thumbnails carried up to 300 MB, originals kept once viewed up to 5 GB.
- A file's age reads when the photo was taken, not when it arrived.
- The revision log is kept by database triggers, whichever route or job wrote.
- A hidden or binned photo leaves a reader's phone; an admin keeps it.
- A photo edit or delete takes `If-Match` and answers its `ETag`.
- Vendored hmkit tools moved to 7.38.0.
- refs labmk/hmkit#645

## Widgets and wallpaper (8.09.0)

- Contract 2.22: an on-this-day and a favourite card for HMC's widget feed.
- Favourites and every album are wallpaper sources.
- A 2880 px wallpaper copy is made on first request and kept, never for the whole archive.
- A HEIC original is never sent to a screen; its JPEG copy is.
- Vendored hmkit tools moved to 7.37.0.

## Nightly duplicate check, one-page menus (8.08.0)

- Duplicates is one page: last check, schedule, Check now, Merge, the schedule form.
- The duplicate check runs every night at 03:30 and only counts unless merging is chosen.
- Translations is one list with its upload; Create missing thumbnails is a button on Status.

## Plugins in the app's menu (8.07.0)

- The Telegram token and the Imgflip login are set in the app's own menu under Plugins, by the admin, once for the household.
- Telegram: Bot facts, a Token form with an off switch that keeps the token, the Chats to approve or revoke.
- Imgflip: a form with the username and a write-only password.
- Values are the app's own rows, a secret sealed with the new deploy secret `HMEDIA_SEAL_KEY`; no page reads one back.
- What HMC held is taken once at the first start; the old settings stay declared one release, labelled as moved.
- refs labmk/hmkit#613

## AI through HMC's gateway (8.06.0)

- Text and picture description are asked of HMC (`POST /_hmc/ai/run`); HMC picks the model and climbs its ladder.
- The app holds no provider key and no provider code; the three key settings and the Anthropic SDK are gone.
- The description names the model HMC ran. Picture search and text recognition stay in the app.
- Contract 2.20; the vendored contract checks and `hmai.py` follow hmkit 7.29.0. refs HMC#658

## The bot wears the deployment's icon (8.05.0)

- The Telegram bot's profile photo is the deployment's icon, by profile.
- Set when HMC's token is taken: at enroll, and for a bot connected before.
- Once per token and photo; a refusal is tried at the next start.

## Documentation in the shared structure (8.04.3)

- README, user, architecture, operations, development and agent files written from the code.
- Architecture notes, requirements, reference, scaling, rename and feature notes moved to `the archive`.
- Photo correction keeps its plan in `docs/plans/289-photo-correction.md`.
- The requirements traceability test went with the requirements document.

## Finished plans retired (8.04.2)

- Finished plans moved to the `the archive` repo; routing lines no longer cite them.

## Grey tiles fill in where the flick stops (8.04.1)

Operator, 2026-12-09, on hmfoto's real library: scrolling scrolls, but leaves grey sections that do not fill until scrolled further down.

- **The trigger was the loader line under the ghosts.** On the real library tiles are drawn large, so a page of forty ghosts is taller than three screens. A flick that stopped inside them left the loader beyond the observer's two-screen margin, and nothing asked for the page. The 200 invented photos of 8.04.0's check were small tiles, where the loader always stayed close.
- **The first ghost is now the edge** (`timelineEdge`): it is observed beside the loader, and the after-page re-check measures from it. It is in view whenever any ghost is.
- Measured on a copy of hmfoto's database (26,419 photos), 390 px @3x, fifteen flicks of 3,600 px: Chromium 8 flicks still grey after 2.5 s before, 0 after; WebKit 0 after.

## The timeline never waits on a tile (8.04.0)

hmfoto's web timeline is fine again after 8.03.1, but a flick still stopped on tiles not loaded yet. The phone app shows empty tiles and fills them in, low to high resolution. The web now does the same.

- **Empty tiles for the page that is coming** (`paintGhosts`). One page of grey squares follows the last real tile while there is more, so momentum runs on into tiles that fill in instead of stopping at a "Loading" line. They are `.tile-ghost`, not `.meme-card`, because selection, the scrubber and every count read `.meme-card`.
- **The list kept stalling at the end of a page**: IntersectionObserver reports a change, and a sentinel still inside the margin after a page landed reported nothing. The page now checks after each load and asks again. A failed page is not retried in a loop.
- **Two screens ahead** (`rootMargin: 200%`) instead of 600px, which on a dense grid was three rows.
- **Thumbnail first, sharp where it shows** (`sharpTiles`). A grid tile starts on the 200px thumbnail (~6 KB) loaded eagerly. The `card` rendition (~120 KB) is decoded off-screen and swapped in only for a tile near the screen and drawn wider than 240 device pixels. A failed swap keeps the thumbnail.
- Album skin: a tile whose picture is still on its way is the same grey square, not a gap. Other skins keep a clear ground, so transparent PNGs do not sit on grey.

**The 120 Hz Safari trick (rida.dev, "bypassing iOS Safari 60 fps limit") does not apply.** It lifts the 60 Hz cap on `requestAnimationFrame` and touch events for JS-driven rendering (an invisible scroller read in a `MessageChannel` loop, drawing into an `OffscreenCanvas`). Native scrolling is the compositor's and already runs at 120 Hz, which is what the timeline uses. The trick costs a busy core and heat, and relies on WebKit behaviour Apple can change. Its general advice is what this release follows: leave scroll and momentum native, keep listeners passive, and do the work off the scroll path.

## ui_check matches the app again (8.03.2)

Build queue item "ui_check: triage its findings". Seeded memes scratch, Chromium and WebKit, phone and desktop: 52 problems on main, 0 after. All harness drift, no app bug.

- Card-bars still expected a tap on a still to do nothing; since hmedia#179 it opens the viewer.
- That open viewer swallowed clicks in every later check: a stopped check now reloads the page.
- A stop names the locator it waited for.
- Heart and Select are bar buttons again (8.03.0); the 8.02.0 Tools-menu harness edits are reverted.
- Scrubber: the compact bar (both profiles) has none by design; noted, not failed.
- Map 404: memes has no map module; the check opens the map only where `app.has('map')`.
- Share: `governed` is always true since 7.00.0; Send to an hm app is now expected.
- Share: the posted file may be JPEG, PNG or the seeded MP4; WebKit closes its stubbed menu.
- The left-open share menu was what painted over the select bar in WebKit.
- Select bar: Album buttons hidden without an albums module are no longer measured.
- File pickers: archive, restore and translation left with Administration; Create's own-background picker is measured.


## Native threads fit the pod's CPU quota (8.03.1)

"hmfoto is extremely slow accessing via web, iOS app is fine."

- Measured on hmfoto's log: the timeline took 16 ms idle, 2.5 s while HMC's classify and ingest ran.
- `/api/health` went from 4 ms to 622 ms median when both ran; 16,529 periods throttled in 13 h.
- Cause: OpenBLAS, OpenMP and OpenCV sized pools from the host's 6 cores in a 2-CPU pod.
- CFS throttled the whole cgroup, the event loop with it.
- In a 2-CPU scope a 6-thread matmul took loop latency from 3 to 93 ms; 1 thread, 3 ms.
- `app/cpu_quota.py` defaults every pool to quota minus one, before numpy loads; a set variable wins.


## Wrench holds Describe and Remove dust, toggles in Describe, a bigger map (8.03.0)

Operator, 2026-12-07.

- The wrench holds Describe and Remove dust only, and is the bar's last icon.
- Heart, labels, RU/EN, grouping, order, grid size and select are back in the bar.
- On a phone the compact bar keeps no gap, so eight 44px controls stay one row.
- Account menu: Account, About, App settings (admins), Reload, Sign out.
- Describe shows the heart and the Art and Food toggles; needs-text sends their state.
- Map: no places list; the map takes the screen's height; a place scrolls into view.

## ui_check's run time is bounded (8.02.5)

A full ui_check run passed seven minutes: each moved control waited out Playwright's 30s default.

- An action waits 8s (`ACTION_MS`), a check 60s (`CHECK_LIMIT_S`), then it is reported.
- Each check prints its time to stderr; checks over 20s are noted.
- `ENGINES` runs one engine; two instances run the engines side by side.
- Both engines at once on one instance read each other's edits; the docs say so.
- Measured on `seed.py memes`: chromium 361s and webkit 310s in parallel, 374s wall.
- Left for triage: Chromium 17 problems, WebKit 29, the same with 30s waits.

## real_upload_check counts what the app counted (8.02.4)

real_upload_check reported every batch short. The script was wrong, not the app.

- It counted per-file rows; finished rows are removed, so it counted 0.
- Counts now come from `app.lastUploadSummary`, the record the diagnostics package keeps.
- Batches follow the server's ceiling (500), not a literal 100.
- `seed.py gallery` invents the gallery: JPEG with orientation, spaced PNG names, HEIC.
- `seed.py memes` seeds ui_check: six pictures and a clip.
- The album seed retries the "no item you may see" answer seen right after a start.
- Verified, Chromium and WebKit, 50 files, ceiling 40: 0 problems.

## upload_check and image_check follow the screens (8.02.3)

Both harnesses passed sign-in in 8.02.1 and then waited for screens that had changed.

- upload_check fires `change` after setting files; Upload stays disabled until something is chosen.
- The over-ceiling batch reads the server's ceiling (500), not a literal 100.
- Queued count comes from the overall line; finished rows are removed by design.
- A bare "Failed" is looked for in the summary, where the per-row statuses went.
- image_check checks the viewer's image; a tile opens the viewer since hmedia#179.
- Verified on a scratch photos instance, Chromium and WebKit: both 0 problems.

## Harness fixtures from a seed (8.02.2)

Six harnesses failed after sign-in for want of data: albums, labels, places, Live pairs and a
Telegram export were seeded by hand from prose recipes, and tg_import_check read a real export
from a home directory. `tools/seed.py` makes each one's data from invented colours.

- `seed.py` recipes: albums, album-edit, labels, places, live, telegram.
- `seed.py state` adds a `home` to mock-hmc's app state; only HMC writes `home`.
- A chapter names its 1-based position in the album, not a photo id.
- albums_check presses Everything by its action; Rename and Delete album share the bar.
- Verified on a scratch photos instance: albums_check 68 ok, album_edit_check 20 ok per engine.
- labels_check 64 ok, map_zoom_check, live_check and tg_import_check 0 problems.

## Harnesses sign in with the cookie (8.02.1)

hmedia has no sign-in page (7.00.0), so the 16 browser harnesses that filled `#login-form` could not
get past their first step.

- Each harness adds `shot_auth.cookie(BASE)` to its context; recipes mount the vendored token module.
- manage_check drops the password, account-creation and settings-form checks, which no longer exist.
- manage_check runs against a memes-profile instance; its docstring now says so.
- The plain-user run signs in with a `user`-level token; image_check expects `hm_access`.

## Tools menu, a four-item account menu, menu places (8.02.0)

Operator, 2026-12-07 (hmkit 7.03.0, contract 2.2; `blocks/ui.md` "Behind the account button" and
"Tools go behind the wrench"): tools were in two places and in neither the one a person looks for.

- Account menu is Account, About, Reload, Sign out. Describe and Remove dust left it.
- One wrench button (`tools`, "Tools") right of the search field, in both timeline bars, opens a
  dropdown built on open: Describe a {sg}, Remove dust and spots, favourites, one item per label,
  RU/EN (memes), grouping, order, grid size (full bar), select. A dot shows while a filter is on.
- The loose heart, label, RU/EN, grouping, order, grid-size and select buttons are gone from the
  bar, so it no longer wraps on a phone. Handlers and state are unchanged; Random keeps its own
  heart and RU/EN, Places its label buttons.
- Contract 2.2: `status` is placed `status`, `diagnostics` `observability`, `telegram` and the
  `imgflip_username` setting `plugins`; the document declares 2.2. hmkit re-vendored at 7.03.0.
- New string `nav.tools` in every language table (Tools, Werkzeuge, Инструменты).
- The Tools menu hangs from the wrench's left edge and is pulled back on screen when it is
  opened: anchored at the right like the account menu, it ran 148px off the left of a 390px phone
  (found by rendering it, elementFromPoint at each item, Chromium and WebKit).

---


## Light and dark only (8.01.0)

Operator, 2026-12-06 (hmkit 7.01.0): Tron is dropped to concentrate on a proper light and dark,
after a UI-slop audit that also removed small-caps labels from the kit.

- `vendor/tron.css` is no longer linked or precached; the appearance choice is System, Light, Dark.
- A device or household that had Tron reads as System; the views theme has no Tron accent.
- Skins lose their `:not([data-theme="tron"])` guards and rule 4; `ui_check` measures two themes.
- Group and chapter headings in the grid are sentence case, no letter-spacing.

## Contract 2.0 (8.00.0)

hmkit 7.00.0 (HMC#527, hmkit docs/contract-2.0-plan.md step 2): HMC speaks one contract major, and
2.0 removes the one-time `app/import` that carried the 1.x stores to HMC.

- Declares contract 2.0; vendors hmkit 7.00.0 at 145e7ec, including `hm-bar.js` in both copies.
- The hand-over of `app_settings` rows and the Telegram token file to HMC is gone.
- Runs only against an HMC on 2.0: a 1.x HMC refuses it at enrol.
