from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy import text, event
from typing import AsyncGenerator

from app.config import settings
from app.logging import get_logger

log = get_logger("hmedia.database")


engine = create_async_engine(
    settings.DATABASE_URL,
    echo=settings.DEBUG,
    future=True
)


if settings.DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine.sync_engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):
        """WAL so a reader is never blocked by the writer, and foreign_keys ON -
        SQLite does NOT enforce foreign keys by default, so every FK in
        models.py was decorative."""
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False
)


class Base(DeclarativeBase):
    pass


# The indexed text for one meme, as SQL. Written once and reused by the
# triggers and by the reconcile pass, because a definition of "what is indexed"
# that exists in five places drifts, and the failure is silent - a search that
# quietly stops matching something.
_OCR_SQL = "COALESCE((SELECT ocr_text FROM memes WHERE id = {id}), '')"
# WHAT THIS IS, as opposed to what is written on it. A separate column from
# `ocr_text` and a separate FTS column, because they answer different
# questions - and both have to be searchable, since a person typing "birthday"
# does not know or care which of the two holds the word.
_DESC_SQL = "COALESCE((SELECT description FROM memes WHERE id = {id}), '')"
# THE PROFILE'S OWN FIELDS, indexed as one blob of words.
#
# Every value, not only the ones a profile marks searchable: this SQL is baked
# into a TRIGGER at creation, so a list of keys taken from the running profile
# would go stale the moment a deployment's profile changed and nothing would
# say so. Indexing everything is profile-independent, which is the property
# that keeps the triggers honest.
#
# `json_each` over an empty object for a NULL attrs - it is NULL for every
# meme, which is most of the rows this will ever see.
_ATTRS_SQL = """COALESCE((SELECT GROUP_CONCAT(value, ' ') FROM json_each(
                  COALESCE((SELECT attrs FROM memes WHERE id = {id}), '{{}}'))), '')"""


# What the index holds. Named here so the shape probe below can compare
# against it rather than against one hardcoded column name.
FTS_COLUMNS = ("meme_id", "ocr_text", "description", "attrs")


def _refresh_for(id_expr: str) -> str:
    """UPDATE the FTS row for one meme id to match the database."""
    return f"""
        UPDATE memes_fts SET
            ocr_text   = {_OCR_SQL.format(id=id_expr)},
            description = {_DESC_SQL.format(id=id_expr)},
            attrs      = {_ATTRS_SQL.format(id=id_expr)}
        WHERE meme_id = {id_expr}
    """


# WHAT 5.3.0 TOOK OUT, named once so the migration and the FTS shape probe
# cannot disagree about it.
#
# Categories, tags and the curated collection ("Memology") are gone: measured
# on all four live deployments the day it was decided, 0 categories, 0 tags and
# 0 attachments across 19,939 items - nobody had ever made one - and the
# collection was 521 entries in one deployment, exported before this ran. The
# triggers are listed separately because a trigger outlives the table it reads
# and fails on the NEXT INSERT, not at the DROP.
# EVERY TRIGGER THE OLD SHAPE CREATED, not only the ones ON the tables being
# dropped. `memes_au` is on `memes` and SURVIVES this migration by name - but
# the copy sitting in a live database was compiled with the old refresh SQL,
# which reads `FROM tags`. Found by running the migration against a copy of the
# live archive: dropping the tables succeeded and then `ALTER TABLE memes DROP
# COLUMN ai_labels` failed with *error in trigger memes_au: no such table:
# main.tags*, because a trigger outlives the table it reads and fails on the
# next WRITE rather than at the DROP. `create_fts_table` recreates all three
# from the current definition immediately afterwards.
LEGACY_TRIGGERS = ("meme_tag_ai", "meme_tag_ad",
                   "meme_category_ai", "meme_category_ad",
                   "memes_ai", "memes_ad", "memes_au")
# Join tables FIRST: `PRAGMA foreign_keys=ON` is set on every connection, so
# dropping `tags` while `meme_tag` still references it is refused.
LEGACY_TABLES = ("meme_tag", "tags", "meme_category", "categories", "golden",
                 # 7.00.0 (hmedia#281): passkeys and the sign-in throttle went with local sign-in.
                 "credentials", "login_attempts")
