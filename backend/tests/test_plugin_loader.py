"""The plugin loader.

app/plugins/__init__.py was 27% covered: TC-3.1.1 (plugin loading), TC-3.1.2
(plugin configuration) and TC-3.3.1 (version compatibility) had no test at all,
and `required_api_version` was declared on PluginBase and read by nothing - so
the version check TC-3.3.1 describes did not exist to be tested.

Every case here writes a plugin into a temp directory and loads it for real.
A mocked loader would not have caught that the check was missing.
"""
import json
import textwrap

import pytest

from app.plugins import (
    PLUGIN_API_VERSION,
    PluginBase,
    PluginManager,
    api_version_compatible,
)


PLUGIN_SRC = textwrap.dedent('''
    from app.plugins import PluginBase

    class {cls}(PluginBase):
        def __init__(self):
            super().__init__()
            self.name = "{name}"
            self.version = "{version}"
            self.description = "{name} test plugin"
            self.required_api_version = "{api}"
            self.setup_config = None
            self.started = False
            self.stopped = False

        def setup(self, config):
            self.setup_config = config

        def start(self):
            self.started = True

        def stop(self):
            self.stopped = True
''')


def write_plugin(root, name, *, api=PLUGIN_API_VERSION, version="1.0.0", config=None,
                 body=None):
    d = root / name
    d.mkdir(parents=True)
    (d / "main.py").write_text(
        body if body is not None
        else PLUGIN_SRC.format(cls=name.title().replace("_", "") + "Plugin",
                               name=name, version=version, api=api)
    )
    if config is not None:
        (d / "config.json").write_text(json.dumps(config))
    return d


@pytest.fixture
def manager(tmp_path, monkeypatch):
    from app import plugins as plugins_mod
    monkeypatch.setattr(plugins_mod.settings, "PLUGINS_DIR", str(tmp_path))
    return PluginManager(), tmp_path


# --------------------------------------------------------------------------
# TC-3.1.1 loading
# --------------------------------------------------------------------------

def test_loads_a_plugin_from_a_directory(manager):
    """TC-3.1.1: a directory with a main.py defining a PluginBase subclass loads."""
    mgr, root = manager
    write_plugin(root, "alpha")
    mgr.load_plugins()
    assert "alpha" in mgr.plugins
    assert mgr.plugins["alpha"].name == "alpha"


def test_directory_without_main_py_is_skipped(manager):
    mgr, root = manager
    (root / "empty").mkdir()
    mgr.load_plugins()
    assert mgr.plugins == {}


def test_underscore_prefixed_directory_is_skipped(manager):
    mgr, root = manager
    write_plugin(root, "_private")
    mgr.load_plugins()
    assert mgr.plugins == {}


def test_a_broken_plugin_does_not_stop_the_others(manager):
    """One plugin raising at import must not take the whole application down.

    The loader catches per plugin, which is the right shape - but nothing
    asserted it, so a refactor could have made a bad plugin fatal at startup.
    """
    mgr, root = manager
    write_plugin(root, "broken", body="raise RuntimeError('boom')\n")
    write_plugin(root, "healthy")
    mgr.load_plugins()
    assert "healthy" in mgr.plugins
    assert "broken" not in mgr.plugins


def test_module_without_a_pluginbase_subclass_is_skipped(manager):
    mgr, root = manager
    write_plugin(root, "notaplugin", body="VALUE = 1\n")
    mgr.load_plugins()
    assert mgr.plugins == {}


# --------------------------------------------------------------------------
# TC-3.1.2 configuration
# --------------------------------------------------------------------------

def test_config_json_is_passed_to_setup(manager):
    """TC-3.1.2: config.json reaches the plugin's setup()."""
    mgr, root = manager
    write_plugin(root, "configured", config={"bot_token": "abc", "allowed_chat_ids": [7]})
    mgr.load_plugins()
    assert mgr.plugins["configured"].setup_config == {
        "bot_token": "abc", "allowed_chat_ids": [7]
    }
    assert mgr.plugin_configs["configured"]["bot_token"] == "abc"


def test_missing_config_json_gives_an_empty_dict(manager):
    mgr, root = manager
    write_plugin(root, "bare")
    mgr.load_plugins()
    assert mgr.plugins["bare"].setup_config == {}


# --------------------------------------------------------------------------
# TC-3.3.1 API version compatibility
# --------------------------------------------------------------------------

@pytest.mark.parametrize("required,expected", [
    ("1.0", True),
    ("1", True),
    ("2.0", False),    # different major
    ("0.9", False),    # different major
    ("1.99", False),   # same major, needs a minor this host does not have
])
def test_api_version_compatibility_rule(required, expected):
    assert api_version_compatible(required, "1.0") is expected


def test_incompatible_plugin_is_not_loaded(manager):
    """TC-3.3.1: a plugin declaring an API version this host cannot serve is refused.

    `required_api_version` used to be decoration - declared and never read - so
    an incompatible plugin was loaded like any other and failed later, somewhere
    else, for a reason that did not name the cause.
    """
    mgr, root = manager
    write_plugin(root, "future", api="9.0")
    mgr.load_plugins()
    assert "future" not in mgr.plugins


def test_incompatible_plugin_setup_is_never_called(manager, tmp_path):
    """The refusal happens BEFORE setup(): setup() is where a plugin talks to
    the host, and running it under an interface it was not written for is the
    thing the check exists to prevent."""
    mgr, root = manager
    marker = tmp_path / "setup_ran"
    write_plugin(root, "future2", body=textwrap.dedent(f'''
        from app.plugins import PluginBase

        class Future2Plugin(PluginBase):
            def __init__(self):
                super().__init__()
                self.name = "future2"
                self.required_api_version = "9.0"

            def setup(self, config):
                open({str(marker)!r}, "w").write("ran")
    '''))
    mgr.load_plugins()
    assert "future2" not in mgr.plugins
    assert not marker.exists()


def test_compatible_plugin_is_loaded(manager):
    mgr, root = manager
    write_plugin(root, "current", api=PLUGIN_API_VERSION)
    mgr.load_plugins()
    assert "current" in mgr.plugins


def test_unparseable_api_version_is_refused_not_crashed(manager):
    mgr, root = manager
    write_plugin(root, "nonsense", api="banana")
    mgr.load_plugins()
    assert "nonsense" not in mgr.plugins


# --------------------------------------------------------------------------
# Lifecycle
# --------------------------------------------------------------------------

def test_start_all_and_unload_all(manager):
    mgr, root = manager
    write_plugin(root, "lifecycle")
    mgr.load_plugins()
    plugin = mgr.plugins["lifecycle"]

    mgr.start_all()
    assert plugin.started is True

    mgr.unload_all()
    assert plugin.stopped is True
    assert mgr.plugins == {}
    assert mgr.plugin_configs == {}


def test_list_plugins_reports_both_api_versions(manager):
    """The listing has to say what the plugin asked for AND what the host gives,
    or an operator debugging a refused plugin has to read the source to find out."""
    mgr, root = manager
    write_plugin(root, "listed", version="2.3.4")
    mgr.load_plugins()
    entry = mgr.list_plugins()[0]
    assert entry["name"] == "listed"
    assert entry["version"] == "2.3.4"
    assert entry["required_api_version"] == PLUGIN_API_VERSION
    assert entry["api_version"] == PLUGIN_API_VERSION


def test_get_plugin_returns_none_for_unknown(manager):
    mgr, _ = manager
    assert mgr.get_plugin("nope") is None
