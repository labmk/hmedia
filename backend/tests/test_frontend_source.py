"""`app.js` is one file, and a stray backtick silently deletes the whole app.

The failure is total and looks like nothing: a backtick inside a comment that
lives inside a template literal closes the string, the parser gives up, no
event listener attaches, and the login button does nothing. There is no error
in the server log, the page renders, and every unit test passes.

**This has now happened three times in this repo** - twice in one sitting while
writing 1.8.0 - and each time it was found by driving a browser. This test is
cheaper: it is a text check that runs in the ordinary suite in milliseconds, so
the browser check stays the backstop rather than the only line of defence.
"""
import re
from pathlib import Path

import pytest

APP_JS = Path(__file__).resolve().parent.parent.parent / "frontend" / "public" / "app.js"

pytestmark = pytest.mark.skipif(not APP_JS.is_file(), reason="frontend not present")


def test_no_backtick_inside_an_html_comment():
    """An HTML comment inside a template literal is still inside the string.

    `<!-- like `this` -->` looks like markup and is a syntax error.
    """
    offenders = []
    inside = False
    for n, line in enumerate(APP_JS.read_text().splitlines(), 1):
        if "<!--" in line:
            inside = True
        if inside and "`" in line:
            offenders.append(f"{n}: {line.strip()[:80]}")
        if "-->" in line:
            inside = False
    assert offenders == [], (
        "a backtick inside an HTML comment closes the template literal it "
        "sits in, and app.js stops parsing entirely:\n  " + "\n  ".join(offenders))


def test_backticks_are_balanced():
    """A crude count, and crude is the point: it catches the whole class.

    Backticks come in pairs. An odd number means one of them opened a string
    that never closed, whatever the reason - a comment, a filename in an
    example, a shell snippet somebody pasted.
    """
    src = APP_JS.read_text()
    # Escaped backticks inside a string are not delimiters.
    count = len(re.findall(r"(?<!\\)`", src))
    assert count % 2 == 0, f"{count} backticks in app.js - one of them is unclosed"


ICONS_JS = APP_JS.parent / "vendor" / "icons.js"


def _icon_names() -> set:
    """Every key in the set.

    Anchored on the quote rather than on `<path`: several glyphs are built from
    `<rect>` and `<circle>` pieces concatenated over three lines, and a pattern
    that only knew about paths reported `feed` and `ai` as missing - a check
    that fails on correct code, which is worse than no check.
    """
    return set(re.findall(r"^\s{2}([a-z][a-z0-9]*):\s*'<",
                          ICONS_JS.read_text(), re.M))


@pytest.mark.skipif(not ICONS_JS.is_file(), reason="icon set not vendored")
def test_every_icon_the_app_asks_for_exists():
    """A name that is not in the set renders as WORDS, and nothing complains.

    `set(id, name, label)` falls back to the label when the glyph is missing,
    which is the right behaviour - a missing icon should degrade to something
    readable rather than to an empty button - and is exactly why a typo is
    invisible. `create-btn` asked for `edit` for a whole release and drew the
    text "Make a meme" in a row of icons.
    """
    have = _icon_names()
    assert have, "no icons parsed out of the vendored set"
    src = APP_JS.read_text()
    asked = set(re.findall(r"\bset\(\s*'[^']+'\s*,\s*'([a-z][a-z0-9]*)'", src))
    asked |= set(re.findall(r"\bthis\.icon\(\s*'([a-z][a-z0-9]*)'", src))
    missing = sorted(asked - have)
    assert missing == [], (
        f"app.js asks for icons that are not in the set: {missing}. "
        f"They render as their label text instead.")


