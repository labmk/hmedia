"""A setting has ONE owner, and an instance setting has no environment twin.

Operator, hmedia#102: *"env variable such as AI_ENABLED does conflict with
settings in administration tab — once it's set in the env file, administration
can configure and activate agent, but it can't be used"*.

The shape of the fault, and it is worth naming because it looked like care:
the environment was **the default** and the database **overrode** it. That
reads as the considerate design — a deployment that set a key keeps working —
and it produces a page that owns a setting it can be overruled on, by a value
nobody reading the page can see. `AI_ENABLED` defaults to False, no manifest
set it, so an admin could choose a provider, paste a key, activate it, and the
describe button still answered *"The AI is switched off for this archive"*.

The assertions are what remains of three, because the fault came back in different clothes:
a field on `Settings`, a `key_env` on a provider registry and a route that wrote onto the
process-global settings object. The registry and the provider keys are gone (HMC's gateway holds
them); the environment names that held them stay refused, below. A rule enforced by a naming
convention is escaped by renaming (hmkit `blocks/testing.md`), so the refusal lists names.
"""
import pytest

from app.config import MOVED_TO_ADMINISTRATION, Settings, _refuse_moved_settings


def _instance_setting_keys() -> set[str]:
    """Every `app_settings` key the app writes, collected from the code that
    owns each one rather than listed here - a second list is the thing this
    test exists to forbid."""
    from app.settings_schema import KEYS

    # Since 7.12.0 no setting is a row any more: every one is declared in the document and HMC's.
    return set(KEYS)


def test_no_instance_setting_has_an_environment_twin():
    """`ai_enabled` in the database and `AI_ENABLED` in the environment are
    two owners of one setting, and the environment is the one with no control
    beside it."""
    env_fields = set(Settings.model_fields)
    twins = sorted(k for k in _instance_setting_keys() if k.upper() in env_fields)
    assert not twins, (
        "these settings are owned by BOTH the database and an environment "
        f"variable, so a manifest can overrule the page that sets them: {twins}"
    )
    # A sweep that finds nothing to sweep is not a pass: if the collector stops
    # finding keys, every assertion above passes by being empty.
    assert len(_instance_setting_keys()) >= 8, _instance_setting_keys()


def test_a_setting_that_moved_is_refused_rather_than_ignored():
    """Pydantic IGNORES an environment variable it has no field for - measured,
    not assumed - so deleting a variable turns "the environment silently wins"
    into "the environment is silently discarded". Same fault facing the other
    way, and just as quiet."""
    for name in MOVED_TO_ADMINISTRATION:
        assert name not in Settings.model_fields, (
            f"{name} is both declared as a setting and listed as moved away")

    _refuse_moved_settings({})               # nothing set: starts
    _refuse_moved_settings({"AI_ENABLED": ""})   # set to empty: not a value

    with pytest.raises(RuntimeError) as e:
        _refuse_moved_settings({"AI_ENABLED": "true"})
    # It must say WHERE the setting went. "Unknown setting" sends somebody to
    # grep the code; this sends them to the control.
    assert "HMC" in str(e.value)
    assert "AI_ENABLED" in str(e.value)


