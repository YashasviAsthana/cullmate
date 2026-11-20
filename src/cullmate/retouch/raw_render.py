"""RAW photos for the retouch editor. The RAW file is only ever read; the result is always a new JPEG.

Two sources, picked per file:

* "embedded": many cameras store their own full-size JPEG rendering inside the RAW (Sony A7 IV: 7008x4672).
  That is the camera's look exactly (tone, colour, lens corrections, noise reduction), so it is used as it is
  and saved by DCT splice: bit-identical outside the edits, also for photos taken upright (portrait).
* "developed": the RAW only holds a small preview (Sony A7 III: 1616x1080). The sensor data is developed with
  LibRaw to linear 16-bit, then a 3D look table is fitted so the result matches that file's own embedded
  preview (the camera's rendering of this very shot). An optional per-camera table, fitted on other RAWs of
  the same camera, is the starting point, so colours the preview hardly contains still follow the camera.

Logs carry sizes, counts, timings and colour differences only: never a path or a file name.
"""

from __future__ import annotations

import io
import logging
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import cv2
import numpy as np
import rawpy
from PIL import Image

from .. import safety

log = logging.getLogger(__name__)

VERSION = 1                  # bump when the developed pixels change (it is part of the preview cache key)
FULL_PREVIEW = 0.9           # an embedded JPEG at least this fraction of the sensor's long side is "full size"
LUT_N = 33                   # look table nodes per axis (input: sRGB-encoded linear RGB, output: display sRGB)
RES_N = 17                   # the colour residual is fitted on this coarser lattice, then added to the table
FIT_SIDE = 808               # long side of the images the look is fitted on
MIN_SAMPLES = 4000
JPEG_QUALITY = 95
SHARPEN = (0.5, 1.0)         # (amount, radius in pixels) of the capture sharpening after developing. Measured on
                             # 14 A7 III RAW + camera JPEG pairs: without it the developed picture has 0.68 of
                             # the camera's fine-detail energy, with it 0.91 (kept a little under the camera)

_EXIF_FOR_FLIP = {0: 1, 3: 3, 5: 8, 6: 6}   # LibRaw flip -> the EXIF orientation that means the same thing


@dataclass
class Source:
    mode: str                         # "embedded" | "developed"
    rgb: np.ndarray                   # full-size upright RGB uint8: what the editor works on
    jpeg: bytes | None = None         # the camera JPEG stored in the RAW ("embedded"), in sensor orientation
    flip: int = 0                     # LibRaw flip that turns sensor orientation upright (0, 3, 5, 6)
    servable: bool = False            # a browser shows that JPEG upright as it is (its own EXIF says the same)
    icc: bytes = b""
    info: dict = field(default_factory=dict)
    base: bytes | None = None         # cache of base_jpeg()


# -- reading the RAW ---------------------------------------------------------------------------

def _thumb(raw) -> bytes | None:
    try:
        th = raw.extract_thumb()
    except (rawpy.LibRawNoThumbnailError, rawpy.LibRawUnsupportedThumbnailError):
        return None
    return bytes(th.data) if th.format == rawpy.ThumbFormat.JPEG else None


def _is_full(tw: int, th: int, w: int, h: int) -> bool:
    return max(tw, th) >= FULL_PREVIEW * max(w, h)


_QUARTER_TURNS = {3: 2, 5: 1, 6: -1}   # LibRaw flip: 3 = 180, 5 = 90 counter-clockwise, 6 = 90 clockwise


def _rotate(a: np.ndarray, flip: int) -> np.ndarray:
    """sensor orientation -> upright"""
    k = _QUARTER_TURNS.get(flip)
    return a if k is None else np.ascontiguousarray(np.rot90(a, k))


def _unrotate(a: np.ndarray, flip: int) -> np.ndarray:
    """upright -> sensor orientation (how the camera JPEG inside the RAW is stored)"""
    k = _QUARTER_TURNS.get(flip)
    return a if k is None else np.ascontiguousarray(np.rot90(a, -k))


def _linear(raw, half: bool = False) -> np.ndarray:
    """Linear 16-bit RGB (sRGB primaries, camera white balance, no auto exposure), sensor orientation."""
    return raw.postprocess(demosaic_algorithm=rawpy.DemosaicAlgorithm.AHD, half_size=half, use_camera_wb=True,
                           no_auto_bright=True, output_bps=16, gamma=(1, 1), output_color=rawpy.ColorSpace.sRGB,
                           highlight_mode=rawpy.HighlightMode.Clip, user_flip=0)


