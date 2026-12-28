"""Give freed heap back to the kernel after a heavy piece of work.

glibc keeps what Python and onnxruntime free in its arenas, so a process that
decoded two 24 MP photos and ran OCR on them stays at its peak while idle, and
the next burst starts from there. hmfoto sat at 2.3-3 GB between uploads with a
4 GiB limit and was OOM-killed twice on 2026-11-16. `malloc_trim(0)` returns
the free top of every arena. The image also sets `MALLOC_ARENA_MAX=2`, so
there are few arenas to fragment in the first place.
"""
import ctypes
import ctypes.util

from app.logging import get_logger

log = get_logger("hmedia.allocator")

_libc = None


def trim() -> None:
    """Best effort: a libc without malloc_trim (musl, macOS) is a no-op."""
    global _libc
    try:
        if _libc is None:
            _libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6")
        _libc.malloc_trim(0)
    except (OSError, AttributeError):
        _libc = False
