"""Takes the chassis data out of the user's own copy of Sony's WinDAS, and checks it.

Those files are Sony's, so they do not come with this program. What comes with it is manifest.txt: the
SHA-256 of each file it was tested with. Only files that match are kept. The values in them are written
to a monitor's service memory, so a damaged or edited file is refused, not guessed at.

Nothing from the copy is ever run, and names are taken from the manifest, never from the archive.
"""
from __future__ import annotations

import hashlib
import os
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import EasyDasError

MANIFEST = Path(__file__).with_name("manifest.txt")
STORE = Path.home() / "EasyDAS" / "chassis.zip"
MARKER = "mdlsel.ins"  # lies at the top of every WinDAS folder
KNOWN = "11.690.126"  # the release that manifest.txt is made from; see docs/windas-versions.md
MAX_SIZE = 4_000_000  # more than any real file; stops an archive that unpacks to gigabytes


@dataclass
class Report:
    source: str
    good: int
    total: int
    missing: list[str]
    different: list[str]

    @property
    def complete(self) -> bool:
        return self.good == self.total

    def __str__(self):
        text = f"{self.good} of {self.total} files verified"
        if self.different:
            text += f", {len(self.different)} differ from the known release and were left out"
        if self.missing:
            text += f", {len(self.missing)} are missing"
        return text


def manifest() -> dict[str, str]:
    lines = MANIFEST.read_text(encoding="ascii").splitlines()
    return {name: digest for digest, name in (ln.split("  ", 1) for ln in lines if ln and ln[0] != "#")}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def version(files: dict) -> str | None:
    """Sony's number for a WinDAS folder: the last entry of windas.rls, its list of releases."""
    read = files.get("windas.rls")
    found = re.findall(r"(\d+\.\d+(?:\.\d+)?(?:Beta)?)\s+[\w.]+\s+\d{4}/\d\d/\d\d",
                       read().decode("latin-1").replace(chr(0), " ")) if read else []
    return found[-1] if found else None


def _nothing_here(source: Path, names: list[str]) -> str:
    base = [n.lower().rsplit("/", 1)[-1] for n in names]
    if source.name.lower() == "windas.exe" or "windas.exe" in base:
        return (f"{source.name} holds Sony's installer, not an installed WinDAS. Run the installer, or unpack it with 7-Zip, "
                f"then choose the folder that contains {MARKER}")
    if any(re.fullmatch(r"das\w+\.(zip|exe)", b) for b in base):
        return (f"{source.name} holds the older DOS programs called DAS. EasyDAS has its own data for "
                "those monitors and does not need them. Only WinDAS can be added here")
    return (f"There is no WinDAS folder in {source}. Look for the one that contains {MARKER}, next to "
            "folders called data and WinDAS")


def _in_folder(top: Path, check: Callable[[], None]):
    """(name, {lower-case path: read function}) of each WinDAS folder at or below `top`."""
    for here, _, files in os.walk(top):
        check()
        if any(f.lower() == MARKER for f in files):
            root = Path(here)
            yield str(root), {p.relative_to(root).as_posix().lower(): (
                lambda p=p: p.read_bytes() if p.stat().st_size <= MAX_SIZE else b"") for p in root.rglob("*") if p.is_file()}


def _in_zip(path: Path, z: zipfile.ZipFile):
    infos = [i for i in z.infolist() if not i.is_dir()]
    for m in infos:
        if m.filename.lower().rsplit("/", 1)[-1] == MARKER:
            top = m.filename[: -len(MARKER)]
            yield f"{path}, {top or 'top level'}", {i.filename[len(top):].lower(): (
                lambda i=i: z.read(i) if i.file_size <= MAX_SIZE else b"") for i in infos if i.filename.startswith(top)}


def _compare(files: dict, want: dict[str, str]):
    good, missing, different = {}, [], []
    for name, digest in want.items():
        read = files.get(name.lower())
        data = read() if read else None
        if data is None:
            missing.append(name)
        elif _sha(data) != digest:
            different.append(name)
        else:
            good[name] = data
    return good, missing, different


def _keep(store: Path, files: dict[str, bytes]) -> None:
    store.parent.mkdir(parents=True, exist_ok=True)
    part = store.with_suffix(".part")
    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as out:
        for name, data in files.items():
            out.writestr(name, data)
    os.replace(part, store)
    _checked.pop(store, None)


def import_from(source: Path | str, store: Path | None = None, check: Callable[[], None] = lambda: None) -> Report:
    """Find the best WinDAS folder in `source` (a folder or a .zip) and keep its verified files."""
    source, store, want, best, names = Path(source), store or STORE, manifest(), None, []
    z = None
    try:
        if source.is_dir():
            found = _in_folder(source, check)
        elif source.is_file() and zipfile.is_zipfile(source):
            z = zipfile.ZipFile(source)
            found, names = _in_zip(source, z), z.namelist()
        else:
            raise EasyDasError(f"{source} is neither a folder nor a .zip file")
        for where, files in found:
            check()
            result = _compare(files, want)
            if best is None or len(result[0]) > len(best[1][0]):
                best = where, result, version(files)
            if len(result[0]) == len(want):
                break
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as e:  # the last two: encrypted, odd packing
        raise EasyDasError(f"Could not read {source}: {e}") from e
    finally:
        if z:
            z.close()
    if best is None:
        raise EasyDasError(_nothing_here(source, names))
    where, (good, missing, different), number = best
    if MARKER not in good or not any(n.endswith(".mdl") for n in good):
        other = number not in (None, KNOWN)
        raise EasyDasError(f"The copy in {where} " + (f"is WinDAS {number}. Only" if other else "is damaged or was edited: only")
                          + f" {len(good)} of {len(want)} files match WinDAS {KNOWN}, the release that this program was tested "
                          "with. Nothing was imported" + (". Please report this copy: no other release is known to be around"
                                                          if other else ""))
    have = status(store)
    if have and have.good > len(good):
        raise EasyDasError(f"That copy is less complete ({len(good)} files) than the one already imported "
                          f"({have.good}). Nothing was changed")
    _keep(store, good)
    return Report(where, len(good), len(want), missing, different)


_checked: dict[Path, tuple] = {}  # store -> (its size and time when it was verified, report)


def status(store: Path | None = None) -> Report | None:
    """Verify what was imported earlier. None if there is nothing, or if it was damaged since."""
    store = store or STORE
    try:
        st = store.stat()
        key = st.st_size, st.st_mtime_ns
        if store not in _checked or _checked[store][0] != key:
            want = manifest()
            with zipfile.ZipFile(store) as z:
                names = z.namelist()
                ok = len(names) == len(set(names)) and all(n in want and _sha(z.read(n)) == want[n] for n in names)
            missing = [n for n in want if n not in set(names)]
            _checked[store] = key, Report(str(store), len(names), len(want), missing, []) if ok else None
        return _checked[store][1]
    except (OSError, zipfile.BadZipFile):
        return None


def data_root(folder: Path | str | None = None, store: Path | None = None):
    """Where to read Sony's files: the imported ones, or a folder given on purpose, which is not verified."""
    if folder:
        return Path(folder)
    store = store or STORE
    if status(store) is None:
        raise EasyDasError("The imported WinDAS files are damaged. Import them again" if store.exists() else
                          "No WinDAS files were imported. Add them under Advanced, or: easydas import FOLDER_OR_ZIP")
    return zipfile.Path(store)
