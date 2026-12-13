"""Giving memory back to the system after big pictures.

glibc keeps freed memory to reuse it, so a 1920×1080 snapshot or a graph can keep Mooncord several MB larger long
after it was posted. malloc_trim returns what is free. Elsewhere (musl, macOS) this does nothing.
"""

import ctypes
import ctypes.util
import logging

logger = logging.getLogger(__name__)


def _malloc_trim():
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6")
        return libc.malloc_trim
    except (OSError, AttributeError):
        return None


_trim = _malloc_trim()


def release() -> None:
    """Return the memory freed since the last call to the system (a few ms)."""
    if _trim is not None:
        _trim(0)