# Written only by the archive importer's labeller, which asked the model for
# tags and categories. With both gone the column records nothing.
#
# 7.00.0 (hmedia#281, managed only): the credential and session columns of `users`. HMC's token is
# the only way in, so a passphrase hash, a token epoch, the per-account passkey switch and governed
# mode's two flags have nothing to hold. `is_active` stays (the system rows are inactive, and an
# inactive row is never a person). None is indexed, so DROP COLUMN is enough.
LEGACY_COLUMNS = (("memes", "ai_labels"),
                  ("users", "hashed_password"), ("users", "token_epoch"),
                  ("users", "passkeys_allowed"), ("users", "governance_disabled"),
                  ("users", "inactive"))
# `app_settings` rows 7.00.0 stopped reading: the ownership record and governed mode's marker, the
# first-run flow's three markers, the guest switch, and the values HMC holds now (purposes, theme,
# home). NOT the API-key rows or `ocr_enabled`: nothing reads them since the hand-over to HMC went
# (contract 2.0) and no migration drops them. `profile` stays: the environment decides, the row is inert.
LEGACY_SETTING_KEYS = ("hmc_meta", "governed_backup_admin", "allow_anon", "onboarding_step",
                       "onboarding_done", "onboarding_cutover", "ai_embed_image", "ai_ocr",
                       "ai_text_label", "home", "theme")
# (The AI fold's provider, model and local-address rows are NOT here either: nothing reads them.)


async def drop_legacy(db: AsyncSession) -> list[str]:
    """Remove what 5.3.0 deleted. Idempotent, and silent once it has run.

    Runs BEFORE `create_fts_table`, in that order and not the other way round,
    and every trigger goes FIRST inside it: the copies in a live database were
    compiled with the old refresh SQL and read `FROM tags`, so the next write
    to `memes` after the tables go fails inside a trigger - which is the
    loudest possible place and the hardest to read. `create_fts_table`
    recreates them from the current definition on the same boot.

    A DROP is not what `ensure_columns` does and does not belong in its list -
    that one is additive by contract, is safe on every boot for ever, and says
    so. This is a one-way migration and reads like one.
    """
    dropped = []
    for trig in LEGACY_TRIGGERS:
        await db.execute(text(f"DROP TRIGGER IF EXISTS {trig}"))
    for table in LEGACY_TABLES:
        rows = (await db.execute(text(f"PRAGMA table_info({table})"))).all()
        if rows:
            await db.execute(text(f"DROP TABLE IF EXISTS {table}"))
            dropped.append(table)
    for table, column in LEGACY_COLUMNS:
        rows = (await db.execute(text(f"PRAGMA table_info({table})"))).all()
        if any(r[1] == column for r in rows):
            # SQLite has had DROP COLUMN since 3.35 (2021) and refuses it for a
            # column an index or a generated column depends on. This one has
            # neither; if a future one does, the answer is a table rebuild and
            # not a silent skip, so the failure is left to raise.
            await db.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
            dropped.append(f"{table}.{column}")
    rows = (await db.execute(text("PRAGMA table_info(app_settings)"))).all()
    if rows:
        marks = ", ".join(f":k{i}" for i in range(len(LEGACY_SETTING_KEYS)))
        gone = await db.execute(
            text(f"DELETE FROM app_settings WHERE key IN ({marks})"),
            {f"k{i}": k for i, k in enumerate(LEGACY_SETTING_KEYS)})
        if gone.rowcount:
            dropped.append(f"app_settings x{gone.rowcount}")
    if dropped:
        await db.commit()
        log.info("legacy_dropped", extra={"dropped": dropped})
    return dropped


