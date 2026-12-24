"""What is left when the program goes wrong: a report that says what happened, also if it was killed.

While the window is open, running.json tells which copy it is and what it is doing. It goes away when the window is
closed. Found at the next start, it means that the last one ended some other way.
"""
from __future__ import annotations

import faulthandler
import json
import os
import platform
import sys
import threading
import time
import traceback
from pathlib import Path

from . import __version__, alive

_state: dict = {}
_folder: Path | None = None
_native = None  # stays open: Python writes here when it dies of something that is not an exception


def _note() -> Path:
    return _folder / "running.json"


def _write() -> None:
    try:
        _folder.mkdir(parents=True, exist_ok=True)
        part = _note().with_suffix(".part")
        part.write_text(json.dumps(_state), encoding="utf-8")
        os.replace(part, _note())
    except OSError:
        pass  # a full disk must not be what stops the program


def _tail(path, n: int) -> str:
    try:
        return "\n".join(Path(path).read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    except OSError:
        return "(none)"


def begin(folder: Path, log_file: Path) -> dict | None:
    """Call when the window opens. Returns what the last one was doing if it was cut off, with its "report"."""
    global _folder
    _folder = folder
    try:
        old = json.loads(_note().read_text(encoding="utf-8"))
        old = old if old["pid"] != os.getpid() and not alive(old["pid"]) else None
    except (OSError, ValueError, KeyError, TypeError):
        old = None
    if old:
        old["report"] = _report(f"The program ended without being closed, while: {old.get('doing') or 'nothing was running'}",
                                old.get("log", ""), _tail(folder / "logs" / "native.txt", 80))
    _state.clear()
    _state.update(pid=os.getpid(), log=str(log_file), doing="", since=time.strftime("%Y-%m-%d %H:%M:%S"))
    _write()
    return old


def doing(what: str) -> None:
    if _state and _state["doing"] != what:
        _state["doing"] = what
        _write()


def end() -> None:
    """The window was closed the normal way."""
    if _state:
        _state.clear()
        _note().unlink(missing_ok=True)


def _report(what: str, log, more: str) -> str | None:
    path = _folder / "logs" / time.strftime("crash-%Y%m%d-%H%M%S.txt")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"EasyDAS {__version__}, Python {platform.python_version()}, {platform.platform()}\n{what}\n\n"
                    f"--- Details\n{more}\n\n--- Last lines of the log\n{_tail(log, 60)}\n\n")
        return str(path)
    except OSError:
        return None


def report(e: BaseException, where: str) -> str | None:
    """Keep the full story of an unexpected error. Returns the file it is in."""
    if not _folder:
        return None
    return _report(f"Unexpected error in {where}, while: {_state.get('doing') or 'nothing was running'}",
                   _state.get("log", ""), "".join(traceback.format_exception(e)))


def watch(folder: Path) -> None:
    """Once per process: also catch what nothing else catches."""
    global _native, _folder
    _folder = folder
    try:
        (folder / "logs").mkdir(parents=True, exist_ok=True)
        # The one of a copy that was cut off is read by begin(), so keep it until then
        _native = open(folder / "logs" / "native.txt", "a", encoding="utf-8")
        faulthandler.enable(_native)
    except (OSError, ValueError, RuntimeError):
        pass
    before = sys.excepthook

    def hook(kind, e, tb):
        if not issubclass(kind, KeyboardInterrupt):
            report(e, "the program")
        before(kind, e, tb)
    sys.excepthook = hook
    threading.excepthook = lambda a: a.exc_value and report(a.exc_value, f"thread {a.thread.name if a.thread else '?'}")


def forget_native() -> None:
    """Start with an empty file, once the old one is in a report."""
    if _native:
        try:
            _native.truncate(0)
        except OSError:
            pass
