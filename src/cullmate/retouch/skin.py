"""Usable skin on one face: the canonical skin region (no eyes, brows, lips, nostrils, hairline) minus
per-photo exclusions (beard, hair, deep shadow, stubble texture, specular highlights). Corrections are never
allowed outside this mask. Ported from the research prototype (docs/RETOUCH_RESEARCH.md)."""

from __future__ import annotations

import cv2
import numpy as np

from . import facemap as fm


def _g(x, s):
    k = int(s * 3) * 2 + 1
    return cv2.GaussianBlur(x, (k, k), s, borderType=cv2.BORDER_REFLECT)


def _nconv(x, m, s):
    return _g(x * m, s) / np.maximum(_g(m, s), 1e-4)


def _mad(x):
    if x.size == 0:
        return 1.0
    return float(1.4826 * np.median(np.abs(x - np.median(x)))) + 1e-6


def to_lab(rgb_u8: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(rgb_u8.astype(np.float32) / 255.0, cv2.COLOR_RGB2Lab)


def _log_resp(x: np.ndarray, sigma: float) -> np.ndarray:
    """Scale-normalized negative LoG: positive at bright blobs of radius ~ sigma*sqrt(2)."""
    k = int(sigma * 4) * 2 + 1
    g = cv2.GaussianBlur(x, (k, k), sigma, borderType=cv2.BORDER_REFLECT)
    return -(sigma ** 2) * cv2.Laplacian(g, cv2.CV_32F, ksize=3)


STUBBLE_DENSITY = 900.0


def beard_zone(uvm: np.ndarray, skin: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Canonical zones: where facial hair grows (below the nose, lower cheeks, jaw) and a reference
    zone that rarely has hair (forehead, upper cheeks)."""
    u, v = uvm[..., 0], uvm[..., 1]
    beard = skin & ((v > fm.UV[2][1] - 0.01) | ((v > fm.UV[205][1]) & (np.abs(u - 0.5) > 0.12)))
    ref = skin & (v < fm.UV[205][1] - 0.03) & ~beard
    return beard, ref


def exclusions(lab: np.ndarray, skin: np.ndarray, iod: float, ref: np.ndarray | None = None) -> np.ndarray:
    """Pixels inside the canonical skin region that are not usable skin: beard/hair/deep shadow,
    stubble texture, specular highlights. Returns a bool mask to remove.
    Skin statistics come from the reference zone (forehead, upper cheeks) so a beard cannot bias them."""
    L = lab[..., 0]
    a, b = lab[..., 1], lab[..., 2]
    sk = skin.astype(np.float32)
    refm = ref if ref is not None and ref.sum() > 200 else skin
    medL = float(np.median(L[refm]))
    madL = _mad(L[refm])
    # large dark regions (beard, hair, shadow): dark, then opening keeps only big areas
    dark = ((L < medL - max(12.0, 2.5 * madL)) & skin).astype(np.uint8)
    k = int(0.16 * iod) | 1
    big = cv2.morphologyEx(dark, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    # stubble / hair texture: local high-frequency energy far above the face's typical level, over a large area
    hf = np.abs(L - _g(L, max(1.0, 0.012 * iod)))
    tex = _nconv(hf, sk, 0.06 * iod)
    medtex = float(np.median(tex[refm]))
    rough = ((tex > 2.3 * medtex) & skin).astype(np.uint8)
    k2 = int(0.2 * iod) | 1
    rough = cv2.morphologyEx(rough, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k2, k2)))
    # specular highlights: much brighter than skin and low chroma
    chroma = np.sqrt(a * a + b * b)
    spec = ((L > medL + max(15.0, 3 * madL)) & (chroma < np.median(chroma[skin]) * 0.7) & skin).astype(np.uint8)
    # hair edge: moderately dark AND rough (beard borders, brow hairs, stray hair)
    hair = ((L < medL - max(6.0, 1.5 * madL)) & (tex > 1.6 * medtex) & skin).astype(np.uint8)
    k4 = int(0.08 * iod) | 1
    hair = cv2.morphologyEx(hair, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k4, k4)))
    # stubble: dense field of small, strong dark dots (hair shafts); pores are fainter
    sg = max(0.7, 0.008 * iod)
    dots_r = _log_resp(-L, sg)
    dz = dots_r / _mad(dots_r[skin])
    mxd = cv2.dilate(dz, np.ones((3, 3), np.uint8))
    dots = ((dz >= mxd) & (dz > 3.0) & (L - _g(L, 3 * sg) < -4.0) & skin).astype(np.float32)
    dens = _g(dots, 0.05 * iod) * (iod * iod)          # dots per IOD^2
    stub = ((dens > STUBBLE_DENSITY) & skin).astype(np.uint8)
    k5 = int(0.1 * iod) | 1
    stub = cv2.morphologyEx(stub, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k5, k5)))
    ex = big | rough | spec | hair | stub
    k3 = int(0.06 * iod) | 1
    ex = cv2.dilate(ex, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k3, k3)))
    return ex > 0


def skin_mask(rgb: np.ndarray, geom: fm.FaceGeom, scale: float = 1.0) -> np.ndarray:
    """Usable skin at full resolution in roi coordinates, computed at `scale` and resized (much faster for big
    faces; the edge is softened later anyway)."""
    x0, y0, x1, y1 = geom.roi
    scale = min(1.0, scale)
    uvm, _ = fm.uv_coords(geom.lm, geom.roi, scale)
    skin0 = fm.skin_mask_from_uv(uvm)
    h, w = skin0.shape
    crop = cv2.resize(rgb[y0:y1, x0:x1], (w, h), interpolation=cv2.INTER_AREA) if scale < 1 else rgb[y0:y1, x0:x1][:h, :w]
    lab = to_lab(crop)
    _bz, refz = beard_zone(uvm, skin0)
    sk = skin0 & ~exclusions(lab, skin0, geom.iod * scale, refz)
    full = cv2.resize(sk.astype(np.float32), (x1 - x0, y1 - y0), interpolation=cv2.INTER_LINEAR)
    return full > 0.5
