"""HMC's sign-in for the suite (hmedia#281): a throwaway Ed25519 key, set as HMEDIA_HMC_JWKS
before any test module imports the app, and the `hm_access` cookie or Bearer token a test signs
in with.

The cookie path, not only the header, is the default for a browser test: spec §3 "Test the
cookie path, not only the header" (hmedia 6.01.0 tested only the header and every browser got 401).
The level lives in the token's `apps` claim under THIS deployment's name (`mount.APP_ID`), which
is `hmedia` plain and `hmeme` in the mounted run (`HMEDIA_BASE_PATH=/hmeme HMEDIA_APP_ID=hmeme`)."""
from __future__ import annotations

import base64
import json
import os
import secrets
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

AUD = "https://hmc.test"
KID = "test-1"
_KEY = Ed25519PrivateKey.generate()


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


JWKS = {"keys": [{"kty": "OKP", "crv": "Ed25519", "kid": KID,
                  "x": _b64u(_KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))}]}


def install_env() -> None:
    os.environ["HMEDIA_HMC_JWKS"] = json.dumps(JWKS)
    os.environ["HMEDIA_HMC_AUD"] = AUD
    # The pull is never started in the suite (`runtime.use({})`), but the variables are the
    # contract of the app's start and the vendored gate sets the same ones.
    os.environ.setdefault("HMEDIA_HMC_URL", "http://127.0.0.1:1")
    os.environ.setdefault("HMEDIA_HMC_APP_KEY", "hma_" + "x" * 43)


def token(sub: str = "test", level: str | None = "admin", **extra) -> str:
    from app import mount
    now = int(time.time())
    claims = {"iss": "hmc", "aud": AUD, "sub": sub, "iat": now, "exp": now + 900,
              "jti": secrets.token_hex(8), **extra}
    if level is not None:
        claims["apps"] = {mount.APP_ID: level}
    head = _b64u(json.dumps({"alg": "EdDSA", "typ": "JWT", "kid": KID}).encode())
    body = _b64u(json.dumps(claims).encode())
    sig = _b64u(_KEY.sign(f"{head}.{body}".encode()))
    return f"{head}.{body}.{sig}"


def governor_token() -> str:
    """HMC's own token (`sub: "hmc"`), for the routes the governor calls as itself."""
    return token("hmc", None)


def sign_in(client, sub: str = "test", level: str | None = "admin"):
    """Sign `client` in as HMC person `sub` at `level` (None: a token with no entry here)."""
    client.cookies.clear()
    client.cookies.set("hm_access", token(sub, level))
    return client


def sign_out(client):
    client.cookies.clear()
    return client


def menu_headers(actor: str = "admin") -> dict:
    """What HMC's menu proxy sends (contract 2.0 §4 Menu): the governor's token and the person who
    acted, who is never authority (app/api/menu.py)."""
    return {"Authorization": f"Bearer {governor_token()}", "X-HM-Actor": actor}
