"""What this deployment is for.

One image, deployed several times, each holding a different kind of thing. A
PROFILE is the answer to "what is this one" and it decides four things
together: the modules that exist, the extra fields an item carries, the
analysers that run when something is uploaded, and the words the interface
uses for its curated section.

WHY A CLOSED SET IN CODE, and not a schema an administrator builds. The moment
people can declare their own field types this stops being an archive and
becomes a database product: every screen has to cope with anything, no
migration can be reasoned about, and no test can enumerate the cases. Two
profiles reviewed like code beats an editor nobody can test. See
`hmkit blocks/onboarding.md` §1b.

WHY NOT ONE DEPLOYMENT WITH EVERYTHING SWITCHED ON. Measured and rejected: the
resource case did not survive the numbers (the shared model is ~600 MB on a
62 GB host), while the cost was a single authentication boundary around both
an internet-facing archive and the most sensitive one in the house.

THIS FILE MENTIONS NO HOSTNAME AND NO DEPLOYMENT. The kit is going to be open
sourced, so a profile must be as meaningful on `http://192.168.1.40:8080` as
it is here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class Field:
    """One attribute that only some kinds of item have.

    Stored in `Item.attrs` as JSON, never as a column: sixty nullable columns
    to serve every profile is the shape this design exists to avoid. The few
    that must be filtered get SQLite generated columns over `attrs` and are
    indexed like anything else; everything here is searchable already, because
    every attrs value goes into the full-text index (app/database.py).

    `kind` is what the interface draws, not what SQLite stores - JSON has no
    opinion about whether a string is one line or twenty.
    """

    key: str
    label_key: str
    # line | text | number | place | flag
    #
    # `place` is the one that carries weight: it stores a KEY from the bundled
    # reference (app/places.py) and never a label or coordinates, so a stored
    # place always exists, always agrees with its own pin, and reads in the
    # language of whoever is looking. A forged key stores nothing.
    kind: str = "line"
    placeholder_key: str = ""


@dataclass(frozen=True)
class Noun:
    """What this deployment calls the thing it holds, in each language.

    WHY A TABLE AND NOT ONE WORD. Until 4.1.0 the interface said "meme"
    everywhere - `Upload Memes`, `No memes`, `Delete this meme?` - on all four
    deployments, because only the COLLECTION name was ever made per-profile.
    A recipes archive telling you to "upload some memes" is not a cosmetic
    fault: it is the app telling a person they are in the wrong place.

    English needs two forms. **Russian needs five and a gender**, and skipping
    that is how you get `Нет мем` where the language wants `Нет картин`:

      `нет` takes the GENITIVE PLURAL      -> мемов / картин / рецептов / фотографий
      `удалить этот` takes the ACCUSATIVE  -> мем / картину / рецепт / фотографию
      and the demonstrative agrees in GENDER -> этот мем / эту картину

    So the table carries the forms the strings actually use, and the strings
    carry `{sg}`, `{pl}`, `{gen_pl}`, `{acc_sg}`, `{this_acc}` rather than a
    noun. A fifth profile adds a row here and translates nothing.
    """
    sg: str                 # one of them, nominative
    pl: str                 # several, nominative
    gen_pl: str = ""        # "no ___", "5 ___"; English reuses `pl`
    acc_sg: str = ""        # "delete this ___"; English reuses `sg`
    this_acc: str = ""      # the demonstrative agreeing with acc_sg (ru only)

    def forms(self) -> dict:
        return {
            "sg": self.sg,
            "pl": self.pl,
            "gen_pl": self.gen_pl or self.pl,
            "acc_sg": self.acc_sg or self.sg,
            "this_acc": self.this_acc or "this",
        }


@dataclass(frozen=True)
class Profile:
    """One kind of archive.

    `key`      what the deployment is configured with, and what /api/version
               reports. Stable for ever: it is written into stored rows.
    `kind`     the value every item in this deployment carries. Deliberately
               the same for every row - a deployment holds ONE kind, and the
               column exists so the federation contract can say what an item
               is without the reader knowing which app answered.
    `fields`   extra attributes beyond the universal ones, stored in
               `Item.attrs`. Empty for memes, which is the point: the meme
               profile is the whole app as it stands today.
    `analysers` the upload defaults. Text recognition can be overridden in
               Settings; names keep the registry importable without models.
    `modules`  what the interface offers at all. Absent means NOT DRAWN -
               never greyed out, which would be a promise the deployment did
               not make.
    """

    key: str
    kind: str
    # WHAT THIS KIND OF ARCHIVE IS CALLED. The product is hmedia; a deployment
    # has its own name, and before this they were the same string in
    # forty-seven places - which is exactly why they could not be told apart.
    # Overridable per deployment with APP_NAME.
    app_name: str = "HMedia"
    # WHAT THE INTERFACE CALLS THIS KIND OF DEPLOYMENT, which is not the
    # profile KEY. The key is deployment identity - it is in `PROFILE`, in a
    # manifest, in `/api/version` - and renaming it breaks a running system,
    # exactly as the 3.6.0 rename found. The label is what a person reads on
    # the setup screen, and it may change freely.
    label: str = "Media"
    # The word for one of these, per language. See `Noun`.
    nouns: dict = field(default_factory=dict)
    # The biggest single file this kind of archive accepts, or 0 for the
    # deployment default. A photo is not a meme: 10 MB is generous for one
    # and refuses an ordinary phone picture at 48 MP.
    max_file_size: int = 0
    # ONE LINE SAYING WHAT IT IS FOR. Shown in the manifest and the page
    # description, so it is the sentence a browser and a search engine see -
    # and it was "find a meme by the words inside it" on every deployment,
    # including the ones that hold no memes.
    tagline: str = "A private media archive"
    fields: tuple[Field, ...] = ()
    analysers: tuple[str, ...] = ("ocr", "clip")
    modules: tuple[str, ...] = ()
    skin: str = "default"
    # HOW MUCH CHROME THE TIMELINE CARRIES. "full" is the bar every archive
    # grew up with: a search field, a column count, the heart, the grouping
    # word, select, and the year scrubber on the right edge. "compact" is
    # HMfoto's (hmedia#217, hmobile#151): four equal icons - search, heart,
    # headings, select - with the search field opening only when asked for,
    # and no scrubber. A photo library is browsed by scrolling and found by
    # searching; the year strip and the column count were a second and a
    # third way to do what pinch and search already do, in the one row a
    # phone has. A property of the deployment, like the skin, so the native
    # clients read the same answer (`api/views.py`). Every archive here is
    # compact since 6.29.0 (hmedia#221, hmobile#153/#154): the operator asked
    # the paintings, recipes and memes archives to match photos. "full" stays the default, the
    # answer an older client and a new profile get until someone chooses.
    timeline_bar: str = "full"
    # LABELS (6.44.0, docs/architecture.md): the shelves an item can be put on
    # inside this one library, in toolbar order. HMfoto's are `art` and
    # `food`, which replaced the hmart and hmfood deployments (operator,
    # 2026-11-14): a picture lives in one place and a button narrows to it.
    # Also the ingest hints that label (contract 1.48 `ingest.labels`).
    labels: tuple[str, ...] = ()
    # The labels whose items are READ FOR TEXT whatever the OCR switch says.
    # A recipe card is words; hmfood searched them, and the photos default
    # (no OCR, see the photos profile) would have lost that.
    ocr_labels: tuple[str, ...] = ()


# The registry: two profiles. `recipes` and `paintings` were two more until
# their deployments were retired into the `food` and `art` labels of photos
# (docs/architecture.md).
PROFILES: dict[str, Profile] = {
    "memes": Profile(
        key="memes",
        nouns={
            "en": Noun(sg="meme", pl="memes"),
            "ru": Noun(sg="мем", pl="мемы", gen_pl="мемов", acc_sg="мем", this_acc="этот"),
            # German nouns keep their capital and carry a gender, so the only
            # gendered word a string may use is `this_acc` (api/i18n_de.py).
            "de": Noun(sg="Meme", pl="Memes", this_acc="dieses"),
        },
        label="Memes",
        kind="meme",
        app_name="HMeme",
        tagline="Find a meme by the words inside it",
        # No extra fields: everything a meme has - the text read off it, what
        # it is said to be, when it is from - is universal and already a
        # column.
        fields=(),
        analysers=("ocr", "clip"),
        # `bulk` ADDED (hmedia#97, 2026-09-19), one of four profiles picking
        # up multi-select in the same pass rather than only the ones with
        # extra fields. WITH NO `fields` OF ITS OWN, the route still does
        # something real: `/bulk/attrs` also carries `when` (the file-created
        # date), which is a universal column, not a profile field - a batch
        # of memes with a wrong scan date corrects the same way a batch of
        # photos does. The client's quick modify sheet always draws that
        # date input regardless of `field_keys()`, so a fieldless profile gets
        # a working, non-empty sheet rather than the `bulk.nofields` empty
        # state - that fallback exists for the OTHER bulk surface, the
        # full-page editor at `#bulk` (`loadBulkView` in app.js), which has no
        # date field and nothing to offer when `fields` is empty; it is
        # unreached by any nav button on every profile, memes included.
        modules=("timeline", "random", "create", "ai", "bulk"),
        # Density only: no gap between memes, the card kept (6.17.1).
        skin="feed",
        # HMfoto's four icons (hmedia#221); Random stays the landing tab.
        timeline_bar="compact",
    ),
    "photos": Profile(
        key="photos",
        nouns={
            "en": Noun(sg="photo", pl="photos"),
            # Фото and Foto (hmedia#269): the word people say. Russian фото is
            # neuter and does not decline, so every form is the same word and
            # only the demonstrative moves (это); German Foto is neuter (dieses).
            "ru": Noun(sg="фото", pl="фото", gen_pl="фото", acc_sg="фото", this_acc="это"),
            "de": Noun(sg="Foto", pl="Fotos", this_acc="dieses"),
        },
        label="Photos",
        kind="photograph",
        app_name="HMFoto",
        tagline="The family's photos, and who is in them",
        # ONE FIELD, and it is where. `occasion` and `note` went in 5.4.0
        # (hmedia#101) on the measurement: **0 of 103 photos had either**,
        # and a field nobody fills makes every screen longer for nothing - the
        # same reason `medium` and `dimensions` came off paintings. What they
        # were for is `description`, which every profile has and which the
        # model can propose.
        #
        # `who` is deliberately NOT a field either - people are a table, not a
        # string, because a name typed into a box cannot be the same person
        # twice. See `models.Person`.
        fields=(
            Field("where", "photo.where", kind="place"),
        ),
        # NO OCR BY DEFAULT, the first profile to say so rather than inherit
        # it. Measured on this image: 0.73s per picture, which over a family
        # library of 30,000 photos is about six hours of reading the
        # occasional street sign. Nobody searches a photo for the words
        # in it. CLIP stays, because "the one at the beach" is exactly what
        # somebody types and exactly what it answers.
        #
        # `profiles.runs()` had no caller until this profile needed one - it
        # declared an intention that nothing honoured, and every deployment
        # ran every analyser regardless.
        # Superseded as a prohibition on 2026-10-25: the operator wants words
        # in photos searchable. Keep the historical default; the durable
        # Settings toggle now decides whether to run OCR and backfill blanks.
        analysers=("clip",),
        # 90 MB. A 48 MP JPEG is 20-30 MB and a short
        # clip off a phone passes 50 without trying, so the meme-sized ceiling
        # refused ordinary family photos. Deliberately UNDER Cloudflare's
        # 100 MB body limit: a number above that would not raise the ceiling,
        # it would only move the failure from a clear message here to a 413
        # from the edge with nothing of ours attached to it.
        max_file_size=90 * 1024 * 1024,
        # `faces` arrived with its model and its review screen (6.41.0): the
        # People menu is where what the machine got wrong is put right.
        # `bulk` IS DECLARED AND HAS NO NAV BUTTON, deliberately. Editing
        # several photos is not a place you navigate to; it is something
        # you do to what is already on the screen. It lives in the timeline as
        # a selection, over the results you have just narrowed down - the iOS
        # Photos shape - rather than as a menu item that opens a second,
        # separate search. The module still gates the ROUTES, which is what a
        # module is for; where the control lives is the nav's business.
        #
        # NO RANDOM (hmedia#217). A random photo is a meme archive's
        # landing page, not a family album's: here it was a full-screen
        # takeover in front of the gallery, and the operator asked for it to
        # go with its button. HMfoto opens on its photos.
        modules=("timeline", "ai", "map", "bulk", "people", "faces", "collections", "corrections"),
        skin="album",
        timeline_bar="compact",
        labels=("art", "food"),
        ocr_labels=("food",),
    ),
}

DEFAULT_PROFILE = "memes"
# What the app calls itself until a profile is chosen (`app_name`).
UNCHOSEN_NAME = "HMedia"


def get(key: Optional[str] = None) -> Profile:
    """The profile for a key, falling back to the default.

    An UNKNOWN key falls back rather than raising, and that is deliberate: this
    is read on the request path, and a typo in a deployment's configuration
    must not take the app off the air. It is reported instead - `is_known()`
    is what the health and version routes use to say so out loud.
    """
    return PROFILES.get(key or DEFAULT_PROFILE, PROFILES[DEFAULT_PROFILE])


def is_known(key: Optional[str]) -> bool:
    return (key or DEFAULT_PROFILE) in PROFILES


# EVERY MODULE NAME THERE IS. A closed set, for one reason: `has_module` takes
# two strings and swapping them is silent - `has_module(profile, module)`
# resolves an unknown profile to the default and then asks whether the
# profile's NAME is in its module list, which is False every time. The module
# is simply off, everywhere, with nothing said. Both new modules in phase 5
# were written that way round first.
MODULES = frozenset({
    "timeline", "random", "create", "ai", "map", "bulk",
    # phase 6. `people` is naming who is in a photo; `faces` is finding
    # them automatically (6.41.0, app/faces.py, docs/architecture.md).
    "people", "faces",
    # hmedia#233: albums, an ordered set of photos with chapter names
    # (app/api/collections.py, docs/architecture.md).
    "collections",
    # hmedia#289: dust and spot correction, reviewed before it changes a picture
    # (app/api/corrections.py, the retired photo-correction plan). Photos only.
    "corrections",
})


def app_name(key: Optional[str] = None) -> str:
    """WHAT THIS DEPLOYMENT IS CALLED, in one place.

    `APP_NAME` where a deployment sets one, the profile's own name otherwise.
    It was written out at four call sites - the page shell, `/api/version`,
    the i18n table and the passkey prompt - and a fifth caller wrote one
    archive's name as its fallback instead, which is how a deployment's name
    ended up in another household's keychain.
    """
    from app.config import settings
    if settings.APP_NAME:
        return settings.APP_NAME
    # NO PROFILE CHOSEN YET: the software's name, not one profile's. A fresh
    # install greeted a stranger by one profile's name on the setup page, before page two
    # had asked what the archive holds. Since 7.00.0 the profile is the
    # environment's PROFILE or, with none, the stored row (`adopt_stored`).
    if not (key or settings.PROFILE):
        return UNCHOSEN_NAME
    return get(key or settings.PROFILE).app_name


def max_file_size(key: Optional[str] = None) -> int:
    """The biggest single file this deployment accepts.

    The profile's own ceiling where it sets one, the deployment default
    otherwise - so a photos archive takes a 48 MP JPEG and a memes one
    still refuses somebody's holiday video by mistake.
    """
    from app.config import settings
    return get(key).max_file_size or settings.MAX_FILE_SIZE


def has_module(name: str, key: Optional[str] = None) -> bool:
    """Does this deployment have `name`?

    Raises on a module nobody has ever declared, because the alternative is
    the silent False above. A typo in a module name is a feature that never
    appears and never explains why.
    """
    if name not in MODULES:
        raise ValueError(
            f"unknown module {name!r}; known: {', '.join(sorted(MODULES))}. "
            "Arguments are (module, profile) - swapping them fails silently, "
            "which is what this check exists to prevent."
        )
    return name in get(key).modules


def field_keys(key: Optional[str] = None) -> tuple[str, ...]:
    """The attrs keys this deployment accepts. A CLOSED SET.

    Everything that writes attrs filters through this, so a key the profile
    does not declare cannot be stored - which is what keeps `attrs` a typed
    thing rather than a bag anybody can put anything in.
    """
    return tuple(f.key for f in get(key).fields)


def runs(analyser: str, key: Optional[str] = None) -> bool:
    """The profile's analyser default, before deployment overrides.

    OCR call sites use app.ocr_settings for the durable runtime switch.

    Reading it through here rather than testing the profile key means adding a
    profile never means finding every `if profile == "memes"` in the codebase -
    which is the shape that makes a registry worth having at all.
    """
    return analyser in get(key).analysers


def labels(key: Optional[str] = None) -> tuple[str, ...]:
    """The labels an item of this deployment may carry; empty means none.
    No key is THIS deployment, not the default profile."""
    from app.config import settings
    return get(key or settings.PROFILE).labels


def reads_text(label: Optional[str], key: Optional[str] = None) -> bool:
    """Whether an item with this label is read for text whatever the switch."""
    from app.config import settings
    return bool(label) and label in get(key or settings.PROFILE).ocr_labels


async def adopt_stored(db) -> str:
    """At startup: the environment's PROFILE wins; with none, the profile the old first-run flow's
    page two stored (`app_settings.profile`, written until 7.00.0) is kept.

    **Why it stays** (hmedia#281): there is no first-run flow any more, but a deployment made
    with no PROFILE in its manifest has its profile only in that row. Dropping the read would have renamed
    the archive to the software's own name (`UNCHOSEN_NAME`) on the day of the upgrade. The row
    is never written now; a manifest that sets PROFILE retires it.
    """
    from sqlalchemy import text
    from app.config import settings
    if not settings.PROFILE:
        try:
            row = (await db.execute(text(
                "SELECT value FROM app_settings WHERE key = 'profile'"))).first()
        except Exception:               # a database with no settings table yet
            row = None
        if row and is_known(row[0]):
            settings.PROFILE = row[0]
    return get(settings.PROFILE).key
