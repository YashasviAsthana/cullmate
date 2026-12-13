"""Print / share export: real, full-quality JPEG files for a print lab or album designer, a zip of them, and a
print-readiness check. Originals are only read; every write lands inside the export folder (outside the library).

Per photo, best version first: the retouched copy, else the camera JPEG, both copied byte for byte (never
re-saved). A RAW-only photo becomes a JPEG exactly as the retouch editor sees it (retouch/raw_render.py), so it
matches any retouched copies. A PNG, TIFF, WebP or BMP is converted once at quality 95, 4:4:4. Nothing is
resized, cropped or sharpened: the album designer crops to the layout and the lab sharpens for its printer.

Logs carry counts, sizes and timings only: never a path or a file name.
"""

from __future__ import annotations

import io
import logging
import os
import shutil
import time
import zipfile
from pathlib import Path
from typing import Callable

from PIL import Image, ImageCms

from . import config
from .safety import check_write

log = logging.getLogger(__name__)

PRINT_DPI = 300
LOW_PX = 1800                 # long side under this: sharp only up to about 6 in (15 cm) at 300 dpi
SMALL_PX = 3000               # long side under this: fine up to half a page, soft as a full page (10 in and up)
RAW_EST_BYTES = 15_000_000    # space a RAW-only photo needs once it is a JPEG (estimate, for the space check)
CONVERT_QUALITY = 95
_CONVERTIBLE_MODES = {"RGB", "RGBA", "RGBX", "L", "LA", "P", "1"}

RawWriter = Callable[[str, str], dict]   # (raw path, output path) -> info with "mode"

HOW_LABEL = {
    "retouched": "retouched copy",
    "camera-jpeg": "camera JPEG",
    "raw-camera-jpeg": "RAW: camera JPEG stored inside it",
    "raw-developed": "RAW: developed to JPEG",
    "converted": "converted to JPEG",
    "not-jpeg": "copied as it is (not a JPEG)",
}


def estimate_bytes(src: str) -> int:
    ext = src.rsplit(".", 1)[-1].lower()
    if ext in config.RAW_EXTS:
        return RAW_EST_BYTES
    try:
        return os.path.getsize(src)
    except OSError:
        return 0


def check_space(d: Path, need: int) -> None:
    """Refuse up front when the export folder's disk cannot hold `need` bytes (plus a little headroom)."""
    p = d
    while not p.exists() and p != p.parent:
        p = p.parent
    free = shutil.disk_usage(p).free
    log.info("export: needs about %.1f GB, %.1f GB free", need / 1e9, free / 1e9)
    if free < need * 1.05 + 200_000_000:
        raise OSError(f"not enough free space for this export: it needs about {need / 1e9:.1f} GB and the "
                      f"disk has {free / 1e9:.1f} GB free; choose another folder, or turn off the zip of a print export")


def write_photo(src: str, out_dir: Path, stem: str, is_retouched: bool, raw_writer: RawWriter | None) -> tuple[Path, str]:
    """Write one photo into out_dir as `<stem>.<ext>`. Returns (written file, how) with how a HOW_LABEL key."""
    ext = src.rsplit(".", 1)[-1].lower()
    if ext in config.JPEG_EXTS:
        target = out_dir / f"{stem}.{src.rsplit('.', 1)[-1]}"
        check_write(target)
        shutil.copy2(src, target)   # byte for byte: no quality lost
        return target, "retouched" if is_retouched else "camera-jpeg"
    if ext in config.RAW_EXTS:
        if raw_writer is None:
            raise ValueError("no RAW renderer")
        target = out_dir / f"{stem}.jpg"
        check_write(target)
        info = raw_writer(src, str(target))
        return target, "raw-camera-jpeg" if info.get("mode") == "camera-jpeg" else "raw-developed"
    target = out_dir / f"{stem}.jpg"
    check_write(target)
    if _convert(src, target):
        return target, "converted"
    target = out_dir / f"{stem}.{src.rsplit('.', 1)[-1]}"
    check_write(target)
    shutil.copy2(src, target)
    return target, "not-jpeg"


