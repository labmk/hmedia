"""What is IN the picture, as a vector.

OCR reads the words on a meme; this reads the meme. CLIP ViT-B/32 puts images
and text into one 512-dimensional space, so "four cats in headscarves" can be
found by typing `cat` even though the word never appears in the image - which
is the whole point, and is why this is not a label detector. A fixed vocabulary
("person, dog, car") will never contain *distracted boyfriend*.

EMBEDDED, DELIBERATELY. Immich's machine-learning container is on this host and
would have been free; running against it would couple this app to another
app's internal HTTP interface, which is not a contract and changes on their
upgrades. onnxruntime in-process has no such dependency: the only thing shared
with Immich is the idea.

THE MODELS ARE NOT IN THE IMAGE. 606 MB of weights would be carried by every
pull, every layer cache and every registry copy, for bytes that never change
with the code - and derived data fetched at BUILD time is the trap that took
hmtrip off the air when an upstream answered 429. They live on the host at
`/data/hmeme/models/clip`, mounted read-only, fetched once by
`tools/fetch_models.py`.

AND THE APP RUNS WITHOUT THEM. Everything here degrades to a no-op if the
files are absent or will not load: no embeddings, no picture search, and an
app that starts and works exactly as it did before. A feature that takes the
whole instance down when its model is missing is worse than no feature.

MORE THAN ONE MODEL, ONE LOADED (6.05.0, contract 1.6, HMC#53). Which model
makes the picture vectors is HMC's household decision (`ai/embed.image`, see
`app/purposes.py`), so this module is a small registry - model id to loader -
and `configure()` names the active one. Only the active model is loaded:
CLIP's two towers are ~0.6 GB resident and SigLIP2's ~1.6 GB, and holding both
for the length of a re-embed would double the cost on an instance sized for
one. A vector is stored with the id of the model that made it
(`Meme.embedding_model`), because two models' vectors share neither a
dimension nor a space, and a cosine between them is arithmetic on nothing.
"""
import json
import os
import re
import threading
from typing import Optional, Tuple

import numpy as np

from app.config import settings
from app.logging import get_logger

log = get_logger("hmedia.recognition")

# CLIP's numbers, kept under their old names: the stored BLOBs of every archive
# that predates the registry are parsed with them, and the test that pins the
# dimension reads this. The ACTIVE model's dimension is `dim()`.
DIM = 512
CONTEXT = 77

CLIP_ID = "clip-vit-b32"
SIGLIP2_ID = "siglip2-vit-b16"


