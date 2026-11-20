"""Natural spot correction (docs/RETOUCH_RESEARCH.md section 7).

Two steps per spot, both local to a window around it:
1. even_tone: the spot's redness (and the darkness / purple cast that comes with it) is brought back into
   the natural range of the skin around it. Only the spot's colour scale changes; pores, stubble, shading
   and normal blotchiness stay exactly as they are. Nothing is replaced by a flat colour.
2. head_mask + fill: a raised head (whitehead) or a dark red core that colour alone cannot remove gets a
   small LaMa fill, then the fill's fine band is replaced with real skin texture from the best matching
   clean patch nearby (healing-brush style), so it is never smoother than the skin around it.

All functions work on float32 RGB windows in 0..1 (uint8 is accepted and converted).
"""

from __future__ import annotations

import logging
import math

import cv2
import numpy as np

log = logging.getLogger(__name__)


def _f(x: np.ndarray) -> np.ndarray:
    return x.astype(np.float32) / 255.0 if x.dtype == np.uint8 else x.astype(np.float32)


def disk(shape, cx: float, cy: float, r: float) -> np.ndarray:
    yy, xx = np.mgrid[: shape[0], : shape[1]]
    return np.hypot(xx - cx, yy - cy) <= r


def find_donor(img, cx, cy, rm, skin, avoid=None, dists=(2.3, 2.9, 3.6), step_deg=20):
    """Offset (dx, dy) of the best nearby skin patch: fully on usable skin, no other spots, and whose
    surrounding ring looks like the target's ring (colour and texture). None if there is no such patch."""
    H, W = img.shape[:2]
    lab = cv2.cvtColor(_f(img), cv2.COLOR_RGB2Lab)
    R = int(math.ceil(rm * 1.6)) + 1
    yy, xx = np.mgrid[-R:R + 1, -R:R + 1]
    d = np.hypot(xx, yy)
    inner = d <= rm * 1.15
    ring = (d > rm * 1.15) & (d <= rm * 1.6)

    def patch(px, py):
        x0, y0 = int(round(px)) - R, int(round(py)) - R
        if x0 < 0 or y0 < 0 or x0 + 2 * R + 1 > W or y0 + 2 * R + 1 > H:
            return None
        return (slice(y0, y0 + 2 * R + 1), slice(x0, x0 + 2 * R + 1))

    t = patch(cx, cy)
    if t is None:
        return None
    tl = lab[t]
    t_ring = tl[ring]
    t_hf = float(np.std(tl[..., 0][ring] - cv2.GaussianBlur(tl[..., 0], (0, 0), 1.0)[ring]))
    best = None
    for dist in dists:
        for ang in range(0, 360, step_deg):
            dx = dist * rm * math.cos(math.radians(ang))
            dy = dist * rm * math.sin(math.radians(ang))
            p = patch(cx + dx, cy + dy)
            if p is None:
                continue
            if skin is not None and not skin[p][d <= rm * 1.6].all():
                continue
            if avoid is not None and avoid[p][d <= rm * 1.4].any():
                continue
            pl = lab[p]
            c_ring = float(np.mean((pl[ring] - t_ring) ** 2))
            c_in = float(np.mean((pl[inner] - pl[ring].mean(0)) ** 2))  # the donor itself must be clean
            p_hf = float(np.std(pl[..., 0][ring] - cv2.GaussianBlur(pl[..., 0], (0, 0), 1.0)[ring]))
            cost = c_ring + 0.5 * c_in + (p_hf - t_hf) ** 2 * 4 + 0.02 * dist
            if best is None or cost < best[0]:
                best = (cost, int(round(dx)), int(round(dy)))
    return None if best is None else (best[1], best[2])


def shifted(img: np.ndarray, dx: int, dy: int) -> np.ndarray:
    """Image whose pixel (x, y) shows the source pixel (x + dx, y + dy) (edge-replicated)."""
    M = np.float32([[1, 0, -dx], [0, 1, -dy]])
    return cv2.warpAffine(img, M, (img.shape[1], img.shape[0]), flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP,
                          borderMode=cv2.BORDER_REPLICATE)


def lama_fill(sess, img512: np.ndarray, fill512: np.ndarray) -> np.ndarray:
    """LaMa (big-lama ONNX, fixed 512x512): image 0..1, mask 1 = fill; output 0..255."""
    x = _f(img512).transpose(2, 0, 1)[None]
    m = fill512.astype(np.float32)[None, None]
    out = sess.run(None, {"image": x, "mask": m})[0][0].transpose(1, 2, 0) / 255.0
    return np.clip(out, 0, 1).astype(np.float32)


