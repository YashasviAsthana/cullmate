"""Print / share export: real full-quality JPEG files, the best version of each photo, a zip, a print check.
Only synthetic images: no user photo is ever used."""

from __future__ import annotations

import csv
import hashlib
import io
import zipfile
from pathlib import Path

import numpy as np
import piexif
import pytest
from PIL import Image

from cullmate import db, safety, selection
from cullmate.catalog import Catalog
from cullmate.retouch import raw_render as rr
from cullmate.retouch import service


def _jpeg(path: Path, w: int, h: int, seed: int, exif: bytes | None = None, **kw) -> bytes:
    rng = np.random.default_rng(seed)
    a = rng.integers(0, 255, (h // 8, w // 8, 3), dtype=np.uint8).repeat(8, 0).repeat(8, 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(a).save(path, "JPEG", quality=92, **({"exif": exif} if exif else {}), **kw)
    return path.read_bytes()


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class Lib:
    """A throwaway catalog over a throwaway library, filled straight into the real schema."""

    def __init__(self, tmp: Path, monkeypatch):
        monkeypatch.setenv("CULLMATE_HOME", str(tmp / "home"))
        self.lib = tmp / "lib"
        self.lib.mkdir()
        monkeypatch.setenv("CULLMATE_PROTECTED_ROOTS", "")
        safety.protect(self.lib)
        self.cat = Catalog.create("printtest")
        self.con = db.connect(self.cat.db_path)
        self.con.execute("INSERT INTO roots(id, path) VALUES(1, ?)", (str(self.lib),))
        self.con.execute("INSERT INTO folders(id, root_id, relpath, name) VALUES(1, 1, '', 'lib')")
        self.next_asset = 1

    def asset(self, name: str, kind: str) -> int:
        aid = self.next_asset
        self.next_asset += 1
        p = self.lib / name
        self.con.execute("INSERT INTO assets(id, fp, kind) VALUES(?, ?, ?)", (aid, f"fp{aid}", kind))
        stem, ext = name.rsplit(".", 1)
        self.con.execute(
            "INSERT INTO files(root_id, folder_id, relpath, name, stem, ext, kind, size, mtime_ns, asset_id)"
            " VALUES(1, 1, ?, ?, ?, ?, ?, ?, 0, ?)", (name, name, stem, ext.lower(), kind, p.stat().st_size, aid))
        return aid

    def shot(self, sid: int, kind: str = "photo", jpeg: int | None = None, raw: int | None = None,
             other: int | None = None) -> int:
        self.con.execute(
            "INSERT INTO shots(id, kind, jpeg_asset_id, raw_asset_id, other_asset_id, preview_asset_id, taken_at)"
            " VALUES(?, ?, ?, ?, ?, ?, ?)", (sid, kind, jpeg, raw, other, jpeg or raw or other, float(sid)))
        return sid


@pytest.fixture()
def lib(tmp_path: Path, monkeypatch) -> Lib:
    L = Lib(tmp_path, monkeypatch)
    big = 3200, 2400
    # 1: camera JPEG, plenty of pixels, sRGB
    _jpeg(L.lib / "DSC0001.JPG", *big, 1)
    L.shot(1, jpeg=L.asset("DSC0001.JPG", "jpeg"))
    # 2: RAW+JPEG pair that was retouched in cullmate: the retouched copy must go out, not the camera JPEG
    _jpeg(L.lib / "DSC0002.JPG", *big, 2)
    (L.lib / "DSC0002.ARW").write_bytes(b"raw2")
    L.shot(2, jpeg=L.asset("DSC0002.JPG", "jpeg"), raw=L.asset("DSC0002.ARW", "raw"))
    _jpeg(L.lib / "retouched" / "DSC0002.JPG", *big, 22)
    L.con.execute("INSERT INTO retouch_output(shot_id, path) VALUES(2, ?)", (str(L.lib / "retouched" / "DSC0002.JPG"),))
    # 3: RAW only: becomes a JPEG
    (L.lib / "DSC0003.ARW").write_bytes(b"raw3")
    L.shot(3, raw=L.asset("DSC0003.ARW", "raw"))
    # 4: small PNG with transparency (a forwarded graphic): converted to JPEG, flagged as low resolution
    Image.new("RGBA", (1000, 800), (10, 120, 200, 128)).save(L.lib / "card.png")
    L.shot(4, other=L.asset("card.png", "image"))
    # 5: Adobe RGB camera JPEG (EXIF colour space "uncalibrated" + interoperability index R03): flagged
    ex = piexif.dump({"0th": {}, "Exif": {piexif.ExifIFD.ColorSpace: 0xFFFF},
                      "Interop": {piexif.InteropIFD.InteroperabilityIndex: b"R03"}})
    _jpeg(L.lib / "DSC0005.JPG", *big, 5, exif=ex)
    L.shot(5, jpeg=L.asset("DSC0005.JPG", "jpeg"))
    # 6: video: left out of a print export
    (L.lib / "clip.mp4").write_bytes(b"video")
    L.shot(6, kind="video", other=L.asset("clip.mp4", "video"))
    sid = selection.create(L.con, "Album", 10)
    selection.add_items(L.con, sid, [1, 2, 3, 4, 5, 6])
    L.sel = sid
    L.con.commit()
    return L


def _fake_raw(monkeypatch, calls: list):
    def fake(cat, con, asset_id, src, out):
        safety.check_write(out)
        calls.append(asset_id)
        _jpeg(Path(out), 6000, 4000, 33)
        return {"mode": "developed-q95-444"}

    monkeypatch.setattr(service, "raw_export_jpeg", fake)


def test_print_export_sends_the_best_version_of_each_photo_as_real_files(lib: Lib, tmp_path: Path, monkeypatch):
    calls: list[int] = []
    _fake_raw(monkeypatch, calls)
    before = {p: _sha(p) for p in lib.lib.rglob("*") if p.is_file()}
    ticks: list[tuple[int, int]] = []
    dest = tmp_path / "out" / "Album print"
    r = selection.export(lib.cat, lib.con, lib.sel, str(dest), mode="print", progress=lambda d, t: ticks.append((d, t)))

    # originals untouched, nothing new inside the library
    assert {p: _sha(p) for p in lib.lib.rglob("*") if p.is_file()} == before
    assert r["mode"] == "print" and r["created"] == 5 and r["edited"] == 1 and r["missing"] == 0
    assert ticks[-1] == (5, 5)
    files = sorted(p.name for p in dest.iterdir() if p.is_file())
    assert "0001_DSC0001.JPG" in files and "0003_DSC0003.jpg" in files and "0004_card.jpg" in files
    assert not any(n.endswith((".mp4", ".ARW", ".png")) for n in files)
    assert all(not p.is_symlink() for p in dest.iterdir())

    # byte for byte: camera JPEG and the retouched copy (not the camera JPEG) of the retouched pair
    assert (dest / "0001_DSC0001.JPG").read_bytes() == (lib.lib / "DSC0001.JPG").read_bytes()
    assert (dest / "0002_DSC0002.JPG").read_bytes() == (lib.lib / "retouched" / "DSC0002.JPG").read_bytes()
    assert calls == [lib.con.execute("SELECT raw_asset_id FROM shots WHERE id=3").fetchone()[0]]
    with Image.open(dest / "0004_card.jpg") as im:
        assert im.format == "JPEG" and im.size == (1000, 800)

    p = r["print"]
    assert p["raw_rendered"] == 1 and p["videos_skipped"] == 1 and p["low"] == 1 and p["colour"] == 1
    assert p["versions"] == {"camera JPEG": 2, "retouched copy": 1, "RAW: developed to JPEG": 1, "converted to JPEG": 1}
    flagged = {f["file"]: " ".join(f["issues"]) for f in p["flagged"]}
    assert set(flagged) == {"0004_card.jpg", "0005_DSC0005.JPG"}
    assert "low resolution" in flagged["0004_card.jpg"] and "Adobe RGB" in flagged["0005_DSC0005.JPG"]

    rows = list(csv.DictReader(open(dest / "print-check.csv", encoding="utf-8")))
    assert len(rows) == 5 and {r["check"] for r in rows} == {"ok", "check"}
    one = next(r for r in rows if r["file"] == "0001_DSC0001.JPG")
    assert one["max print at 300 dpi (in)"] == "10.7 x 8.0" and one["colour"] == "sRGB"

    # one zip, photos only (the manifest holds local paths and stays out), unzips into one folder
    zp = Path(p["zip"])
    assert zp.parent == dest and zp.name == "Album-print.zip"
    with zipfile.ZipFile(zp) as z:
        names = z.namelist()
        assert sorted(names) == sorted(f"Album-print/{n}" for n in files if n.startswith("000"))
        assert all(i.compress_type == zipfile.ZIP_STORED for i in z.infolist())
        assert z.read("Album-print/0002_DSC0002.JPG") == (lib.lib / "retouched" / "DSC0002.JPG").read_bytes()


def test_print_export_again_replaces_only_its_own_files(lib: Lib, tmp_path: Path, monkeypatch):
    _fake_raw(monkeypatch, [])
    dest = tmp_path / "out" / "album"
    selection.export(lib.cat, lib.con, lib.sel, str(dest), mode="print", layout="by_event")
    lib.con.execute("DELETE FROM selection_items WHERE shot_id=4")
    r = selection.export(lib.cat, lib.con, lib.sel, str(dest), mode="print", make_zip=False)
    left = sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file() and p.name != selection.EXPORT_MARKER)
    assert r["created"] == 4 and r["print"]["zip"] is None
    assert left == ["0001_DSC0001.JPG", "0002_DSC0002.JPG", "0003_DSC0003.jpg", "0004_DSC0005.JPG",
                    "manifest.csv", "print-check.csv"]
    # switching back to links removes the copies and the print check, never anything in the library
    selection.export(lib.cat, lib.con, lib.sel, str(dest), mode="symlink")
    assert not (dest / "print-check.csv").exists()
    assert all(p.is_symlink() for p in dest.iterdir() if p.name.startswith("000"))
    assert (lib.lib / "DSC0001.JPG").exists() and (lib.lib / "retouched" / "DSC0002.JPG").exists()


def test_print_export_checks_free_space_first(lib: Lib, tmp_path: Path, monkeypatch):
    import shutil
    from collections import namedtuple

    _fake_raw(monkeypatch, [])
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(10**9, 10**9, 10_000))
    dest = tmp_path / "out" / "full"
    with pytest.raises(OSError, match="not enough free space"):
        selection.export(lib.cat, lib.con, lib.sel, str(dest), mode="print")
    assert not any(p.name.startswith("000") for p in dest.iterdir())


