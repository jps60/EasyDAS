"""Colorimeter-driven service calibration for Sony-chassis CRT monitors."""
__version__ = "0.1.0-beta.2"


def clean_env() -> dict[str, str]:
    """For starting programs of the system: the packaged program looks for libraries in its own folder first."""
    import os

    env = dict(os.environ)
    for v in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        old = env.pop(v + "_ORIG", None)
        if old:
            env[v] = old
        elif old is not None or "_MEI" in env.get(v, ""):
            env.pop(v, None)
    return env


def alive(pid: int) -> bool:
    """Is another copy of this program, with this process number, still running?"""
    import os
    import subprocess
    import sys

    if pid == os.getpid():
        return True
    # Windows and the others give the number of a dead process to a new one: is it the same program at all?
    if sys.platform != "win32":
        if pid <= 0:
            return False
        name = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True, env=clean_env()).stdout.strip()
        mine = subprocess.run(["ps", "-p", str(os.getpid()), "-o", "comm="], capture_output=True, text=True, env=clean_env()).stdout.strip()
        return bool(name) and os.path.basename(name) == os.path.basename(mine)
    import ctypes

    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x101000, False, pid)
    if not h:
        return False
    running = k.WaitForSingleObject(ctypes.c_void_p(h), 0) == 0x102
    name, size = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
    if running and k.QueryFullProcessImageNameW(ctypes.c_void_p(h), 0, name, ctypes.byref(size)):
        running = os.path.basename(name.value).lower() == os.path.basename(sys.executable).lower()
    k.CloseHandle(ctypes.c_void_p(h))
    return running


class EasyDasError(Exception):
    """Any failure the user should see as a message rather than a traceback."""
