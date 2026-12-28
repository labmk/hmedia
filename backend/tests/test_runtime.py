"""HMC's pulled copy (app/runtime.py, hmedia#281): the readers and the poll's ongoing hooks.

The pull itself is hmstate.py, vendored verbatim and covered by the vendored gate; here HMC is
the suite's stand-in (`runtime.use`) or a fake `_call`."""
from __future__ import annotations

import json

import pytest

from app import hmstate, runtime


# --- the readers -----------------------------------------------------------------

def test_nothing_held_reads_as_unset():
    runtime.use({})
    assert runtime.get("a_value") is None
    assert runtime.theme() == "auto" and runtime.home() is None and runtime.ocr_enabled() is None
    assert runtime.people() == [] and runtime.copied() is True    # `use` stands in for a copy held


def test_get_treats_an_empty_string_as_unset_and_theme_refuses_an_unknown_one():
    runtime.use({"a_value": "", "theme": "sepia", "ocr_enabled": "yes"})
    assert runtime.get("a_value") is None
    assert runtime.theme() == "auto"
    assert runtime.ocr_enabled() is None          # only a real boolean counts


def test_held_values_are_read_back():
    runtime.use({"a_value": "g-key", "theme": "dark", "ocr_enabled": False,
                 "home": {"precision": "none"}},
                people=[{"handle": "anna", "display": "Anna", "email": None, "level": "user"}])
    assert runtime.get("a_value") == "g-key"
    assert runtime.theme() == "dark" and runtime.ocr_enabled() is False
    assert runtime.home() == {"precision": "none"}
    assert [p["handle"] for p in runtime.people()] == ["anna"]



def test_before_the_first_copy_nothing_is_copied():
    saved = runtime.STATE
    try:
        runtime.STATE = None
        assert runtime.copied() is False and runtime.get("theme") is None and runtime.people() == []
    finally:
        runtime.STATE = saved


# --- the poll's hooks ------------------------------------------------------------

class _FakeHMC(runtime._Pulled):
    """The real subclass with HMC's answers scripted: `_call` is the only thing replaced."""
    def __init__(self, *states):
        super().__init__("http://hmc.test", "hma_" + "k" * 43, "hmedia")
        self._states = list(states)

    def _call(self, method, path, body=None, etag=None, timeout=None):
        if not self._states:
            return 304, None
        version, settings = self._states.pop(0)
        return 200, {"version": version, "settings": settings, "people": []}


@pytest.fixture
def hooks(monkeypatch):
    monkeypatch.setattr(runtime, "_hooks", [])
    monkeypatch.setattr(runtime, "_first", [])
    return runtime


def test_the_first_copy_fires_on_first_once_and_never_on_change(hooks):
    seen = []
    hooks.on_first(lambda: seen.append("first"))
    hooks.on_change(lambda before, after: seen.append(("change", before, after)))
    s = _FakeHMC(("v1", {"theme": "dark"}), ("v2", {"theme": "light"}))
    assert s.refresh() is True and seen == ["first"]           # a start, not a change
    assert s.refresh() is True
    assert seen[1] == ("change", {"theme": "dark"}, {"theme": "light"})
    assert s.refresh() is False and len(seen) == 2             # 304: nothing


def test_a_hook_that_raises_does_not_stop_the_poll(hooks, capsys):
    def boom(before, after):
        raise RuntimeError("hook broke")
    hooks.on_first(lambda: None)
    hooks.on_change(boom)
    s = _FakeHMC(("v1", {}), ("v2", {"theme": "dark"}))
    s.refresh()
    assert s.refresh() is True and s.settings == {"theme": "dark"}
    assert "hook failed" in capsys.readouterr().out


def test_no_url_or_key_refuses_to_start():
    with pytest.raises(RuntimeError, match="runs only under HMC"):
        hmstate.AppState(None, None, "hmedia")