class _Clip:
    """Loaded once, lazily, and never twice.

    Lazily because loading 606 MB costs ~2s and several hundred megabytes of
    RSS, and an instance that never uploads or searches should not pay it at
    startup - the liveness probe is the thing that would notice.
    """

    # What distinguishes one model from another; the subclass overrides these
    # and the three methods that depend on them, and nothing else.
    model_id = CLIP_ID
    DIM = 512
    CONTEXT = 77

    def __init__(self, model_dir: str):
        self.dir = model_dir
        self._lock = threading.Lock()
        self._loaded = False
        self._ok = False
        self.visual = None
        self.textual = None
        self.tokenizer = None
        self.cfg = None
        self.reason = "not loaded yet"

    def _paths(self):
        return {
            "visual": os.path.join(self.dir, "visual.onnx"),
            "textual": os.path.join(self.dir, "textual.onnx"),
            "tokenizer": os.path.join(self.dir, "tokenizer.json"),
            "cfg": os.path.join(self.dir, "preprocess_cfg.json"),
        }

    def load(self) -> bool:
        if self._loaded:
            return self._ok
        with self._lock:
            if self._loaded:
                return self._ok
            paths = self._paths()
            missing = [k for k, p in paths.items() if not os.path.isfile(p)]
            if missing:
                self.reason = f"missing model files: {', '.join(sorted(missing))}"
                log.info("recognition_unavailable", extra={"reason": self.reason,
                                                           "model_dir": self.dir})
                self._loaded = True
                return False
            try:
                import onnxruntime as ort
                from tokenizers import Tokenizer

                # THE SAME TRAP AS TESSERACT (docs/architecture.md, "Rules"). onnxruntime sizes
                # its thread pool from the machine's core count, which inside a
                # container is the HOST's - 6 here against a 2-CPU cgroup. Left
                # alone it oversubscribes exactly the way tesseract's OpenMP
                # team did, and the collapse is superlinear rather than a
                # slowdown. Told explicitly, and told a number that leaves room
                # for the OCR running beside it.
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = settings.CLIP_THREADS
                opts.inter_op_num_threads = 1
                provider = ["CPUExecutionProvider"]

                self.visual = ort.InferenceSession(paths["visual"], opts, providers=provider)
                self.textual = ort.InferenceSession(paths["textual"], opts, providers=provider)
                self.tokenizer = Tokenizer.from_file(paths["tokenizer"])
                self.cfg = json.load(open(paths["cfg"]))
                self._text_dtype = self._dtype_of(self.textual.get_inputs()[0].type)
                self._ok = True
                self.reason = ""
                log.info("recognition_ready", extra={
                    "model_dir": self.dir, "threads": settings.CLIP_THREADS,
                    "dim": self.DIM, "model": self.model_id,
                })
            except Exception as e:
                self.reason = f"{type(e).__name__}: {e}"
                log.warning("recognition_load_failed", extra={"error": self.reason})
            # Last: a caller that sees it set does not wait, and would take a load still running
            # for one that failed.
            self._loaded = True
            return self._ok

    # ---- image -----------------------------------------------------------

    def _dtype_of(self, onnx_type: str):
        return np.int32 if "int32" in onnx_type else np.int64

    def _tokens(self, text: str) -> list:
        ids = self.tokenizer.encode(text).ids[:self.CONTEXT]
        return ids + [0] * (self.CONTEXT - len(ids))

    def unload(self) -> None:
        """Give the memory back and forget that it was ever loaded, so the next
        `load()` starts from the files again. Called when another model becomes
        the active one; a request already inside `run()` finishes on the
        session it holds, and one that arrives after gets None, which every
        caller already treats as "no vector"."""
        with self._lock:
            self.visual = self.textual = self.tokenizer = self.cfg = None
            self._loaded = self._ok = False
            self.reason = "not loaded yet"

    def _preprocess(self, path: str) -> np.ndarray:
        """Exactly what the model was trained on, read from the model's own
        `preprocess_cfg.json` rather than retyped: shortest side to 224 with
        bicubic, centre crop, RGB, then per-channel mean/std. Get any of it
        wrong and there is no error - just quietly worse results, which is the
        failure mode that never gets found."""
        from PIL import Image

        size = self.cfg["size"][0]
        with Image.open(path) as im:
            im = im.convert("RGB")
            w, h = im.size
            scale = size / min(w, h)
            im = im.resize((max(size, round(w * scale)), max(size, round(h * scale))),
                           Image.BICUBIC)
            w, h = im.size
            left, top = (w - size) // 2, (h - size) // 2
            im = im.crop((left, top, left + size, top + size))
            arr = np.asarray(im, dtype=np.float32) / 255.0

        arr = (arr - np.array(self.cfg["mean"], np.float32)) / np.array(self.cfg["std"], np.float32)
        return arr.transpose(2, 0, 1)[None]

    def embed_image(self, path: str) -> Optional[np.ndarray]:
        if not self.load():
            return None
        try:
            x = self._preprocess(path)
            name = self.visual.get_inputs()[0].name
            v = self.visual.run(None, {name: x})[0][0].astype(np.float32)
        except Exception as e:
            log.warning("embed_image_failed", extra={"path": path, "error": str(e)})
            return None
        return _normalise(v)

    # ---- text ------------------------------------------------------------

    def embed_text(self, text: str) -> Optional[np.ndarray]:
        if not self.load():
            return None
        try:
            ids = self._tokens(text)
            name = self.textual.get_inputs()[0].name
            v = self.textual.run(None, {name: np.array([ids], self._text_dtype)})[0][0]
        except Exception as e:
            log.warning("embed_text_failed", extra={"error": str(e)})
            return None
        return _normalise(v.astype(np.float32))


