"""Startup invariants: rebuild the FTS shape and safely repeat legacy cleanup.

The historical fixture exercises generic rebuild/idempotence behavior. Completed
archive repair replays were retired under common §8; current caption/search tests
cover writes against the current triggers.
"""
import pytest
from sqlalchemy import text

from app.database import create_fts_table, drop_legacy, FTS_COLUMNS
from tests.conftest import test_session_factory


# The shape a database that has been running since before 5.3.0 has. Written
# out rather than imported from anywhere: the point is to pin what is on the
# family's disk today, and a fixture that follows the models is a fixture that
# changes with them and stops describing the thing being migrated.
OLD_SHAPE = """
CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY, name VARCHAR(50) NOT NULL UNIQUE,
    created_at DATETIME);
CREATE TABLE IF NOT EXISTS meme_tag (
    meme_id INTEGER NOT NULL, tag_id INTEGER NOT NULL,
    PRIMARY KEY (meme_id, tag_id));
CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY, name VARCHAR(100) NOT NULL UNIQUE,
    description TEXT, search_patterns TEXT NOT NULL DEFAULT '[]',
    is_active BOOLEAN, created_at DATETIME, creator_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS meme_category (
    meme_id INTEGER NOT NULL, category_id INTEGER NOT NULL,
    PRIMARY KEY (meme_id, category_id));
CREATE TABLE IF NOT EXISTS golden (
    id INTEGER PRIMARY KEY, title VARCHAR(160) NOT NULL, year INTEGER,
    keywords VARCHAR(255), ocr_text TEXT, notes TEXT,
    filename VARCHAR(255) NOT NULL, content_hash VARCHAR(64) NOT NULL UNIQUE,
    width INTEGER, height INTEGER, meme_id INTEGER, added_by INTEGER,
    created_at DATETIME, updated_at DATETIME);
"""

# 7.00.0 (hmedia#281): the tables local sign-in kept. `credentials` points at `users`, so the
# drop order and the foreign keys are part of what is pinned.
OLD_AUTH = """
CREATE TABLE IF NOT EXISTS credentials (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    credential_id VARCHAR(255) NOT NULL UNIQUE, public_key BLOB, sign_count INTEGER);
CREATE TABLE IF NOT EXISTS login_attempts (
    id INTEGER PRIMARY KEY, username VARCHAR(50), ip VARCHAR(64), failures INTEGER);
"""

# The old index, six columns wide, and the old triggers - including the two
# that read `FROM tags` from a table that is about to go.
OLD_FTS = """
DROP TABLE IF EXISTS memes_fts;
CREATE VIRTUAL TABLE memes_fts USING fts5(
    meme_id UNINDEXED, ocr_text, description, tags, categories, attrs,
    tokenize='porter unicode61');
"""
OLD_REFRESH = """
    UPDATE memes_fts SET
        ocr_text = COALESCE((SELECT ocr_text FROM memes WHERE id = {id}), ''),
        tags = COALESCE((SELECT GROUP_CONCAT(name, ' ') FROM tags
                         WHERE id IN (SELECT tag_id FROM meme_tag
                                      WHERE meme_id = {id})), '')
    WHERE meme_id = {id}
"""


async def _make_an_old_database(db):
    for statement in OLD_SHAPE.strip().split(";\n"):
        if statement.strip():
            await db.execute(text(statement))
    for statement in OLD_AUTH.strip().split(";\n"):
        if statement.strip():
            await db.execute(text(statement))
    for statement in OLD_FTS.strip().split(";\n"):
        if statement.strip():
            await db.execute(text(statement))
    for trig, when, on, expr in (
        ("memes_au", "AFTER UPDATE ON", "memes", "new.id"),
        ("meme_tag_ai", "AFTER INSERT ON", "meme_tag", "new.meme_id"),
        ("meme_tag_ad", "AFTER DELETE ON", "meme_tag", "old.meme_id"),
        ("meme_category_ai", "AFTER INSERT ON", "meme_category", "new.meme_id"),
        ("meme_category_ad", "AFTER DELETE ON", "meme_category", "old.meme_id"),
    ):
        await db.execute(text(
            f"DROP TRIGGER IF EXISTS {trig}"))
        await db.execute(text(
            f"CREATE TRIGGER {trig} {when} {on} BEGIN "
            f"{OLD_REFRESH.format(id=expr)}; END"))
    await db.execute(text("INSERT INTO tags (name) VALUES ('cat')"))
    await db.execute(text(
        "INSERT INTO categories (name, search_patterns, creator_id) "
        "VALUES ('Wholesome', '[]', 1)"))
    await db.execute(text(
        "INSERT INTO golden (title, filename, content_hash) "
        "VALUES ('One does not simply', 'a.jpg', 'a')"))
    await db.commit()


async def test_the_index_is_rebuilt_at_the_new_width():
    """FTS5 has no ALTER, so a column REMOVED needs the table rebuilt - and the
    shape probe compared one way round until 5.3.0, asking only which expected
    columns were missing. A six-column table would have satisfied that and kept
    its old triggers."""
    async with test_session_factory() as db:
        await _make_an_old_database(db)
        cols = [r[1] for r in (await db.execute(
            text("PRAGMA table_info(memes_fts)"))).all()]
        assert "tags" in cols, "the fixture is not the old shape"

    async with test_session_factory() as db:
        await drop_legacy(db)
        assert await create_fts_table(db) is True
        cols = [r[1] for r in (await db.execute(
            text("PRAGMA table_info(memes_fts)"))).all()]
    assert cols == list(FTS_COLUMNS), cols


async def test_running_it_twice_changes_nothing():
    """Idempotent, because it runs on every boot for the rest of the app's
    life and a migration that is only safe once is one somebody has to
    remember to take out."""
    async with test_session_factory() as db:
        await _make_an_old_database(db)
    async with test_session_factory() as db:
        first = await drop_legacy(db)
    async with test_session_factory() as db:
        second = await drop_legacy(db)
    assert first, "the first run found nothing to drop - the fixture is wrong"
    assert second == [], second
