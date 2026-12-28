"""`admin.benchmark` (hmkit contract 1.50, spec.md §10, hmedia#231): one timed job of
`embed.image` or `ocr` on the model HMC configured now, so HMC's Models catalogue can show
seconds per job and, from the watts it reads around the call, a cost for SigLIP2, CLIP,
PP-OCR and Tesseract. HMC cannot run them itself: their runtime and files are only here.

The samples ship in the image (`benchmark_samples/`) and are invented: a drawn landscape, and
two lines of Latin and two of Cyrillic text rendered from DejaVu Sans. Never a household
picture. One warm-up first (the first call loads the model), then one timed job; the results
are discarded, nothing is stored or indexed."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Optional

from fastapi.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession

from app import purposes, recognition

SAMPLES = Path(__file__).resolve().parent / "benchmark_samples"
TIMED = ("embed.image", "ocr")       # the doc's ai.benchmark; text.label runs off-box
_running = threading.Lock()


class Refused(Exception):
    def __init__(self, status: int, error: str):
        self.status, self.error = status, error


def _embed() -> Optional[str]:
    """The model id that embedded the picture, or None when it could not."""
    got = recognition.embed(str(SAMPLES / "picture.png"))
    return None if got is None else got[1]


def _ocr(model: str) -> Optional[str]:
    from app.api.memes import _read_words      # the upload path's reader, by model id
    return _read_words(str(SAMPLES / "ocr.png"), model)


async def run(db: AsyncSession, payload) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("purpose"), str):
        raise Refused(400, "purpose required")
    purpose = payload["purpose"]
    if purpose not in TIMED:
        raise Refused(404, "not benchmarked here")
    value = purposes.effective(purposes.BY_PURPOSE[purpose])
    if value["backend"] == "none" or not value.get("model"):
        raise Refused(409, "purpose is off")
    if not _running.acquire(blocking=False):
        raise Refused(409, "a benchmark is running")
    try:
        job = _embed if purpose == "embed.image" else (lambda: _ocr(value["model"]))
        warm = await run_in_threadpool(job)
        if purpose == "embed.image" and warm is None:
            raise Refused(409, "the picture model is not available")
        t0 = time.monotonic()
        got = await run_in_threadpool(job)
        took = time.monotonic() - t0
    finally:
        _running.release()
    # embed.image reports the id that made the vector: the active model can lag a setting change
    model = got if purpose == "embed.image" and got else value["model"]
    return {"purpose": purpose, "backend": value["backend"], "model": model,
            "s_per_job": max(round(took, 3), 0.001), "jobs": 1}
