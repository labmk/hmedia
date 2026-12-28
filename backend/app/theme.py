"""The household theme HMC may set (hmkit contract/spec.md §6, ref `hm/theme`).

One instance setting, `theme`, held by HMC and read from its copy (app/runtime.py). `auto`, or
nothing held, means "no opinion": the per-device choice in the browser (Settings, PRQ-2.13) still
applies, so a second, instance-wide switch is not two writers for one look.
"""
from __future__ import annotations

from typing import Optional

from app import runtime

KEY = "theme"
REF = "hm/theme"
THEMES = runtime.THEMES


def schema_entry() -> dict:
    return {"key": KEY, "layer": "instance", "type": "enum", "choices": list(THEMES),
            "default": "auto", "ref": REF, "label": "Theme",
            "help": "auto follows each device",
            "group": "look"}


def value() -> str:
    return runtime.theme()


def governed() -> Optional[str]:
    """The palette every device must show, or None when the device decides."""
    v = value()
    return None if v == "auto" else v
