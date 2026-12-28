import asyncio
import sys
import os
import atexit
import shutil
import tempfile
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Everything a test writes goes to one scratch directory per run and xdist
# worker, on tmpfs where the host has one. The media directories defaulted to
# ./data, so uploads from every run piled up there (47k files, 722 MB by
# 2026-11-14) and the export tests archived all of them (30 s each). The
# database shares the directory: on a disk file each schema rebuild waited on
# fsync, and one shared ./test.db made `-n auto` fail (workers dropping each
# other's tables). Set before `main` is imported, so settings read them.
# Kept in the environment because this file is imported twice, as `conftest`
# and as `tests.conftest`, and both must name the same directory.
_WORKER = os.environ.get("PYTEST_XDIST_WORKER", "main")
_KEY = f"HMEDIA_TEST_DIR_{_WORKER}"
if _KEY not in os.environ:
    os.environ[_KEY] = tempfile.mkdtemp(
        prefix=f"hmedia-test-{_WORKER}-",
        dir="/dev/shm" if os.path.isdir("/dev/shm") else None)
    # Only the process that made it removes it: a test that starts a Python
    # subprocess hands it this environment, and that child exiting must not
    # delete the database under the run (it read "readonly database").
    _OWNER = os.getpid()
    atexit.register(lambda: os.getpid() == _OWNER and shutil.rmtree(_TEST_DIR, ignore_errors=True))
_TEST_DIR = Path(os.environ[_KEY])
for _name in ("UPLOAD", "THUMBNAIL", "RENDITION", "OCR", "TEMPLATE", "SNAPSHOT"):
    os.environ[f"{_name}_DIR"] = str(_TEST_DIR / _name.lower())
    (_TEST_DIR / _name.lower()).mkdir(exist_ok=True)

import pytest
from typing import AsyncGenerator
from httpx import AsyncClient, ASGITransport
from sqlalchemy.pool import NullPool
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker

# The app runs only under HMC (hmedia#281): it refuses to start without HMC's JWKS, and the
# settings are HMC's pulled copy. The suite installs a throwaway key first (tests/hmc.py), then
# holds an empty copy (`runtime.use({})`), so a test that wants a value calls `runtime.use({...})`.
from tests import hmc as _hmc  # noqa: E402

_hmc.install_env()

from main import app
from app import mount
from app import pluginvalues as _plugins, runtime as _runtime
from app.database import Base, get_db
from app.models import User
from app.rate_limiter import limiter

_runtime.use({})

# The e2e suite is collected only when it can run. It needs Playwright, which
# the pytest image does not carry, and a live server named on purpose: its
# fixture runs `_ensure_admin.py`, which wipes every meme and non-admin user.
# Without this, `pytest` with no `--ignore` died at collection on
# `ModuleNotFoundError: playwright` and ran nothing at all (2026-10-06).
import importlib.util

E2E_SKIP_REASON = (
    "playwright not installed" if importlib.util.find_spec("playwright") is None
    else "HMEME_E2E_URL not set" if not os.environ.get("HMEME_E2E_URL")
    else None
)
collect_ignore = ["e2e"] if E2E_SKIP_REASON else []


def pytest_report_header(config):
    return f"e2e: {'not collected, ' + E2E_SKIP_REASON if E2E_SKIP_REASON else 'collected'}"


# Disable rate limiting for tests
limiter.enabled = False

TEST_DB_PATH = _TEST_DIR / "test.db"
TEST_DATABASE_URL = f"sqlite+aiosqlite:///{TEST_DB_PATH}"

# No pool: every test drops and makes the tables, and a connection kept from an earlier test can still go by
# the table list it read then ("no such table: memes" while the file has it).
test_engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
test_session_factory = async_sessionmaker(
    test_engine, class_=AsyncSession, expire_on_commit=False
)


async def override_get_db():
    async with test_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


@pytest.fixture(scope="session", autouse=True)
def _apply_db_override():
    app.dependency_overrides[get_db] = override_get_db
    yield
    app.dependency_overrides.clear()


# A DEPENDENCY OVERRIDE ONLY REACHES CODE THAT ASKS FOR A SESSION. Anything
# that opens its OWN - the job worker, the warm pass, and since 5.2.0 the AI
# routes, which read the admin config rather than the environment - goes
# through `async_session_factory` and never sees the override at all. Against
# a fresh checkout that fails loudly (`no such table: app_settings`), which is
# how this was found; against a box where the real database exists it is far
# worse, because the test quietly reads and writes the LIVE archive and
# passes.
#
# So the factory is rebound for the whole session, on `app.database` and on
# every module that has already taken its own reference to it - `from x import
# y` copies the object, so patching only the defining module leaves every
# module-level importer still pointed at production.
@pytest.fixture(scope="session", autouse=True)
def _bind_session_factory():
    import sys
    import app.database as database

    original = database.async_session_factory
    touched = []
    for name, mod in list(sys.modules.items()):
        if mod is None or not (name == "main" or name.split(".")[0] == "app"):
            continue
        if getattr(mod, "async_session_factory", None) is original:
            mod.async_session_factory = test_session_factory
            touched.append(name)
    # The walk finding nothing means the names moved, not that there is
    # nothing to bind - and a fixture that silently does nothing is the shape
    # this whole comment is about.
    assert touched, "no module holds `async_session_factory` - has it been renamed?"
    yield
    for name in touched:
        sys.modules[name].async_session_factory = original