async def create_fts_table(db: AsyncSession) -> bool:
    """Create the FTS5 virtual table + sync triggers. Returns False if FTS5 is unavailable."""
    try:
        # A COLUMN ADDED TO AN FTS5 TABLE NEEDS THE TABLE REBUILT. `CREATE ...
        # IF NOT EXISTS` silently keeps the old shape, and FTS5 has no ALTER,
        # so an archive upgraded in place would index the new column nowhere
        # and searches over it would return nothing at all - quietly, for ever.
        #
        # Dropping is cheap here and only here: every row is rewritten by the
        # reconcile at the bottom of this function on EVERY boot anyway, so the
        # rebuild costs one extra pass on the day of the upgrade and nothing
        # afterwards. The triggers go too - they reference the old column list.
        try:
            cols = [r[1] for r in (await db.execute(
                text("PRAGMA table_info(memes_fts)"))).all()]
            # EVERY EXPECTED COLUMN, not one named one. The first version
            # probed for `attrs` alone, which worked for `attrs` and would
            # have silently done nothing for the next column added - and
            # "silently does nothing" here means a search over that column
            # returns no rows, for ever, with no error anywhere.
            #
            # AND EVERY COLUMN THAT IS NO LONGER EXPECTED. The probe compared
            # one way round until 5.3.0, so a column REMOVED was not a shape
            # change: dropping `tags` and `categories` left the live table at
            # its old width with the old triggers still on it, and those
            # triggers read `FROM tags` - a table the same release deletes.
            # The first upload afterwards fails inside a trigger, which is the
            # loudest possible place and the hardest to read. A shape probe
            # that only looks for additions is a probe for half the shapes.
            missing = [c for c in FTS_COLUMNS if c not in cols]
            extra = [c for c in cols if c not in FTS_COLUMNS]
            if cols and (missing or extra):
                log.info("fts_rebuild", extra={"reason":
                         f"columns added: {missing}; removed: {extra}"})
                for trig in LEGACY_TRIGGERS:
                    await db.execute(text(f"DROP TRIGGER IF EXISTS {trig}"))
                await db.execute(text("DROP TABLE IF EXISTS memes_fts"))
        except Exception as e:
            log.warning("fts_shape_probe_failed", extra={"error": str(e)})

        await db.execute(text("""
            CREATE VIRTUAL TABLE IF NOT EXISTS memes_fts USING fts5(
                meme_id UNINDEXED,
                ocr_text,
                description,
                attrs,
                tokenize='porter unicode61'
            )
        """))

        # A meme's row is created empty of everything that is not on the row
        # itself, and FILLED IN by the update trigger below. `attrs` is written
        # by the upload after the insert, so computing it here would index an
        # empty string - which is exactly what happened to tags and categories
        # for the whole life of those two columns.
        await db.execute(text("""
            CREATE TRIGGER IF NOT EXISTS memes_ai AFTER INSERT ON memes BEGIN
                INSERT INTO memes_fts (meme_id, ocr_text, description, attrs)
                VALUES (new.id, COALESCE(new.ocr_text, ''),
                        COALESCE(new.description, ''), '');
            END
        """))

        await db.execute(text("""
            CREATE TRIGGER IF NOT EXISTS memes_ad AFTER DELETE ON memes BEGIN
                DELETE FROM memes_fts WHERE meme_id = old.id;
            END
        """))

        await db.execute(text(f"""
            -- OF ocr_text, attrs: both, or editing a profile field changes
            -- nothing in the index and the search for it quietly returns
            -- nothing. The same shape as the tag columns that were decorative
            -- for the whole life of the feature, and it fails just as silently.
            CREATE TRIGGER IF NOT EXISTS memes_au
                AFTER UPDATE OF ocr_text, description, attrs ON memes BEGIN
                {_refresh_for('new.id')};
            END
        """))

        # Reconcile. Three cases, and only the first two were handled:
        #
        #   orphaned - a row for a meme deleted while the table was absent.
        #              Left behind, it is returned by searches forever.
        #   missing  - a meme stored before the index existed. The backfill.
        #   STALE    - a row whose content no longer matches its meme. This one
        #              was missed, and it is not hypothetical: it is exactly
        #              what every row was, because the insert trigger above
        #              writes the row before `attrs` exists. Without this
        #              refresh, fixing a trigger would only help items stored
        #              from now on and the existing archive would stay
        #              unsearchable by whatever the trigger got wrong.
        await db.execute(text(
            "DELETE FROM memes_fts WHERE meme_id NOT IN (SELECT id FROM memes)"
        ))
        await db.execute(text("""
            INSERT INTO memes_fts (meme_id, ocr_text, description, attrs)
            SELECT m.id, COALESCE(m.ocr_text, ''),
                   COALESCE(m.description, ''), ''
            FROM memes m
            WHERE m.id NOT IN (SELECT meme_id FROM memes_fts)
        """))
        await db.execute(text(
            _refresh_for("memes_fts.meme_id")
            + " AND meme_id IN (SELECT id FROM memes)"
        ))

        await db.commit()
        return True
    except Exception as e:
        # FTS5 is compiled out of some SQLite builds; search falls back to LIKE.
        # This used to be a silent `pass`, which is how triggers naming a
        # non-existent table ("tag" instead of "tags") survived undetected.
        await db.rollback()
        log.warning("fts_unavailable", extra={"error": str(e)})
        return False


