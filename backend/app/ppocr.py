"""PP-OCRv5 (Eastern Slavic) through RapidOCR, from local files only
(`ai/ocr` = onnx / `ppocrv5-eslav`, contract 1.6).

RapidOCR is Apache-2.0 and runs the PaddleOCR models on onnxruntime, so it adds
a pip package and no service. The model files are NOT in the image and are
never fetched: `<models>/ppocrv5-eslav/{det,rec,cls}.onnx` are placed once on
the host (tools/fetch_models.py) and mounted read-only like CLIP's. RapidOCR
downloads a missing model on first use by default, which on a pod with no
route out would be a hang followed by an error on every upload - so every
model path is passed explicitly and a missing file degrades to NO OCR TEXT with
the reason logged, the way a missing CLIP model does. Never a download.

`rapidocr` is imported INSIDE the loader so the app, and the test suite, run
without it installed (the tests replace `_engine`).
"""
import os
import threading
from typing import Optional

from app.config import settings
from app.logging import get_logger

log = get_logger("hmedia.ppocr")

FILES = ("det.onnx", "rec.onnx", "cls.onnx")

_lock = threading.Lock()
# ONE READ AT A TIME. A read of a 24 MP photo peaks near half a GB above the
# engine (measured 2026-11-16), and two uploads run side by side
# (UPLOAD_WORKERS): two reads at once took hmfoto to its 4 GiB limit and the
# kernel killed it twice in one night. The wait is the length of a read.
_run_lock = threading.Lock()
_engine = None
_failed: Optional[str] = None


def model_dir() -> str:
    from app import recognition
    return os.path.join(recognition.models_root(), "ppocrv5-eslav")


def _load():
    """The engine, or None with the reason in `_failed`. Built once: loading is
    seconds and ~100 MB, and an instance that never OCRs with it never pays."""
    global _engine, _failed
    if _engine is not None or _failed is not None:
        return _engine
    with _lock:
        if _engine is not None or _failed is not None:
            return _engine
        d = model_dir()
        missing = [f for f in FILES if not os.path.isfile(os.path.join(d, f))]
        if missing:
            _failed = f"missing model files in {d}: {', '.join(missing)}"
            log.warning("ppocr_unavailable", extra={"reason": _failed})
            return None
        try:
            from rapidocr import RapidOCR
            from rapidocr.utils.typings import LangRec, ModelType, OCRVersion

            _engine = RapidOCR(params={
                "Det.ocr_version": OCRVersion.PPOCRV5,
                "Det.model_type": ModelType.MOBILE,
                "Det.model_path": os.path.join(d, "det.onnx"),
                "Rec.ocr_version": OCRVersion.PPOCRV5,
                "Rec.lang_type": LangRec.ESLAV,
                "Rec.model_type": ModelType.MOBILE,
                "Rec.model_path": os.path.join(d, "rec.onnx"),
                "Cls.model_path": os.path.join(d, "cls.onnx"),
                "Global.log_level": "error",
                # The same trap as CLIP's and tesseract's: onnxruntime sizes
                # its pool from the host's cores, not the 2-CPU cgroup.
                "EngineConfig.onnxruntime.intra_op_num_threads": settings.CLIP_THREADS,
            })
        except Exception as e:
            _failed = f"{type(e).__name__}: {e}"
            log.warning("ppocr_load_failed", extra={"error": _failed})
            return None
    return _engine


def read(file_path: str) -> Optional[str]:
    """The lines found in the picture, joined by newlines; "" when it shows none, None when it
    could not be read (an upload must never fail on its OCR)."""
    try:
        engine = _load()
        if engine is None:
            return None
        with _run_lock:
            result = engine(file_path)
        return "\n".join(t.strip() for t in (result.txts or ()) if t and t.strip())
    except Exception as e:
        log.warning("ppocr_failed", extra={"error": str(e), "file_path": file_path})
        return None


def has_text(rgb) -> bool:
    """Whether the detector finds any text line in an RGB array (detection only, no reading).
    False when the engine is not there: a missing model must not stop a correction run, and
    the caller says what that means for its own result (hmedia#289, corrections.scan)."""
    try:
        engine = _load()
        if engine is None:
            return False
        with _run_lock:
            result = engine(rgb, use_det=True, use_cls=False, use_rec=False)
        boxes = getattr(result, "boxes", None)
        return boxes is not None and len(boxes) > 0
    except Exception as e:
        log.warning("ppocr_failed", extra={"error": str(e)})
        return False
