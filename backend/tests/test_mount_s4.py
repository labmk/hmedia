"""S4a hmedia: mount and contract 2.0 (, and
hmedia#281: managed only). Mirrors hmbi's `tests/test_mount_s3.py` in shape.

RUN TWICE, AS TWO PROCESSES (the "Tests and gate" section, and hmbi's
identical rule for `HMBI_BASE_PATH`): once with no environment set, and once
with `HMEDIA_BASE_PATH=/hmeme HMEDIA_APP_ID=hmeme`. Every assertion here
reads `mount.BASE`/`mount.APP_ID` rather than a hardcoded `/` or a fixed
cookie name, so the same file passes under both invocations - `mount.BASE`
and `mount.APP_ID` are read ONCE at import, like every other environment
constant in this app, so switching modes mid-process is not attempted here.

Sign-in is HMC's token and the suite's one throwaway key signs it (`tests/hmc.py`, installed by
conftest before the app is imported). Other test files import `_mint`, `hmc_identity`,
`sso_enabled` and `hc` from here; the first three keep their old shape over that one key.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from app import mount
from tests import hmc

# Two layouts, same reasoning as `main.py`'s `_frontend_dir()`: a checkout
# has `backend/tests/../../../vendor` (repo root, three hops up), the image
# built by `Dockerfile.backend` flattens `backend/` into `/app` so it is
# `/app/tests/../vendor` (two hops) - `Dockerfile.tests` builds FROM that
# image, so this file must resolve under both or the container suite cannot
# collect it at all.
_HERE = Path(__file__).resolve().parent
for _candidate in (_HERE.parent.parent / "vendor", _HERE.parent / "vendor"):
    if (_candidate / "hmkit" / "tools" / "hmcontract.py").is_file():
        VENDOR_TOOLS = _candidate / "hmkit" / "tools"
        break
else:
    raise RuntimeError(f"no vendor/hmkit/tools/hmcontract.py found from {_HERE}")
sys.path.insert(0, str(VENDOR_TOOLS))
import hmcontract as hc  # noqa: E402


def _u(path: str) -> str:
    """A bare root-relative path, deliberately NOT run through `mount.url()`
    here: the `client` fixture's `base_url` already carries `mount.BASE`
    (`tests/conftest.py`, httpx merges a leading-slash path onto a base_url
    that itself has one), so doing it again here would double it under a
    mounted test run. Kept as a named wrapper anyway so every call site
    reads the same and says why, rather than a bare literal that looks like
    it forgot the mount rule."""
    return path


@pytest.fixture
def hmc_identity():
    """The suite's HMC: its JWKS and audience (what `HMEDIA_HMC_JWKS`/`_AUD` hold)."""
    return {"jwks": hmc.JWKS, "aud": hmc.AUD, "kid": hmc.KID}


def _mint(identity, sub, level="admin", **kw):
    """An `hm-access/1` token for `sub` at `level` in THIS deployment; `sub="hmc"` is the
    governor's (no `apps`, it is nobody's)."""
    return hmc.token(sub, None if sub == "hmc" else level, **kw)


@pytest.fixture
def sso_enabled(hmc_identity):
    """Kept for the files that name it: the app always verifies HMC's token now."""
    return hmc_identity


# --- contract (spec.md §1) ------------------------------------------------

async def test_contract_document(client):
    r = await client.get(_u("/.well-known/hm-app.json"))
    assert r.status_code == 200
    assert r.headers["content-type"].split(";")[0] == "application/json"
    doc = r.json()
    errs = hc.validate(doc)
    assert errs == [], errs
    assert doc["contract"] == "2.29"
    assert doc["app"] == mount.APP_ID
    assert doc["base_path"] == (mount.BASE or "/")
    assert doc["name"].startswith("HM")
    assert doc["anonymous"] is False
    assert doc["managed_by"] == "hmc"
    assert doc["sso"] == {"accepts": "hm-access/1"}
    # 1.65: the settings are in the document and HMC pulls their values; the routes that pushed
    # them (admin.schema, admin.config) and governed mode (admin.users) are gone.
    assert set(doc["admin"]) == {"backup", "reset", "benchmark"}
    keys = [s["key"] for s in doc["settings"]]
    assert {"ai_text_label", "theme", "home", "ocr_enabled"} <= set(keys)
    # HMC's app list draws this; it was missing until 6.01.2 (no icon in HMC).
    assert doc["icon"].startswith("icons/") and doc["icon"].endswith(".png")
    assert (await client.get(_u("/" + doc["icon"]))).status_code == 200


