"""Sign-in for the render harnesses (hmedia#281): HMC's token is the only way in, so a scratch
instance trusts a throwaway key and the browser carries the `hm_access` cookie signed with it.
Ported from hmbi's tools/shot_auth.py.

  eval "$(python tools/shot_auth.py env)"      # before starting the instance under test
  python tools/shot_auth.py token [handle] [admin|user]

`SHOT_USER` is the HMC handle (default `hmadmin`), `SHOT_LEVEL` its level (default `admin`),
`SHOT_APP` the app id the `apps` claim is keyed by (default `hmedia`; a mounted instance uses its
`HMEDIA_APP_ID`, e.g. `hmeme`). Run the instance with the same `HMEDIA_APP_ID`.
The key is a published constant on purpose: it is only ever trusted by an instance started from
the `env` line above, never by a real one, and signs nothing but the app entry of a token that
only a scratch instance accepts. The token lives 15 minutes, so a long run mints a fresh one
per browser context (`cookie()`), not one up front.
"""
import json, os, sys
from pathlib import Path
from urllib.parse import urlsplit

for _p in (Path(__file__).resolve().parent.parent / "vendor" / "hmkit" / "tools", Path("/hmtoken")):
    if _p.is_dir():
        sys.path.insert(0, str(_p))
import hmtoken  # noqa: E402  (vendored, pure Python: the playwright image needs nothing installed)

SEED = b"hmedia screenshot seed 32 bytes!!!!"[:32]
KID, AUD = "shot-1", "https://hmc.shot"
assert len(SEED) == 32


def env() -> dict:
    jwks = {"keys": [hmtoken.jwk(KID, hmtoken.public_key(SEED))]}
    return {"HMEDIA_HMC_JWKS": json.dumps(jwks), "HMEDIA_HMC_AUD": AUD}


def token(sub: str | None = None, level: str | None = None) -> str:
    sub = sub or os.environ.get("SHOT_USER", "hmadmin")
    level = level or os.environ.get("SHOT_LEVEL", "admin")
    return hmtoken.issue(SEED, KID, "hmc", AUD, sub, apps={os.environ.get("SHOT_APP", "hmedia"): level})


def cookie(base: str, sub: str | None = None, level: str | None = None) -> dict:
    """A playwright cookie for `context.add_cookies([...])`. `base` may carry a mount path: the
    cookie is set for the origin's `/`, which is where HMC's own is."""
    u = urlsplit(base)
    return {"name": "hm_access", "value": token(sub, level), "url": f"{u.scheme}://{u.netloc}"}


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "env"
    if cmd == "env":
        for k, v in env().items():
            print(f"export {k}='{v}'")
    elif cmd == "token":
        print(token(*sys.argv[2:4]))
    else:
        raise SystemExit(__doc__)
