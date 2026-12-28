"""Load the pinned contract helpers in both checkout and container layouts."""
import importlib.util
from pathlib import Path


def _load():
    here = Path(__file__).resolve()
    for root in (here.parents[2], here.parents[1]):
        path = root / "vendor/hmkit/tools/hmcontract.py"
        if path.is_file():
            spec = importlib.util.spec_from_file_location("hmedia_hmcontract", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise RuntimeError("pinned hmkit contract helpers are missing")


hc = _load()
