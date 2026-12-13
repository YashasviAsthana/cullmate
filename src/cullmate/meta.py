"""Local metadata extraction (EXIF for photos, container tags for videos). Runs in workers."""

from __future__ import annotations

import calendar
import json
import shutil
import subprocess
from datetime import datetime

import exifread

from .log import scrub


def _first(tags: dict, *keys: str):
    for k in keys:
        if k in tags:
            return tags[k]
    return None


def _num(tag) -> float | None:
    if tag is None:
        return None
    try:
        v = tag.values[0] if isinstance(tag.values, (list, tuple)) else tag.values
        return float(v)
    except (TypeError, ValueError, ZeroDivisionError, IndexError, AttributeError):
        return None


def _str(tag) -> str | None:
    if tag is None:
        return None
    s = str(tag).strip().strip("\x00").strip()
    return s or None


def parse_exif_datetime(s: str | None) -> float | None:
    """EXIF local wall-clock time as seconds, treated as UTC for arithmetic (no tz shifting)."""
    if not s:
        return None
    s = s.strip().strip("\x00")
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M"):
        try:
            dt = datetime.strptime(s[:19], fmt)
            return float(calendar.timegm(dt.timetuple()))
        except ValueError:
            continue
    return None


def read_photo_meta(path: str) -> dict:
    with open(path, "rb") as f:
        tags = exifread.process_file(f, details=False, extract_thumbnail=False)
    dto_raw = _str(_first(tags, "EXIF DateTimeOriginal", "EXIF DateTimeDigitized", "Image DateTime"))
    subsec = _str(_first(tags, "EXIF SubSecTimeOriginal", "EXIF SubSecTimeDigitized", "EXIF SubSecTime"))
    taken = parse_exif_datetime(dto_raw)
    if taken is not None and subsec and subsec.isdigit():
        taken += float("0." + subsec)
    orientation = _num(_first(tags, "Image Orientation"))
    iso = _num(_first(tags, "EXIF ISOSpeedRatings", "EXIF PhotographicSensitivity"))
    return {
        "taken_at": taken,
        "taken_at_raw": dto_raw,
        "subsec": subsec,
        "camera_make": _str(_first(tags, "Image Make")),
        "camera_model": _str(_first(tags, "Image Model")),
        "camera_serial": _str(_first(tags, "EXIF BodySerialNumber", "Image CameraSerialNumber", "MakerNote SerialNumber")),
        "lens": _str(_first(tags, "EXIF LensModel")),
        "iso": int(iso) if iso is not None else None,
        "exposure": _num(_first(tags, "EXIF ExposureTime")),
        "fnumber": _num(_first(tags, "EXIF FNumber")),
        "focal": _num(_first(tags, "EXIF FocalLength")),
        "orientation": int(orientation) if orientation is not None else None,
    }


_FFPROBE = shutil.which("ffprobe")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # Windows: no console flashing up per video


def read_video_meta(path: str) -> dict:
    out: dict = {"taken_at": None, "taken_at_raw": None, "width": None, "height": None}
    if not _FFPROBE:
        return out
    proc = subprocess.run(
        [_FFPROBE, "-v", "error", "-print_format", "json", "-show_entries",
         "format_tags=creation_time:stream=width,height", path],
        capture_output=True, timeout=30, check=False, creationflags=_NO_WINDOW,
    )
    if proc.returncode != 0:
        return out
    data = json.loads(proc.stdout or b"{}")
    ct = (data.get("format", {}).get("tags", {}) or {}).get("creation_time")
    if ct:
        out["taken_at_raw"] = ct
        try:
            dt = datetime.fromisoformat(ct.replace("Z", "+00:00"))
            out["taken_at"] = float(calendar.timegm(dt.utctimetuple())) + dt.microsecond / 1e6
        except ValueError:
            pass
    for st in data.get("streams", []):
        if st.get("width") and st.get("height"):
            out["width"], out["height"] = int(st["width"]), int(st["height"])
            break
    return out


def meta_job(args: tuple[int, str, str]) -> tuple[int, dict | None, str | None]:
    asset_id, path, kind = args
    try:
        if kind == "video":
            return asset_id, read_video_meta(path), None
        return asset_id, read_photo_meta(path), None
    except Exception as e:  # noqa: BLE001
        return asset_id, None, f"{type(e).__name__}: {scrub(str(e), path)}"
