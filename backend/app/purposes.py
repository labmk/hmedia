"""AI purposes (hmkit contract 1.6, spec.md §10, HMC#53): the jobs hmedia uses a
model for, and which model HMC says does each.

An app asks for a PURPOSE, never a model. HMC's household Models section maps
`embed.image`, `ocr`, `text.label` and `vision.describe` to a backend and a model and pushes the
result through `admin.config` like any other setting; this module is the
app's side of that: what each purpose accepts, what a held value means, and
what happens while nobody holds it.

THE VALUE IS HMC'S AND LIVES IN MEMORY ONLY (app/runtime.py, contract 2.0): a purpose HMC holds
governs; one it holds none for (`null`) runs the default below: CLIP for pictures, Tesseract for
words, a local Ollama for text and for describing a picture. Until 7.00.0 the value was an
`app_settings` row with an owner flag and "released" kept the row without obeying it; with one
store there is no owner to flip.

`none` IS ALWAYS ACCEPTED, listed in `choices` or not, and takes no model
(spec §10). The feature is off, not broken: upload, text
search and `/api/health` work on a small box that runs no model at all.

EVERY CALL TO A MODEL FOR `text.label` AND `vision.describe` GOES THROUGH HMC'S GATEWAY
(app/aiassist.py, contract 2.20); `embed.image` and `ocr` run in the app. The app holds no provider
key. The value HMC hands for a purpose tells the app whether the feature is off (`none`).

PICTURE DESCRIPTION (`/api/ai/describe`) IS `vision.describe` SINCE 7.12.0. Until then it stayed
on the Administration AI panel's provider, on the reasoning that `vision.describe` was another
app's overnight batch and hmedia's describe is interactive, one picture under a person's finger.
That reasoning kept a second place to choose a model (provider, model, local address) beside the
one HMC owns, and the rule is that a
household setting has one owner, HMC. The contract's `vision.describe` is "a description of an
image, prose", which is exactly this route; interactive or batch is the app's business, not a
second purpose. `vision.extract` stays another job: parsed output, not prose.
"""
from __future__ import annotations

from typing import Any, Optional, Tuple

from app import runtime

# setting key -> everything the schema, the PUT validator and the readers need.
# `models` is the closed list of in-process model ids per purpose; a cloud
# backend's model is the provider's own business and is not validated here.
PURPOSES = {
    "ai_embed_image": {
        "purpose": "embed.image",
        "label": "Picture search model",
        "help": "the model that turns pictures and search words into vectors; changing it re-indexes the archive in the background",
        "choices": ["onnx"],
        "models": ("clip-vit-b32", "siglip2-vit-b16"),
        "default": {"backend": "onnx", "model": "clip-vit-b32", "endpoint": None},
    },
    "ai_ocr": {
        "purpose": "ocr",
        "label": "Text-in-picture (OCR) model",
        "help": "reads the words printed in an upload; applies to new uploads, existing text is not redone",
        "choices": ["onnx"],
        "models": ("tesseract-eng-rus", "ppocrv5-eslav"),
        "default": {"backend": "onnx", "model": "tesseract-eng-rus", "endpoint": None},
    },
    "ai_text_label": {
        "purpose": "text.label",
        "label": "Text model (labels, folder dates, suggestions)",
        "help": "the language model behind the AI buttons that work on words",
        "choices": ["ollama", "openai", "anthropic", "gemini"],
        "models": (),
        "default": {"backend": "ollama", "model": "qwen2.5:7b-instruct", "endpoint": None},
    },
    "ai_describe": {
        "purpose": "vision.describe",
        "label": "Picture description model",
        "help": "looks at one picture and says what is in it; needs a model that can see pictures",
        "choices": ["ollama", "openai", "anthropic", "gemini"],
        "models": (),
        "default": {"backend": "ollama", "model": "qwen2.5vl:7b", "endpoint": None},
    },
}
KEYS = tuple(PURPOSES)
BY_PURPOSE = {v["purpose"]: k for k, v in PURPOSES.items()}


def ref_of(key: str) -> str:
    return f"ai/{PURPOSES[key]['purpose']}"


def schema_entry(key: str) -> dict:
    p = PURPOSES[key]
    return {"key": key, "layer": "instance", "type": "purpose", "ref": ref_of(key),
            "choices": list(p["choices"]), "default": dict(p["default"]),
            "label": p["label"], "help": p["help"], "group": "ai"}


