from pathlib import Path
from pydantic_settings import BaseSettings
from typing import List, Optional
import os


def _read_version() -> str:
    """The repo-root VERSION file is the single source of the version number.

    It was previously written out in four places (config.py, main.py, .env.example
    and the deployment label) which is drift by construction: the image tag is
    derived from it (0.1.1 -> :v011), so they must not be able to disagree.
    """
    for candidate in (
        Path(__file__).resolve().parent.parent / "VERSION",        # in-image: /app/VERSION
        Path(__file__).resolve().parent.parent.parent / "VERSION",  # repo checkout
    ):
        if candidate.is_file():
            return candidate.read_text().strip()
    return "0.0.0"


# Read once, at import. Deliberately NOT a Settings field: a pydantic-settings
# field is overridable from the environment, and `.env.example` shipped a
# `VERSION=0.1.0` line - so anyone who copied it as the README instructs got a
# `/api/version` and a `/api/health` reporting a build that was not running.
# A version you can override is a version that lies, which is the exact drift
# the single-source rule exists to prevent.
APP_VERSION = _read_version()


class Settings(BaseSettings):
    # Application
    #
    # APP_NAME IS DECLARED ONCE, further down. It was declared twice - here
    # with one archive's name and there as "" - and Python keeps the LAST one,
    # which is the only reason each deployment is called its own name. A
    # duplicate field is not an error and the winner is decided by file order,
    # so the dead one sat here reading like the default for as long as it took
    # somebody to grep for the string.
    DEBUG: bool = False
    PORT: int = 8000
    
    # Database
    DATABASE_URL: str = "sqlite+aiosqlite:///./data/hmeme.db"
    
    # Security. EMPTY BY DEFAULT: `_ensure_secret_key()` below generates one
    # and keeps it next to the database. It signs the read-only API's picture URLs
    # (app/api/v1.py); sign-in is HMC's token, not a session this app signs
    # (hmedia#281). It used to default to a string printed in this repository, and
    # nothing refused it.
    SECRET_KEY: str = ""

    # CORS
    CORS_ORIGINS: List[str] = ["http://localhost:3000", "http://localhost:8080"]
    
    # File Storage
    UPLOAD_DIR: str = "./data/memes"
    THUMBNAIL_DIR: str = "./data/thumbnails"
    # SCALED COPIES FOR SHOWING, between the 200px thumbnail and the original.
    #
    # The timeline served the ORIGINAL for every picture until 4.7.0, which on
    # a photo archive means 4.5 MB per card - measured on hmfoto, where a
    # screenful is 30-45 MB and a full-resolution decode each. Reported as "no
    # thumbnails, full size photos are provided straight in the timeline" and,
    # in the same breath, "CPU spikes in the browser and extremely slow".
    #
    # Its own directory, like every other derived tree: renditions are
    # re-creatable from the originals, so they are excluded from backup the
    # way thumbnails are.
    RENDITION_DIR: str = "./data/renditions"
    OCR_DIR: str = "./data/ocr"
    # Backgrounds the household keeps for making memes. Its own
    # directory rather than a corner of the meme store: a template is
    # not a meme, it is never in the timeline, and mixing them would
    # put every template into the archive's own counts.
    TEMPLATE_DIR: str = "./data/templates"
    # `admin.backup` (contract 1.3, app/snapshots.py): where snapshots land,
    # the contract's `storage.snapshots`, and how many routine ones are kept.
    # Inside data on purpose: HMC mounts it over its parent, so the host side
    # stays flat and nothing is backed up twice.
    SNAPSHOT_DIR: str = "./data/backups"
    BACKUP_KEEP: int = 3
    # Memology: the curated canon. Its own directory for the same
    # reason it is its own table - an entry outlives the meme it was
    # promoted from, so it cannot share that meme's file.
    # 10 MB is a meme. A PHOTO off a modern phone is not: 12 MP HEIC is
    # 3-5 MB, a 48 MP JPEG is 20-30, and a short clip passes 50 without
    # trying. So the ceiling is per PROFILE (`profiles.max_file_size`) and this
    # is only the default for a deployment whose profile does not raise it.
    #
    # It is still a real limit rather than a formality: the Cloudflare edge
    # refuses a body over 100 MB whatever this says, so anything larger has to
    # come over the LAN, and a number above that would only move where the
    # failure happens.
    MAX_FILE_SIZE: int = 10 * 1024 * 1024  # 10MB
    # How many files one submission may carry. 100 was chosen when a batch was
    # a handful of memes; a phone gallery selection is routinely several
    # hundred, and being sent back to pick them again in groups is the whole
    # friction. Over this the browser takes the first N and SAYS SO.
    MAX_FILES_PER_BATCH: int = 500
    # heic/heif are what an iPhone produces by default. They are transcoded to
    # JPEG on the way in (see app/api/memes.py) rather than stored as-is,
    # because Chrome and Firefox cannot display HEIC at all - a stored original
    # would be an archive entry that half the household sees as a broken image.
    ALLOWED_EXTENSIONS: List[str] = ["jpg", "jpeg", "png", "gif", "webp", "heic", "heif",
                                     # Video is a meme too (2.4.0). `mov` is
                                     # what an iPhone shoots; `mkv` is left out
                                     # because it holds codecs a browser will
                                     # not play, and storing a meme the app
                                     # cannot show is not support for it.
                                     "mp4", "m4v", "mov", "webm", "3gp"]

    # Video, and animated GIFs, get their own ceiling: 10 MB is a generous
    # still picture and a very short clip. Bounded at 50 rather than the
    # Cloudflare edge's 100 MB, because the edge counts the whole multipart
    # body and a request that dies at the edge reports nothing this app can
    # explain - so the app should refuse first, in its own words.
    MAX_VIDEO_SIZE: int = 50 * 1024 * 1024

    # A video delivered by HMC's ingest (HMC#259). That path never crosses the
    # Cloudflare edge: a phone sends to HMC, HMC delivers over the LAN, so the
    # 100 MB reasoning above does not bind it, and phone videos are hundreds of
    # megabytes. Ingest streams such a video to disk and moves it into the
    # store (`memes._OnDisk`), so the size costs disk, not memory. It is the
    # `max_bytes` the contract declares, so HMC refuses a bigger file itself.
    MAX_INGEST_VIDEO_SIZE: int = 2 * 1024 * 1024 * 1024

    # How many uploads are decoded and indexed at once (`memes._store_upload`).
    # One full-size phone photo peaks at a few hundred MB; ten together killed
    # hmfoto at 3 GiB (HMC#259). The rest wait their turn.
    UPLOAD_WORKERS: int = 2
    
    # Picture recognition (CLIP). See app/recognition.py.
    #
    # The models are NOT in the image - 606 MB of weights that never change
    # with the code - so this points at a host directory mounted read-only.
    # Absent, the feature is simply off and the app is unchanged.
    CLIP_MODEL_DIR: str = "/app/models/clip"
    # onnxruntime sizes its thread pool from the machine's cores, which inside
    # a container is the HOST's. Told explicitly, and told a number that leaves
    # room for the tesseract running beside it on the same 2-CPU budget.
    CLIP_THREADS: int = 1

    # OCR
    TESSERACT_CMD: Optional[str] = None
    
    # AI INTEGRATION HAS NO ENVIRONMENT VARIABLES, AND THAT IS THE FIX
    # (operator, hmedia#102, 5.6.0).
    #
    # There used to be six here - AI_ENABLED, three keys, a URL and a model -
    # beside an administration page that sets the same things in the database.
    # Two owners of one setting, and the environment won silently: the page
    # would let an admin choose a provider, paste a key and activate it, and
    # the describe button still answered **"The AI is switched off for this
    # archive"**, because `AI_ENABLED` defaults to False and no manifest sets
    # it. Nothing on the page said so. That is the report, in the operator's
    # words: *"administration can configure and activate agent, but it can't
    # be used"*.
    #
    # "The environment is the DEFAULT and the page overrides it" sounds like
    # the careful answer and is what produced this: a default that cannot be
    # seen, changed or overridden from the place that claims to own the
    # setting. **One owner per setting.** Which provider, which model, which
    # key and whether the whole thing is on are ALL instance settings now,
    # rows in `app_settings`, edited in Administration -> Plugins -> AI.
    #
    # Measured before removing them rather than argued about: none of the four
    # deployments set any of the six, so nothing was relying on the default
    # half.
    #
    # A REMOVED VARIABLE THAT IS STILL SET MUST NOT BE IGNORED. Pydantic
    # ignores an environment variable it has no field for - measured, not
    # assumed - so deleting these would turn "the environment silently wins"
    # into "the environment is silently discarded", which is the same fault
    # facing the other way: somebody sets AI_ENABLED in a manifest, the app
    # comes up, and the setting does nothing with nothing said. `_refuse_moved
    # _settings()` below refuses to start and names where the setting went.
    # `extra = "forbid"` was the other candidate and is wrong here: it would
    # judge every variable in a container's environment, PATH included.
    #
    # `test_no_instance_setting_has_an_environment_twin` is the guard against
    # a second owner coming back.
    
    # Observability. Prometheus, not OpenTelemetry - see app/metrics.py for the
    # reasoning. OTEL_ENABLED/OTEL_ENDPOINT were read here and used nowhere for
    # the whole life of the project; METRICS_ENABLED replaces them and is wired
    # to a real endpoint.
    METRICS_ENABLED: bool = True
    # A deliberate remote scraper. Unset means NOBODY may scrape from off the
    # LAN, never "anybody may".
    METRICS_TOKEN: str = ""

    # WHAT THIS DEPLOYMENT IS CALLED. Empty means "ask the profile", which is
    # the right answer almost always: every profile carries the name of the
    # deployment it makes. Set it to run two archives of the same kind and
    # tell them apart. The PRODUCT is hmedia and is never this string.
    APP_NAME: str = ""

    # WHAT THIS DEPLOYMENT HOLDS (app/profiles.py). One image, deployed
    # several times; this is the only thing that differs between them besides
    # the data. Unknown values fall back to the default and are reported by
    # /api/version rather than refusing to start - a typo in a deployment's
    # configuration must not take an archive off the air.
    #
    # EMPTY = the profile the retired first-run flow (5.9.0 to 6.x) stored in
    # `app_settings.profile`, read once at startup (`profiles.adopt_stored`);
    # `profiles.get("")` is the default, so every read keeps working before it is
    # answered. Set here, it wins and the stored row is ignored.
    PROFILE: str = ""

    # EMPTY BY DEFAULT, and that is the rule rather than an oversight: this
    # used to default to one particular household's hostname, which every
    # other deployment would silently inherit. No hostname, scheme or port
    # belongs in application code (`hmkit blocks/deployment.md`, "A stranger's
    # deployment") - the kit is going to be open sourced and the same image
    # has to serve `http://192.168.1.40:8080`.
    #
    # The only consumer already handles empty: the Telegram plugin refuses to
    # register a webhook and says "Set PUBLIC_URL", which is the honest
    # outcome. Our own deployment sets it in the manifest.
    PUBLIC_URL: str = ""
    
    # Plugins. Code lives in PLUGINS_DIR (shipped in the image); operator
    # secrets live in PLUGIN_CONFIG_DIR (a host mount), because a mount over
    # PLUGINS_DIR would shadow the shipped code entirely.
    PLUGINS_DIR: str = "./plugins"
    PLUGIN_CONFIG_DIR: Optional[str] = None

    # ---- the read-only API (2.4.0) ----------------------------------------
    #
    # For a wall dashboard, a script, a cron that posts the meme of the day -
    # anything that is not a person in a browser. It is a SEPARATE credential
    # from an account on purpose: a dashboard on a kitchen screen holds its
    # token forever and is read by whoever walks past, so it must not be able
    # to upload, delete, edit, or see a hidden meme.
    #
    # Unset means the whole of `/api/v1` answers **404**, never "anybody". A
    # feature that is off should be indistinguishable from one that does not
    # exist - a 401 tells a scanner there is a read-only API here worth
    # guessing at.
    API_TOKEN: str = ""
    # How long a signed image URL stays good. An `<img>` cannot send an
    # Authorization header - which is the whole reason those URLs exist - so
    # the signature is the credential, and it is scoped to ONE meme and
    # expires. A dashboard that refreshes hourly wants more than an hour.
    API_URL_TTL: int = 21600

    # HTTPS / TLS
    SSL_CERTFILE: Optional[str] = None
    SSL_KEYFILE: Optional[str] = None
    REDIRECT_HTTP_TO_HTTPS: bool = False

    @property
    def VERSION(self) -> str:
        """The repo-root VERSION file, and nothing else."""
        return APP_VERSION

    class Config:
        # NO `env_prefix`. Every setting here is read from an environment
        # variable of its own BARE name - `SECRET_KEY`, `METRICS_TOKEN`,
        # `API_TOKEN` - which is what a deployment's manifest sets. Several
        # docstrings used to name prefixed variables that have never
        # existed, so following them set nothing and the feature stayed off
        # with no error anywhere.
        env_file = ".env"
        env_file_encoding = "utf-8"


