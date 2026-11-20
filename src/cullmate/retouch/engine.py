"""Opt-in retouch of one photo (no database, no paths in logs).

The user opens a photo and asks for it: they click each blemish (spot fix) and/or turn on a face filter.
Only the spots they clicked are corrected; the filter only touches usable skin of the faces. Nothing the
user did not point at (a tika, a bindi, a mole, jewellery) is ever changed.
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from dataclasses import dataclass, field

import cv2
import numpy as np
from PIL import Image, ImageOps

from .. import models, safety
from . import correct as cr
from . import facemap as fm
from . import skin as sk

log = logging.getLogger(__name__)

TONE_R_IOD = 0.03            # marks at least this big (eye distances) also get a wider second pass
MIN_FACE_PX = 100            # faces narrower than this (full resolution) are too small for the face filter
SNAP_IOD = 0.03              # how far (eye distances) a click may move to sit on the actual blemish
MIN_CONTRAST = 2.0           # Lab units: below this nothing stands out at a remembered spot in another photo
SKIN_IOD = 520.0             # the skin mask is built at up to this eye distance, then scaled up
LAMA_FILE = "lama_fp32.onnx"
KPS_OK = 0.25                # landmarks agree with cullmate's face keypoints within this many eye distances
KPS_MAX = 0.35               # beyond this the face is skipped: a wrong face map could edit the wrong place

LOOKS: dict[str, dict] = {
    "light":   dict(strength=0.6, knee=1.0),
    "natural": dict(strength=1.0, knee=1.0),
    "strong":  dict(strength=1.0, knee=0.6),
}


def look(name: str) -> dict:
    if name not in LOOKS:
        raise ValueError("unknown retouch look")
    return LOOKS[name]


@dataclass
class Mark:
    """One blemish in one photo: centre and radius in full-resolution upright pixels."""
    x: float
    y: float
    r: float
    r_iod: float = 0.0


# -- image io ----------------------------------------------------------------------------------

def load_oriented(path: str) -> np.ndarray:
    """Full-resolution RGB uint8, upright (EXIF orientation applied). The file is only read."""
    with Image.open(path) as im:
        return np.asarray(ImageOps.exif_transpose(im).convert("RGB")).copy()


# -- face geometry -----------------------------------------------------------------------------

def _kps_error(g: fm.FaceGeom, kps: np.ndarray) -> float:
    """Mean distance (in eye distances) between MediaPipe's iris centres + nose tip and cullmate's detector
    keypoints (left eye, right eye, nose, as seen in the image)."""
    mp_pts = np.stack([g.lm[fm.RIGHT_IRIS_C, :2], g.lm[fm.LEFT_IRIS_C, :2], g.lm[1, :2]])
    iod = max(float(np.linalg.norm(kps[0] - kps[1])), 1.0)
    return float(np.linalg.norm(mp_pts - kps[:3], axis=1).mean() / iod)


def landmarks(rgb: np.ndarray, box: tuple[float, float, float, float], kps: np.ndarray | None = None) -> fm.FaceGeom | None:
    """Face geometry for one detected face, deterministic. With the detector's keypoints the landmarks must
    agree with them (other crops are tried, else the face is skipped). Without: the nose must be in the box."""
    L = fm.default_landmarker()
    g = L.run(rgb, box, side=1024)
    if kps is None:
        if g is None:
            return None
        nx, ny = g.lm[1, :2]
        x0, y0, x1, y1 = box
        mx, my = 0.2 * (x1 - x0), 0.2 * (y1 - y0)
        return g if (x0 - mx <= nx <= x1 + mx and y0 - my <= ny <= y1 + my) else None
    best, err = g, _kps_error(g, kps) if g is not None else 9.0
    if err > KPS_OK:
        for margin, b in ((1.4, box), (0.7, box), (0.9, None)):
            g2 = L.run(rgb, b, side=1024, margin=margin)
            if g2 is None:
                continue
            e2 = _kps_error(g2, kps)
            if e2 < err:
                best, err = g2, e2
            if err <= KPS_OK:
                break
    if best is None or err > KPS_MAX:
        log.debug("landmarks disagree with the face detector (%.2f eye distances); face skipped", err)
        return None
    return best


def face_skin(rgb: np.ndarray, g: fm.FaceGeom) -> np.ndarray:
    """Usable skin of one face as a full-image-sized bool mask (no eyes, brows, lips, nostrils, beard, hair,
    stubble, specular highlights)."""
    m = np.zeros(rgb.shape[:2], bool)
    roi = sk.skin_mask(rgb, g, min(1.0, SKIN_IOD / max(g.iod, 1.0)))
    x0, y0 = int(g.roi[0]), int(g.roi[1])
    h, w = min(roi.shape[0], m.shape[0] - y0), min(roi.shape[1], m.shape[1] - x0)
    m[y0:y0 + h, x0:x0 + w] = roi[:h, :w]
    return m


# -- marks -------------------------------------------------------------------------------------

def to_canonical(g: fm.FaceGeom, m: Mark) -> tuple[float, float, float] | None:
    """A mark on one photo -> (u, v, radius in eye distances) on the canonical face, None if off the face."""
    uv = fm.img_to_uv(g.lm, m.x, m.y)
    if uv is None:
        return None
    return uv[0], uv[1], m.r / max(g.iod, 1.0)


def place(g: fm.FaceGeom, u: float, v: float, r_iod: float) -> Mark | None:
    """Where a remembered canonical mark lands on this face; None when that part is turned away."""
    p = fm.uv_to_img_visible(g.lm, u, v)
    if p is None:
        return None
    return Mark(p[0], p[1], max(2.0, r_iod * g.iod), r_iod)


def snap(rgb: np.ndarray, m: Mark, iod: float) -> tuple[Mark, float]:
    """Move a mark onto the actual blemish nearby (the point that is reddest / darkest against the skin
    around it, within SNAP_IOD eye distances). Returns (mark, contrast in Lab units there)."""
    H, W = rgb.shape[:2]
    reach = max(2.0, SNAP_IOD * iod)
    half = int(3 * m.r + reach) + 4
    x0, y0 = max(0, int(m.x) - half), max(0, int(m.y) - half)
    x1, y1 = min(W, int(m.x) + half + 1), min(H, int(m.y) + half + 1)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return m, 0.0
    lab = cv2.cvtColor(rgb[y0:y1, x0:x1].astype(np.float32) / 255.0, cv2.COLOR_RGB2Lab)
    near = np.stack([cv2.GaussianBlur(lab[..., c], (0, 0), max(1.0, 0.4 * m.r)) for c in range(3)], -1)
    around = np.stack([cv2.GaussianBlur(lab[..., c], (0, 0), max(3.0, 2.0 * m.r)) for c in range(3)], -1)
    res = near - around
    score = np.maximum(res[..., 1], 0) + 0.5 * np.maximum(-res[..., 0], 0)
    yy, xx = np.mgrid[y0:y1, x0:x1]
    score = np.where(np.hypot(xx - m.x, yy - m.y) <= reach, score, -1.0)
    iy, ix = np.unravel_index(int(np.argmax(score)), score.shape)
    c = float(score[iy, ix])
    if c < 0.5:
        return m, max(c, 0.0)
    return Mark(float(x0 + ix), float(y0 + iy), m.r, m.r_iod), c


# -- LaMa --------------------------------------------------------------------------------------

_LAMA = None
_LAMA_LOCK = threading.Lock()


def lama_ready() -> bool:
    return (models.models_dir() / LAMA_FILE).exists()


def lama_session():
    global _LAMA
    with _LAMA_LOCK:
        if _LAMA is None:
            from ..faces import make_session

            t0 = time.perf_counter()
            _LAMA = make_session(str(models.model_path(LAMA_FILE)), use_gpu=True)
            log.info("LaMa ready on %s in %.1fs", _LAMA.get_providers()[0], time.perf_counter() - t0)
        return _LAMA


# -- correction --------------------------------------------------------------------------------

@dataclass
class FaceEdit:
    geom: fm.FaceGeom
    skin: np.ndarray                  # full-image bool mask (face_skin)
    marks: list = field(default_factory=list)
    filter: float = 0.0               # face filter strength 0..1 (0 = off)
    stats: dict = field(default_factory=dict)


def edit_box(rgb_shape, edits: list[FaceEdit]) -> tuple[int, int, int, int] | None:
    """Region that the edits can change (faces with a filter, windows around marks), full-res pixels."""
    H, W = rgb_shape[:2]
    boxes = []
    for e in edits:
        if e.filter > 0:
            x0, y0, x1, y1 = e.geom.roi
            boxes.append((x0, y0, x1, y1))
        for m in e.marks:
            h = max(256, int(7.2 * m.r) + 40)
            boxes.append((m.x - h, m.y - h, m.x + h, m.y + h))
    if not boxes:
        return None
    b = np.array(boxes, np.float64)
    return (max(0, int(b[:, 0].min())), max(0, int(b[:, 1].min())), min(W, int(math.ceil(b[:, 2].max()))),
            min(H, int(math.ceil(b[:, 3].max()))))


def apply(rgb: np.ndarray, edits: list[FaceEdit], lk: dict, lama=None) -> tuple[np.ndarray, np.ndarray]:
    """Apply face filters first (whole usable skin), then the clicked spots. Returns (uint8 image, changed)."""
    out8 = rgb.copy()
    box = edit_box(rgb.shape, edits)
    if box is None:
        return out8, np.zeros(rgb.shape[:2], bool)
    X0, Y0, X1, Y1 = box
    sub = out8[Y0:Y1, X0:X1].astype(np.float32) / 255.0
    for e in edits:
        t0 = time.perf_counter()
        skin = e.skin[Y0:Y1, X0:X1]
        if e.filter > 0:
            sub = cr.face_filter(sub, skin, e.geom.iod, e.filter)
        marks = [Mark(m.x - X0, m.y - Y0, m.r, m.r_iod) for m in e.marks]
        heads = 0
        if marks:
            sub, heads = _spots(sub, marks, lk["strength"], lk["knee"], skin, lama)
        e.stats.update(ms=round((time.perf_counter() - t0) * 1000), heads=heads, marks=len(marks))
    out8[Y0:Y1, X0:X1] = np.clip(sub * 255.0 + 0.5, 0, 255).astype(np.uint8)
    return out8, np.any(out8 != rgb, axis=2)


def _spots(out: np.ndarray, marks: list, strength: float, knee: float, skin_full: np.ndarray, lama) -> tuple[np.ndarray, int]:
    out = out.copy()
    H, W = out.shape[:2]

    def window(m, half=None):
        half = half or max(256, int(4 * m.r) + 32)
        x0, y0 = int(round(m.x)) - half, int(round(m.y)) - half
        x1, y1 = x0 + 2 * half, y0 + 2 * half
        if x0 >= 0 and y0 >= 0 and x1 <= W and y1 <= H:
            return x0, y0, out[y0:y1, x0:x1].copy(), skin_full[y0:y1, x0:x1]
        cx0, cy0, cx1, cy1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
        pad = ((cy0 - y0, y1 - cy1), (cx0 - x0, x1 - cx1))
        win = np.pad(out[cy0:cy1, cx0:cx1], pad + ((0, 0),), mode="reflect")
        skw = np.pad(skin_full[cy0:cy1, cx0:cx1], pad, mode="constant")
        return x0, y0, win, skw

    def paste(x0, y0, res):
        half = res.shape[0] // 2
        ys0, xs0 = max(0, y0), max(0, x0)
        ys1, xs1 = min(H, y0 + 2 * half), min(W, x0 + 2 * half)
        out[ys0:ys1, xs0:xs1] = res[ys0 - y0:ys1 - y0, xs0 - x0:xs1 - x0]

    # 1. even the colour of each clicked spot (largest first); texture untouched
    for m in sorted(marks, key=lambda m: -m.r):
        x0, y0, win, skw = window(m)
        avoid = np.zeros(win.shape[:2], bool)
        for o in marks:
            if o is not m and math.hypot(o.x - m.x, o.y - m.y) > 1.2 * max(o.r, m.r):
                avoid |= cr.disk(win.shape[:2], o.x - x0, o.y - y0, 1.3 * o.r)
        paste(x0, y0, cr.even_tone(win, m.x - x0, m.y - y0, m.r, avoid=avoid, skin=skw, strength=strength, knee=knee, dark=True))
    # wider second pass for big swellings: their diffuse redness reaches into the first reference ring
    for m in sorted((m for m in marks if m.r_iod >= TONE_R_IOD), key=lambda m: -m.r):
        big = Mark(m.x, m.y, 1.8 * m.r, 1.8 * m.r_iod)
        x0, y0, win, skw = window(big)
        paste(x0, y0, cr.even_tone(win, m.x - x0, m.y - y0, big.r, skin=skw, strength=strength, knee=knee))
    # 2. a raised head or dark red core at the click: a small LaMa fill with real skin texture from nearby
    n_heads = 0
    if lama is not None:
        for m in sorted(marks, key=lambda m: -m.r):
            x0, y0, win, skw = window(m, half=256)
            cx, cy = m.x - x0, m.y - y0
            hm = cr.head_mask(win, cx, cy, min(m.r, 200.0), skin=skw)
            if not hm.any():
                continue
            n_heads += 1
            paste(x0, y0, cr.fill_mask(win, hm, cx, cy, lama, skin=skw, strength=strength))
    log.debug("spot fix: %d spots evened, %d heads filled", len(marks), n_heads)
    return out, n_heads


# -- writing -----------------------------------------------------------------------------------

def write_jpeg(src_path: str, rgb_u8: np.ndarray, changed: np.ndarray, out_path: str) -> dict:
    """New JPEG at out_path (outside the library, or in a "retouched" folder next to the original). Camera JPEG with normal orientation: DCT splice
    (bit-identical outside the edits, camera quantization and metadata). Rotated by EXIF: re-encode at
    quality 95 4:4:4 with EXIF (orientation reset) and ICC copied."""
    safety.check_retouch_write(out_path)  # outside the library, or a "retouched" folder next to the original
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    tmp = f"{out_path}.tmp{os.getpid()}"
    try:
        with Image.open(src_path) as im:
            exif = im.getexif()
            orient = exif.get(0x0112, 1)
            icc = im.info.get("icc_profile")
        if orient == 1:
            from . import jpeg_splice

            st = jpeg_splice.splice(src_path, rgb_u8, changed, tmp)
            os.replace(tmp, out_path)
            return dict(mode="dct-splice", **st)
        exif[0x0112] = 1
        Image.fromarray(rgb_u8).save(tmp, "JPEG", quality=95, subsampling=0, exif=exif.tobytes(), icc_profile=icc)
        os.replace(tmp, out_path)
        return dict(mode="reencode-q95-444", bytes_out=os.path.getsize(out_path))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
