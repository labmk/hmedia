"""SECRET_KEY: generated once when unset, never the one this repo used to ship.

The default used to be a string printed in the repository and nothing refused
it, so a stranger following docker-compose.yml signed every session with a
public key - anybody could mint an administrator's token (hmedia#118).
"""
import os
import stat

from app.config import Settings, _ensure_secret_key


def _settings(tmp_path, key=""):
    return Settings(DATABASE_URL=f"sqlite+aiosqlite:///{tmp_path}/a.db",
                    SECRET_KEY=key)


def test_unset_key_is_generated_and_kept_0600(tmp_path):
    s = _settings(tmp_path)
    _ensure_secret_key(s)
    key_file = tmp_path / ".secret_key"
    assert len(s.SECRET_KEY) == 64
    assert key_file.read_text().strip() == s.SECRET_KEY
    assert stat.S_IMODE(os.stat(key_file).st_mode) == 0o600


def test_the_same_key_survives_a_restart(tmp_path):
    first = _settings(tmp_path)
    _ensure_secret_key(first)
    second = _settings(tmp_path)
    _ensure_secret_key(second)
    assert second.SECRET_KEY == first.SECRET_KEY


def test_the_published_default_is_treated_as_unset(tmp_path):
    s = _settings(tmp_path, "your-secret-key-change-in-production")
    _ensure_secret_key(s)
    assert s.SECRET_KEY != "your-secret-key-change-in-production"
    assert len(s.SECRET_KEY) == 64


def test_a_configured_key_is_left_alone_and_writes_nothing(tmp_path):
    s = _settings(tmp_path, "set-by-the-deployment")
    _ensure_secret_key(s)
    assert s.SECRET_KEY == "set-by-the-deployment"
    assert not (tmp_path / ".secret_key").exists()
