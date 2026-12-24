"""Colorimeter-driven service calibration for Sony-chassis CRT monitors."""
__version__ = "0.1.0-beta.1"


def alive(pid: int) -> bool:
    """Is another copy of this program, with this process number, still running?"""
    import os
    import sys

    if pid == os.getpid():
        return True
    if sys.platform != "win32":
        return False
    import ctypes

    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x101000, False, pid)
    if not h:
        return False
    running = k.WaitForSingleObject(ctypes.c_void_p(h), 0) == 0x102
    # Windows gives the number of a dead process to a new one: is it the same program at all?
    name, size = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
    if running and k.QueryFullProcessImageNameW(ctypes.c_void_p(h), 0, name, ctypes.byref(size)):
        running = os.path.basename(name.value).lower() == os.path.basename(sys.executable).lower()
    k.CloseHandle(ctypes.c_void_p(h))
    return running


class EasyDasError(Exception):
    """Any failure the user should see as a message rather than a traceback."""