def _normalise(v: np.ndarray) -> np.ndarray:
    """L2-normalised, ALWAYS, and at the point of creation.

    Every vector that leaves this module is unit length, which is what turns
    cosine similarity into a plain dot product - one matrix multiply for the
    whole library instead of a per-row division. Normalising at read time
    instead would mean every consumer had to remember."""
    n = float(np.linalg.norm(v))
    return v / n if n else v


class _Siglip2(_Clip):
    """SigLIP2 ViT-B/16, 768 dimensions, from `<models>/siglip2-vit-b16`.

    Same four files and the same two-tower shape as CLIP, so everything but
    the three things that differ is inherited: how a picture becomes a tensor,
    how text becomes ids, and which integer type the text input wants. What
    differs is measured, not remembered, and each difference is a quiet
    quality loss when wrong (no error, only worse neighbours):

      - the picture is SQUASHED to 224x224 (bicubic), not cropped to a square
        after resizing the short side - SigLIP2 was trained on the whole frame;
      - mean and std are 0.5, not CLIP's per-channel statistics;
      - the text is lower-cased, stripped of punctuation and whitespace-
        collapsed before it is tokenised (the model's own preprocessing),
        truncated to 64 ids and right-padded with 0;
      - the text input's integer type is read off the session (int64 where the
        export says so), because an export can be either.

    The text tower ships with only its embedding table (`Gather`) quantized to
    int8: that table is 0.79 GB of the 1.17 GB fp32 file, the top-10 agreement
    with fp32 was 9.7 of 10 over 30 queries, and the vectors of the pictures
    are unchanged since the visual tower stays fp32. Quantizing every weight
    instead was measured at 7.2 of 10 and rejected (tools/fetch_models.py).
    """

    model_id = SIGLIP2_ID
    DIM = 768
    CONTEXT = 64

    def _dtype_of(self, onnx_type: str):
        return np.int64 if "int64" in onnx_type else np.int32

    def _tokens(self, text: str) -> list:
        clean = re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", text.lower())).strip()
        ids = self.tokenizer.encode(clean).ids[:self.CONTEXT]
        return ids + [0] * (self.CONTEXT - len(ids))

    def _preprocess(self, path: str) -> np.ndarray:
        from PIL import Image

        cfg = self.cfg or {}
        size = cfg.get("size", 224)
        size = int(size[0] if isinstance(size, (list, tuple)) else size)
        mean = np.array(cfg.get("mean") or [0.5, 0.5, 0.5], np.float32)
        std = np.array(cfg.get("std") or [0.5, 0.5, 0.5], np.float32)
        with Image.open(path) as im:
            arr = np.asarray(im.convert("RGB").resize((size, size), Image.BICUBIC),
                             dtype=np.float32) / 255.0
        return ((arr - mean) / std).transpose(2, 0, 1)[None]


def models_root() -> str:
    """`<models>`: the parent of the CLIP directory. One read-only mount holds
    every model (`/data/shared/hmedia-models` on the host, `/app/models` in the
    container), so a second model needs no second setting."""
    return os.path.dirname(os.path.normpath(settings.CLIP_MODEL_DIR))


_clip = _Clip(settings.CLIP_MODEL_DIR)
_siglip2 = _Siglip2(os.path.join(models_root(), "siglip2-vit-b16"))

# model id -> loader. The ids are the ones `app/purposes.py` accepts for
# `embed.image` and the ones stored in `memes.embedding_model`.
MODELS = {CLIP_ID: _clip, SIGLIP2_ID: _siglip2}

# The active model id, or None for "off" (`ai/embed.image` = none: no vectors,
# picture search answers nothing, text search and upload are untouched). CLIP
# until `configure()` says otherwise: that is what an app-owned purpose means.
_active: Optional[str] = CLIP_ID

# Progress of the background re-embed (`app/reembed.py`); a plain dict that one
# writer replaces wholesale, so a reader never sees half of an update.
_reindex: dict = {"running": False, "done": 0, "total": 0, "failed": 0, "model": None}


def configure(model_id: Optional[str]) -> bool:
    """Make `model_id` the active model (None = off). True if that changed it.

    Every other model is unloaded here: two resident at once is the cost the
    re-embed job exists to avoid. The query cache is dropped too - a cached
    vector of the old model against the new model's rows is a wrong answer
    with a right shape."""
    global _active
    if model_id is not None and model_id not in MODELS:
        model_id = None
    changed = model_id != _active
    _active = model_id
    for mid, m in MODELS.items():
        if mid != model_id:
            m.unload()
    if changed:
        _text_cache.clear()
    return changed


