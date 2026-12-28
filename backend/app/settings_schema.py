"""The settings HMC stores for this app (contract 2.2, hm-settings/1 items; hmedia#281).

The document (`/.well-known/hm-app.json`, main.py `hm_app_contract`) declares these under
`settings`, HMC's Settings page edits them and `app/runtime.py` holds the pulled copy. Until 7.00.0
the same list was served by `admin.schema` and written through `admin.config`
(`app/api/hmc.py`); both are gone, there is one store.

Deploy-layer items (`app_id`, `base_path`, `profile`, `public_url`, `data_dir`) are not settings:
the manifest owns them.
"""
from __future__ import annotations

from app import grouping, home as home_mod, ocr_settings, purposes, theme as theme_mod

# The AI purposes (contract 1.6, spec.md §10): one `purpose` setting per job the app declares in
# `ai.purposes`, ref `ai/<purpose>`. See app/purposes.py.
INSTANCE_SETTINGS = [purposes.schema_entry(k) for k in purposes.KEYS]

# The AI master switch (7.12.0): a row of the Administration AI fold until then.
# `ai_enabled` is off by default, as it always was: a paid third-party call is not a default anybody
# should inherit. The Telegram token and the Imgflip login are the app's own plugin values
# (app/pluginvalues.py), not settings.
INSTANCE_SETTINGS = INSTANCE_SETTINGS + [
    {"key": "ai_enabled", "layer": "instance", "type": "bool", "default": False,
     "label": "Use AI in this archive",
     "help": "off: the AI buttons answer nothing, whatever models are chosen", "group": "ai"},
]

# The household look (ref `hm/theme`), applied while HMC holds one. See app/theme.py.
INSTANCE_SETTINGS = INSTANCE_SETTINGS + [theme_mod.schema_entry()]

INSTANCE_SETTINGS = INSTANCE_SETTINGS + [ocr_settings.schema_entry()]

# How the timeline opens (7.11.0): the household's choice, moved here from the Administration page.
INSTANCE_SETTINGS = INSTANCE_SETTINGS + [grouping.schema_entry()]

# The household's home (ref `hm/location`, contract 1.35), drawn on the map. See app/home.py.
INSTANCE_SETTINGS = INSTANCE_SETTINGS + [home_mod.schema_entry()]

KEYS = tuple(s["key"] for s in INSTANCE_SETTINGS)


def settings_list() -> list[dict]:
    # The default depends on this deployment's profile, not import order.
    return [ocr_settings.schema_entry() if s["key"] == ocr_settings.KEY else s
            for s in INSTANCE_SETTINGS]
