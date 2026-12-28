"""Every deployment speaks its own language.

Reported by the *"every deployment type still talks
about memes in the UI"*. It did. Only the COLLECTION name had ever been made
per-profile, so a recipes archive said `Upload Memes`, `No memes` and `Delete
this meme?` - which is not a cosmetic fault. It is the app telling somebody
they are in the wrong place.

The check that matters is the NEGATIVE one, and it is the reason this file
exists rather than a handful of spot assertions: no string served to a
non-memes deployment may name another profile's noun. That enumerates itself,
so a string added next year with `meme` in it fails here instead of shipping.
"""
import re

import pytest

from app import profiles
from app.api.i18n import DEFAULT_TRANSLATIONS, localise
from app.config import settings

# The words that would give the game away, per profile that must not say them.
#
# `картин` needs the negative lookahead: `картинка` is PICTURE, an ordinary
# Russian word this app uses constantly ("сопоставление картинок"), and
# matching it flagged six innocent strings. A word list without word
# boundaries finds the wrong things confidently.
FOREIGN = {
    # `Memology` had to be added by hand after the operator found it in a
    # helper text on three deployments. The first list looked for the NOUN and
    # missed the COLLECTION'S NAME, which is just as memes-specific - and the
    # English "Memology" does not contain "meme" as a word, so no amount of
    # word-boundary care would have caught it. **A vocabulary check has to
    # enumerate every word a profile owns, not only the one it is named after.**
    "memes": (r"\bмем\w*\b", r"\bmemes?\b", r"memolog\w*", r"мемолог\w*"),
    "photos": (r"\bфотограф(ия|ии|ию|ий|иями|иях)?\b", r"\bphotographs?\b",
               # German: the noun was Fotografie until hmedia#269 and must not
               # come back; "Foto" is the ordinary word every deployment uses.
               r"\bfotografien?\b"),
}

# Keys only rendered where a particular thing exists, so another profile's
# word in them is never seen by anybody.
#
#   - a profile's FIELD labels (`recipe.source`, `art.artist`, `photo.where`)
#     are drawn only where that profile declares the field;
#   - a module's strings are drawn only where the module is.
#
# Scoping this properly is what makes the check trustworthy: a test that
# cannot pass gets weakened until it says nothing.
MODULE_PREFIXES = {
    "people.": "people", "map.": "map", "bulk.": "bulk",
    "create.": "create",
}


def _reachable(key: str, profile_key: str) -> bool:
    if key.startswith("nav."):
        return False
    for prefix, module in MODULE_PREFIXES.items():
        if key.startswith(prefix):
            return profiles.has_module(module, profile_key)
    field_keys = {f.label_key for p in profiles.PROFILES.values() for f in p.fields}
    field_keys |= {f.placeholder_key for p in profiles.PROFILES.values()
                   for f in p.fields if f.placeholder_key}
    if key in field_keys:
        mine = {f.label_key for f in profiles.get(profile_key).fields}
        mine |= {f.placeholder_key for f in profiles.get(profile_key).fields
                 if f.placeholder_key}
        return key in mine
    return True


@pytest.mark.parametrize("profile_key", sorted(profiles.PROFILES))
@pytest.mark.parametrize("locale", ("en", "ru", "de"))
def test_no_deployment_speaks_another_deployments_vocabulary(
    profile_key, locale, monkeypatch
):
    monkeypatch.setattr(settings, "PROFILE", profile_key)
    table = localise(DEFAULT_TRANSLATIONS[locale], locale)

    for other, words in FOREIGN.items():
        if other == profile_key:
            continue
        for word in words:
            hits = [k for k, v in table.items()
                    if isinstance(v, str) and re.search(word, v, re.I)
                    and _reachable(k, profile_key)]
            assert not hits, (
                f"{profile_key}/{locale} says {word!r} in: {hits[:6]}")