def _convert(src: str, target: Path) -> bool:
    """PNG/TIFF/WebP/BMP -> one JPEG encode (quality 95, 4:4:4), colour profile and EXIF kept. False when the
    file cannot be opened or holds something a plain conversion would get wrong (CMYK, 16-bit)."""
    tmp = target.with_name(target.name + ".part")
    try:
        with Image.open(src) as im:
            if im.mode not in _CONVERTIBLE_MODES:
                log.debug("print export: image mode %s left as it is", im.mode)
                return False
            im.load()
            icc = im.info.get("icc_profile")
            ex = im.getexif()
            exif = ex.tobytes() if len(ex) else None
            if im.mode in ("RGBA", "LA", "P"):
                rgba = im.convert("RGBA")
                flat = Image.new("RGB", rgba.size, (255, 255, 255))
                flat.paste(rgba, mask=rgba.getchannel("A"))
                rgb = flat
            else:
                rgb = im.convert("RGB")
            kw = {"quality": CONVERT_QUALITY, "subsampling": 0}
            if icc:
                kw["icc_profile"] = icc
            if exif:
                kw["exif"] = exif
            rgb.save(tmp, "JPEG", **kw)
        os.replace(tmp, target)
        return True
    except (OSError, ValueError, SyntaxError) as e:
        log.debug("print export: conversion not possible (%s)", type(e).__name__)
        return False
    finally:
        if tmp.exists():
            tmp.unlink()


def _colour(im: Image.Image) -> str:
    icc = im.info.get("icc_profile")
    if icc:
        try:
            desc = ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(io.BytesIO(icc))).strip()
        except (OSError, ImageCms.PyCMSError, TypeError):
            return "unknown profile"
        return "sRGB" if "srgb" in desc.lower() else (desc or "unknown profile")
    try:
        exif = im.getexif()
        cs = exif.get_ifd(0x8769).get(0xA001)
        if cs == 0xFFFF:   # "uncalibrated": Adobe RGB when the interoperability index says R03
            return "Adobe RGB" if exif.get_ifd(0xA005).get(1) == "R03" else "uncalibrated"
    except (KeyError, ValueError, TypeError):
        pass
    return "sRGB"   # tagged sRGB, or untagged, which labs treat as sRGB


def inspect(path: Path) -> dict:
    """Print-readiness of one written file: upright size, largest sharp print at 300 dpi, colour space, issues."""
    issues: list[str] = []
    try:
        with Image.open(path) as im:
            w, h = im.size
            fmt = im.format
            if (im.getexif().get(0x0112) or 1) in (5, 6, 7, 8):
                w, h = h, w
            colour = _colour(im)
    except (OSError, ValueError, SyntaxError):
        return {"width": "", "height": "", "print_in": "", "print_cm": "", "colour": "", "level": "unknown",
                "issues": ["could not be read to check it (HEIC needs converting before most labs accept it)"]}
    long_side = max(w, h)
    win, hin = w / PRINT_DPI, h / PRINT_DPI
    if long_side < LOW_PX:
        level = "low"
        issues.append(f"low resolution: sharp only up to {win:.1f} x {hin:.1f} in; keep it small in the album")
    elif long_side < SMALL_PX:
        level = "small"
        issues.append(f"fine up to {win:.1f} x {hin:.1f} in; may look soft as a full page or spread")
    else:
        level = "ok"
    if colour != "sRGB":
        issues.append(f"{colour} colours: ask the lab whether they accept it, sRGB is safest")
    if fmt != "JPEG":
        issues.append(f"{fmt or 'unknown'} file, not a JPEG: most labs and album designers want JPEG")
    return {"width": w, "height": h, "print_in": f"{win:.1f} x {hin:.1f}", "print_cm": f"{win * 2.54:.0f} x {hin * 2.54:.0f}",
            "colour": colour, "level": level, "issues": issues, "format": fmt}


def zip_photos(d: Path, rels: list[str], name: str) -> Path:
    """One zip of the exported photos (no compression: JPEGs do not shrink, storing is fast). Unzips to a single
    folder. The manifest (local source paths) and cullmate's own files stay out of it."""
    zp = d / name
    check_write(zp)
    part = zp.with_name(zp.name + ".part")
    t0 = time.perf_counter()
    top = Path(name).stem
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
            for rel in rels:
                z.write(d / rel, arcname=f"{top}/{Path(rel).as_posix()}")
        os.replace(part, zp)
    finally:
        if part.exists():
            part.unlink()
    log.info("print export: zip of %d photos, %.1f MB in %.1fs", len(rels), zp.stat().st_size / 1e6, time.perf_counter() - t0)
    return zp
