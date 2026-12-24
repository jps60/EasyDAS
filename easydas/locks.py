"""Names that one process at a time can hold. The system lets go of them when that process ends, however it ends."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path


def _file(name: str) -> Path:
    return Path(tempfile.gettempdir()) / f"{name}-{os.getuid()}.lock"


def hold(name: str):
    """Something to keep for as long as the name is wanted, or None if another process has it."""
    if sys.platform == "win32":
        import ctypes

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.restype = ctypes.c_void_p
        h = k.CreateMutexW(None, False, name)
        if ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
            return h
        k.CloseHandle(ctypes.c_void_p(h))  # or this process would keep the name alive as well
        return None
    import fcntl

    f = open(_file(name), "a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def held(name: str) -> bool:
    if sys.platform == "win32":
        import ctypes

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenMutexW.restype = ctypes.c_void_p
        h = k.OpenMutexW(0x100000, False, name)
        if h:
            k.CloseHandle(ctypes.c_void_p(h))
        return bool(h)
    if not _file(name).exists():
        return False
    f = hold(name)
    if f:
        f.close()
    return f is None
