"""The annotations are gone from the RUNNING deployment, not just from a file.

Reported (hmedia#104): "menus are cluttered with text currently, let's
radically cleanup". Twenty-two paragraphs of standing prose came off the
settings and administration pages, two sections were merged away, and one
sentence moved into a flash.

**Why this is a text check and not a browser one.** Everything it asks about
is a string in a served file or a key in the served catalogue, and a check
that needs playwright is one that gets skipped on the box where it matters -
`gone_check.py` earns its keep the same way. It takes no credential either:
`/api/i18n/{locale}` and `/app.js` are both served unauthenticated, which is
the point of a version being readable when signing in is what is broken.

**A deletion this wide fails by half-landing, and every half is quiet.** A
string removed from the markup with its key left in the catalogue is a
sentence a translator pays for and nobody ever sees. A key removed with its
caller left behind renders as `settings.focus_note` on screen - `t()` returns
the key it does not know, which is right, but nothing asks. A subfold deleted
with its loader left calling `getElementById` returns null and warns into a
console no installed app has. So this asks both directions for every key, and
names the two structural merges separately.

    python3 tools/notes_check.py http://127.0.0.1:8399

**Red against `:v540`, 0 against `:v550`.** A check written after a change
that also passes against the build before it is checking nothing.
"""
import json
import sys
import urllib.request

# The twenty-two. Each was a paragraph under a control that already said it,
# and each is asserted BY KEY rather than by its English text: the key is the
# contract, the sentence is one of two languages.
GONE_KEYS = [
    # account settings
    "settings.access_note",
    "settings.focus_note",
    "settings.motion_note",
    "settings.offline_note",
    "settings.download_my_data_note",
    "settings.delete_account_note",
    # System Information, which belongs to administration
    "settings.system_info", "settings.status", "settings.version",
    "settings.database",
    # administration
    "admin.diagnostics_note",
    "admin.dedupe_note",
    "admin.backup_note",
    "admin.restore_note",
    "admin.grouping_note",
    "admin.thumbs_note",
    "admin.bots_more_note",
    "admin.tg_phase2",
    # the Installed list, folded into the bot it described
    "admin.plugins_installed",
    "admin.plugin_token",
    # dead before this release and removed with the rest: a translator was
    # paying for strings whose section no longer existed.
    "settings.troubleshooting", "settings.troubleshooting_note",
    "admin.imports_start", "admin.imports_year_note",
]

# What replaced them, asserted so a half-landed purge cannot pass by deleting
# everything and putting nothing back.
KEPT_KEYS = [
    "admin.imports_note",       # now a flash, said when an import starts
    "admin.tg_privacy",         # the one disclosure that survived
    "admin.m_users", "admin.m_items", "admin.m_status",
    "admin.m_version", "admin.m_database",   # the metric cards, translated
    "admin.plugin_enabled", "admin.plugin_disabled", "admin.plugin_absent",
]

# Markup and handlers that must be gone with them. `plugins-installed` is the
# subfold; `plugin-key-` is the second bot-token field that sat under the
# wizard and wrote the same secret WITHOUT asking Telegram whether it worked.
GONE_MARKUP = [
    "plugins-installed",
    "plugin-key-",
    "savePluginConfig",
    "system-info",
    "No translations uploaded yet",
    "No plugins installed",
]

KEPT_MARKUP = [
    "telegram-plugin",   # the bot's state, inside the bot's own subfold
]

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8399").rstrip("/")


def get(path):
    with urllib.request.urlopen(f"{BASE}{path}", timeout=20) as r:
        return r.read().decode("utf-8")


def main():
    problems = []

    app_js = get("/app.js")
    # A SWEEP THAT FINDS NOTHING TO SWEEP IS NOT A PASS. If the file served is
    # not the one this check thinks it is - a stale worker, a wrong port, an
    # empty response - every assertion below passes by being unreachable.
    if len(app_js) < 100_000 or "api.t(" not in app_js:
        print(f"served app.js is {len(app_js)} bytes and does not call t() - "
              f"this check measured nothing")
        return 2

    catalogues = {}
    for locale in ("en", "ru"):
        raw = json.loads(get(f"/api/i18n/{locale}"))
        cat = raw.get("translations", raw)
        if len(cat) < 200:
            print(f"the served {locale} catalogue has {len(cat)} keys - "
                  f"this check measured nothing")
            return 2
        catalogues[locale] = cat

    for key in GONE_KEYS:
        for locale, cat in catalogues.items():
            if key in cat:
                problems.append(f"{locale}: '{key}' is still in the served catalogue")
        if f"'{key}'" in app_js or f'"{key}"' in app_js:
            problems.append(f"app.js still renders '{key}'")

    for key in KEPT_KEYS:
        for locale, cat in catalogues.items():
            if key not in cat:
                problems.append(f"{locale}: '{key}' is missing - "
                                f"the purge took something it was meant to keep")
        if f"'{key}'" not in app_js:
            problems.append(f"app.js never asks for '{key}'")

    for frag in GONE_MARKUP:
        if frag in app_js:
            problems.append(f"app.js still carries '{frag}'")
    for frag in KEPT_MARKUP:
        if frag not in app_js:
            problems.append(f"app.js does not carry '{frag}'")

    # THE BUTTON SAYS THE VERB. "Make them now" needed the sentence above it
    # to say what "them" were; "Create thumbnails" does not, which is what
    # let the sentence go.
    for locale, cat in catalogues.items():
        go = cat.get("admin.thumbs_go", "")
        if go.lower() in ("make them now", "сделать сейчас"):
            problems.append(f"{locale}: the thumbnails button still says "
                            f"'{go}' - it names no object")

    # ONE SENTENCE, AND ONLY AT THE STEP WHERE THE DECISION IS TAKEN. It was
    # two sentences rendered twice; the configured panel repeated a
    # disclosure about a choice already made.
    if app_js.count("t('admin.tg_privacy')") != 1:
        problems.append(f"admin.tg_privacy is rendered "
                        f"{app_js.count(chr(39).join(['t(', 'admin.tg_privacy', ')']))} "
                        f"times - it belongs at the connect step and nowhere else")
    for locale, cat in catalogues.items():
        privacy = cat.get("admin.tg_privacy", "")
        if privacy.count(".") > 1 or len(privacy.split()) > 14:
            problems.append(f"{locale}: admin.tg_privacy is "
                            f"{len(privacy.split())} words in "
                            f"{privacy.count('.')} sentences")

    print(f"--- {len(problems)} problems ---")
    for p in problems:
        print(" ", p)
    return 1 if problems else 0


sys.exit(main())
