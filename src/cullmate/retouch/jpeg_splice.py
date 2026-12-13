"""Write a retouched copy of a camera JPEG by splicing DCT blocks: only the 8x8 blocks (whole MCUs) that
overlap the retouched areas are re-encoded, with the camera's own quantization tables and chroma
subsampling; every other block keeps the original coefficients, so it decodes bit-identically.
APPn/COM segments (EXIF, ICC, XMP) are copied from the original; MPF (multi-picture) is dropped
because the appended secondary images are not carried over.

Library use: splice(src_path, edited_rgb_uint8, changed_mask_bool, out_path) -> stats dict
The caller is responsible for safety.check_write(out_path); the source is only read.
"""
from __future__ import annotations

import os
import struct
import tempfile

import cv2
import jpeglib
import numpy as np


def _segments(data: bytes):
    """Yield (marker, start, end) for header segments up to and including SOS; then ('scan', start, end)."""
    assert data[:2] == b"\xff\xd8", "not a JPEG"
    i = 2
    while i < len(data):
        if data[i] != 0xFF:
            raise ValueError("bad marker")
        m = data[i + 1]
        if m == 0xFF:  # fill byte
            i += 1
            continue
        L = struct.unpack(">H", data[i + 2:i + 4])[0]
        yield m, i, i + 2 + L
        if m == 0xDA:
            # entropy-coded data runs to EOI (FFD9 not preceded by a stuffed 00 / RST)
            j = i + 2 + L
            while True:
                k = data.find(b"\xff", j)
                if k < 0:
                    raise ValueError("no EOI")
                nb = data[k + 1]
                if nb == 0xD9:
                    yield "scan", i + 2 + L, k
                    yield 0xD9, k, k + 2
                    return
                j = k + 2 if (nb == 0x00 or 0xD0 <= nb <= 0xD7) else k + 1
        i += 2 + L


def transplant_markers(orig: bytes, new: bytes, drop_mpf: bool = True, exif: bytes | None = None) -> bytes:
    """Header APPn/COM segments from orig, tables + frame + scan from new."""
    keep = []
    for m, s, e in _segments(orig):
        if m == "scan" or m == 0xDA:
            break
        if isinstance(m, int) and (0xE0 <= m <= 0xEF or m == 0xFE):
            seg = orig[s:e]
            if drop_mpf and m == 0xE2 and seg[4:8] == b"MPF\x00":
                continue
            if exif is not None and m == 0xE1 and seg[4:10] == b"Exif\x00\x00":
                seg = b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif
            keep.append(seg)
    body = []
    for m, s, e in _segments(new):
        if isinstance(m, int) and (0xE0 <= m <= 0xEF or m == 0xFE):
            continue  # drop the encoder's own JFIF/APP segments
        body.append(new[s:e])
        if m == 0xD9:
            break
    return b"\xff\xd8" + b"".join(keep) + b"".join(body)


def splice(src_path: str, edited: np.ndarray, changed: np.ndarray, out_path: str, exif: bytes | None = None) -> dict:
    with open(src_path, "rb") as f:
        orig = f.read()
    with tempfile.TemporaryDirectory() as td:
        # jpeglib opens files by narrow C strings, which on Windows cannot spell every file name: give it a plain one
        plain = os.path.join(td, "in.jpg")
        with open(plain, "wb") as f:
            f.write(orig)
        im, out = jpeglib.read_dct(plain), jpeglib.read_dct(plain)
    sf = np.array(im.samp_factor)  # rows: Y, Cb, Cr ; columns (v, h)
    vmax, hmax = sf[:, 0].max(), sf[:, 1].max()
    mcu_h, mcu_w = 8 * vmax, 8 * hmax
    # MCUs touched by the edit (plus one MCU of margin for chroma upsampling and block edges)
    H, W = changed.shape
    nmy, nmx = -(-H // mcu_h), -(-W // mcu_w)
    pad = np.zeros((nmy * mcu_h, nmx * mcu_w), bool)
    pad[:H, :W] = changed
    mcu = pad.reshape(nmy, mcu_h, nmx, mcu_w).any(axis=(1, 3))
    mcu = cv2.dilate(mcu.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    n_blocks = 0
    # re-encode only MCU-aligned crops around each group of edits with the camera's tables and
    # sampling (blocks of an MCU-aligned crop are identical to those of a full-image encode)
    ncomp, lbl, stats, _ = cv2.connectedComponentsWithStats(mcu.astype(np.uint8), connectivity=8)
    edited_p = np.pad(edited, ((0, nmy * mcu_h - H), (0, nmx * mcu_w - W), (0, 0)), mode="edge")
    with tempfile.TemporaryDirectory() as td:
        tmp = os.path.join(td, "re.jpg")
        for k in range(1, ncomp):
            mx0, my0, mw, mh = stats[k, :4]
            crop = edited_p[my0 * mcu_h:(my0 + mh) * mcu_h, mx0 * mcu_w:(mx0 + mw) * mcu_w]
            sp = jpeglib.from_spatial(np.ascontiguousarray(crop))
            sp.samp_factor = im.samp_factor
            sp.write_spatial(tmp, qt=im.qt, quant_tbl_no=im.quant_tbl_no)
            re = jpeglib.read_dct(tmp)
            sel = lbl[my0:my0 + mh, mx0:mx0 + mw] == k
            for comp, (v, h) in zip(("Y", "Cb", "Cr"), sf):
                a, b = getattr(out, comp), getattr(re, comp)
                bm = np.repeat(np.repeat(sel, v, axis=0), h, axis=1)
                ys, xs = my0 * v, mx0 * h
                region = a[ys:ys + bm.shape[0], xs:xs + bm.shape[1]]
                bm = bm[: region.shape[0], : region.shape[1]]
                region[bm] = b[: bm.shape[0], : bm.shape[1]][bm]
                n_blocks += int(bm.sum())
                setattr(out, comp, a)
    with tempfile.TemporaryDirectory() as td:
        tmp = os.path.join(td, "out.jpg")
        out.write_dct(tmp)
        new = open(tmp, "rb").read()
    data = transplant_markers(orig, new, exif=exif)
    with open(out_path, "wb") as f:
        f.write(data)
    return dict(mcus_changed=int(mcu.sum()), mcus_total=int(mcu.size), blocks_changed=n_blocks, bytes_in=len(orig), bytes_out=len(data))