def probe(path: str) -> tuple[str, int, int]:
    """(mode, upright width, upright height) without developing anything."""
    with rawpy.imread(path) as raw:
        s = raw.sizes
        flip, w, h = s.flip, s.width, s.height
        mode = "developed"
        jpeg = _thumb(raw)
    if jpeg:
        with Image.open(io.BytesIO(jpeg)) as im:
            tw, th = im.size
        if _is_full(tw, th, w, h):
            mode, w, h = "embedded", tw, th
    if flip in (5, 6):
        w, h = h, w
    return mode, w, h


def load(path: str, prior: np.ndarray | None = None) -> Source:
    """The full-size picture to retouch for one RAW file (see the module text for the two modes)."""
    t0 = time.perf_counter()
    with rawpy.imread(path) as raw:
        s = raw.sizes
        flip = s.flip
        jpeg = _thumb(raw)
        if jpeg:
            with Image.open(io.BytesIO(jpeg)) as im:
                tw, th = im.size
                if _is_full(tw, th, s.width, s.height):
                    orient = im.getexif().get(0x0112, 1) or 1
                    icc = im.info.get("icc_profile") or b""
                    rgb = _rotate(np.asarray(im.convert("RGB")), flip)
                    src = Source("embedded", rgb, jpeg, flip=flip if flip in _EXIF_FOR_FLIP else -1,
                                 servable=(orient == _EXIF_FOR_FLIP.get(flip)), icc=icc,
                                 info=dict(secs=round(time.perf_counter() - t0, 2)))
                    log.info("raw source: embedded camera JPEG %dx%d (flip %d, shown as it is: %s) in %.2fs", tw, th,
                             flip, src.servable, time.perf_counter() - t0)
                    return src
        lin = _linear(raw)
    t1 = time.perf_counter()
    lut, st = None, {}
    if jpeg:
        pair = _fit_pair(lin, jpeg)
        if pair is not None:
            lut, st = fit_look(pair[0], pair[1], prior)
    if lut is None and prior is not None:
        lut, st = prior, dict(look="camera")
    t2 = time.perf_counter()
    if lut is None:
        # no camera rendering to match at all: LibRaw's own default look
        with rawpy.imread(path) as raw:
            rgb8 = raw.postprocess(use_camera_wb=True, user_flip=0)
        st = dict(look="default")
    else:
        rgb8 = _sharpen(apply_lut(lin, lut))
    del lin
    info = dict(st, develop=round(t1 - t0, 2), fit=round(t2 - t1, 2), secs=round(time.perf_counter() - t0, 2))
    log.info("raw source: developed %dx%d (flip %d, look %s, tone dE %s, camera prior %s): develop %.2fs, fit %.2fs,"
             " table %.2fs", rgb8.shape[1], rgb8.shape[0], flip, st.get("look", "fitted"), st.get("tone_de", "n/a"),
             prior is not None, t1 - t0, t2 - t1, time.perf_counter() - t2)
    return Source("developed", _rotate(rgb8, flip), flip=flip, icc=srgb_icc(), info=info)


def base_jpeg(src: Source) -> bytes:
    """The JPEG the editor shows as "before": exactly the pixels the edits are computed on."""
    if src.base is None:
        if src.mode == "embedded" and src.servable:
            src.base = src.jpeg
        else:
            buf = io.BytesIO()
            Image.fromarray(src.rgb).save(buf, "JPEG", quality=JPEG_QUALITY, subsampling=0, icc_profile=src.icc or None)
            src.base = buf.getvalue()
    return src.base


# -- the look table ----------------------------------------------------------------------------

def _oetf(x: np.ndarray) -> np.ndarray:
    """sRGB encoding of linear 0..1 (it spaces the table's nodes evenly for the eye)"""
    x = np.clip(x, 0.0, 1.0)
    return np.where(x <= 0.0031308, 12.92 * x, 1.055 * np.power(np.maximum(x, 0.0031308), 1 / 2.4) - 0.055).astype(np.float32)


def identity_lut(n: int = LUT_N) -> np.ndarray:
    ax = np.linspace(0, 1, n, dtype=np.float32)
    return np.stack(np.meshgrid(ax, ax, ax, indexing="ij"), -1)