# Columns added after a table already existed on somebody's disk.
#
# `Base.metadata.create_all` creates MISSING TABLES and nothing else - it does
# not look at the columns of a table that is already there. So a new column is
# invisible on every deployment that has ever run, and the failure is a query
# that raises "no such column" at the first request touching it, not at
# startup. There is no Alembic here (one SQLite file, one process); this is the
# honest minimum, and it is idempotent, so it is safe to run on every boot.
#
# ONLY additive, NULLABLE-or-defaulted columns belong here. Anything that
# renames, drops or retypes needs a real migration and a backup first.
# NOTE: a brand-new TABLE (like `telegram_chats`) is created by
# Base.metadata.create_all at startup and needs nothing here. This list is for
# columns added to tables that already exist, which create_all will not touch.
NEW_COLUMNS = (
    # table,   column,      DDL
    # WHAT AN ITEM IS, and what only its kind has. Additive and defaulted, so
    # an archive of 19,141 memes takes them without a rewrite and without a
    # window: every existing row is a meme, which is what the default says.
    ("memes",  "kind",  "VARCHAR(20) NOT NULL DEFAULT 'meme'"),
    ("memes",  "attrs", "TEXT"),
    ("memes",  "is_hidden", "BOOLEAN NOT NULL DEFAULT 0"),
    ("users",  "is_system", "BOOLEAN NOT NULL DEFAULT 0"),
    # 512 float32 = 2 KB. A BLOB, not JSON: the bytes go straight into numpy,
    # where 512 floats as text would be ~9 KB and parsed on every search.
    ("memes",  "embedding", "BLOB"),
    # Which model made `embedding` (6.05.0); see Meme.embedding_model. Existing
    # vectors are CLIP's - the only model there was - and are labelled in
    # `ensure_columns` in the same transaction as the ALTER.
    ("memes",  "embedding_model", "VARCHAR(40)"),
    ("memes",  "pixel_hash", "VARCHAR(64)"),
    ("telegram_chats", "approved_via", "VARCHAR(160)"),
    ("memes",  "source", "VARCHAR(20)"),
    ("memes",  "ai_labels", "TEXT"),
    # "ocr" or "human". NULL on every row that predates it, which is the
    # honest state - see Meme.text_source.
    ("memes",  "text_source", "VARCHAR(10)"),
    # WHAT THIS IS, as opposed to what is written on it (4.8.0). Nullable,
    # because NULL and "" are different answers: nobody has said, against
    # somebody looked and there is nothing to say.
    ("memes",  "description", "TEXT"),
    # A reaction in the channel, or the heart in the app. Defaulted rather than
    # nullable: "nobody has said" and "not a favourite" are the same state here.
    ("memes",  "is_favorite", "BOOLEAN NOT NULL DEFAULT 0"),
    # Where in Telegram a meme came from, so a reaction update - which names a
    # message and nothing else - can be traced back to the picture. NULL for
    # everything not posted in a watched chat, which is most of the archive.
    ("memes",  "tg_chat_id", "BIGINT"),
    ("memes",  "tg_message_id", "BIGINT"),
    # Whole seconds. NULL for a picture and for a clip stored before this
    # existed; `tools/backfill_duration.py` fills the second kind in.
    ("memes",  "duration_s", "INTEGER"),
    # The language of the words on it (hmedia#132); filled by text_lang.backfill.
    ("memes",  "text_lang", "VARCHAR(5)"),
    # The HMC person a row belongs to (app/api/auth.py `for_person`) - see the column
    # comments in app/models.py for why `hmc_sub` carries no UNIQUE constraint at the
    # database level. The other columns governed mode added (inactive, governance_disabled,
    # passkeys_allowed) and token_epoch are NOT here: 7.00.0 dropped them (LEGACY_COLUMNS), and
    # listing them again would add them back at every boot.
    ("users",  "hmc_sub", "VARCHAR(64)"),
    ("users",  "display_name", "VARCHAR(120)"),
    # Live Photos and edits as one item (hmedia#186, app/live.py): Apple's
    # content identifier, the primary a part belongs to and in what role, and
    # on the primary the ids of its parts. All NULL on every existing row,
    # which is the truth: nothing was paired before 6.16.0.
    ("memes",  "live_id", "VARCHAR(64)"),
    ("memes",  "companion_of", "INTEGER"),
    ("memes",  "companion_role", "VARCHAR(16)"),
    ("memes",  "motion_id", "INTEGER"),
    ("memes",  "original_id", "INTEGER"),
    # Faces (docs/architecture.md): which face model scanned a picture, and a
    # person's chosen face and hidden flag. NULL/0 everywhere is the truth:
    # nothing was scanned before 6.41.0.
    ("memes",  "faces_model", "VARCHAR(40)"),
    ("people", "cover_face_id", "INTEGER"),
    ("people", "is_hidden", "BOOLEAN NOT NULL DEFAULT 0"),
    # Labels (docs/architecture.md, 6.44.0): one of the profile's `labels` or
    # NULL. NULL everywhere is the truth: nothing was labelled before.
    ("memes",  "label", "VARCHAR(16)"),
    # Contract 1.56 (app/metadata.py): who set the date and place, and what an
    # overwrite replaced. 0/NULL is the truth for every existing row as far as
    # anything recorded it.
    ("memes",  "date_by_hand", "BOOLEAN NOT NULL DEFAULT 0"),
    ("memes",  "place_by_hand", "BOOLEAN NOT NULL DEFAULT 0"),
    ("memes",  "replaced", "TEXT"),
    # hmedia#276: the file's own point beside its place key; NULL until read.
    ("memes",  "gps_lat", "FLOAT"),
    ("memes",  "gps_lon", "FLOAT"),
    ("memes",  "gps_place", "VARCHAR(64)"),
    # hmedia#290: the 30-day bin and the origin of a device delete (contract 1.66 §17).
    ("memes",  "binned_at", "DATETIME"),
    ("device_delete_requests", "origin", "VARCHAR(16) NOT NULL DEFAULT 'explicit'"),
    # hmedia#290: the device album a phone made an album from (contract 1.67 §17 Albums).
    ("collections", "source", "VARCHAR(200)"),
    # hmedia#289: the corrected picture's hash; NULL is the truth, nothing was corrected before.
    ("memes",  "corrected_hash", "VARCHAR(64)"),
    # hmedia#289 part 4: the glare model's filled box; NULL for every other kind.
    ("corrections", "patch", "BLOB"),
    # hmedia#338: what a new item still waits for (app/readlater.py).
    ("memes",  "read_later", "TEXT"),
)