def test_the_service_worker_cache_name_is_the_app_version():
    """A shell cache that does not move is a release nobody receives.

    `sw.js` names its caches after this constant, so leaving it alone across a
    release means every browser that has already opened the app keeps serving
    the JavaScript it cached last time. It fails in the cruellest way
    available: the server's strings are fetched fresh while the code is stale,
    so the app describes behaviour it does not have - which is exactly how
    3.0.1 and 3.0.2 shipped a diagnostic the operator could not see, and
    reported back as the fix not working.

    The placeholder `__VERSION__` in the repo is substituted by the server on
    the way out, so the cache name cannot be wrong: it is always derived from
    the VERSION file. A constant plus a test is a number that CAN be wrong until
    the test runs; a substitution is a number that CANNOT. The check is on the
    SERVED file, not the repo one — an unsubstituted placeholder reaching a
    browser names the cache `__VERSION__` and pins every device to that string.
    """
    import re
    from pathlib import Path

    # The repo file should have the placeholder.
    root = Path(__file__).resolve().parents[2]
    sw_repo = (root / "frontend" / "public" / "sw.js").read_text(encoding="utf-8")
    m = re.search(r"const VERSION = '([^']+)'", sw_repo)
    assert m, "sw.js has no VERSION constant"
    assert m.group(1) == "__VERSION__", (
        f"sw.js should have the placeholder '__VERSION__', not {m.group(1)!r} - "
        "the substitution happens server-side")

    # Verify _substituted() performs the replacement correctly.
    # Import after assertions on the repo file to avoid path issues.
    from app.config import settings
    from main import _substituted

    # _substituted() returns the file with placeholders filled in.
    # If the file path is wrong, that is a deployment layout failure and must be loud.
    served = _substituted("sw.js")

    # The placeholder must be gone from the served file.
    assert "__VERSION__" not in served, (
        "served sw.js still contains '__VERSION__' placeholder - substitution failed")

    # The version constant must be present and correct.
    m_served = re.search(r"const VERSION = '([^']+)'", served)
    assert m_served, "served sw.js has no VERSION constant"
    expected_version = f"v{settings.VERSION}"
    assert m_served.group(1) == expected_version, (
        f"substituted sw.js cache is {m_served.group(1)!r} but the app is "
        f"{settings.VERSION!r} - the cache name does not match the VERSION file"
    )


def test_every_shell_asset_the_page_loads_is_precached():
    """A script named by index.html and absent from the shell is a page that
    throws with no signal. tgexport.js was added in 3.0.0 and only caught
    because the deploy was checked against what the edge served.

    Since S4a (), every `src` in index.html carries the
    `__HMEDIA_BASE__` mount placeholder rather than a bare `/`, and `sw.js`
    lists its shell URLs as `BASE + '/name'` rather than the literal path -
    both substituted at serve time, so the check compares the SAME name each
    carries in the repo rather than either one's SERVED form.
    """
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "frontend" / "public"
    index = (root / "index.html").read_text(encoding="utf-8")
    sw = (root / "sw.js").read_text(encoding="utf-8")
    found = re.findall(r'<script src="__HMEDIA_BASE__(/[^"]+)"', index)
    assert found, "no script src found - the extraction pattern is stale"
    for src in found:
        assert f"BASE + '{src}'" in sw, f"{src} is loaded by index.html but never precached"


def test_no_method_is_defined_twice_in_app_js():
    """A duplicate method name is a SILENT OVERWRITE, not an error.

    JavaScript keeps the last definition and says nothing. A blanket rename
    during the Collections extraction mapped two different methods -
    `loadMemology` (the view) and `loadGolden` (the list loader) - onto one
    name, and the loader replaced the view. The screen sat on "Loading..."
    for ever, no request failed, no console error appeared, and nothing in
    the browser could say why.

    Cheap to check and impossible to spot by reading, because the two
    definitions were forty lines apart.
    """
    import re
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "frontend" / "public"
           / "app.js").read_text(encoding="utf-8")
    # Class methods only: four-space indent, a name, an argument list, a brace.
    # Deliberately narrow - matching anything callable would catch every
    # object literal in the file.
    names = re.findall(r"^    (?:async )?([a-zA-Z_$][\w$]*)\s*\([^)]*\)\s*\{",
                       src, re.M)
    seen, dupes = set(), []
    for n in names:
        if n in seen:
            dupes.append(n)
        seen.add(n)
    assert not dupes, f"defined more than once in app.js, silently: {sorted(set(dupes))}"