def _lut_eval(lut: np.ndarray, g: np.ndarray) -> np.ndarray:
    """Trilinear lookup. lut: (n, n, n, C); g: (..., 3) node coordinates in 0..n-1."""
    n = lut.shape[0]
    flat = lut.reshape(n * n * n, -1)
    i = np.clip(g.astype(np.int32), 0, n - 2)
    f = g - i
    base = (i[..., 0] * n + i[..., 1]) * n + i[..., 2]
    fr, fg, fb = f[..., 0:1], f[..., 1:2], f[..., 2:3]

    def along_b(o):
        a = flat[base + o]
        return a + (flat[base + o + 1] - a) * fb

    c0 = along_b(0)
    c0 += (along_b(n) - c0) * fg
    c1 = along_b(n * n)
    c1 += (along_b(n * n + n) - c1) * fg
    c0 += (c1 - c0) * fr
    return c0


_ENC16: np.ndarray | None = None


def apply_lut(lin16: np.ndarray, lut: np.ndarray) -> np.ndarray:
    """Linear 16-bit RGB -> display uint8 through the look table (rows in parallel)."""
    global _ENC16
    if _ENC16 is None:
        _ENC16 = _oetf(np.arange(65536, dtype=np.float32) / 65535.0)
    enc = _ENC16 * np.float32(lut.shape[0] - 1)
    H, W = lin16.shape[:2]
    out = np.empty((H, W, 3), np.uint8)
    rows = max(8, 300_000 // max(W, 1))

    def run(y0: int) -> None:
        g = enc[lin16[y0:y0 + rows]]
        out[y0:y0 + rows] = np.clip(_lut_eval(lut, g) * 255.0 + 0.5, 0, 255).astype(np.uint8)

    with ThreadPoolExecutor(max_workers=min(16, os.cpu_count() or 4)) as ex:
        list(ex.map(run, range(0, H, rows)))
    return out


def _sharpen(rgb8: np.ndarray) -> np.ndarray:
    """Mild unsharp mask on brightness only (the same amount on R, G and B, so colours do not shift)."""
    amount, sigma = SHARPEN
    if amount <= 0:
        return rgb8
    y = cv2.cvtColor(rgb8, cv2.COLOR_RGB2GRAY).astype(np.float32)
    d = (y - cv2.GaussianBlur(y, (0, 0), sigma)) * np.float32(amount)
    out = np.empty_like(rgb8)
    for c in range(3):
        out[..., c] = np.clip(rgb8[..., c] + d + 0.5, 0, 255).astype(np.uint8)
    return out


def _blur3(a: np.ndarray) -> np.ndarray:
    """[1, 2, 1] / 4 along each of the first three axes (edges repeat)"""
    for ax in range(3):
        p = np.concatenate([np.take(a, [0], ax), a, np.take(a, [-1], ax)], ax)
        n = a.shape[ax]
        a = 0.25 * np.take(p, range(0, n), ax) + 0.5 * a + 0.25 * np.take(p, range(2, n + 2), ax)
    return a


def _flat_weight(ref: np.ndarray) -> np.ndarray:
    """High where the picture is locally even: there a small misalignment between the developed RAW and the
    camera's rendering (lens corrections, crop) does not pair up different colours."""
    g = cv2.cvtColor(ref, cv2.COLOR_RGB2GRAY)
    m = cv2.blur(g, (5, 5))
    var = np.maximum(cv2.blur(g * g, (5, 5)) - m * m, 0)
    return 1.0 / (1.0 + var / (0.02 ** 2))


def _curve(x: np.ndarray, y: np.ndarray, w: np.ndarray, bins: int = 128) -> tuple[np.ndarray, np.ndarray]:
    """Monotone curve y(x) through weighted bin means, anchored at black and white."""
    from sklearn.isotonic import IsotonicRegression

    idx = np.clip((x * bins).astype(np.int32), 0, bins - 1)
    sw = np.bincount(idx, w, bins)
    ok = sw > max(5.0, 1e-5 * float(sw.sum()))
    xs = np.bincount(idx, w * x, bins)[ok] / sw[ok]
    ys = np.bincount(idx, w * y, bins)[ok] / sw[ok]
    ws = sw[ok]
    lo = float(ws.sum()) * 1e-3
    if xs[0] > 2e-3:
        xs, ys, ws = np.r_[0.0, xs], np.r_[0.0, ys], np.r_[lo, ws]
    if xs[-1] < 1 - 2e-3:
        xs, ys, ws = np.r_[xs, 1.0], np.r_[ys, 1.0], np.r_[ws, lo]
    ys = IsotonicRegression(increasing=True).fit_transform(xs, ys, sample_weight=ws)
    if len(ys) > 4:
        ys = np.r_[ys[0], 0.25 * ys[:-2] + 0.5 * ys[1:-1] + 0.25 * ys[2:], ys[-1]]
    return xs.astype(np.float32), np.clip(ys, 0, 1).astype(np.float32)


def _splat(E: np.ndarray, r: np.ndarray, w: np.ndarray, lam: float, n: int = RES_N) -> np.ndarray:
    """Residuals r at encoded colours E gathered onto an n^3 lattice; thinly covered nodes stay near zero."""
    g = E * (n - 1)
    i = np.clip(g.astype(np.int32), 0, n - 2)
    f = g - i
    base = (i[:, 0] * n + i[:, 1]) * n + i[:, 2]
    sw = np.zeros(n ** 3)
    sr = np.zeros((n ** 3, 3))
    for dr in (0, 1):
        for dg in (0, 1):
            for db in (0, 1):
                wk = w * (f[:, 0] if dr else 1 - f[:, 0]) * (f[:, 1] if dg else 1 - f[:, 1]) * (f[:, 2] if db else 1 - f[:, 2])
                idx = base + (dr * n + dg) * n + db
                sw += np.bincount(idx, wk, n ** 3)
                for c in range(3):
                    sr[:, c] += np.bincount(idx, wk * r[:, c], n ** 3)
    sw = _blur3(sw.reshape(n, n, n, 1))
    sr = _blur3(sr.reshape(n, n, n, 3))
    return (sr / (sw + lam)).astype(np.float32)


def _upsample(res: np.ndarray, n: int = LUT_N) -> np.ndarray:
    return _lut_eval(res, identity_lut(n) * (res.shape[0] - 1))


def samples(lin: np.ndarray, ref: np.ndarray, limit: int | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(encoded input colours, camera colours, weights) from a developed linear image and the camera's rendering
    of the same picture, both float 0..1 and the same size."""
    w = _flat_weight(ref)
    keep = w > 0.2
    E, T, W = _oetf(lin)[keep], ref[keep], w[keep].astype(np.float32)
    if limit and len(E) > limit:
        pick = np.random.default_rng(0).choice(len(E), limit, replace=False)
        E, T, W = E[pick], T[pick], W[pick]
    return E, T, W


def fit_samples(E: np.ndarray, T: np.ndarray, W: np.ndarray, prior: np.ndarray | None = None, lam: float = 20.0) -> np.ndarray:
    """Look table from paired colours: per-channel tone curves on top of the prior, then a 3D colour residual."""
    P = prior if prior is not None else identity_lut()
    g = E * (LUT_N - 1)
    p = _lut_eval(P, g)
    L = np.empty_like(P)
    for c in range(3):
        xs, ys = _curve(p[:, c], T[:, c], W)
        L[..., c] = np.interp(P[..., c], xs, ys)
    for _ in range(2):
        L = np.clip(L + _upsample(_splat(E, T - _lut_eval(L, g), W, lam)), 0, 1).astype(np.float32)
    return L


def fit_look(lin: np.ndarray, ref: np.ndarray, prior: np.ndarray | None = None) -> tuple[np.ndarray | None, dict]:
    """Look table matching `lin` (developed, linear 0..1) to `ref` (the camera's rendering, 0..1), and how close
    it gets (tone dE2000: colour difference after a blur, so detail and sharpening do not count)."""
    E, T, W = samples(lin, ref)
    if len(E) < MIN_SAMPLES:
        log.debug("look fit skipped: only %d even samples", len(E))
        return None, {}
    lut = fit_samples(E, T, W, prior)
    de = tone_de(_lut_eval(lut, _oetf(lin) * (LUT_N - 1)), ref)
    de0 = tone_de(_lut_eval(prior, _oetf(lin) * (LUT_N - 1)), ref) if prior is not None else None
    st = dict(look="fitted", tone_de=round(de, 2), samples=int(len(E)))
    if de0 is not None:
        st["prior_de"] = round(de0, 2)
    log.debug("look fit: %d samples, tone dE %.2f (camera table alone: %s)", len(E), de, st.get("prior_de", "n/a"))
    return lut, st


def _fit_pair(lin16: np.ndarray, jpeg: bytes) -> tuple[np.ndarray, np.ndarray] | None:
    """The developed image and the embedded preview, both shrunk to the same small size (sensor orientation)."""
    with Image.open(io.BytesIO(jpeg)) as im:
        im.draft("RGB", (FIT_SIDE * 2, FIT_SIDE * 2))
        ref = np.asarray(im.convert("RGB"))
    # some previews are letterboxed: drop black bars at the borders
    lit_r = np.where(ref.max(axis=(1, 2)) >= 12)[0]
    lit_c = np.where(ref.max(axis=(0, 2)) >= 12)[0]
    if len(lit_r) < 16 or len(lit_c) < 16:
        return None
    ref = ref[lit_r[0]:lit_r[-1] + 1, lit_c[0]:lit_c[-1] + 1]
    H, W = lin16.shape[:2]
    if abs((ref.shape[1] / ref.shape[0]) / (W / H) - 1) > 0.03:
        log.debug("look fit skipped: the preview has another shape than the sensor image")
        return None
    k = FIT_SIDE / max(ref.shape[:2])
    fw, fh = max(16, round(ref.shape[1] * min(k, 1.0))), max(16, round(ref.shape[0] * min(k, 1.0)))
    ref_s = cv2.resize(ref, (fw, fh), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    lin_s = cv2.resize(lin16, (fw, fh), interpolation=cv2.INTER_AREA).astype(np.float32) / 65535.0
    return lin_s, ref_s


def camera_samples(path: str, limit: int = 30_000) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Paired colours (developed RAW vs its own embedded preview) from one RAW, for a per-camera table."""
    with rawpy.imread(path) as raw:
        jpeg = _thumb(raw)
        if not jpeg:
            return None
        lin = _linear(raw, half=True)
    pair = _fit_pair(lin, jpeg)
    return samples(pair[0], pair[1], limit) if pair is not None else None


def fit_camera(paths: list[str]) -> np.ndarray | None:
    """Per-camera look table from several RAWs of one camera (each matched to its own embedded preview)."""
    t0 = time.perf_counter()
    parts = []
    for p in paths:
        try:
            s = camera_samples(p)
        except (rawpy.LibRawError, OSError) as e:
            log.debug("camera look: one RAW skipped (%s)", type(e).__name__)
            continue
        if s is not None and len(s[0]) >= 1000:
            parts.append(s)
    if len(parts) < 3:
        log.info("camera look: not enough usable RAWs (%d of %d)", len(parts), len(paths))
        return None
    E, T, W = (np.concatenate([p[i] for p in parts]) for i in range(3))
    lut = fit_samples(E, T, W, None, lam=5.0)
    log.info("camera look fitted on %d RAWs, %d samples in %.1fs", len(parts), len(E), time.perf_counter() - t0)
    return lut


# -- colour difference -------------------------------------------------------------------------

def de2000(lab1: np.ndarray, lab2: np.ndarray) -> np.ndarray:
    """CIEDE2000 between two Lab arrays (..., 3)."""
    L1, a1, b1 = (lab1[..., i].astype(np.float64) for i in range(3))
    L2, a2, b2 = (lab2[..., i].astype(np.float64) for i in range(3))
    cm = (np.hypot(a1, b1) + np.hypot(a2, b2)) / 2
    g = 0.5 * (1 - np.sqrt(cm ** 7 / (cm ** 7 + 25.0 ** 7)))
    a1p, a2p = (1 + g) * a1, (1 + g) * a2
    c1, c2 = np.hypot(a1p, b1), np.hypot(a2p, b2)
    h1, h2 = np.degrees(np.arctan2(b1, a1p)) % 360, np.degrees(np.arctan2(b2, a2p)) % 360
    grey = c1 * c2 == 0
    dh = h2 - h1
    dh = np.where(dh > 180, dh - 360, np.where(dh < -180, dh + 360, dh))
    dh = np.where(grey, 0, dh)
    dH = 2 * np.sqrt(c1 * c2) * np.sin(np.radians(dh) / 2)
    Lm, Cm = (L1 + L2) / 2, (c1 + c2) / 2
    hs = h1 + h2
    hm = np.where(np.abs(h1 - h2) > 180, np.where(hs < 360, (hs + 360) / 2, (hs - 360) / 2), hs / 2)
    hm = np.where(grey, hs, hm)
    T = (1 - 0.17 * np.cos(np.radians(hm - 30)) + 0.24 * np.cos(np.radians(2 * hm)) + 0.32 * np.cos(np.radians(3 * hm + 6))
         - 0.20 * np.cos(np.radians(4 * hm - 63)))
    rc = 2 * np.sqrt(Cm ** 7 / (Cm ** 7 + 25.0 ** 7))
    sl = 1 + 0.015 * (Lm - 50) ** 2 / np.sqrt(20 + (Lm - 50) ** 2)
    sc, sh = 1 + 0.045 * Cm, 1 + 0.015 * Cm * T
    rt = -np.sin(np.radians(60 * np.exp(-(((hm - 275) / 25) ** 2)))) * rc
    dL, dC = (L2 - L1) / sl, (c2 - c1) / sc
    return np.sqrt(np.maximum(dL ** 2 + dC ** 2 + (dH / sh) ** 2 + rt * dC * (dH / sh), 0))


def tone_de(a: np.ndarray, b: np.ndarray, sigma: float | None = None) -> float:
    """Mean dE2000 between two float RGB images after a blur, over the central 60% (tone and colour only)."""
    h, w = a.shape[:2]
    sigma = sigma or max(1.0, 6.0 * max(h, w) / 1616.0)
    la = cv2.cvtColor(cv2.GaussianBlur(np.ascontiguousarray(a, np.float32), (0, 0), sigma), cv2.COLOR_RGB2Lab)
    lb = cv2.cvtColor(cv2.GaussianBlur(np.ascontiguousarray(b, np.float32), (0, 0), sigma), cv2.COLOR_RGB2Lab)
    y0, y1, x0, x1 = int(0.2 * h), int(0.8 * h), int(0.2 * w), int(0.8 * w)
    return float(de2000(la[y0:y1, x0:x1], lb[y0:y1, x0:x1]).mean())


# -- writing -----------------------------------------------------------------------------------

_SRGB: bytes | None = None


def srgb_icc() -> bytes:
    global _SRGB
    if _SRGB is None:
        from PIL import ImageCms

        _SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    return _SRGB


def exif_from_raw(raw_path: str, rgb8: np.ndarray, orientation: int = 1) -> bytes | None:
    """EXIF for the new JPEG, copied from the RAW (capture time, camera, lens, exposure). `rgb8` is the picture
    as it is stored in the new file and `orientation` the EXIF orientation that shows it upright. The maker
    note is dropped (its internal offsets would be wrong in a new file); the small embedded thumbnail is made
    from the retouched picture."""
    import piexif

    try:
        d = piexif.load(raw_path)
    except Exception as e:  # noqa: BLE001 - piexif raises plain exceptions on files it cannot parse
        log.debug("exif: the RAW's tags could not be read (%s)", type(e).__name__)
        return None
    I, X = piexif.ImageIFD, piexif.ExifIFD
    keep = (I.Make, I.Model, I.Software, I.DateTime, I.Artist, I.Copyright, I.ImageDescription, I.XResolution,
            I.YResolution, I.ResolutionUnit)
    zeroth = {k: d["0th"][k] for k in keep if k in d.get("0th", {})}
    zeroth[I.Orientation] = int(orientation)
    ex = {k: v for k, v in d.get("Exif", {}).items() if k != X.MakerNote}
    ex[X.PixelXDimension], ex[X.PixelYDimension] = int(rgb8.shape[1]), int(rgb8.shape[0])
    im = Image.fromarray(rgb8)
    im.thumbnail((160, 160), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    first = {I.Compression: 6, I.XResolution: (72, 1), I.YResolution: (72, 1), I.ResolutionUnit: 2}
    for attempt in ({"0th": zeroth, "Exif": ex, "GPS": d.get("GPS", {}), "1st": first, "thumbnail": buf.getvalue()},
                    {"0th": zeroth, "Exif": ex, "1st": first, "thumbnail": buf.getvalue()},
                    {"0th": zeroth}):
        try:
            return piexif.dump(attempt)
        except Exception as e:  # noqa: BLE001
            log.debug("exif: a tag group could not be written (%s); trying with fewer tags", type(e).__name__)
    return None


def _insert_exif(path: str, exif: bytes | None) -> bool:
    """Put `exif` into the JPEG at `path` (a temporary file cullmate is writing). False when it could not."""
    if not exif:
        return False
    import piexif

    buf = io.BytesIO()
    try:
        with open(path, "rb") as f:
            piexif.insert(exif, f.read(), buf)
        with open(path, "wb") as f:
            f.write(buf.getvalue())
        return True
    except Exception as e:  # noqa: BLE001 - piexif raises plain exceptions
        log.warning("exif: could not be added to the new JPEG (%s); it was saved without", type(e).__name__)
        return False


def export_jpeg(raw_path: str, out_path: str, prior: np.ndarray | None = None) -> dict:
    """A full-quality JPEG of a RAW-only photo for printing or sharing, written outside the library (the RAW is
    only read). Same picture the editor starts from, so it matches any retouched copies:
    a full-size camera JPEG inside the RAW is written byte for byte as the camera made it (only the RAW's EXIF
    is added); otherwise the development is saved once at quality 95, 4:4:4, sRGB."""
    safety.check_write(out_path)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    tmp = f"{out_path}.tmp{os.getpid()}"
    t0 = time.perf_counter()
    try:
        src = load(raw_path, prior)
        if src.mode == "embedded" and src.jpeg and src.flip in _EXIF_FOR_FLIP:
            stored, orientation = _unrotate(src.rgb, src.flip), _EXIF_FOR_FLIP[src.flip]
            with open(tmp, "wb") as f:
                f.write(src.jpeg)
            mode = "camera-jpeg"
        else:
            stored, orientation = src.rgb, 1
            Image.fromarray(src.rgb).save(tmp, "JPEG", quality=JPEG_QUALITY, subsampling=0,
                                          icc_profile=src.icc or srgb_icc())
            mode = "developed-q95-444"
        exif = _insert_exif(tmp, exif_from_raw(raw_path, stored, orientation))
        os.replace(tmp, out_path)
        n = os.path.getsize(out_path)
        log.info("raw export written: %s %dx%d, exif %s, %d bytes in %.2fs", mode, src.rgb.shape[1], src.rgb.shape[0],
                 exif, n, time.perf_counter() - t0)
        return dict(mode=mode, width=int(src.rgb.shape[1]), height=int(src.rgb.shape[0]), exif=exif, bytes_out=n)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def write(raw_path: str, src: Source, rgb8: np.ndarray, changed: np.ndarray, out_path: str) -> dict:
    """New JPEG at out_path from the retouched picture of a RAW (never touches the RAW).
    Embedded camera JPEG: DCT splice in the orientation the camera stored it, bit-identical outside the edits.
    Developed: one encode at quality 95, 4:4:4, stored upright. EXIF comes from the RAW either way."""
    safety.check_retouch_write(out_path)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    tmp = f"{out_path}.tmp{os.getpid()}"
    t0 = time.perf_counter()
    try:
        st: dict = {}
        stored, orientation = rgb8, 1
        if src.mode == "embedded" and src.jpeg and src.flip in _EXIF_FOR_FLIP:
            from . import jpeg_splice

            # back to the camera's stored orientation: its blocks are untouched there, and EXIF turns it upright
            stored, orientation = _unrotate(rgb8, src.flip), _EXIF_FOR_FLIP[src.flip]
            with tempfile.TemporaryDirectory() as td:
                cam = os.path.join(td, "camera.jpg")
                with open(cam, "wb") as f:
                    f.write(src.jpeg)
                st = jpeg_splice.splice(cam, stored, _unrotate(changed, src.flip), tmp)
            mode = "raw-embedded-splice"
        else:
            Image.fromarray(rgb8).save(tmp, "JPEG", quality=JPEG_QUALITY, subsampling=0, icc_profile=src.icc or None)
            mode = f"raw-{src.mode}-q95-444"
        exif = _insert_exif(tmp, exif_from_raw(raw_path, stored, orientation))
        os.replace(tmp, out_path)
        log.info("raw retouch written: %s, exif %s, %d bytes in %.2fs", mode, bool(exif), os.path.getsize(out_path),
                 time.perf_counter() - t0)
        return dict(st, mode=mode, exif=bool(exif), bytes_out=os.path.getsize(out_path))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
