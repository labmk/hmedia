"""A field's description is one short sentence (hmkit blocks/ui.md).

Operator, 2026-09-12. The screens had drifted to a median of 17 words and a
worst case of **47 across two sentences**, and every long one had grown the
same way: by explaining the REASON on screen. *"Leave the year empty and each
file keeps the date it carries. Fill it in for a batch whose folders say
nothing"* is a code comment that escaped into the interface.

A rule about prose that is not counted goes back to 17 words within a release,
so this walks the whole table in every language and names every key that is
over. It is a text check, in the ordinary suite, in milliseconds.
"""
import re

import pytest

from app.api.i18n import DEFAULT_TRANSLATIONS

# One sentence, and short. Both numbers come from what the good half of these
# screens already did: the readable ones were 1-8 words.
MAX_WORDS = 14
MAX_SENTENCES = 1
# A placeholder is a hint INSIDE a box, not a sentence under one - it competes
# with the value for the same space.
MAX_PLACEHOLDER_WORDS = 6

# THE RULE WAS ENFORCED BY A NAMING CONVENTION, so anything not called
# `*_note` escaped it (hmedia#104). That is how `admin.tg_privacy` stood at
# **31 words in two sentences** under the Telegram panel through the sweep
# that was meant to find exactly it, and why the operator had to report the
# clutter by hand a week later. A description does not stop being one because
# somebody called it `intro`.
#
# Widened to every suffix this catalogue actually uses for a sentence under a
# control. Adding a new one is cheap; the alternative - deciding descriptive
# by measuring the string - flags every label that happens to be long, which
# is a check nobody can keep green.
DESCRIPTIVE = re.compile(
    r"(_note|_hint|hint|note|_body|_warning|intro|explain|privacy)$")
PLACEHOLDER = re.compile(r"(_ph|_placeholder|placeholder)$")

# THE CARVE-OUTS, each with its reason. Not a list of "too hard to fix": a
# list of strings that are not a field's description at all.
EXEMPT = {
    # Prose sections, which are meant to be read as prose - the About screen's
    # explanation of what this archive is.
    "about.what", "about.howto_body",
    # (`chatHint` was here, excusing a string this app has never had: a
    #  camelCase key is hmtree's convention, not this catalogue's. Carried
    #  across with the rule and caught by the assertion below.)
    # (The Telegram setup steps, `admin.tg_step{1,2,3}_body`, went with the Administration page,
    #  HMC#557; the rule that a step is not a field's description stays with `tgimport.intro`.)
    "tgimport.intro",
}


def _sentences(text: str) -> int:
    return len([s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s])


def _strings(locale: str):
    """Every descriptive string, with `{...}` placeholders counted as one word
    each rather than expanded - `{collection}` is one thing a reader sees."""
    for key, value in DEFAULT_TRANSLATIONS[locale].items():
        if not isinstance(value, str) or key in EXEMPT:
            continue
        if "<" in value:
            continue                     # markup blocks are prose, not labels
        yield key, value


def test_every_carve_out_names_a_string_that_exists():
    """A carve-out for a key that is gone is one nobody notices went stale.

    `admin.restore_note` sat in this list after 5.5.0 deleted the string, so
    the list was quietly excusing nothing - and the next person reading it
    would have taken it as evidence that a long restore note was acceptable.
    """
    known = set()
    for d in DEFAULT_TRANSLATIONS.values():
        known |= set(d)
    gone = sorted(k for k in EXEMPT if k not in known)
    assert not gone, f"EXEMPT names strings that no longer exist: {gone}"


@pytest.mark.parametrize("locale", sorted(DEFAULT_TRANSLATIONS))
def test_ui_descriptions_are_one_short_sentence(locale):
    over = []
    for key, value in _strings(locale):
        if not DESCRIPTIVE.search(key):
            continue
        words = len(value.split())
        if words > MAX_WORDS or _sentences(value) > MAX_SENTENCES:
            over.append(f"{key} ({words}w, {_sentences(value)}s)")
    assert not over, (
        f"{locale}: these are longer than one short sentence "
        f"(max {MAX_WORDS} words) — the REASON belongs in the code, not "
        f"under the control: {', '.join(sorted(over))}")


@pytest.mark.parametrize("locale", sorted(DEFAULT_TRANSLATIONS))
def test_placeholders_are_shorter_than_the_value_they_stand_in_for(locale):
    over = []
    for key, value in _strings(locale):
        if not PLACEHOLDER.search(key):
            continue
        if len(value.split()) > MAX_PLACEHOLDER_WORDS:
            over.append(f"{key} ({len(value.split())}w)")
    assert not over, (
        f"{locale}: a placeholder competes with the value for the same box "
        f"(max {MAX_PLACEHOLDER_WORDS} words): {', '.join(sorted(over))}")


@pytest.mark.parametrize("locale", sorted(DEFAULT_TRANSLATIONS))
def test_a_description_does_not_restate_its_own_label(locale):
    """"Description — what this thing is" is the label twice.

    Compared word-for-word rather than by substring, because a note that
    happens to contain the label's word is ordinary - it is a note that IS the
    label, with nothing added, that has bought nothing.
    """
    table = DEFAULT_TRANSLATIONS[locale]
    same = []
    for key, value in _strings(locale):
        # ONLY the descriptive ones. The first version compared every string,
        # and for a key that is not a note `DESCRIPTIVE.sub` returns the key
        # unchanged - so `table.get(base)` handed back the very string being
        # checked and all 400 labels "restated themselves". A check that fails
        # on everything says nothing about anything.
        if not DESCRIPTIVE.search(key):
            continue
        base = DESCRIPTIVE.sub("", key).rstrip("._")
        label = table.get(base)
        if not isinstance(label, str) or not label:
            continue
        if value.strip().lower().rstrip(".") == label.strip().lower().rstrip("."):
            same.append(key)
    assert not same, f"{locale}: these restate their own label: {same}"