def test_no_deployments_name_is_baked_into_the_product():
    """The product is hmedia; a deployment has its own name.

    `hmeme` is one installation's name. It belongs in that deployment's
    manifest, its hostname, its data directory and its podman secrets - and
    nowhere in the software, or a household running this for recipes finds
    another deployment's name in their logs and their browser storage.

    Deployment files are exempt: describing THIS deployment is what they are
    for. So is the legacy cookie name and the old storage keys, which are read
    to avoid signing everybody out, and the backup prefix, which is read to
    avoid losing archives already on disk. Each of those is a compatibility
    shim with a comment beside it.
    """
    import re
    from pathlib import Path

    # THE TREES IT MEANS TO WALK, IN BOTH LAYOUTS - and this is the half that
    # was missing. In a checkout everything hangs off the repo root; in the
    # image the backend is at `/app/app`, the plugins at `/app/plugins` and
    # the frontend at `/frontend/public`, so `parents[2]/backend/app` is a
    # path that does not exist. `rglob` over a missing directory yields
    # nothing and raises nothing, so this check walked ONE of its three trees
    # in the image, found the two offender-free ones, and reported a clean
    # pass. Measured the day it was noticed: 37 offenders in a checkout, 0 in
    # the image, from the same code.
    root = Path(__file__).resolve().parents[2]
    # ONE base per tree, the first candidate that exists. Not "every candidate
    # that exists": a checkout mounted over the image has BOTH copies of the
    # frontend on disk, which is the two-copies trap `Dockerfile.tests` exists
    # to remove - and scanning both reports every offender twice.
    trees = (
        ("backend", (root / "backend" / "app", Path("/app/app"))),
        ("plugins", (root / "plugins", Path("/app/plugins"))),
        ("frontend", (root / "frontend" / "public", Path("/frontend/public"))),
    )
    bases = []
    for name, candidates in trees:
        found = next((c for c in candidates if c.is_dir()), None)
        assert found is not None, (
            f"no {name} tree at any of {[str(c) for c in candidates]} - this "
            "check would walk nothing and pass")
        bases.append(found)
    exempt_files = {"RENAME.md", "CHANGELOG.md"}
    # `vendor/` is byte-identical from hmkit and policed by design-check.
    # Its comments record which app each rule came from, which is the kit
    # doing its job - editing them here would be drift, not a rename.
    exempt_dirs = {"deploy", "tests", "vendor"}
    allowed = re.compile(
        r"hmeme_session|hmeme_[a-z_]*|hmeme_\$\{[a-z]\}|hmeme_\*|hmeme_backup_|hmeme\.db|"
        r"hmeme\.novak\.com|/data/hmeme|hmeme\.kube|hmeme-secret|hmeme-tunnel|"
        r"hmeme-backend-pod|HMEME_[A-Z_]+|"
        # THE REGISTRY, which is where a deployment's name belongs: the memes
        # profile's `app_name` IS the string "HMeme", and a rule against
        # naming a deployment cannot forbid the one line that names them all.
        r'app_name="HMeme"|'
        # A fabricated address on a row that already exists on four
        # deployments. `email` is unique; rewriting it is a migration for a
        # string nothing reads. The comment beside it says so.
        r"@hmeme\.local")

    offenders = []
    scanned = 0
    for base in bases:
        for f in base.rglob("*"):
            if not f.is_file() or f.suffix not in (".py", ".js", ".css", ".html", ".json"):
                continue
            if f.name in exempt_files or set(f.parts) & exempt_dirs:
                continue
            scanned += 1
            for n, line in enumerate(f.read_text(encoding="utf-8",
                                                 errors="ignore").splitlines(), 1):
                # NOT INSIDE A LONGER WORD. `searchMemes` lowercases to
                # `searchmemes`, which contains `hmeme`, and the first version
                # of this test dutifully reported it.
                if not re.search(r"(?<![a-z])hmeme", line.lower()):
                    continue
                stripped = allowed.sub("", line)
                if re.search(r"(?<![a-z])hmeme", stripped.lower()):
                    offenders.append(f"{f.relative_to(root)}:{n}: {line.strip()[:80]}")
    # IT FOUND SOMETHING TO LOOK AT. The assertion below is worth nothing
    # without this one, which is exactly how it passed for a release while
    # blind to two thirds of the code.
    # 60 as this was written, and the floor is a floor rather than the count:
    # the number moves with every file added, and a check that has to be
    # edited on every commit is one somebody edits without reading.
    assert scanned > 40, f"only {scanned} files scanned - the paths are wrong"
    assert not offenders, ("a deployment's name is baked into the product:\n"
                           + "\n".join(offenders[:15]))