# Indexes on NEW_COLUMNS: create_all makes them only for a new table, so they
# are created here, IF NOT EXISTS, on every boot (cheap once they exist).
NEW_INDEXES = (
    # Every listing adds `companion_of IS NULL` (memes.visible_only).
    ("ix_memes_companion_of", "memes", "companion_of"),
    # The pairing lookup at upload (app/live.py).
    ("ix_memes_live_id", "memes", "live_id"),
    # The nightly pass's work list (app/facescan.py).
    ("ix_memes_faces_model", "memes", "faces_model"),
    # The Art and Food buttons filter on it.
    ("ix_memes_label", "memes", "label"),
    # The queue (app/readlater.py): asked after every item and by Status.
    ("ix_memes_read_later", "memes", "read_later"),
)


async def ensure_columns(db: AsyncSession) -> list[str]:
    """Add any NEW_COLUMNS the live database has not got. Returns what it added."""
    added = []
    for table, column, ddl in NEW_COLUMNS:
        try:
            rows = (await db.execute(text(f"PRAGMA table_info({table})"))).all()
        except Exception as e:
            log.warning("schema_probe_failed", extra={"table": table, "error": str(e)})
            continue
        if not rows:
            continue  # the table itself is absent; create_all owns that case
        if any(r[1] == column for r in rows):
            continue
        await db.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
        added.append(f"{table}.{column}")
        if (table, column) == ("memes", "embedding_model"):
            # Only at the moment the column appears: every later write carries
            # its own id, and re-running this each boot would label a row that
            # some future bug wrote without one as CLIP's.
            await db.execute(text("UPDATE memes SET embedding_model = 'clip-vit-b32' "
                                  "WHERE embedding IS NOT NULL"))
    for name, table, column in NEW_INDEXES:
        try:
            await db.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({column})"))
        except Exception as e:                    # pragma: no cover - a table not there yet
            log.warning("schema_index_failed", extra={"index": name, "error": str(e)})
    await db.commit()
    if added:
        log.info("schema_columns_added", extra={"columns": added})
    return added


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