# SETTINGS THAT MOVED INTO THE APP, and where they went. Read at import so the
# refusal happens at startup rather than the first time somebody presses the
# button the variable used to control (hmedia#102).
# Since 7.12.0 the page they moved to is gone too: HMC holds all of them (Settings > Apps > this app
# > Configuration), so the text says that rather than naming an Administration fold that no longer
# exists. The name of the table stays; renaming it would break the test that pins it.
MOVED_TO_ADMINISTRATION = {
    "AI_ENABLED": "HMC, the setting `ai_enabled` (the on/off switch)",
    "AI_API_KEY": "nowhere: HMC holds the provider keys and the app calls models through its gateway",
    "AI_CLAUDE_KEY": "nowhere: HMC holds the provider keys and the app calls models through its gateway",
    "AI_GEMINI_KEY": "nowhere: HMC holds the provider keys and the app calls models through its gateway",
    "AI_API_URL": "HMC, the endpoint of the purpose `ai_text_label` or `ai_describe`",
    "AI_MODEL": "HMC, the model of the purpose `ai_text_label` or `ai_describe`",
}


def _refuse_moved_settings(env=None) -> None:
    """Fail loudly for a variable whose setting now lives in the database.

    The alternative is what pydantic does on its own: ignore it. That reads as
    working and is how somebody spends an afternoon setting a variable that
    has not been read since a release they did not follow.
    """
    env = os.environ if env is None else env
    found = [n for n in MOVED_TO_ADMINISTRATION if env.get(n)]
    if not found:
        return
    lines = "\n".join(f"  {n} -> {MOVED_TO_ADMINISTRATION[n]}" for n in found)
    raise RuntimeError(
        "These settings moved out of the environment and into HMC, where "
        "one place owns each of them (hmedia#102). Unset them in the "
        "deployment and set them in HMC instead:\n" + lines)