def test_the_displayed_name_is_not_a_constant():
    """Before the rename the product name and the deployment name were the
    same string in forty-seven places, which is precisely why they could not
    be told apart. The static files carry a placeholder the server fills in -
    including the two iOS reads at add-to-home-screen and never updates."""
    from pathlib import Path

    pub = Path(__file__).resolve().parents[2] / "frontend" / "public"
    for name in ("index.html", "offline.html", "manifest.json"):
        text = (pub / name).read_text(encoding="utf-8")
        assert "__APP_NAME__" in text, f"{name} has no name placeholder"
    idx = (pub / "index.html").read_text(encoding="utf-8")
    assert 'content="__APP_NAME__"' in idx, \
        "the iOS install-time title is not substituted, so it can never be per-deployment"


def test_every_icon_url_is_a_placeholder_with_a_set_behind_it():
    """One image, four deployments, four faces.

    An icon URL written as a constant is one deployment's icon on all of them.
    Worse in `sw.js` than anywhere else: the 192 goes into the precache list,
    so an unsubstituted placeholder or a URL that 404s makes `cache.addAll`
    reject and the ENTIRE offline shell fails to install. The app then stops
    working offline because of an icon, which is not a connection anybody
    makes while debugging it.

    So this asserts both halves - the served files carry placeholders, and
    `sets.json` has a real file behind every placeholder for every profile.
    """
    import json
    import re
    from pathlib import Path

    pub = Path(__file__).resolve().parents[2] / "frontend" / "public"
    used = set()
    for name in ("index.html", "manifest.json", "sw.js", "app.js"):
        text = (pub / name).read_text(encoding="utf-8")
        assert not re.search(r'/icons/[^"\'\s]*\.[0-9a-f]{8}\.png', text), \
            f"{name} carries a hashed icon URL as a constant"
        used.update(re.findall(r"__ICON_[A-Z0-9_]+__", text))
    assert used, "no icon placeholders at all - the substitution is not wired up"

    sets = json.loads((pub / "icons" / "sets.json").read_text(encoding="utf-8"))
    from app import profiles
    for key in profiles.PROFILES:
        assert key in sets, f"profile {key} has no icon set"
        for placeholder in used:
            url = sets[key].get(placeholder)
            assert url, f"{key} has no {placeholder}"
            assert (pub / url.lstrip("/")).exists(), f"{key}: {url} is not on disk"


def test_no_response_dict_repeats_a_key():
    """A duplicate key in a dict literal is legal Python and silent: the last
    one wins and nothing says so. A sweep that inserted a field under two
    indentations put `attrs` in one response twice, and only a place field
    going missing revealed it.

    Same family as the duplicate JS method name, and worth the same cheap
    check - `ast` sees the literal, so this is exact rather than a regex.
    """
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    offenders = []
    for f in root.rglob("*.py"):
        if "tests" in f.parts:
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            names = [k.value for k in node.keys
                     if isinstance(k, ast.Constant) and isinstance(k.value, str)]
            dupes = {n for n in names if names.count(n) > 1}
            if dupes:
                offenders.append(f"{f.relative_to(root)}:{node.lineno}: {sorted(dupes)}")
    assert not offenders, "a dict literal repeats a key:\n" + "\n".join(offenders[:10])