# The FTS5 virtual table and its triggers are NOT in SQLAlchemy's metadata, so
# `drop_all` leaves them behind - and with the autoincrement counter reset by
# the drop, meme ids restart at 1, so a stale index row from an earlier test
# comes back attached to a completely different meme. That produced tests which
# passed alone and failed in the suite, depending on file order. Dropped
# explicitly, in the one place every test goes through.
FTS_OBJECTS = (
    ("TABLE", "memes_fts"),
    ("TRIGGER", "memes_ai"), ("TRIGGER", "memes_ad"), ("TRIGGER", "memes_au"),
)


async def _drop_fts(conn):
    from sqlalchemy import text as sql

    # Triggers first: dropping the table first leaves triggers referring to
    # nothing, and the next `CREATE TRIGGER IF NOT EXISTS` then keeps the stale
    # one instead of building the current definition.
    for kind, name in reversed(FTS_OBJECTS):
        await conn.execute(sql(f"DROP {kind} IF EXISTS {name}"))


@pytest.fixture(autouse=True)
async def setup_database():
    async with test_engine.begin() as conn:
        await _drop_fts(conn)
        await conn.run_sync(Base.metadata.create_all)
        from app.database import create_sync_log
        await create_sync_log(conn)
    # What main.py's lifespan does, because the tests drive the app through
    # ASGITransport and the lifespan never runs. The `deleted` account is an
    # invariant of a live database, not of a code path - a test database that
    # lacks it is testing a state no deployment is ever in.
    from app.api.admin import ensure_system_user
    async with test_session_factory() as session:
        await ensure_system_user(session)
    yield
    # What the test started in the background (a count behind a page) finishes first: cancelled with the
    # test's loop in the middle of a query, it keeps the lock.
    left = asyncio.all_tasks() - {asyncio.current_task()}
    if left:
        await asyncio.wait(left, timeout=2)
    async with test_engine.begin() as conn:
        await _drop_fts(conn)
        await conn.run_sync(Base.metadata.drop_all)


@pytest.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    transport = ASGITransport(app=app)
    # `mount.BASE` folded into `base_url`, not into every call site (the suite
    # runs at / and at /hmeme): httpx
    # MERGES a leading-slash relative URL with a base_url that itself has a
    # path (`http://test/hmeme` + `/api/x` -> `http://test/hmeme/api/x`,
    # verified against httpx's own `_merge_url`), unlike a browser's
    # `new URL()`. So every one of this suite's existing `client.get("/api/
    # ...")` calls reaches the right place under either mode with no change
    # to the ~600 call sites across the suite - `HMEDIA_BASE_PATH=""` makes
    # this exactly `"http://test"`, unchanged.
    async with AsyncClient(transport=transport, base_url=f"http://test{mount.BASE}") as ac:
        yield ac


@pytest.fixture(autouse=True)
def _fresh_hmc_copy():
    """Each test starts with HMC holding nothing (and no people) and no plugin value stored; a test sets
    its own."""
    _runtime.use({})
    _plugins.use({})
    yield
    _runtime.use({})
    _plugins.use({})


class FakeGateway:
    """HMC's AI gateway as a stand-in (hmkit tests/test_hmai.py does the same over HTTP): it
    records every call and answers `reply`, a dict, a callable `(purpose, input) -> dict`, or an
    exception to raise. Until a test sets `reply`, HMC is unreachable, so no test calls a model
    by accident and "still green" cannot hide one."""

    def __init__(self):
        from app import hmai
        self.calls = []
        self.reply = hmai.Unavailable("HMC is not reachable in the tests")

    def run(self, purpose, input, job, rung="basic"):
        self.calls.append({"purpose": purpose, "input": input, "job": job, "rung": rung})
        got = self.reply(purpose, input) if callable(self.reply) else self.reply
        if isinstance(got, Exception):
            raise got
        return got


def answer(output, model="ollama/test-model"):
    """What HMC's 200 carries, as much as the app reads."""
    return {"output": output, "run": "r1", "rung": "basic", "model": model,
            "usage": {"in": 1, "out": 1}, "cost": None, "next": None}


@pytest.fixture(autouse=True)
def gateway(monkeypatch):
    from app import aiassist
    g = FakeGateway()
    monkeypatch.setattr(aiassist, "gateway", lambda: g)
    return g


@pytest.fixture
async def test_user() -> dict:
    """An ordinary person, as HMC's `user`. The row is linked by `hmc_sub`, like one `for_person`
    makes on first sight; `auth_token` is their token."""
    async with test_session_factory() as session:
        user = User(
            username="testuser",
            email="test@example.com",
            hmc_sub="testuser",
            is_active=True,
            role="user"
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return {
            "id": user.id,
            "username": user.username,
            "email": user.email,
        }


@pytest.fixture
async def admin_user() -> dict:
    async with test_session_factory() as session:
        user = User(
            username="admin",
            email="admin@example.com",
            hmc_sub="admin",
            is_active=True,
            role="admin"
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return {
            "id": user.id,
            "username": user.username,
            "email": user.email,
        }


# The tokens are HMC's: a Bearer string a test sends as `Authorization`. The names stay (about 57
# call sites), the way they mint changed.
@pytest.fixture
async def auth_token(test_user: dict) -> str:
    return _hmc.token(test_user["username"], "user")


@pytest.fixture
async def admin_token(admin_user: dict) -> str:
    return _hmc.token(admin_user["username"], "admin")
