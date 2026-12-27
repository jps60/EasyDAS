"""Importing and verifying the user's own WinDAS files, with made-up files in place of Sony's."""
import hashlib
import zipfile

import pytest

from easydas import EasyDasError, importer

FILES = {"mdlsel.ins": b"models", "data/A.mdl": b"model a", "data/B.mdl": b"model b", "WinDAS/X/x_wb.prc": b"steps"}


@pytest.fixture
def store(tmp_path, monkeypatch):
    listing = tmp_path / "manifest.txt"
    listing.write_text("# test\n" + "".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n" for n, d in FILES.items()))
    monkeypatch.setattr(importer, "MANIFEST", listing)
    return tmp_path / "store" / "chassis.zip"


def folder(top, files):
    for n, d in files.items():
        (top / n).parent.mkdir(parents=True, exist_ok=True)
        (top / n).write_bytes(d)
    return top


def test_folder(tmp_path, store):
    assert importer.status(store) is None
    with pytest.raises(EasyDasError, match="No WinDAS files were imported"):
        importer.data_root(store=store)
    # Other cases in names, extra files, and a folder above the right one
    src = folder(tmp_path / "copy" / "old stuff", {n.upper(): d for n, d in FILES.items()} | {"windas.exe": b"MZ"})
    r = importer.import_from(src.parent, store)
    assert r.complete and importer.status(store).complete
    root = importer.data_root(store=store)
    assert (root / "data" / "A.mdl").read_bytes() == b"model a"
    assert set(zipfile.ZipFile(store).namelist()) == set(FILES)  # nothing but known files


def test_zip_takes_the_best_copy(tmp_path, store):
    src = tmp_path / "copies.zip"
    with zipfile.ZipFile(src, "w") as z:
        for n, d in FILES.items():
            z.writestr("bad/" + n, d if n != "data/A.mdl" else b"edited")
            z.writestr("deep/good/" + n, d)
        z.writestr("../../evil.txt", b"x")
    r = importer.import_from(src, store)
    assert r.complete and "deep/good" in r.source


def test_edited_files_are_left_out(tmp_path, store):
    src = folder(tmp_path / "copy", FILES | {"data/A.mdl": b"edited"})
    (src / "WinDAS/X/x_wb.prc").unlink()
    r = importer.import_from(src, store)
    assert (r.good, r.different, r.missing) == (2, ["data/A.mdl"], ["WinDAS/X/x_wb.prc"])
    assert "2 of 4" in str(importer.status(store))
    assert importer.import_from(folder(tmp_path / "full", FILES), store).complete
    with pytest.raises(EasyDasError, match="less complete"):  # a worse copy does not replace a better one
        importer.import_from(src, store)
    assert importer.status(store).complete


def test_wrong_things(tmp_path, store):
    (tmp_path / "empty").mkdir()
    with pytest.raises(EasyDasError, match="no WinDAS folder"):
        importer.import_from(tmp_path / "empty", store)
    with pytest.raises(EasyDasError, match="damaged or was edited"):
        importer.import_from(folder(tmp_path / "other", {"mdlsel.ins": b"another version"}), store)
    (tmp_path / "x.zip").write_bytes(b"not a zip")
    with pytest.raises(EasyDasError, match="neither"):
        importer.import_from(tmp_path / "x.zip", store)
    assert not store.exists()


def test_damage_after_import_is_noticed(tmp_path, store):
    importer.import_from(folder(tmp_path / "copy", FILES), store)
    with zipfile.ZipFile(store, "w") as z:
        for n in FILES:
            z.writestr(n, b"tampered")
    assert importer.status(store) is None
    with pytest.raises(EasyDasError, match="damaged"):
        importer.data_root(store=store)


def test_real_manifest():
    want = importer.manifest()
    assert len(want) == 787 and importer.MARKER in want and all(len(d) == 64 for d in want.values())


RLS = b"\x1c\0\0\0First one\0Nobody\0\0" + b"2001/02/03 04:05\0" + b"11.690.126\0\0\0Nobody\0\0\0" + b"2003/04/05 06:07\0\0"


def test_version_from_sonys_own_list():
    assert importer.version({"windas.rls": lambda: RLS}) == "11.690.126"
    assert importer.version({"windas.rls": lambda: RLS.replace(b"11.690.126", b"11.680.126")}) == "11.680.126"
    assert importer.version({"windas.rls": lambda: b""}) is None and importer.version({}) is None


def test_another_release_is_named(tmp_path):
    top = tmp_path / "w"
    top.mkdir()
    (top / "mdlsel.ins").write_bytes(b"other")
    (top / "windas.rls").write_bytes(RLS.replace(b"11.690.126", b"11.500.117"))
    with pytest.raises(EasyDasError, match="is WinDAS 11.500.117.*Please report"):
        importer.import_from(top, tmp_path / "s.zip")
    (top / "windas.rls").write_bytes(RLS)
    with pytest.raises(EasyDasError, match="damaged or was edited"):
        importer.import_from(top, tmp_path / "s.zip")


@pytest.mark.parametrize("name, says", [("windas.exe", "installer"), ("SonyDAS/dasv35.zip", "older DOS"),
                                        ("x.txt", "no WinDAS folder")])
def test_the_wrong_package_is_explained(tmp_path, name, says):
    with zipfile.ZipFile(tmp_path / "a.zip", "w") as z:
        z.writestr(name, "x")
    with pytest.raises(EasyDasError, match=says):
        importer.import_from(tmp_path / "a.zip", tmp_path / "s.zip")
