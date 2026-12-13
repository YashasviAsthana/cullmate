"""Canonical face map: MediaPipe 478 landmarks -> canonical UV space of the MediaPipe face mesh.

Every pixel of a face can be mapped to (u, v) in [0, 1]^2 on the canonical face texture using the
898 mesh triangles (barycentric coordinates). The same skin spot lands on the same (u, v) in every
photo of a person, whatever the pose, scale or framing, within landmark error.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass

import cv2
import numpy as np

# MediaPipe canonical face mesh (Apache-2.0, google-ai-edge/mediapipe face_geometry/data), vendored so no
# download is needed: sha256 8bac80443397e113f41a8b565ea72c59390bc031d9defab289dba7bc0c54e618
OBJ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "canonical_face_model.obj")

UV_SIZE = 1024


def _load_obj(path: str):
    verts, vts, tris = [], [], []
    v2t: dict[int, int] = {}
    with open(path) as f:
        for line in f:
            p = line.split()
            if not p:
                continue
            if p[0] == "v":
                verts.append([float(x) for x in p[1:4]])
            elif p[0] == "vt":
                vts.append([float(x) for x in p[1:3]])
            elif p[0] == "f":
                tri = []
                for c in p[1:4]:
                    vi, ti = (int(x) - 1 for x in c.split("/")[:2])
                    v2t[vi] = ti
                    tri.append(vi)
                tris.append(tri)
    verts = np.array(verts, np.float32)
    vts = np.array(vts, np.float32)
    uv = np.zeros((len(verts), 2), np.float32)
    for vi, ti in v2t.items():
        uv[vi] = vts[ti]
    uv[:, 1] = 1.0 - uv[:, 1]  # OBJ origin is bottom-left
    return verts, uv, np.array(tris, np.int32)


VERTS3D, UV, TRIS = _load_obj(OBJ)
# orientation of each triangle in UV space (sign of signed area); a triangle whose image-space sign
# differs is seen from behind (folded away from the camera) and is not visible
_uvt = UV[TRIS]
UV_SIGN = np.sign((_uvt[:, 1, 0] - _uvt[:, 0, 0]) * (_uvt[:, 2, 1] - _uvt[:, 0, 1]) - (_uvt[:, 1, 1] - _uvt[:, 0, 1]) * (_uvt[:, 2, 0] - _uvt[:, 0, 0]))

# landmark index groups (MediaPipe face mesh topology)
FACE_OVAL = [10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288, 397, 365, 379, 378, 400, 377, 152, 148, 176, 149, 150, 136, 172, 58, 132, 93, 234, 127, 162, 21, 54, 103, 67, 109]
LEFT_EYE = [263, 249, 390, 373, 374, 380, 381, 382, 362, 398, 384, 385, 386, 387, 388, 466]
RIGHT_EYE = [33, 7, 163, 144, 145, 153, 154, 155, 133, 173, 157, 158, 159, 160, 161, 246]
LEFT_BROW = [276, 283, 282, 295, 285, 300, 293, 334, 296, 336]
RIGHT_BROW = [46, 53, 52, 65, 55, 70, 63, 105, 66, 107]
LIPS_OUTER = [61, 146, 91, 181, 84, 17, 314, 405, 321, 375, 291, 409, 270, 269, 267, 0, 37, 39, 40, 185]
# nose underside: nostrils, columella and alar creases (the nose tip and bridge stay in the skin mask)
NOSTRILS_L = [64, 219, 79, 239, 241, 125, 19, 94, 2, 97, 98, 240]
NOSTRILS_R = [294, 439, 309, 459, 461, 354, 19, 94, 2, 326, 327, 460]
LEFT_IRIS_C, RIGHT_IRIS_C = 473, 468


def _poly_mask(idx: list[int], size: int, dilate: float = 0.0, hull: bool = True) -> np.ndarray:
    pts = (UV[idx] * size).astype(np.float32)
    m = np.zeros((size, size), np.uint8)
    if hull:
        pts = cv2.convexHull(pts)
    cv2.fillPoly(m, [pts.astype(np.int32)], 255)
    if dilate > 0:
        k = int(dilate * size) | 1
        m = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    return m


def uv_skin_mask(size: int = UV_SIZE) -> np.ndarray:
    """Skin region on the canonical texture: face oval (eroded from the hairline/jaw edge) minus eyes,
    brows, lips and nostrils, each with a safety margin."""
    oval = _poly_mask(FACE_OVAL, size, hull=False)
    k = int(0.05 * size) | 1
    oval = cv2.erode(oval, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    excl = np.zeros_like(oval)
    for idx, d in ((LEFT_EYE, 0.06), (RIGHT_EYE, 0.06), (LEFT_BROW, 0.045), (RIGHT_BROW, 0.045), (LIPS_OUTER, 0.025), (NOSTRILS_L, 0.012), (NOSTRILS_R, 0.012)):
        excl |= _poly_mask(idx, size, d)
    return np.where(excl > 0, 0, oval).astype(np.uint8)


_UV_SKIN = uv_skin_mask()


@dataclass
class FaceGeom:
    lm: np.ndarray        # 478 x 3 landmarks, x/y in full-image pixels, z in pixels (smaller = closer)
    bshapes: dict         # blendshape name -> score
    iod: float            # inter-ocular distance (iris centres) in pixels
    roi: tuple            # x0, y0, x1, y1 integer bounding box of the face mesh (clipped to image)


class Landmarker:
    """MediaPipe FaceLandmarker on a square crop around a face box (one per thread)."""

    def __init__(self, model_path: str):
        with open(model_path, "rb") as f:
            self._model = f.read()  # bytes: MediaPipe cannot open every path on Windows
        self._local = threading.local()

    def _lm(self):
        lm = getattr(self._local, "lm", None)
        if lm is None:
            from mediapipe.tasks import python as mpt
            from mediapipe.tasks.python import vision

            opts = vision.FaceLandmarkerOptions(
                base_options=mpt.BaseOptions(model_asset_buffer=self._model),
                running_mode=vision.RunningMode.IMAGE,
                num_faces=1,
                output_face_blendshapes=True,
                min_face_detection_confidence=0.3,
                min_face_presence_confidence=0.3,
            )
            lm = vision.FaceLandmarker.create_from_options(opts)
            self._local.lm = lm
        return lm

    def run(self, rgb: np.ndarray, box=None, side: int = 768, margin: float = 0.9) -> FaceGeom | None:
        import mediapipe as mp

        h, w = rgb.shape[:2]
        if box is None:
            box = (0, 0, w, h)
        x1, y1, x2, y2 = box
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        half = max(x2 - x1, y2 - y1) * margin
        a, b = int(max(0, cx - half)), int(max(0, cy - half))
        c, d = int(min(w, cx + half)), int(min(h, cy + half))
        crop = rgb[b:d, a:c]
        sc = min(1.0, side / max(crop.shape[:2]))
        if sc < 1:
            crop = cv2.resize(crop, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA)
        res = self._lm().detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(crop)))
        if not res.face_landmarks:
            return None
        ch, cw = crop.shape[:2]
        pts = np.array([[p.x * cw, p.y * ch, p.z * cw] for p in res.face_landmarks[0]], np.float32)
        pts /= sc
        pts[:, 0] += a
        pts[:, 1] += b
        bs = {c.category_name: c.score for c in res.face_blendshapes[0]} if res.face_blendshapes else {}
        iod = float(np.linalg.norm(pts[LEFT_IRIS_C, :2] - pts[RIGHT_IRIS_C, :2]))
        x0, y0 = np.floor(pts[:468, :2].min(0)).astype(int)
        x1_, y1_ = np.ceil(pts[:468, :2].max(0)).astype(int)
        roi = (max(0, x0), max(0, y0), min(w, x1_ + 1), min(h, y1_ + 1))
        return FaceGeom(pts, bs, iod, roi)


def tri_index_map(lm: np.ndarray, roi, scale: float = 1.0) -> np.ndarray:
    """Per-pixel index of the visible front-facing mesh triangle inside roi (-1 = not on the face).
    Triangles are drawn far to near so the nearest surface wins."""
    x0, y0, x1, y1 = roi
    W, H = int(round((x1 - x0) * scale)), int(round((y1 - y0) * scale))
    p = (lm[:468, :2] - np.array([x0, y0], np.float32)) * scale
    t = p[TRIS]
    sign = np.sign((t[:, 1, 0] - t[:, 0, 0]) * (t[:, 2, 1] - t[:, 0, 1]) - (t[:, 1, 1] - t[:, 0, 1]) * (t[:, 2, 0] - t[:, 0, 0]))
    front = sign == UV_SIGN
    depth = lm[TRIS, 2].mean(1)
    order = np.argsort(-depth)
    m = np.full((H, W), -1, np.int32)
    for ti in order:
        if not front[ti]:
            continue
        cv2.fillConvexPoly(m, np.round(t[ti] * 16).astype(np.int32), int(ti), lineType=cv2.LINE_8, shift=4)
    return m


def _affines(src_tris: np.ndarray, dst_tris: np.ndarray) -> np.ndarray:
    """Affine 2x3 per triangle mapping src -> dst."""
    n = len(src_tris)
    S = np.concatenate([src_tris, np.ones((n, 3, 1), np.float32)], axis=2)  # n,3,3
    Sinv = np.linalg.pinv(S)
    return np.einsum("nij,njk->nki", Sinv, dst_tris)  # n,2,3 ... (solve S @ A^T = D)


def uv_coords(lm: np.ndarray, roi, scale: float = 1.0):
    """For each roi pixel (at the given scale): canonical (u, v) and the triangle index map."""
    tmap = tri_index_map(lm, roi, scale)
    x0, y0, _, _ = roi
    src = (lm[:468, :2][TRIS] - np.array([x0, y0], np.float32)) * scale
    A = _affines(src.astype(np.float32), UV[TRIS].astype(np.float32))  # n,2,3
    H, W = tmap.shape
    ys, xs = np.nonzero(tmap >= 0)
    ti = tmap[ys, xs]
    a = A[ti]
    u = a[:, 0, 0] * xs + a[:, 0, 1] * ys + a[:, 0, 2]
    v = a[:, 1, 0] * xs + a[:, 1, 1] * ys + a[:, 1, 2]
    uvm = np.full((H, W, 2), -1, np.float32)
    uvm[ys, xs, 0] = u
    uvm[ys, xs, 1] = v
    return uvm, tmap


def skin_mask_from_uv(uvm: np.ndarray) -> np.ndarray:
    """Warp the canonical skin mask into the photo using the per-pixel uv map."""
    valid = uvm[..., 0] >= 0
    mx = (uvm[..., 0] * (UV_SIZE - 1)).astype(np.float32)
    my = (uvm[..., 1] * (UV_SIZE - 1)).astype(np.float32)
    m = cv2.remap(_UV_SKIN, mx, my, cv2.INTER_NEAREST, borderValue=0)
    return (m > 0) & valid


_UV_TMAP = None


def _uv_tmap():
    global _UV_TMAP
    if _UV_TMAP is None:
        m = np.full((UV_SIZE, UV_SIZE), -1, np.int32)
        t = UV[TRIS] * UV_SIZE
        for ti in range(len(TRIS)):
            cv2.fillConvexPoly(m, np.round(t[ti] * 16).astype(np.int32), int(ti), shift=4)
        _UV_TMAP = m
    return _UV_TMAP


def uv_to_img(uv_pts: np.ndarray, lm: np.ndarray) -> np.ndarray:
    """Map canonical (u, v) points to image pixels for this face (NaN if outside the mesh)."""
    tm = _uv_tmap()
    A = _affines(UV[TRIS].astype(np.float32), lm[:468, :2][TRIS].astype(np.float32))
    out = np.full((len(uv_pts), 2), np.nan, np.float32)
    for i, (u, v) in enumerate(uv_pts):
        xi, yi = int(np.clip(u * UV_SIZE, 0, UV_SIZE - 1)), int(np.clip(v * UV_SIZE, 0, UV_SIZE - 1))
        ti = tm[yi, xi]
        if ti < 0:
            continue
        out[i] = A[ti] @ np.array([u, v, 1.0], np.float32)
    return out


def iod_in_uv() -> float:
    """Inter-ocular distance on the canonical texture (eye contour centres), to express UV radii in IOD."""
    return float(np.linalg.norm(UV[LEFT_EYE].mean(0) - UV[RIGHT_EYE].mean(0)))


def unwrap(rgb: np.ndarray, lm: np.ndarray, size: int = 512) -> np.ndarray:
    """Face texture in canonical UV space (for visualisation and per-person maps)."""
    tm = _uv_tmap()
    if size != UV_SIZE:
        tm = cv2.resize(tm.astype(np.float32), (size, size), interpolation=cv2.INTER_NEAREST).astype(np.int32)
    A = _affines(UV[TRIS].astype(np.float32) * size, lm[:468, :2][TRIS].astype(np.float32))
    ys, xs = np.nonzero(tm >= 0)
    a = A[tm[ys, xs]]
    mx = np.full((size, size), -1, np.float32)
    my = np.full((size, size), -1, np.float32)
    mx[ys, xs] = a[:, 0, 0] * xs + a[:, 0, 1] * ys + a[:, 0, 2]
    my[ys, xs] = a[:, 1, 0] * xs + a[:, 1, 1] * ys + a[:, 1, 2]
    return cv2.remap(rgb, mx, my, cv2.INTER_LINEAR, borderValue=0)


_DEFAULT: "Landmarker | None" = None
_DEFAULT_LOCK = threading.Lock()


def default_landmarker() -> "Landmarker":
    """Shared landmarker (one MediaPipe graph per thread inside it), from cullmate's local model folder."""
    global _DEFAULT
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            from .. import models

            _DEFAULT = Landmarker(str(models.model_path("face_landmarker.task")))
        return _DEFAULT


