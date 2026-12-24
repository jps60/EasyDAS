"""The typefaces of each system. Tk takes the nearest one if a name is missing."""
import sys

FACE = {"win32": "Segoe UI", "darwin": "Helvetica Neue"}.get(sys.platform, "Noto Sans")
MONO = {"win32": "Consolas", "darwin": "Menlo"}.get(sys.platform, "DejaVu Sans Mono")


def _real(size: int) -> int:
    """macOS draws a point as one pixel, the others as a third more. Negative sizes are pixels everywhere."""
    return round(size * 1.28) if sys.platform == "darwin" and size > 0 else size


def plain(size: int) -> tuple:
    return FACE, _real(size)


def strong(size: int) -> tuple:
    return ("Segoe UI Semibold", size) if sys.platform == "win32" else (FACE, _real(size), "bold")