def normalise(key: str, value: Any) -> dict:
    """The stored form of a purpose value, or ValueError with the reason the
    400 will carry. `none` drops the model and endpoint: a model named under a
    backend that is off is a setting that reads as active and is not."""
    p = PURPOSES[key]
    if not isinstance(value, dict):
        raise ValueError("a purpose value is an object {backend, model, endpoint}")
    backend = value.get("backend")
    if backend == "none":
        return {"backend": "none", "model": None, "endpoint": None}
    if not isinstance(backend, str) or backend not in p["choices"]:
        raise ValueError(f"backend must be one of {', '.join(p['choices'])} or none")
    model, endpoint = value.get("model"), value.get("endpoint")
    if model is not None and not isinstance(model, str):
        raise ValueError("model must be a string")
    if endpoint is not None and not isinstance(endpoint, str):
        raise ValueError("endpoint must be a string or null")
    endpoint = (endpoint or "").strip() or None
    if backend == "onnx":
        if model not in p["models"]:
            raise ValueError(f"unknown onnx model {model!r}; known: {', '.join(p['models'])}")
        return {"backend": "onnx", "model": model, "endpoint": None}
    if endpoint and not endpoint.startswith(("http://", "https://")):
        raise ValueError("endpoint must be an http(s) URL")
    if backend == "ollama":
        return {"backend": "ollama", "model": (model or "").strip() or p["default"]["model"],
                "endpoint": endpoint}
    # openai / anthropic / gemini: the key and the endpoint are HMC's (the gateway holds them).
    return {"backend": backend, "model": (model or "").strip() or None, "endpoint": None}


def stored(key: str) -> Optional[dict]:
    """The value HMC holds for this purpose, normalised, or None (unset, or not a value the
    purpose accepts: today's behaviour is safer than a purpose that fails on every upload)."""
    got = runtime.value(key)
    if not got:
        return None
    try:
        return normalise(key, got)
    except (ValueError, TypeError):
        return None


def held(key: str) -> bool:
    return stored(key) is not None


def effective(key: str) -> dict:
    """What the app does for this purpose RIGHT NOW: the held value while HMC holds one, the
    default (today's behaviour) otherwise."""
    return stored(key) or dict(PURPOSES[key]["default"])


# ---- the readers -------------------------------------------------------------

def embed_model() -> Optional[str]:
    """The embedding model id, or None for off."""
    v = effective("ai_embed_image")
    return v["model"] if v["backend"] == "onnx" else None


def ocr_model() -> Optional[str]:
    """The OCR model id, or None for off."""
    v = effective("ai_ocr")
    return v["model"] if v["backend"] == "onnx" else None


# backend -> the provider name `/api/ai/status` has always shown.
_PROVIDER = {"ollama": "local", "openai": "openai", "anthropic": "claude", "gemini": "gemini"}

OFF_WORDS = {
    "ai_text_label": "AI text features are off (HMC Models)",
    "ai_describe": "Picture description is off (HMC Models)",
}
TEXT_OFF = OFF_WORDS["ai_text_label"]


def served(key: str) -> Tuple[str, Optional[dict], Optional[str]]:
    """What a text or picture-description call is routed to: (state, info, reason).

    state `ok`: `info` is `{provider, model}`, the household's value for the purpose (the held
    one, or the default while HMC holds none); `off`: the purpose is `none`. The call itself goes
    through HMC's gateway (app/aiassist.py), which picks the model, holds the key and climbs the
    ladder, so a missing key or a cloud model on a local-only purpose is HMC's answer to the call
    and not something this app can know beforehand: `info` is for showing, not for calling.
    """
    v = effective(key)
    if v["backend"] == "none":
        return "off", None, OFF_WORDS[key]
    return "ok", {"provider": _PROVIDER[v["backend"]], "model": v["model"]}, None


def summary() -> dict:
    """The purposes as `/api/ai/status` shows them: what is in force, and whether HMC is the
    one holding it."""
    from app import recognition
    out = {}
    for key, p in PURPOSES.items():
        v = effective(key)
        out[p["purpose"]] = {"backend": v["backend"], "model": v["model"],
                             "held": held(key)}
    out["embed.image"]["reindex"] = recognition.status()["reindex"]
    return out


def apply_embed() -> None:
    """Push `embed.image` into the recognition registry and wake the re-embed.

    Called at the first copy from HMC and whenever `ai_embed_image` changes there,
    because the registry is process state and the setting is HMC's copy: the two
    are brought together here and nowhere else."""
    from app import recognition, reembed
    changed = recognition.configure(embed_model())
    if changed:
        from app import similarity
        similarity.invalidate()
    reembed.wake()