def retexture_fill(f, res, fill, cx, cy, rm, skin, avoid=None):
    """Keep the fill's colour and shape (low band) and take the fine band (pores, grain, micro relief) from
    the best matching clean skin patch nearby. Falls back to the plain fill when there is no donor."""
    off = find_donor(f, cx, cy, max(rm, 3.0), skin, avoid)
    if off is None:
        log.debug("retexture: no clean donor patch (rm %.1f), plain fill kept", rm)
        return res
    log.debug("retexture: donor at %.1f rm", math.hypot(*off) / max(rm, 1.0))
    s = float(np.clip(0.8 * rm, 2.5, 6.0))

    def band(x):
        return x - cv2.GaussianBlur(x, (0, 0), s)

    donor = shifted(band(f), *off)
    a = cv2.GaussianBlur(fill.astype(np.float32), (0, 0), 1.0)[..., None]
    return np.clip(res - band(res) * a + donor * a, 0, 1)


def fill_mask(img, mask, cx, cy, sess, skin=None, avoid=None, strength=1.0, feather=2.0) -> np.ndarray:
    """Fill `mask` (a raised head) in a 512x512 window with LaMa + donor texture, feathered `feather` px."""
    f = _f(img)
    dist = cv2.distanceTransform((~mask).astype(np.uint8), cv2.DIST_L2, 3)
    fill = dist <= feather
    a = np.clip(1 - dist / max(feather, 1e-3), 0, 1)
    a = (0.5 - 0.5 * np.cos(np.pi * a)).astype(np.float32)[..., None]
    ys, xs = np.nonzero(mask)
    rm = float(max(np.hypot(xs - cx, ys - cy).max(), 1.0)) if len(xs) else 1.0
    res = retexture_fill(f, lama_fill(sess, img, fill), fill, cx, cy, rm, skin, avoid)
    out = f * (1 - a) + res * a
    return f + (out - f) * float(strength)


