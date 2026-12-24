"""Colorimeter drivers.

A driver is a subclass of Colorimeter with @register on it. Extra drivers are picked up from
  * *.py files in the user folder (~/EasyDAS/colorimeters), and
  * installed packages that declare an entry point in the group "easydas.colorimeters".
See docs/colorimeter-modules.md.
"""
from __future__ import annotations

import importlib.metadata
import importlib.util
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .. import EasyDasError

USER_FOLDER = Path.home() / "EasyDAS" / "colorimeters"


class ColorimeterError(EasyDasError):
    pass


@dataclass(frozen=True)
class Reading:
    """Absolute CIE 1931 XYZ, Y in cd/m2."""
    X: float
    Y: float
    Z: float

    @property
    def x(self) -> float:
        s = self.X + self.Y + self.Z
        return self.X / s if s > 0 else 0.0

    @property
    def y(self) -> float:
        s = self.X + self.Y + self.Z
        return self.Y / s if s > 0 else 0.0

    @classmethod
    def from_xyY(cls, x: float, y: float, Y: float) -> "Reading":
        return cls(x * Y / y, Y, (1 - x - y) * Y / y)

    def __str__(self) -> str:
        return f"x={self.x:.4f} y={self.y:.4f} Y={self.Y:.3f} cd/m2"


class Colorimeter:
    """Base class for drivers. Only measure() is mandatory."""

    id = ""  # used on the command line
    label = ""

    def __init__(self, prompt: Callable[[str], None] = input, **options: str):
        """prompt(text) shows an instruction and returns once the user has done it."""
        self.prompt, self.options = prompt, options

    @classmethod
    def detect(cls) -> list[str]:
        """Descriptions of connected instruments this driver can use."""
        return []

    def open(self) -> None: ...

    def close(self) -> None: ...

    def measure(self) -> Reading:
        """Take one reading of what is on screen now. Raise ColorimeterError if that fails."""
        raise NotImplementedError

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()


_drivers: dict[str, type[Colorimeter]] = {}
load_errors: list[str] = []


def register(cls: type[Colorimeter]) -> type[Colorimeter]:
    if not cls.id:
        raise ValueError(f"{cls.__name__} needs an id")
    _drivers[cls.id] = cls
    return cls


def drivers(user_folder: Path | None = None) -> dict[str, type[Colorimeter]]:
    """All drivers. One broken plugin is recorded in load_errors and does not hide the others."""
    from . import argyll, manual  # noqa: F401  (they register themselves)

    load_errors.clear()
    folder = USER_FOLDER if user_folder is None else user_folder
    for path in sorted(folder.glob("*.py")) if folder.is_dir() else []:
        try:
            spec = importlib.util.spec_from_file_location(f"windas_user_{path.stem}", path)
            spec.loader.exec_module(importlib.util.module_from_spec(spec))
        except Exception as e:  # a plugin can fail in any way
            load_errors.append(f"{path}: {e!r}")
    for ep in importlib.metadata.entry_points(group="easydas.colorimeters"):
        try:
            ep.load()
        except Exception as e:
            load_errors.append(f"{ep.name}: {e!r}")
    return dict(_drivers)


def create(driver: str, prompt=input, **options) -> Colorimeter:
    found = drivers()
    if driver not in found:
        raise ColorimeterError(f"No colorimeter driver {driver!r}. Available: {', '.join(sorted(found))}")
    return found[driver](prompt, **options)
