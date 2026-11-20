"""Paths and constants. Everything cullmate writes lives under the data dir, never on source drives."""

from __future__ import annotations

import os
import re
from pathlib import Path

from platformdirs import user_data_dir

APP = "cullmate"

RAW_EXTS = {
    "arw", "srf", "sr2", "cr2", "cr3", "crw", "nef", "nrw", "raf", "dng", "orf", "rw2",
    "pef", "srw", "x3f", "3fr", "iiq", "rwl", "erf", "kdc", "mrw", "mos",
}
JPEG_EXTS = {"jpg", "jpeg", "jpe"}
IMAGE_EXTS = {"png", "tif", "tiff", "heic", "heif", "webp", "bmp"}
VIDEO_EXTS = {"mp4", "mov", "m4v", "avi", "mts", "m2ts", "mkv", "3gp", "wmv", "mpg", "mpeg"}

# Directories that are filesystem or OS clutter, never user content.
SKIP_DIRS = {
    "$recycle.bin", "system volume information", ".trashes", ".spotlight-v100", ".fseventsd",
    ".temporaryitems", "@eadir", ".thumbnails", "lost+found",
}

THUMB_SIDE = 480
PREVIEW_SIDE = 2560
DEFAULT_PORT = 8765

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def kind_for_ext(ext: str) -> str | None:
    e = ext.lower()
    if e in RAW_EXTS:
        return "raw"
    if e in JPEG_EXTS:
        return "jpeg"
    if e in IMAGE_EXTS:
        return "image"
    if e in VIDEO_EXTS:
        return "video"
    return None


def data_dir() -> Path:
    d = Path(os.environ.get("CULLMATE_HOME") or user_data_dir(APP, appauthor=False))
    d.mkdir(parents=True, exist_ok=True)
    return d


def validate_catalog_name(name: str) -> str:
    if not _NAME_RE.match(name):
        raise ValueError("catalog name must be 1-64 chars: letters, digits, '_', '-', '.'")
    return name


def catalog_dir(name: str) -> Path:
    d = data_dir() / "catalogs" / validate_catalog_name(name)
    return d


def list_catalogs() -> list[str]:
    root = data_dir() / "catalogs"
    if not root.exists():
        return []
    return sorted(p.name for p in root.iterdir() if (p / "catalog.db").exists())


def default_export_dir(name: str) -> Path:
    return Path.home() / "Pictures" / APP / validate_catalog_name(name)