async def test_the_removed_routes_are_gone(client, admin_token):
    h = {"Authorization": f"Bearer {admin_token}"}
    for path in ("/api/admin/schema", "/api/admin/config", "/api/admin/hmc/users",
                 "/api/auth/token", "/api/setup/status", "/api/passkeys/status",
                 "/api/onboarding/state"):
        r = await client.get(_u(path), headers=h)
        assert r.status_code in (404, 405), (path, r.status_code)


async def test_health_route_answers(client):
    r = await client.get(_u("/api/health"))
    assert r.status_code in (200, 503)


# --- namespacing (spec.md §2 rule 3, decision 2) --------------------------

async def test_storage_keys_namespaced_by_deployment(client):
    sw = (await client.get(_u("/sw.js"))).text
    assert "APP + ':shell-'" in sw
    assert "APP + ':media-'" in sw
    assert "hmedia-shell-" not in sw and "hmedia-items-" not in sw

    base_js = (await client.get(_u("/base.js"))).text
    assert "HM_APP + ':'" in base_js

    api_js = (await client.get(_u("/utils/api.js"))).text
    assert "hmKey(" in api_js
    # WRITES always go through hmKey(); a bare `hmedia_*`/`hmeme_*` literal
    # may still appear as a READ fallback (the migration window) or a
    # `removeItem` cleanup of the old generation - only setItem is the
    # rule (contract/spec.md §2 rule 3).
    assert not re.search(r"localStorage\.setItem\(\s*['\"]hmedia_", api_js)

    app_js = (await client.get(_u("/app.js"))).text
    assert "hmKey(" in app_js
    assert not re.search(r"localStorage\.setItem\(\s*['\"]hmedia_", app_js)


# --- no placeholder ever reaches a browser (decision 3) -------------------

_PLACEHOLDERS = ("__HMEDIA_BASE__", "__HMEDIA_APP__", "__APP_NAME__", "__PRODUCT_NAME__", "__APP_TAGLINE__",
                 "__VERSION__", "__ICON_192__", "__ICON_512__", "__ICON_APPLE__", "__ICON_MASKABLE__")


@pytest.mark.parametrize("path", ["/", "/index.html", "/offline.html", "/manifest.json",
                                  "/app.js", "/sw.js", "/base.js", "/utils/api.js"])
async def test_no_placeholder_served(client, path):
    r = await client.get(_u(path))
    assert r.status_code == 200
    for placeholder in _PLACEHOLDERS:
        assert placeholder not in r.text, f"{placeholder} leaked into {path}"


async def test_hm_bar_first_in_body(client):
    """First IN <body> (hmkit blocks/governance.md): only the module
    <script> that loads it may sit between <body> and <hm-bar>."""
    for path in ("/index.html", "/offline.html"):
        body = (await client.get(_u(path))).text
        assert "<hm-bar>" in body
        after_body = body.split("<body>", 1)[1]
        before_bar = after_body.split("<hm-bar>", 1)[0]
        # Strip comments and the one permitted <script> tag; nothing else
        # (no other element) may remain.
        stripped = re.sub(r"<!--.*?-->", "", before_bar, flags=re.S)
        stripped = re.sub(r"<script\b[^>]*>.*?</script>", "", stripped, flags=re.S)
        assert stripped.strip() == "", f"{path}: {stripped!r} before <hm-bar>"


async def test_strict_csp_header(client):
    r = await client.get(_u("/index.html"))
    csp = r.headers.get("content-security-policy", "")
    assert "script-src 'self'" in csp
    assert "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0]
    assert "object-src 'none'" in csp