@pytest.mark.parametrize("profile_key", sorted(profiles.PROFILES))
@pytest.mark.parametrize("locale", ("en", "ru", "de"))
def test_nothing_is_served_with_an_unfilled_placeholder(profile_key, locale, monkeypatch):
    """A `{sg}` reaching the screen is worse than the wrong word - it is
    visibly broken, and it means the noun table is missing a form.

    `{n}` is exempt: the CLIENT fills that in, so it must survive this pass.
    """
    monkeypatch.setattr(settings, "PROFILE", profile_key)
    table = localise(DEFAULT_TRANSLATIONS[locale], locale)
    # Discovered rather than guessed: these are every placeholder the CLIENT
    # fills in, taken from the tables themselves. `{g}` was missing from the
    # first version of this list and the test found it - which is the point of
    # asserting an allowlist rather than a denylist.
    known_client_side = {"n", "name", "keys", "when", "g", "shown", "total",
                         "profile", "count", "size", "date", "user", "who",
                         "version", "path", "error", "size", "done", "f", "v",
                         "tables", "full", "index", "edge",
                         # `grouping.button` reads "Grouped by: {what}" and
                         # the client fills in the current state's own word.
                         "what"}
    for key, text in table.items():
        if not isinstance(text, str):
            continue
        for found in re.findall(r"\{([a-zA-Z_]+)\}", text):
            assert found in known_client_side, \
                f"{profile_key}/{locale} {key} still has {{{found}}}"


@pytest.mark.parametrize("profile_key", sorted(profiles.PROFILES))
def test_every_profile_has_a_noun_in_every_locale(profile_key):
    """A profile with no noun falls back to "item", which is nobody's word for
    anything. Cheap to assert, and it is what makes the fifth profile a table
    row rather than a bug report."""
    profile = profiles.PROFILES[profile_key]
    for locale in ("en", "ru", "de"):
        noun = (profile.nouns or {}).get(locale)
        assert noun, f"{profile_key} has no {locale} noun"
        forms = noun.forms()
        assert all(forms.values()), f"{profile_key}/{locale} has an empty form: {forms}"


def test_russian_declines_rather_than_repeating_the_nominative():
    """The reason the table has five forms and not one.

    `нет` takes the genitive plural and `удалить этот` the accusative singular,
    so a table carrying only the nominative produces `Нет мемы` where the
    language wants `Нет мемов`. Gender moves the demonstrative: фото is neuter
    and does not decline (hmedia#269), so every form is the word and only
    `это` differs - `удалить это фото`, never `этот фото`.
    """
    art = profiles.PROFILES["photos"].nouns["ru"].forms()
    assert art["gen_pl"] == art["acc_sg"] == "фото"
    assert art["this_acc"] == "это", "a neuter noun needs its own demonstrative"

    memes = profiles.PROFILES["memes"].nouns["ru"].forms()
    assert memes["this_acc"] == "этот", "masculine keeps этот"
    assert memes["gen_pl"] != memes["pl"], "genitive plural is not the nominative"


def test_the_app_name_is_not_baked_into_a_translation(monkeypatch):
    """`Set up HMeme` on an HMfoto deployment is the same fault one level up."""
    for key in ("app.title", "about.title"):
        for locale in ("en", "ru", "de"):
            monkeypatch.setattr(settings, "PROFILE", "photos")
            assert "HMeme" not in localise(DEFAULT_TRANSLATIONS[locale], locale)[key]


def test_an_unchosen_profile_is_called_by_the_softwares_name(monkeypatch):
    """A fresh install said "Set up HMeme" before page two had asked what the
    archive holds. Until a profile is chosen the app is
    HMedia; a chosen or pinned profile and an explicit APP_NAME still win."""
    monkeypatch.setattr(settings, "APP_NAME", "")
    monkeypatch.setattr(settings, "PROFILE", "")
    assert profiles.app_name() == "HMedia"
    monkeypatch.setattr(settings, "PROFILE", "memes")
    assert profiles.app_name() == "HMeme"
    monkeypatch.setattr(settings, "PROFILE", "photos")
    assert profiles.app_name() == "HMFoto"
    monkeypatch.setattr(settings, "APP_NAME", "Ours")
    assert profiles.app_name() == "Ours"


async def test_the_header_names_the_product_not_the_instance(client, monkeypatch):
    """hmkit design/maui.md P2: HMFoto, never HMFoto-Alex."""
    import main
    main._substituted.cache_clear()
    monkeypatch.setattr(settings, "PROFILE", "photos")
    monkeypatch.setattr(settings, "APP_NAME", "HMFoto-Invented")
    try:
        page = (await client.get("/")).text
    finally:
        main._substituted.cache_clear()
    assert '<span id="app-name" class="app-name">HMFoto</span>' in page
    assert "<title>HMFoto-Invented" in page