def _quad_fit(vals, u, v, m):
    """Least-squares quadratic surface through vals[m] (u, v normalised coords); returns the full surface."""
    idx = np.flatnonzero(m)
    if idx.size > 20000:
        idx = idx[:: idx.size // 20000 + 1]
    uu, vv, zz = u.ravel()[idx], v.ravel()[idx], vals.ravel()[idx]
    A = np.stack([np.ones(idx.size, np.float32), uu, vv, uu ** 2, uu * vv, vv ** 2], 1)
    coef, *_ = np.linalg.lstsq(A, zz, rcond=None)
    return coef[0] + coef[1] * u + coef[2] * v + coef[3] * u * u + coef[4] * u * v + coef[5] * v * v


def even_tone(img, cx, cy, r, avoid=None, skin=None, strength=1.0, knee=1.0, reach=2.2, protect=None, dark=False):
    """Calm one spot's colour within the natural range of the skin around it.
    1. the skin around the spot (annulus 1.8r..3.2r, outliers rejected) gives a smooth quadratic background
       and the skin's own natural variation (robust sigma) per Lab channel;
    2. the spot's shape is the connected area that is REDDER than that range (up to reach x r, faded out by
       (reach + 0.6) x r). Beard, stubble, hair and shadows are darker but not redder, so they never join it;
    3. 90% of the excess above knee x sigma is removed (smooth hinge; values inside the natural range are
       left exactly as they are). Darkness and the purple cast are corrected only where the skin is also red,
       highlights are never lowered, and the correction itself is a smooth field so every pore keeps its own
       contrast. Pixels outside `skin` are never changed.
    dark=True (a spot the user pointed at): a mark that is darker without being red (a scab, a dark mark) is
    evened too, inside the spot's own shape only.
    The correction field is smooth (sigma 0.3r), so it is computed on a reduced copy of the window for big
    spots and scaled back up; only the final addition happens at full resolution."""
    f = _f(img)
    H, W = f.shape[:2]
    k = max(1, int(r // 10))  # work scale: the spot spans about 20 work pixels
    if k > 1:
        ws, hs = max(8, W // k), max(8, H // k)
        sx, sy = ws / W, hs / H
        small = cv2.resize(f, (ws, hs), interpolation=cv2.INTER_AREA)
        sk_s = cv2.resize(skin.astype(np.float32), (ws, hs), interpolation=cv2.INTER_AREA) > 0.5 if skin is not None else None
        av_s = cv2.resize(avoid.astype(np.float32), (ws, hs), interpolation=cv2.INTER_AREA) > 0 if avoid is not None else None
        core = _tone_core(small, cx * sx, cy * sy, r * sx, av_s, sk_s, knee, reach, dark)
        if core is None:
            return f
        delta_s, wgt_s = core
        delta = cv2.resize(delta_s, (W, H), interpolation=cv2.INTER_LINEAR)
        wgt = cv2.resize(wgt_s, (W, H), interpolation=cv2.INTER_LINEAR)
    else:
        core = _tone_core(f, cx, cy, r, avoid, skin, knee, reach, dark)
        if core is None:
            return f
        delta, wgt = core
    yy, xx = np.mgrid[:H, :W].astype(np.float32)
    edge = np.minimum(np.minimum(xx, W - 1 - xx), np.minimum(yy, H - 1 - yy))
    wgt = wgt * np.clip(edge / 24.0, 0, 1)  # never reach the window border (a straight cut would show)
    if skin is not None:
        wgt *= cv2.GaussianBlur(skin.astype(np.float32), (0, 0), 1.5)
    if protect is not None:
        wgt *= 1.0 - protect.astype(np.float32)
    on = wgt > 1e-3
    if not on.any():
        return f
    ys, xs = np.nonzero(on)
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    out = f.copy()
    lab = cv2.cvtColor(f[y0:y1, x0:x1], cv2.COLOR_RGB2Lab)
    lab2 = lab + delta[y0:y1, x0:x1] * (wgt[y0:y1, x0:x1] * float(strength))[..., None]
    rgb2 = np.clip(cv2.cvtColor(lab2.astype(np.float32), cv2.COLOR_Lab2RGB), 0, 1)
    out[y0:y1, x0:x1] = np.where(on[y0:y1, x0:x1, None], rgb2, f[y0:y1, x0:x1])
    return out


def _tone_core(f, cx, cy, r, avoid, skin, knee, reach, dark=False):
    """Correction field (Lab delta, H x W x 3) and weight (H x W, not yet limited to skin) for even_tone."""
    lab = cv2.cvtColor(f, cv2.COLOR_RGB2Lab)
    H, W = f.shape[:2]
    yy, xx = np.mgrid[:H, :W].astype(np.float32)
    d = np.hypot(xx - cx, yy - cy)
    R = max(4.0, 3.2 * r)
    u, v = (xx - cx) / R, (yy - cy) / R
    sig = max(2.0, 0.3 * r)
    low = np.stack([cv2.GaussianBlur(lab[..., c], (0, 0), sig) for c in range(3)], -1)
    ring = (d >= 1.8 * r) & (d <= 3.2 * r + 2)
    if avoid is not None:
        ring &= ~avoid
    if skin is not None and (ring & skin).sum() > 0.5 * ring.sum():
        ring &= skin
    if ring.sum() < 40:
        return None
    use = ring.copy()
    floor = np.array([0.8, 0.5, 0.5], np.float32)
    for _ in range(4):
        bg = np.stack([_quad_fit(low[..., c], u, v, use) for c in range(3)], -1)
        res = low - bg
        # natural spread from the cleaner part of the ring: 35th percentile of |res| is 0.454 sigma for a
        # normal distribution, so neighbouring spots in the ring cannot inflate it
        sd = np.maximum(floor, np.percentile(np.abs(res[use]), 35, axis=0) / 0.454)
        # asymmetric rejection: the background follows clean skin, not redder or darker neighbours
        bad = (res[..., 1] > 1.5 * sd[1]) | (res[..., 0] < -1.5 * sd[0]) | (np.abs(res) > 3.0 * sd).any(-1)
        keep = ring & ~bad
        if keep.sum() < 30:
            break
        use = keep
    za = res[..., 1] / sd[1]
    zsrc = np.maximum(za, 0.8 * (-res[..., 0] / sd[0])) if dark else za
    zs = cv2.GaussianBlur(zsrc.astype(np.float32), (0, 0), max(1.0, 0.2 * r))
    seed = d <= max(2.0, 0.8 * r)
    cand = ((zs > 1.2) & (d <= reach * r)) | seed
    _n, lbl = cv2.connectedComponents(cand.astype(np.uint8))
    ids = np.unique(lbl[seed])
    sup = np.isin(lbl, ids[ids > 0]) | seed
    if skin is not None:
        sup &= skin
    kk = int(max(1, 0.4 * r)) * 2 + 1
    sup = cv2.dilate(sup.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kk, kk))).astype(np.float32)
    wgt = np.clip(cv2.GaussianBlur(sup, (0, 0), max(1.0, 0.35 * r)) * 1.25, 0, 1)
    fall = np.clip(((reach + 0.6) * r - d) / max(0.6 * r, 1.0), 0, 1)  # stop before the reference ring
    wgt *= (0.5 - 0.5 * np.cos(np.pi * fall)).astype(np.float32)

    def hinge(x, t):
        y = x - t
        e = 0.35 * t
        return x - 0.9 * 0.5 * (y + np.sqrt(y * y + e * e))

    new = res.copy()
    t = knee * sd
    a = res[..., 1]
    new[..., 1] = np.where(a > 0, hinge(a, t[1]), a)                         # redness: only reduced
    gate = np.clip(zs / 1.5, 0, 1)                                           # inflamed skin only
    Lr = res[..., 0]
    Ln = np.where(Lr < 0, -hinge(-Lr, t[0]), Lr)                             # darkening only, highlights kept
    new[..., 0] = Lr + (Ln - Lr) * gate
    b = res[..., 2]
    new[..., 2] = b + (np.sign(b) * hinge(np.abs(b), t[2]) - b) * gate       # purple cast
    sd_c = max(1.5, 0.3 * r)
    delta = np.stack([cv2.GaussianBlur((new - res)[..., c].astype(np.float32), (0, 0), sd_c) for c in range(3)], -1)
    return delta.astype(np.float32), wgt.astype(np.float32)


def head_mask(img, cx, cy, r, thr=3.5, skin=None) -> np.ndarray:
    """The raised head or dark red core of a spot that colour evening cannot remove: small blobs near the
    centre whose fine detail (DoG 1 px .. 0.5 r) stands far outside the skin texture of the ring around it.
    Whitehead = brighter + yellower; dark core = darker + clearly redder. A stubble hair is dark but not red,
    so it is never selected. Returns a bool mask (may be empty)."""
    f = _f(img)
    lab = cv2.cvtColor(f, cv2.COLOR_RGB2Lab)
    H, W = f.shape[:2]
    yy, xx = np.mgrid[:H, :W].astype(np.float32)
    d = np.hypot(xx - cx, yy - cy)
    s2 = max(2.5, 0.5 * r)
    dog = np.stack([cv2.GaussianBlur(lab[..., c], (0, 0), 1.0) - cv2.GaussianBlur(lab[..., c], (0, 0), s2)
                    for c in range(3)], -1)
    ring = (d >= 1.5 * r) & (d <= 2.5 * r + 3)
    if ring.sum() < 30:
        return np.zeros((H, W), bool)
    sd = np.maximum([0.6, 0.4, 0.4], 1.4826 * np.median(np.abs(dog[ring] - np.median(dog[ring], 0)), 0))
    zL, za, zb = dog[..., 0] / sd[0], dog[..., 1] / sd[1], dog[..., 2] / sd[2]
    # also absolutely brighter (whitehead) or redder (core) than the skin of the ring: the bright fringe a
    # band-pass filter draws beside a dark hair is ordinary skin, not a head
    sm = np.stack([cv2.GaussianBlur(lab[..., c], (0, 0), 1.0) for c in range(3)], -1)
    ref = np.median(lab[ring], 0)
    abs_l, abs_a = sm[..., 0] - ref[0], sm[..., 1] - ref[1]
    white = ((zL + zb) / math.sqrt(2)) * (abs_l > 3.0)
    core = np.where((za > 1.5) & (abs_a > 3.0) & (abs_l < 0), (-zL + za) / math.sqrt(2), 0)
    z = np.maximum(white, core)
    cand = (z > thr) & (d <= 1.2 * r + 1)
    if skin is not None:
        cand &= skin
    n, lbl, st, _ = cv2.connectedComponentsWithStats(cand.astype(np.uint8))
    m = np.zeros((H, W), bool)
    amax = math.pi * (0.9 * r) ** 2
    for i in range(1, n):
        if 4 <= st[i, cv2.CC_STAT_AREA] <= amax:
            m |= lbl == i
    if not m.any():
        return m
    grow = (z > 0.5 * thr) & (d <= 1.4 * r + 2)  # the whole blob, not just its peak
    _n, lbl = cv2.connectedComponents(grow.astype(np.uint8))
    ids = np.unique(lbl[m])
    m = (np.isin(lbl, ids[ids > 0]) & (d <= 1.4 * r + 2)) | m
    if skin is not None:
        m &= skin
    return cv2.dilate(m.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))) > 0


