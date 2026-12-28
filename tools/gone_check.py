"""What 5.3.0 removed has to be gone from the RUNNING deployment.

A deletion this wide fails in a particular way: it half-lands. A router is
unmounted and its buttons stay; a table is dropped and a query still reaches
for it; a module name comes out of the profile and the nav still gates on it.
Every one of those is quiet - a 404 nobody presses, a `null` that reads as
"nothing to show", a button that does nothing at all.

So this is the assertion that the removal FINISHED, and it is deliberately
made against a served instance rather than against the checkout: the thing
that ships is an image, and an image built before the last edit is how a
stale service worker went out once already.

**It is red against `:v520` and green against `:v530`, which is the point.**
A check written after a change that passes against the build before it is
checking nothing. Prove it bites before believing it:

    podman run --rm -d --name gone-old -p 8399:8000 localhost/hmedia-backend:v520
    python3 tools/gone_check.py http://127.0.0.1:8399     # expect problems
    python3 tools/gone_check.py http://127.0.0.1:8398     # expect 0

No browser: everything here is a status code or a string in a served file, and
a check that needs playwright is one that gets skipped on the box where it
matters. `ui_check.py` covers what needs a DOM.
"""
import json
import sys
import urllib.error
import urllib.request

# The routers 5.3.0 unmounted. `/api/search/suggestions` is in the list because
# it was NOT a router - it was one route inside a surviving one, which is the
# half of a removal most likely to be left behind.
GONE_ROUTES = (
    "/api/categories/",
    "/api/tags/",
    "/api/collections/",
    "/api/search/suggestions?q=cat",
)

# Modules `/api/version` must no longer advertise. A module named here that is
# still in the list is a capability the client will draw a control for.
GONE_MODULES = ("collections", "tags")

# Strings that must not be in the SERVED frontend. Each is a control or a
# handler for something that no longer has a route behind it - the shape that
# leaves a button doing nothing.
GONE_IN_APP_JS = (
    "loadCollectionsView",
    "meme-tags-input",
    "app.loadView('collections')",
    "getCategories",
    "assign_category",
    "fillTagSuggestions",
)
GONE_IN_INDEX_HTML = ("collections-btn",)

problems = []


def bad(msg):
    problems.append(msg)


def note(msg):
    print("  " + msg)


def get(base, path):
    """Status and body. A refusal is an answer here, so 4xx is not an error."""
    try:
        with urllib.request.urlopen(base.rstrip("/") + path, timeout=15) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001 - a dead instance is a real answer
        return None, str(e)


def main(base):
    # 1. THE ROUTES. 404 and never 401: an authentication-shaped refusal
    #    confirms there is something here worth coming back for, and these
    #    routes do not exist at all.
    for path in GONE_ROUTES:
        status, _ = get(base, path)
        if status is None:
            bad(f"{path}: could not reach the instance at all")
        elif status != 404:
            bad(f"{path}: answered {status}, expected 404 - the route is still mounted")
        else:
            note(f"{path} -> 404")

    # 2. THE MODULES. Unauthenticated on purpose - the shell is built before
    #    anybody signs in, so this is exactly what the client reads.
    status, body = get(base, "/api/version")
    if status != 200:
        bad(f"/api/version answered {status}")
    else:
        v = json.loads(body)
        modules = v.get("modules", [])
        for m in GONE_MODULES:
            if m in modules:
                bad(f"/api/version still advertises the '{m}' module")
        if "collection_key" in v:
            bad("/api/version still carries collection_key")
        note(f"version {v.get('version')} profile {v.get('profile')} modules {modules}")

    # 3. THE FRONTEND, as served. A control whose route is gone is worse than
    #    no control: it looks broken rather than absent.
    for path, needles in (("/app.js", GONE_IN_APP_JS),
                          ("/", GONE_IN_INDEX_HTML)):
        status, body = get(base, path)
        if status != 200:
            bad(f"{path} answered {status}")
            continue
        for needle in needles:
            if needle in body:
                bad(f"{path} still contains {needle!r}")
        note(f"{path}: {len(body)} bytes, {len(needles)} string(s) checked")

    print()
    for p in problems:
        print("PROBLEM " + p)
    print(f"\n{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8399"))