def test_the_hidden_attribute_is_not_overridden_by_an_author_rule():
    """`el.hidden = true` did nothing, for every deployment, from the day it
    was written.

    The browser's rule is `[hidden] { display: none }` in the USER-AGENT
    stylesheet, and **any author rule beats a UA rule whatever the
    specificity**. `.nav-btn { display: inline-flex }` is an author rule, so
    every module gate in the nav was inert: hmart and hmfood drew the meme
    editor's button from the day they existed, and hmfoto offered "Make a
    photograph" for a module it does not have.

    Nothing could see it. `/api/version` reported the right modules, the routes
    answered 404, and a unit test of `applyModules` would have asserted the
    attribute that was being ignored. It only exists in the pixels - which is
    why `tools/nav_check.py` renders, and why this cheap source check stands
    behind it: the stylesheet must carry a rule that wins against components
    nobody has written yet.
    """
    from pathlib import Path
    css = (Path(__file__).resolve().parents[2] / "frontend" / "public" / "styles"
           / "main.css").read_text(encoding="utf-8")
    assert "[hidden] { display: none !important; }" in css, \
        "nothing makes `hidden` beat a component's own display rule"

def test_no_log_call_uses_a_reserved_logrecord_field():
    """`extra={"name": ...}` raises `KeyError: Attempt to overwrite 'name' in
    LogRecord` — and it fails the REQUEST, not the log line.

    Worse, it only raises once logging is configured, so the call passes in
    isolation and breaks in the app. This repo has now paid for it twice: three
    tag routes in 2.4.0, and the import path-traversal guard in 4.2.0 — where
    the failing branch was the SECURITY one, reached only by a crafted archive.

    A grep is enough, and it is the kind of check worth having precisely
    because the mistake is invisible at the call site.
    """
    import re
    from pathlib import Path

    reserved = {"name", "msg", "args", "levelname", "levelno", "pathname",
                "filename", "module", "exc_info", "lineno", "funcName",
                "created", "msecs", "thread", "threadName", "process",
                "processName", "stack_info", "message", "asctime"}
    root = Path(__file__).resolve().parents[1] / "app"
    offenders = []
    for path in root.rglob("*.py"):
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            # A COMMENT WARNING ABOUT THIS MISTAKE IS NOT THE MISTAKE. The
            # first version of this check flagged the two comments that explain
            # the trap - which would have meant deleting the explanation to
            # make the test pass, the exact opposite of the point.
            if line.lstrip().startswith("#"):
                continue
            if "extra={" not in line:
                continue
            for key in re.findall(r'["\'](\w+)["\']\s*:', line.split("extra={", 1)[1]):
                if key in reserved:
                    offenders.append(f"{path.name}:{i} extra={{{key!r}: ...}}")
    assert not offenders, "reserved LogRecord field(s) in extra: " + "; ".join(offenders)


def test_no_api_call_repeats_the_api_prefix():
    """`API_BASE` is already `/api`, so `api.request('/api/…')` asks for
    `/api/api/…` and gets a 404.

    EIGHT CALLS DID THIS, across five features, and every one of them was
    dead: the map view, the bulk modify (both callers), the bulk screen's
    search, and the backup panel's preview, thumbnail status, warm button and
    import. Some had shipped in 3.9.0 and none had ever worked.

    It survived because nothing drove the client and because the failures were
    quiet in exactly the wrong way - the map's catch reported "not available on
    this deployment", which reads as a property of the deployment rather than a
    404. The live log is what settled it: four hits on `/api/api/map/points`.

    A text check, like the backtick one above: milliseconds, in the ordinary
    suite, so a browser check stays the backstop rather than the only line of
    defence. `fetch('/api/…')` is fine and is left alone - it is the raw URL
    and there is no base to prepend.
    """
    text = (Path(__file__).resolve().parents[2] / "frontend" / "public"
            / "app.js").read_text(encoding="utf-8")
    bad = re.findall(r"api\.request\(\s*[`'\"]/api/[^`'\"]*", text)
    assert not bad, ("these repeat the /api prefix and will 404: "
                     + ", ".join(sorted(set(bad))))


