"""A deployment's identity comes from its mount, never from the label.

The label (`hm-deploy.json`) used to ship `DATABASE_URL=.../hmedia.db` and
`HMEDIA_APP_ID=hmedia`. HMC's "image and latest manifest" offers a label's
value as "shipped" against a deployment's own, and hmeme took both: it came up
on an empty `hmedia.db` beside its own database and failed HMC's contract
recheck as an app named `hmedia` (HMC op 64, 2026-10-09). The values are now
derived from `HMEDIA_BASE_PATH`, so either answer to that question is safe.

`mount` and `config` read the environment once at import, so each case runs
in its own interpreter.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
LABEL = BACKEND.parent / "hm-deploy.json"

PROBE = ("from app import mount; from app.config import settings; "
         "print(mount.APP_ID); print(settings.DATABASE_URL)")


def _identity(tmp_path, **env) -> tuple[str, str]:
    e = {k: v for k, v in os.environ.items()
         if k not in ("HMEDIA_BASE_PATH", "HMEDIA_APP_ID", "DATABASE_URL")}
    # A SECRET_KEY keeps `_ensure_secret_key` from writing beside the database.
    e.update(SECRET_KEY="x" * 64, **env)
    out = subprocess.run([sys.executable, "-c", PROBE], cwd=tmp_path, env=e,
                         capture_output=True, text=True, check=True,
                         ).stdout.split()
    return out[-2], out[-1]


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(BACKEND))
    return lambda **env: _identity(tmp_path, **env)


def test_mounted_deployment_is_named_after_its_mount(run):
    assert run(HMEDIA_BASE_PATH="/hmeme") == ("hmeme", "sqlite+aiosqlite:///./data/hmeme.db")
    assert run(HMEDIA_BASE_PATH="/hmfood") == ("hmfood", "sqlite+aiosqlite:///./data/hmfood.db")


def test_explicit_values_win(run):
    assert run(HMEDIA_BASE_PATH="/hmfoto", HMEDIA_APP_ID="hmart",
               DATABASE_URL="sqlite+aiosqlite:///./data/other.db") == (
        "hmart", "sqlite+aiosqlite:///./data/other.db")


def test_standalone_does_not_move(run):
    assert run() == ("hmedia", "sqlite+aiosqlite:///./data/hmeme.db")


@pytest.mark.skipif(not LABEL.is_file(), reason="label is not in the image layout")
def test_label_ships_no_identity():
    env = json.loads(LABEL.read_text())["env"]
    assert "DATABASE_URL" not in env and "HMEDIA_APP_ID" not in env
    name = json.loads(LABEL.read_text())["name"]
    assert not [k for k, v in env.items() if name in v], "a label value names the app literally"