def _front(lm: np.ndarray) -> np.ndarray:
    """Per-triangle: True when the triangle faces the camera in this photo (same winding as in UV space)."""
    t = lm[:468, :2][TRIS]
    sign = np.sign((t[:, 1, 0] - t[:, 0, 0]) * (t[:, 2, 1] - t[:, 0, 1]) - (t[:, 1, 1] - t[:, 0, 1]) * (t[:, 2, 0] - t[:, 0, 0]))
    return sign == UV_SIGN


def _bary(tri: np.ndarray, p: np.ndarray) -> np.ndarray:
    """Barycentric coordinates (n, 3) of point p in each of n triangles (n, 3, 2)."""
    v0, v1, v2 = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0], p[None, :] - tri[:, 0]
    d00, d01, d11 = (v0 * v0).sum(1), (v0 * v1).sum(1), (v1 * v1).sum(1)
    d20, d21 = (v2 * v0).sum(1), (v2 * v1).sum(1)
    den = d00 * d11 - d01 * d01
    den = np.where(np.abs(den) < 1e-9, 1e-9, den)
    b1 = (d11 * d20 - d01 * d21) / den
    b2 = (d00 * d21 - d01 * d20) / den
    return np.stack([1 - b1 - b2, b1, b2], 1)


def img_to_uv(lm: np.ndarray, x: float, y: float) -> tuple[float, float] | None:
    """Canonical (u, v) of an image point on this face (the nearest visible triangle), None if off the face."""
    t = lm[:468, :2][TRIS].astype(np.float64)
    b = _bary(t, np.array([x, y], np.float64))
    inside = (b >= -1e-6).all(1) & _front(lm)
    if not inside.any():
        return None
    idx = np.flatnonzero(inside)
    ti = idx[np.argmin(lm[TRIS[idx], 2].mean(1))]  # the triangle closest to the camera wins
    uv = (b[ti][:, None] * UV[TRIS[ti]]).sum(0)
    return float(uv[0]), float(uv[1])


def uv_to_img_visible(lm: np.ndarray, u: float, v: float) -> tuple[float, float] | None:
    """Image position of canonical (u, v) on this face, None when that part of the face is turned away."""
    tm = _uv_tmap()
    xi, yi = int(np.clip(u * UV_SIZE, 0, UV_SIZE - 1)), int(np.clip(v * UV_SIZE, 0, UV_SIZE - 1))
    ti = tm[yi, xi]
    if ti < 0 or not _front(lm)[ti]:
        return None
    b = _bary(UV[TRIS[ti]][None].astype(np.float64), np.array([u, v], np.float64))[0]
    p = (b[:, None] * lm[TRIS[ti], :2]).sum(0)
    return float(p[0]), float(p[1])
