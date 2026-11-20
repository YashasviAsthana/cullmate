"""Image decoding helpers. Fast paths: JPEG DCT draft scaling, RAW embedded previews.

These functions run inside worker processes, so they must stay top-level and picklable.
"""

from __future__ import annotations

import io
import os
import time
from pathlib import Path

import rawpy
from PIL import Image, ImageOps

from .log import scrub
from .safety import check_write

Image.MAX_IMAGE_PIXELS = 400_000_000

_ROTATE_FOR_FLIP = {
    3: Image.Transpose.ROTATE_180,
    5: Image.Transpose.ROTATE_90,   # LibRaw 5: rotate 90 CCW
    6: Image.Transpose.ROTATE_270,  # LibRaw 6: rotate 90 CW
}


def _raw_image(path: str, max_side: int) -> tuple[Image.Image, tuple[int, int], str]:
    with rawpy.imread(path) as raw:
        flip = raw.sizes.flip
        w0, h0 = raw.sizes.width, raw.sizes.height
        if flip in (5, 6):
            w0, h0 = h0, w0
        th = None
        try:
            th = raw.extract_thumb()
        except (rawpy.LibRawNoThumbnailError, rawpy.LibRawUnsupportedThumbnailError):
            th = None
        if th is not None and th.format == rawpy.ThumbFormat.JPEG:
            im = Image.open(io.BytesIO(th.data))
            im.draft("RGB", (max_side, max_side))
            im = im.convert("RGB")
            source = "raw-embedded"
        elif th is not None and th.format == rawpy.ThumbFormat.BITMAP:
            im = Image.fromarray(th.data).convert("RGB")
            source = "raw-bitmap"
        else:
            rgb = raw.postprocess(half_size=True, use_camera_wb=True, output_bps=8)
            im = Image.fromarray(rgb)
            flip = 0  # postprocess output is already oriented
            source = "raw-demosaic"
    rot = _ROTATE_FOR_FLIP.get(flip)
    if rot is not None:
        im = im.transpose(rot)
    return im, (w0, h0), source


def _plain_image(path: str, max_side: int) -> tuple[Image.Image, tuple[int, int], str]:
    im = Image.open(path)
    fmt = im.format
    w0, h0 = im.size
    orientation = im.getexif().get(0x0112, 1)
    if orientation in (5, 6, 7, 8):
        w0, h0 = h0, w0
    if fmt in ("JPEG", "MPO"):  # Sony JPEGs often carry MPF data and open as MPO
        im.draft("RGB", (max_side, max_side))
    im = ImageOps.exif_transpose(im)
    if im.mode != "RGB":
        im = im.convert("RGB")
    return im, (w0, h0), "jpeg" if fmt in ("JPEG", "MPO") else "image"


def open_oriented(path: str, kind: str, max_side: int) -> tuple[Image.Image, tuple[int, int], str]:
    """Return (RGB image with long side <= max_side, original oriented (w, h), source tag)."""
    if kind == "raw":
        im, dims, src = _raw_image(path, max_side)
    else:
        im, dims, src = _plain_image(path, max_side)
    if max(im.size) > max_side:
        im.thumbnail((max_side, max_side), Image.Resampling.BICUBIC, reducing_gap=2.0)
    return im, dims, src


def save_jpeg(im: Image.Image, out: Path, quality: int) -> None:
    check_write(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(f".tmp{os.getpid()}")
    im.save(tmp, "JPEG", quality=quality, optimize=False, progressive=False)
    os.replace(tmp, out)


def thumb_job(args: tuple[int, str, str, str, int, int]) -> tuple[int, bool, float, int, int, str, str | None]:
    """Worker: render one cached JPEG. Returns (asset_id, ok, secs, w, h, source, error)."""
    asset_id, path, kind, out, side, quality = args
    t0 = time.perf_counter()
    try:
        im, (w, h), src = open_oriented(path, kind, side)
        save_jpeg(im, Path(out), quality)
        return asset_id, True, time.perf_counter() - t0, w, h, src, None
    except Exception as e:  # noqa: BLE001 - report any decode failure per asset
        return asset_id, False, time.perf_counter() - t0, 0, 0, "", f"{type(e).__name__}: {scrub(str(e), path)}"