def active_model() -> Optional[str]:
    return _active


def _model() -> Optional[_Clip]:
    return MODELS.get(_active) if _active else None


def dim() -> int:
    m = _model()
    return m.DIM if m is not None else DIM


def set_reindex(**fields) -> None:
    global _reindex
    _reindex = {**_reindex, **fields}


# A small cache of QUERY vectors. Somebody typing into the search box sends a
# request per keystroke after the debounce, and "cat", "cats", "cat m" all cost
# a 40 ms text encode. Images are not cached: each is embedded once, ever.
# Keyed by model too, though `configure()` clears it: a cache that is right
# only because every caller remembered to clear it is the kind that is not.
_text_cache: dict = {}
_TEXT_CACHE_MAX = 256
# One text encode at a time. A phone sends several photos at once and each is scored against the same
# prompts: without this every one of them encoded all the prompts itself, and the first files of a
# backup waited 24 to 36 s (hmedia#338).
_text_lock = threading.Lock()


def available() -> bool:
    m = _model()
    return m is not None and m.load()


def status(probe: bool = False) -> dict:
    """Is it on, and if not, why.

    DOES NOT LOAD unless asked. `/api/health` is hit by the liveness probe
    every 30 seconds, and a status call that loaded the models made the first
    probe pull 606 MB into RSS on every instance - including ones that never
    search a picture. Presence of the files is what health should report;
    whether they PARSE is a question for diagnostics, which is run by a person
    who wants the answer.
    """
    m = _model()
    base = {"model": _active, "reindex": dict(_reindex)}
    if m is None:
        # Off by choice (`none`), which is not a fault: health stays 200 and
        # the reason says whose decision it was.
        return {**base, "available": False, "loaded": False, "model_dir": None,
                "missing": [], "reason": "picture search is off (HMC Models)", "dim": DIM}
    files = m._paths()
    missing = sorted(k for k, path in files.items() if not os.path.isfile(path))
    if probe:
        ok = m.load()
        return {**base, "available": ok, "loaded": m._loaded, "model_dir": m.dir,
                "missing": missing, "reason": None if ok else m.reason, "dim": m.DIM}
    return {
        **base,
        # "installed" is what can be known without paying for it; "loaded" says
        # whether the cost has already been paid.
        "available": not missing,
        "loaded": m._ok,
        "model_dir": m.dir,
        "missing": missing,
        "reason": None if not missing else f"missing model files: {', '.join(missing)}",
        "dim": m.DIM,
    }


def embed(path: str) -> Optional[Tuple[bytes, str]]:
    """(vector bytes, id of the model that made them), or None.

    The id is captured BEFORE the work and returned with it: the active model
    can change while a picture is being embedded in the threadpool, and a
    vector stored under the id that became active afterwards is the exact
    mix-up the id exists to prevent.

    The stored form is raw float32 bytes - 2 KB per meme at 512 dimensions.
    A BLOB rather than JSON: 512 floats as text is ~9 KB and has to be parsed
    on every search, where the bytes go straight into numpy with no copy.
    """
    mid = _active
    m = MODELS.get(mid) if mid else None
    if m is None:
        return None
    v = m.embed_image(path)
    return None if v is None else (v.astype(np.float32).tobytes(), mid)


def embed_image(path: str) -> Optional[bytes]:
    """The bytes alone, for callers that do not store the model id."""
    got = embed(path)
    return None if got is None else got[0]


def embed_text(text: str) -> Optional[np.ndarray]:
    mid = _active
    m = MODELS.get(mid) if mid else None
    if m is None:
        return None
    key = (mid, text.strip().lower())
    if key in _text_cache:
        return _text_cache[key]
    with _text_lock:
        if key in _text_cache:   # another request made it while this one waited
            return _text_cache[key]
        v = m.embed_text(key[1])
        if v is not None:
            if len(_text_cache) >= _TEXT_CACHE_MAX:
                _text_cache.clear()
            _text_cache[key] = v
        return v


def to_vector(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)
