"""The translation catalogue is self-consistent.

UI_KEYS drives the downloadable template a translator fills in;
DEFAULT_TRANSLATIONS is what the app actually asks for at runtime. They had
drifted: `search.results` and `categories.created` existed in ru but not en,
`offline` was referenced by index.html and app.js and defined nowhere, and
`common.required` / `common.at_least_one` appeared twice in the same en dict
literal. A missing key renders as the raw key on screen.
"""
import pytest

from app.api.i18n import UI_KEYS, DEFAULT_TRANSLATIONS


def test_ui_keys_has_no_duplicates():
    assert len(UI_KEYS) == len(set(UI_KEYS))


@pytest.mark.parametrize("locale", sorted(DEFAULT_TRANSLATIONS))
def test_every_locale_covers_exactly_the_template(locale):
    """TC-I18N-001: template and runtime catalogue agree, both directions."""
    keys = set(DEFAULT_TRANSLATIONS[locale])
    assert not set(UI_KEYS) - keys, f"{locale} is missing keys the template offers"
    assert not keys - set(UI_KEYS), f"{locale} has keys absent from the template"


@pytest.mark.parametrize("locale", sorted(DEFAULT_TRANSLATIONS))
def test_every_locale_keeps_the_clients_placeholders_and_markup(locale):
    """`{n}` and `{name}` are filled in by the client. A translation that drops
    one shows a sentence with the number missing, and one that invents one
    shows braces. The noun forms are left out: which of them a sentence needs
    is the language's business (Russian declines, German has a gender)."""
    import re
    noun = {"sg", "pl", "gen_pl", "acc_sg", "this_acc"}
    def slots(text):
        return sorted({m for m in re.findall(r"\{(\w+)\}", text) if m.lower() not in noun})
    def tags(text):
        return sorted(re.findall(r"</?\w+", text))
    en, mine = DEFAULT_TRANSLATIONS["en"], DEFAULT_TRANSLATIONS[locale]
    assert [k for k in en if slots(en[k]) != slots(mine[k])] == []
    assert [k for k in en if tags(en[k]) != tags(mine[k])] == []


@pytest.mark.parametrize("locale", sorted(DEFAULT_TRANSLATIONS))
def test_no_translation_is_empty(locale):
    blank = [k for k, v in DEFAULT_TRANSLATIONS[locale].items() if not str(v).strip()]
    assert blank == []


def test_every_key_the_interface_asks_for_exists():
    """`t()` returns the KEY when it does not know one, and that is right -
    empty space on a screen is invisible while `admin.imports_go` on a button
    is not. **But nothing ever asked.**

    Found by asking: `admin.imports_ai` and `admin.imports_go` were rendered
    as their own names on the archive import panel, and the catalogue had
    `admin.imports_ai_folders` beside them all along - a rename that moved the
    string and left the caller. hmtree shipped three of these on its security
    panel in the same week; it is a text check that runs in milliseconds and
    it belongs in every app here.

    The floor on the count is the other half: a sweep that finds nothing to
    sweep is not a pass. If the regex stops matching how the app calls `t()`,
    this fails instead of quietly approving everything.
    """
    import re
    from pathlib import Path

    candidates = [Path("/frontend/public/app.js"),
                  Path(__file__).resolve().parents[2] / "frontend" / "public" / "app.js"]
    app_js = next((c for c in candidates if c.is_file()), None)
    assert app_js is not None, f"no app.js at any of {[str(c) for c in candidates]}"
    src = app_js.read_text(encoding="utf-8")

    used = set(re.findall(r"""api\.t\(['"]([a-z0-9_.]+)['"]\)""", src))
    assert len(used) > 200, f"only {len(used)} t() calls found - the regex is stale"

    missing = sorted(k for k in used if k not in set(UI_KEYS))
    assert not missing, (
        "the interface asks for keys the catalogue does not have, and they "
        f"render as their own names on screen: {missing}")
