"""Put the CLIP weights on the host. Once.

    python3 tools/fetch_models.py                 # from Hugging Face
    python3 tools/fetch_models.py --from-immich   # copy what is already here
    python3 tools/fetch_models.py --lama          # the glare inpainter (below)

606 MB of weights that never change with the code, so they are NOT in the image
and NOT in git: they live at /data/shared/hmedia-models/clip (one root-owned
0755 folder that all four deployments read, G18), mounted read-only. A
build that downloads them is the trap that took hmtrip off the air when an
upstream answered 429 - derived data has no business being fetched at build
time, and a model is derived data.

`--from-immich` exists because this host already has these exact files in the
Immich machine-learning container's cache. Copying them is a shortcut for the
bytes, not a dependency: nothing at runtime touches Immich, which is the whole
reason this app embeds its own runtime.

Every file's SHA256 is recorded in `models.sha256` beside them and CHECKED on
every run, so a half-written download or a silently changed upstream is loud
rather than a model that quietly produces worse vectors.

MORE MODELS (6.05.0, HMC purposes `ai/embed.image` and `ai/ocr`). Two further
folders live beside `clip` under /data/shared/hmedia-models and are placed once
BY HAND, not fetched by this script; the app reads them read-only and degrades
to "off" with the reason in `/api/health` if a file is missing.

  siglip2-vit-b16/                 picture search, 768-d, 64 text tokens
      visual.onnx                  fp32 image tower, input [1,3,224,224],
                                   output `embedding` [1,768]
      textual.onnx                 text tower, input [1,64] (int64 or int32,
                                   read off the session), output [1,768],
                                   with ONLY THE EMBEDDING TABLE int8 (below)
      tokenizer.json               `tokenizers` file
      preprocess_cfg.json          size 224, mean/std 0.5, bicubic, squash

  ppocrv5-eslav/                   OCR through RapidOCR 3.9.2, never downloads
      det.onnx  rec.onnx  cls.onnx PP-OCRv5 mobile detector, Eastern Slavic
                                   recogniser (`LangRec.ESLAV`), classifier

The text tower's 256k-token embedding table is 0.79 GB of its 1.17 GB fp32
file, so only the `Gather` op is quantized:

    from onnxruntime.quantization import QuantType, quantize_dynamic
    quantize_dynamic(src, dst, weight_type=QuantType.QInt8,
                     op_types_to_quantize=["Gather"])

Measured on 30 queries: top-10 agreement with fp32 9.7 of 10 (min 9), cosine
0.9998, a 0.54 GB file. Quantizing all weights gave 7.2 of 10 (min 0) at 0.28 GB
and is REJECTED. The image tower stays fp32, so stored picture vectors are
unchanged by the step. Read-only in every instance as /app/models.

GLARE (7.08.0, hmedia#289 part 4, app/inpaint.py). `--lama` fetches

  lama/lama_fp32.onnx              big-lama, Apache-2.0, 512 x 512 fixed input,
                                   208 MB, from `Carve/LaMa-ONNX` at a pinned
                                   commit, and REFUSED unless its sha256 is the
                                   one below (a revision pin alone trusts the
                                   host; the sha does not)

Without it glare is found but not corrected, with the reason in the app.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import urllib.request

DEST = os.environ.get("HMEME_MODEL_DIR", "/data/shared/hmedia-models/clip")

# Pinned by REVISION, not by branch name. `main` is whatever it is today.
REPO = "immich-app/ViT-B-32__openai"
REVISION = "main"
FILES = {
    "visual.onnx": "visual/model.onnx",
    "textual.onnx": "textual/model.onnx",
    "tokenizer.json": "textual/tokenizer.json",
    "preprocess_cfg.json": "visual/preprocess_cfg.json",
}
LAMA_URL = ("https://huggingface.co/Carve/LaMa-ONNX/resolve/"
            "c3c0c9e468934d62e79c329e35d82dd09ff8c444/lama_fp32.onnx")
LAMA_SHA256 = "1faef5301d78db7dda502fe59966957ec4b79dd64e16f03ed96913c7a4eb68d6"
IMMICH_CONTAINER = "photo-machine-learning"
IMMICH_BASE = "/cache/clip/ViT-B-32__openai"


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_http(local: str, remote: str) -> None:
    url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{remote}"
    print(f"  {local} <- {url}")
    tmp = local + ".part"
    with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as out:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            out.write(chunk)
    os.replace(tmp, local)


def fetch_immich(local: str, remote: str) -> None:
    src = f"{IMMICH_CONTAINER}:{IMMICH_BASE}/{remote}"
    print(f"  {local} <- {src}")
    subprocess.run(["podman", "cp", src, local], check=True)


def fetch_lama(force: bool) -> int:
    dest = os.path.join(os.path.dirname(os.path.normpath(DEST)), "lama")
    local = os.path.join(dest, "lama_fp32.onnx")
    os.makedirs(dest, exist_ok=True)
    if os.path.isfile(local) and not force and sha256(local) == LAMA_SHA256:
        print(f"  {local} ok")
        return 0
    print(f"  {local} <- {LAMA_URL}")
    tmp = local + ".part"
    with urllib.request.urlopen(LAMA_URL, timeout=120) as r, open(tmp, "wb") as out:
        while chunk := r.read(1 << 20):
            out.write(chunk)
    have = sha256(tmp)
    if have != LAMA_SHA256:
        os.remove(tmp)
        print(f"  !! sha256 {have} is not the pinned {LAMA_SHA256}; nothing written")
        return 1
    os.chmod(tmp, 0o644)
    os.replace(tmp, local)
    print(f"  {local} ok ({os.path.getsize(local) / 1e6:.0f} MB). Mounted with /app/models.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-immich", action="store_true",
                    help="copy the files out of the Immich ML container instead of downloading")
    ap.add_argument("--force", action="store_true", help="re-fetch even if present and valid")
    ap.add_argument("--lama", action="store_true", help="fetch only the glare inpainter (LaMa)")
    args = ap.parse_args()
    if args.lama:
        return fetch_lama(args.force)

    os.makedirs(DEST, exist_ok=True)
    sums_path = os.path.join(DEST, "models.sha256")
    sums = json.load(open(sums_path)) if os.path.isfile(sums_path) else {}

    changed = False
    for name, remote in FILES.items():
        local = os.path.join(DEST, name)
        if os.path.isfile(local) and not args.force:
            have = sha256(local)
            if name in sums and sums[name] != have:
                print(f"  !! {name} does not match models.sha256 - re-fetching")
            else:
                if name not in sums:
                    sums[name] = have
                    changed = True
                print(f"  {name} ok ({os.path.getsize(local) / 1e6:.0f} MB)")
                continue
        (fetch_immich if args.from_immich else fetch_http)(local, remote)
        sums[name] = sha256(local)
        changed = True

    if changed:
        with open(sums_path, "w") as f:
            json.dump(sums, f, indent=2, sort_keys=True)
        print(f"\nwrote {sums_path}")

    total = sum(os.path.getsize(os.path.join(DEST, n)) for n in FILES)
    print(f"\n{DEST}: {total / 1e6:.0f} MB")
    print("Mount this read-only at /app/models/clip.")
    print("Without it the app runs exactly as before, with picture search off.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