# The photos' revision log (contract §16, app/api/carried.py): SQLite triggers, so every write to
# what a carried photo shows takes the next revision whichever route, job or bulk UPDATE made it.
# Only the columns `views.item` reads, and only when one really changed: a backfill that rewrites
# a value with itself, or an embedding, moves nothing. A photo's log row is `item/<id>`; the uri
# is drawn when it is answered, because the kind and the app's name are the deployment's.
ITEM_COLUMNS = ("kind", "attrs", "filename", "original_filename", "file_size", "mime_type",
                "width", "height", "content_hash", "corrected_hash", "ocr_text", "description",
                "is_favorite", "label", "is_hidden", "companion_of", "motion_id", "original_id",
                "binned_at", "gps_lat", "gps_lon", "gps_place", "file_created_at", "uploaded_at")


def _bump(id_expr: str, deleted: int = 0) -> str:
    return (f"INSERT OR REPLACE INTO sync_log (uri, deleted, at) "
            f"VALUES ('item/' || {id_expr}, {deleted}, CURRENT_TIMESTAMP);")


SYNC_TRIGGERS = {
    "sync_memes_ai": f"AFTER INSERT ON memes BEGIN {_bump('NEW.id')} END",
    "sync_memes_au": (f"AFTER UPDATE OF {', '.join(ITEM_COLUMNS)} ON memes WHEN "
                      + " OR ".join(f"OLD.{c} IS NOT NEW.{c}" for c in ITEM_COLUMNS)
                      + f" BEGIN {_bump('NEW.id')} END"),
    "sync_memes_ad": f"AFTER DELETE ON memes BEGIN {_bump('OLD.id', 1)} END",
    # Who is in a photo is in its item (`people`, `who`); a link dropped as its photo goes is not
    # a change of a photo that is no longer there.
    "sync_meme_person_ai": f"AFTER INSERT ON meme_person BEGIN {_bump('NEW.meme_id')} END",
    "sync_meme_person_ad": ("AFTER DELETE ON meme_person WHEN EXISTS "
                            f"(SELECT 1 FROM memes WHERE id = OLD.meme_id) BEGIN {_bump('OLD.meme_id')} END"),
    "sync_people_au": ("AFTER UPDATE OF name, is_hidden ON people WHEN OLD.name IS NOT NEW.name "
                       "OR OLD.is_hidden IS NOT NEW.is_hidden BEGIN "
                       "INSERT OR REPLACE INTO sync_log (uri, deleted, at) SELECT 'item/' || meme_id, 0, "
                       "CURRENT_TIMESTAMP FROM meme_person WHERE person_id = NEW.id; END"),
}


async def create_sync_log(db) -> int:
    """(Re)create the triggers, then give every photo made before them its first row, oldest
    first. `db` is a session or a connection; the caller commits. Answers the rows added."""
    for name, body in SYNC_TRIGGERS.items():
        await db.execute(text(f"DROP TRIGGER IF EXISTS {name}"))
        await db.execute(text(f"CREATE TRIGGER {name} {body}"))
    r = await db.execute(text(
        "INSERT INTO sync_log (uri, deleted, at) SELECT 'item/' || id, 0, CURRENT_TIMESTAMP FROM memes "
        "WHERE companion_of IS NULL AND NOT EXISTS (SELECT 1 FROM sync_log WHERE uri = 'item/' || memes.id) "
        "ORDER BY id"))
    return r.rowcount or 0
