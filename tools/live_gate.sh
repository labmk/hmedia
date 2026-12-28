#!/bin/sh
# The HMC gate, live (hmedia#281): contract-check and mount-check against the vendored mock-hmc,
# with the app standalone on the root path and mounted at /hmeme. hmedia runs only under HMC and
# refuses to start without it (HMEDIA_HMC_JWKS and _AUD), so the app is started against the
# mock's own keys and its MOCK ONLY app key. CI runs this as the last step of the tests job; run
# it by hand the same way: `PYTHON=python3 tools/live_gate.sh` from the repo root, with the
# backend's requirements installed.
#
# Only the processes this script started are killed (by PID): a `pkill -f uvicorn` would take
# down any other instance on the host.
set -eu
PY=${PYTHON:-python3}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
G=$(mktemp -d)
PIDS=""
cleanup() { for p in $PIDS; do kill "$p" 2>/dev/null || true; done; rm -rf "$G"; }
trap cleanup EXIT

cd "$ROOT"
$PY vendor/hmkit/tools/mock-hmc --port 8794 --test-control >"$G/mock.log" 2>&1 &
PIDS="$PIDS $!"
export HMEDIA_HMC_URL=http://127.0.0.1:8794
export HMEDIA_HMC_APP_KEY="hma_$(printf 'm%.0s' $(seq 43))"
export HMEDIA_HMC_AUD=http://127.0.0.1:8794
HMEDIA_HMC_JWKS="$($PY - <<'PYEOF'
import time, urllib.request
for _ in range(30):
    try:
        print(urllib.request.urlopen("http://127.0.0.1:8794/_hmc/api/keys", timeout=1).read().decode()); break
    except Exception:
        time.sleep(1)
else:
    raise SystemExit("mock-hmc never came up")
PYEOF
)"
export HMEDIA_HMC_JWKS
export SECRET_KEY="$(printf 'k%.0s' $(seq 40))"
export PLUGINS_DIR="$ROOT/plugins"

start() {  # name, port, [base path, app id]: the standalone run sets neither (an empty base path is refused)
  name=$1; port=$2; shift 2
  mkdir -p "$G/$name/pc"
  ( cd backend && exec \
    env UPLOAD_DIR="$G/$name/memes" THUMBNAIL_DIR="$G/$name/thumbs" RENDITION_DIR="$G/$name/rend" \
    OCR_DIR="$G/$name/ocr" PLUGIN_CONFIG_DIR="$G/$name/pc" DATABASE_URL="sqlite+aiosqlite:///$G/$name.db" \
    ${1:+HMEDIA_BASE_PATH="$1"} ${2:+HMEDIA_APP_ID="$2"} \
    $PY -m uvicorn main:app --host 127.0.0.1 --port "$port" >"$G/$name.log" 2>&1 ) &
  PIDS="$PIDS $!"
}
start a 8395
start b 8396 /hmeme hmeme

$PY - <<'PYEOF'
import time, urllib.request
for url in ("http://127.0.0.1:8395/api/health", "http://127.0.0.1:8396/hmeme/api/health"):
    for _ in range(60):
        try:
            urllib.request.urlopen(url, timeout=2)
            break
        except Exception:
            time.sleep(1)
    else:
        raise SystemExit(f"{url} never came up")
PYEOF

# The governor's token, signed with the mock's MOCK ONLY key, so contract-check also walks the app's
# menu (contract 2.0, backend/app/api/menu.py) with every read it names, and checks admin.backup as
# HMC calls it (the only caller since HMC#557).
HM_GOV_TOKEN="$($PY -c 'import sys;sys.path.insert(0,"vendor/hmkit/tools");import hmtoken;print(hmtoken.issue(bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"),"mock-1","hmc","http://127.0.0.1:8794","hmc"))')"
export HM_GOV_TOKEN

fail=0
for check in contract-check mount-check; do
  $PY vendor/hmkit/tools/$check http://127.0.0.1:8395/ --base / || fail=1
  $PY vendor/hmkit/tools/$check http://127.0.0.1:8396/hmeme/ --base /hmeme || fail=1
done
exit $fail