_refuse_moved_settings()

# The key this repository used to ship as a default. Treated as unset, so an
# old .env copied forward gets a real key instead of keeping a published one.
_PUBLISHED_SECRET_KEYS = {"your-secret-key-change-in-production",
                          "dev-secret-key-change-in-production"}


def _ensure_secret_key(s: "Settings") -> None:
    """A deployment with no SECRET_KEY gets one of its own, once.

    First run must complete with nothing but the image and a port
    (hmkit blocks/deployment.md), so "set SECRET_KEY" cannot be a step a
    stranger has to know about. And the fallback cannot be a constant: the key
    signs every session token, so a key anybody can read in the repository
    means anybody can mint an administrator's session.

    Kept beside the database, 0600, because that is the one directory every
    deployment already persists and backs up - a key that changed on every
    restart would sign everybody out each time the container was replaced.
    A deployment that sets SECRET_KEY (every one at home does) never reaches
    the file.
    """
    if s.SECRET_KEY and s.SECRET_KEY not in _PUBLISHED_SECRET_KEYS:
        return
    import secrets
    db_path = s.DATABASE_URL.split(":///", 1)[-1]
    key_file = Path(db_path).parent / ".secret_key"
    try:
        s.SECRET_KEY = key_file.read_text().strip()
        if s.SECRET_KEY:
            return
    except FileNotFoundError:
        pass
    key_file.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_hex(32)
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key + "\n")
    os.chmod(key_file, 0o600)  # the mode on open applies only on creation
    s.SECRET_KEY = key


def _default_database(s: "Settings") -> None:
    """Mounted with no DATABASE_URL: the file is named after the deployment,
    `data/<app id>.db`. The label used to ship `hmedia.db` literally; a refresh
    that took it opened an empty database beside a deployment's own (HMC op
    64, 2026-10-09). Standalone keeps the old default, so it does not move."""
    from . import mount
    if "DATABASE_URL" not in os.environ and mount.BASE:
        s.DATABASE_URL = f"sqlite+aiosqlite:///./data/{mount.APP_ID}.db"


settings = Settings()
_default_database(settings)
_ensure_secret_key(settings)