def _blur(x: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian blur; large sigmas are done on a reduced copy (same result for smooth bands, much faster)."""
    if sigma <= 6:
        return cv2.GaussianBlur(x, (0, 0), sigma)
    k = int(sigma // 3)
    h, w = x.shape[:2]
    small = cv2.resize(x, (max(4, w // k), max(4, h // k)), interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (0, 0), sigma / k)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)


def face_filter(img, skin, iod: float, strength: float) -> np.ndarray:
    """Phone-camera style skin smoothing, kept natural. The skin is split into three bands:
    fine (pores, grain), mid (blotches, unevenness, fine lines) and low (shape and shading).
    - mid band, brightness: softened by up to 75%, but big deviations (deep folds, contours) much less;
    - mid band, colour: evened by up to 85% (blotchy redness);
    - fine band: softened by at most 25%, so pores stay and it never looks plastic;
    - larger patches (up to 0.12 eye distances): colour evened by up to 50%, brightness untouched;
    - low band brightness: untouched (the face keeps its shape and light).
    Only usable skin changes (no eyes, brows, lips, nostrils, beard, stubble, hair, specular highlights)."""
    f = _f(img)
    if strength <= 0 or skin is None or not skin.any():
        return f
    s = float(np.clip(strength, 0.0, 1.0))
    H, W = f.shape[:2]
    ys, xs = np.nonzero(skin)
    pad = int(0.1 * iod) + 8
    y0, y1 = max(0, ys.min() - pad), min(H, ys.max() + pad + 1)
    x0, x1 = max(0, xs.min() - pad), min(W, xs.max() + pad + 1)
    crop, sk = f[y0:y1, x0:x1], skin[y0:y1, x0:x1]
    lab = cv2.cvtColor(crop, cv2.COLOR_RGB2Lab)
    s1 = max(1.0, 0.008 * iod)   # pores and grain live below this
    s2 = max(3.0, 0.04 * iod)    # blotches and unevenness between s1 and this
    g1 = np.stack([cv2.GaussianBlur(lab[..., c], (0, 0), s1) for c in range(3)], -1)
    g2 = np.stack([_blur(g1[..., c], s2) for c in range(3)], -1)
    fine, mid = lab - g1, g1 - g2
    spread = 1.4826 * float(np.median(np.abs(mid[..., 0][sk]))) + 1e-3
    keep_big = np.exp(-((mid[..., 0] / (3.0 * spread)) ** 2))       # 1 for small wiggles, 0 for deep folds
    k_l = 1.0 - 0.75 * s * keep_big
    k_ab = 1.0 - 0.85 * s
    k_fine = 1.0 - 0.25 * s
    new = g2.copy()
    new[..., 0] += mid[..., 0] * k_l + fine[..., 0] * k_fine
    new[..., 1:] += mid[..., 1:] * k_ab + fine[..., 1:] * k_fine
    # larger redness patches: colour only (brightness at this scale is the face's shading and stays)
    s3 = max(8.0, 0.12 * iod)
    for c in (1, 2):
        g3 = _blur(g2[..., c], s3)
        new[..., c] -= (g2[..., c] - g3) * 0.5 * s
    er = int(max(1, 0.01 * iod)) * 2 + 1
    inner = cv2.erode(sk.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (er, er))).astype(np.float32)
    w = cv2.GaussianBlur(inner, (0, 0), max(1.5, 0.012 * iod)) * sk
    out_lab = lab + (new - lab) * w[..., None]
    res = f.copy()
    rgb2 = np.clip(cv2.cvtColor(out_lab.astype(np.float32), cv2.COLOR_Lab2RGB), 0, 1)
    res[y0:y1, x0:x1] = np.where((w > 1e-4)[..., None], rgb2, crop)  # untouched pixels stay bit-identical
    return res