def test_print_export_refuses_the_library(lib: Lib):
    with pytest.raises(PermissionError):
        selection.export(lib.cat, lib.con, lib.sel, str(lib.lib / "print"), mode="print")


def test_raw_export_writes_the_editor_picture_and_never_the_raw(tmp_path: Path, monkeypatch):
    """Embedded full-size camera JPEG: written byte for byte. Developed: one quality 95, 4:4:4, sRGB encode."""
    rng = np.random.default_rng(7)
    base = rng.integers(0, 255, (60, 80, 3), dtype=np.uint8).repeat(8, 0).repeat(8, 1)
    buf = io.BytesIO()
    Image.fromarray(base).save(buf, "JPEG", quality=80)
    cam = buf.getvalue()
    raw = tmp_path / "DSC0009.ARW"
    raw.write_bytes(b"not really a raw file")

    monkeypatch.setattr(rr, "load", lambda path, prior=None: rr.Source("embedded", rr._rotate(base, 6), cam, flip=6))
    st = rr.export_jpeg(str(raw), str(tmp_path / "out" / "a.jpg"))
    assert st["mode"] == "camera-jpeg" and (tmp_path / "out" / "a.jpg").read_bytes() == cam

    monkeypatch.setattr(rr, "load", lambda path, prior=None: rr.Source("developed", base, icc=rr.srgb_icc()))
    st = rr.export_jpeg(str(raw), str(tmp_path / "out" / "b.jpg"))
    with Image.open(tmp_path / "out" / "b.jpg") as im:
        assert st["mode"] == "developed-q95-444" and im.size == (640, 480) and im.info.get("icc_profile")
    assert raw.read_bytes() == b"not really a raw file"

    lib = tmp_path / "lib"
    lib.mkdir()
    monkeypatch.setenv("CULLMATE_PROTECTED_ROOTS", "")
    safety.protect(lib)
    with pytest.raises(safety.UnsafeWriteError):
        rr.export_jpeg(str(raw), str(lib / "retouched" / "c.jpg"))   # not even a retouched folder