def test_the_api_base_is_what_the_test_above_assumes():
    """A guard on the guard. If `API_BASE` ever stops ENDING in `/api`, the
    check above is asserting about a prefix that no longer exists - it would
    pass for ever while every call was wrong in the other direction.

    Since S4a (), `API_BASE` is `HM_BASE + '/api'` rather
    than the bare literal `'/api'` - `HM_BASE` is the mount prefix
    (`__HMEDIA_BASE__`, "" standalone), substituted at serve time. The
    assumption the test above actually needs is narrower than the exact
    literal: every call still ends in `/api`, so `api.request('/api/…')`
    still means `/api/api/…` under either form.
    """
    text = (Path(__file__).resolve().parents[2] / "frontend" / "public"
            / "utils" / "api.js").read_text(encoding="utf-8")
    assert re.search(r"const API_BASE\s*=.*['\"]/api['\"]", text), \
        "API_BASE no longer ends in '/api'; the prefix check needs rewriting"


def _method_body(src: str, name: str) -> str:
    """The text of a class method: from its 4-space header to the next one."""
    m = re.search(rf"^    {name}\([^)]*\) \{{\n(.*?)(?=^    [A-Za-z_$][\w$]*\([^)]*\) \{{$)",
                  src, re.M | re.S)
    assert m, f"{name}() not found in app.js"
    return m.group(1)


def test_the_account_menu_is_account_about_reload_sign_out():
    """hmkit blocks/ui.md "Behind the account button": those four, in that
    order, and nothing else.

    hmedia had put Describe and Remove dust between Account and About: tools in
    two places. They are items of the Tools menu now; a later change that puts
    a chore back here fails this."""
    body = _method_body(APP_JS.read_text(), "toggleAccountMenu")
    built = body[body.index("menu.innerHTML"):body.index("menu.querySelectorAll")]
    assert re.findall(r"\bitem\('[a-z]+',\s*api\.t\('[a-z.]+'\),\s*'([a-z]+)'\)", built) == \
        ["settings", "about", "reload", "logout"]
    assert "caption" not in built and "corrections" not in built


def test_the_wrench_holds_the_operations_and_ends_the_bar():
    """8.03.0: "keep only describe and remove the dust in
    the wrench, bring the rest back as it was before, wrench shall be just last
    icon in that line". The wrench holds Describe and Remove dust; the filters,
    grouping, order and select are loose in the bar again; the wrench is last."""
    src = APP_JS.read_text()
    items = _method_body(src, "toolsItems")
    assert re.findall(r"\bid: '([a-z-]+)'", items) == ["caption", "corrections"]
    assert "this.has('corrections')" in items
    toggle = _method_body(src, "toggleToolsMenu")
    assert "aria-expanded" in toggle and 'role="menuitem"' in toggle
    assert 'aria-haspopup="menu"' in _method_body(src, "toolsButton")
    loose = {"fullTimelineBar": ("fav-filter-btn", "grouping-btn", "order-btn", "select-btn",
                                 "grid-size-btn", "lang-filter-btn", "labelButtons"),
             "compactTimelineBar": ("fav-filter-btn", "grouping-btn", "order-btn", "select-btn", "labelButtons")}
    for bar, ids in loose.items():
        body = _method_body(src, bar)
        for b in ids:
            assert b in body, f"{bar} lost {b}"
        row = body.rsplit("</div>", 1)[0].rstrip()
        assert row.endswith("${this.toolsButton()}"), f"{bar}: the wrench is not last"
    # the account menu keeps neither chore, and offers App settings to admins
    acct = _method_body(src, "toggleAccountMenu")
    assert "nav.caption" not in acct and "nav.corrections" not in acct
    assert "currentUser?.role === 'admin'" in acct and "nav.app_settings" in acct
