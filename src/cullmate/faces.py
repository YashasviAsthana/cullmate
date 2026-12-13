"""Face engine: SCRFD detection + ArcFace embeddings (ONNX Runtime, GPU when available) and
MediaPipe blendshapes for eyes-closed / smile. Thread-safe: share one FaceEngine across threads.

Per-face quality (`measure_face`) is usable without the detector, so older catalogs can be enriched
in place from the preview cache without re-detecting (which would drop face-to-person links).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

import cv2
import numpy as np

from . import models
from .log import redact, scrub

log = logging.getLogger(__name__)

DET_SIZES = (1280, 640)  # square canvases: small faces at 1280, large close-ups at 640
DET_THRESHOLD = 0.5
NMS_IOU = 0.4
MIN_FACE_PX = 20         # ignore faces smaller than this (short side, analysis-image pixels)
FX_VERSION = 2          # bump when measure_face changes; enrich() recomputes older rows
FOCUS_EYE_PX = 64       # eye-focus is measured with the eyes this far apart (bigger faces scaled down)
ARCFACE_DST = np.array(
    [[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041]],
    dtype=np.float32,
)


@dataclass
class Face:
    box: np.ndarray        # x1, y1, x2, y2 in image pixels
    kps: np.ndarray        # 5 x 2 landmarks (eyes, nose, mouth corners)
    score: float
    emb: np.ndarray | None = None
    sharpness: float = 0.0
    yaw: float = 0.0
    blink_l: float | None = None
    blink_r: float | None = None
    smile: float | None = None
    # v5 quality extras (see measure_face)
    focus: float | None = None      # eye-band sharpness at a fixed face scale, log10 Laplacian variance
    focus_n: float | None = None    # same at native resolution (for comparing frames of one face)
    luma: float | None = None       # mean brightness of the face centre, 0..1
    clip: float | None = None       # fraction of blown pixels on the face centre
    dark: float | None = None       # fraction of crushed pixels on the face centre
    look_down: float | None = None
    jaw_open: float | None = None
    squint: float | None = None
    bshapes: np.ndarray | None = None  # all 52 MediaPipe blendshape scores, by index

    @property
    def size_px(self) -> float:
        return float(min(self.box[2] - self.box[0], self.box[3] - self.box[1]))


_dlls_loaded = False


def gpu_provider() -> str | None:
    """The GPU backend of the installed ONNX Runtime: CUDA (Linux) or DirectML (Windows, any DirectX 12 GPU)."""
    import onnxruntime as ort

    have = ort.get_available_providers()
    return next((p for p in ("CUDAExecutionProvider", "DmlExecutionProvider") if p in have), None)


class _DmlSession:
    """A DirectML session: one run at a time (DirectML does not allow concurrent runs on a session), and a
    permanent switch to the CPU if the GPU or its driver fails, so a long analysis never dies half way."""

    def __init__(self, sess, cpu_factory):
        self._sess, self._cpu_factory = sess, cpu_factory
        self._lock = threading.Lock()
        self._on_gpu = True

    def run(self, names, feed):
        with self._lock:
            if self._on_gpu:
                try:
                    return self._sess.run(names, feed)
                except Exception as e:  # noqa: BLE001 - driver reset, out of GPU memory, unsupported operator
                    log.warning("DirectML inference failed, this model now runs on the CPU: %s",
                                " ".join(redact(str(e)).split())[:300])
                    self._sess = self._cpu_factory()
                    self._on_gpu = False
        return self._sess.run(names, feed)

    def get_inputs(self):
        return self._sess.get_inputs()

    def get_outputs(self):
        return self._sess.get_outputs()

    def get_providers(self):
        return self._sess.get_providers()


def _session(path: str, use_gpu: bool):
    global _dlls_loaded
    import onnxruntime as ort

    try:
        ort.disable_telemetry_events()
    except Exception:  # noqa: BLE001 - not present on every build
        pass
    gpu = gpu_provider() if use_gpu else None
    if gpu == "CUDAExecutionProvider" and not _dlls_loaded:
        try:
            ort.preload_dlls()  # CUDA/cuDNN from the nvidia-* pip wheels
        except Exception as e:  # noqa: BLE001
            log.warning("could not preload CUDA libraries: %s", type(e).__name__)
        _dlls_loaded = True

    def options():
        so = ort.SessionOptions()
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        so.log_severity_level = 3
        return so

    def cpu():
        return ort.InferenceSession(path, sess_options=options(), providers=["CPUExecutionProvider"])

    if gpu == "DmlExecutionProvider":
        so = options()
        so.enable_mem_pattern = False  # both required by DirectML
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        try:
            # high_performance: the discrete GPU on laptops that also have an integrated one
            # enable_fallback=0: otherwise ONNX Runtime switches to the CPU itself and the log never says why
            sess = ort.InferenceSession(path, sess_options=so, enable_fallback=0, providers=[
                ("DmlExecutionProvider", {"performance_preference": "high_performance"}), "CPUExecutionProvider"])
        except Exception as e:  # noqa: BLE001 - no DirectX 12 GPU (virtual machine, very old card)
            log.warning("DirectML is not usable here, using the CPU: %s", " ".join(scrub(str(e), path).split())[:300])
            return cpu()
        return _DmlSession(sess, cpu) if "DmlExecutionProvider" in sess.get_providers() else sess
    if gpu == "CUDAExecutionProvider":
        cuda = ("CUDAExecutionProvider", {"device_id": 0, "cudnn_conv_algo_search": "HEURISTIC"})
        return ort.InferenceSession(path, sess_options=options(), providers=[cuda, "CPUExecutionProvider"])
    return cpu()


make_session = _session


def _nms(dets: np.ndarray, thresh: float) -> list[int]:
    x1, y1, x2, y2, scores = dets[:, 0], dets[:, 1], dets[:, 2], dets[:, 3], dets[:, 4]
    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    order = scores.argsort()[::-1]
    keep = []
    while order.size > 0:
        i = order[0]
        keep.append(int(i))
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0.0, xx2 - xx1 + 1)
        h = np.maximum(0.0, yy2 - yy1 + 1)
        ovr = w * h / (areas[i] + areas[order[1:]] - w * h)
        order = order[np.where(ovr <= thresh)[0] + 1]
    return keep


class FaceEngine:
    def __init__(self, use_gpu: bool = True, expressions: bool = True):
        t0 = time.perf_counter()
        models.ensure_models()
        self._load(use_gpu)
        try:
            self._warmup()
        except Exception as e:  # noqa: BLE001 - broken GPU stack: fall back to CPU, slower but correct
            if not use_gpu:
                raise
            log.warning("GPU inference failed (%s); falling back to CPU", type(e).__name__)
            self._load(False)
            self._warmup()
        self.expressions = expressions
        self.expr = Expressions() if expressions else None
        log.info("face engine ready on %s (expressions=%s) in %.1fs", self.provider, expressions, time.perf_counter() - t0)

    def _load(self, use_gpu: bool) -> None:
        self.det = _session(str(models.model_path("scrfd_10g.onnx")), use_gpu)
        self.rec = _session(str(models.model_path("arcface_w600k_r50.onnx")), use_gpu)
        self.provider = self.det.get_providers()[0]
        self.det_in = self.det.get_inputs()[0].name
        self.det_out = [o.name for o in self.det.get_outputs()]
        self.rec_in = self.rec.get_inputs()[0].name
        self.batched = len(self.det.get_outputs()[0].shape) == 3
        self._centers: dict[tuple[int, int, int], np.ndarray] = {}

    def _warmup(self) -> None:
        self.detect(np.zeros((480, 640, 3), dtype=np.uint8))
        self.embed([np.zeros((112, 112, 3), dtype=np.uint8)] * 2)

    # -- detection -------------------------------------------------------------------------

    def _anchor_centers(self, h: int, w: int, stride: int) -> np.ndarray:
        key = (h, w, stride)
        c = self._centers.get(key)
        if c is None:
            c = np.stack(np.mgrid[:h, :w][::-1], axis=-1).astype(np.float32)
            c = (c * stride).reshape(-1, 2)
            c = np.stack([c, c], axis=1).reshape(-1, 2)  # 2 anchors per location
            self._centers[key] = c
        return c

    def _detect_at(self, rgb: np.ndarray, size: int, scale: float):
        h0, w0 = rgb.shape[:2]
        nh, nw = int(round(h0 * scale)), int(round(w0 * scale))
        canvas = np.zeros((size, size, 3), dtype=np.uint8)
        canvas[:nh, :nw] = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA) if scale != 1 else rgb
        blob = ((canvas.astype(np.float32) - 127.5) / 128.0).transpose(2, 0, 1)[None]
        outs = self.det.run(self.det_out, {self.det_in: blob})
        boxes, kpss, scores = [], [], []
        for idx, stride in enumerate((8, 16, 32)):
            sc = outs[idx][0] if self.batched else outs[idx]
            bbox = (outs[idx + 3][0] if self.batched else outs[idx + 3]) * stride
            kps = (outs[idx + 6][0] if self.batched else outs[idx + 6]) * stride
            centers = self._anchor_centers(size // stride, size // stride, stride)
            pos = np.where(sc[:, 0] >= DET_THRESHOLD)[0]
            if not pos.size:
                continue
            c = centers[pos]
            b = bbox[pos]
            boxes.append(np.stack([c[:, 0] - b[:, 0], c[:, 1] - b[:, 1], c[:, 0] + b[:, 2], c[:, 1] + b[:, 3]], axis=1) / scale)
            kpss.append((kps[pos].reshape(-1, 5, 2) + c[:, None, :]) / scale)
            scores.append(sc[pos, 0])
        return boxes, kpss, scores

    def detect(self, rgb: np.ndarray) -> list[Face]:
        """Two passes: a large canvas for small faces (group shots) and a small canvas for big faces
        (close-up portraits). Images are never upscaled: SCRFD misses faces that are blown up."""
        h0, w0 = rgb.shape[:2]
        all_boxes, all_kps, all_scores = [], [], []
        done_scales: set[float] = set()
        for size in DET_SIZES:
            scale = round(min(size / max(h0, w0), 1.0), 4)
            if scale in done_scales:
                continue
            done_scales.add(scale)
            b, k, s = self._detect_at(rgb, size, scale)
            all_boxes += b
            all_kps += k
            all_scores += s
        if not all_boxes:
            return []
        boxes = np.concatenate(all_boxes)
        kpss = np.concatenate(all_kps)
        scores = np.concatenate(all_scores)
        keep = _nms(np.hstack([boxes, scores[:, None]]), NMS_IOU)
        faces = []
        for i in keep:
            f = Face(box=boxes[i].clip(0, [w0, h0, w0, h0]), kps=kpss[i], score=float(scores[i]))
            if f.size_px >= MIN_FACE_PX:
                faces.append(f)
        return faces

    # -- recognition and quality -----------------------------------------------------------

    @staticmethod
    def align(rgb: np.ndarray, kps: np.ndarray) -> np.ndarray:
        m, _ = cv2.estimateAffinePartial2D(kps.astype(np.float32), ARCFACE_DST, method=cv2.LMEDS)
        if m is None:
            m = cv2.getAffineTransform(kps[:3].astype(np.float32), ARCFACE_DST[:3])
        return cv2.warpAffine(rgb, m, (112, 112), borderValue=0)

    def embed(self, crops: list[np.ndarray]) -> np.ndarray:
        blob = ((np.stack(crops).astype(np.float32) - 127.5) / 127.5).transpose(0, 3, 1, 2)
        e = self.rec.run(None, {self.rec_in: blob})[0]
        return e / np.linalg.norm(e, axis=1, keepdims=True).clip(1e-6)

    @staticmethod
    def _yaw(kps: np.ndarray) -> float:
        """Rough left/right head turn from landmarks: 0 frontal, about +-1 for full profile."""
        le, re, nose = kps[0], kps[1], kps[2]
        eye_dist = max(np.linalg.norm(re - le), 1e-3)
        return float(np.clip((nose[0] - (le[0] + re[0]) / 2) / (eye_dist / 2), -2, 2))

    def analyze(self, rgb: np.ndarray) -> list[Face]:
        faces = self.detect(rgb)
        if not faces:
            return faces
        crops = [self.align(rgb, f.kps) for f in faces]
        embs = self.embed(crops)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        for f, crop, e in zip(faces, crops, embs):
            f.emb = e.astype(np.float32)
            f.sharpness = float(cv2.Laplacian(cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())
            f.yaw = self._yaw(f.kps)
            measure_face(rgb, gray, f, self.expr)
        return faces


class Expressions:
    """MediaPipe FaceLandmarker blendshapes on a face crop. One landmarker per thread (not thread-safe)."""

    def __init__(self) -> None:
        models.ensure_models()
        self._model = models.model_path("face_landmarker.task").read_bytes()  # bytes: MediaPipe cannot open every path
        self._local = threading.local()

    def _landmarker(self):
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

    def apply(self, rgb: np.ndarray, f: Face) -> bool:
        import mediapipe as mp

        x1, y1, x2, y2 = f.box
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        half = max(x2 - x1, y2 - y1) * 0.8
        h, w = rgb.shape[:2]
        a, b = int(max(0, cx - half)), int(max(0, cy - half))
        c, d = int(min(w, cx + half)), int(min(h, cy + half))
        if c - a < 16 or d - b < 16:
            return False
        crop = cv2.resize(rgb[b:d, a:c], (256, 256), interpolation=cv2.INTER_CUBIC)
        res = self._landmarker().detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(crop)))
        if not res.face_blendshapes:
            return False
        cats = res.face_blendshapes[0]
        bs = {c.category_name: c.score for c in cats}
        f.blink_l = bs.get("eyeBlinkLeft")
        f.blink_r = bs.get("eyeBlinkRight")
        sl, sr = bs.get("mouthSmileLeft"), bs.get("mouthSmileRight")
        f.smile = (sl + sr) / 2 if sl is not None and sr is not None else None
        dl, dr = bs.get("eyeLookDownLeft"), bs.get("eyeLookDownRight")
        f.look_down = (dl + dr) / 2 if dl is not None and dr is not None else None
        f.jaw_open = bs.get("jawOpen")
        ql, qr = bs.get("eyeSquintLeft"), bs.get("eyeSquintRight")
        f.squint = max(ql, qr) if ql is not None and qr is not None else None
        vec = np.zeros(max(52, len(cats)), dtype=np.float16)
        for i, c in enumerate(cats):
            vec[c.index if c.index is not None and c.index >= 0 else i] = c.score
        f.bshapes = vec
        return True


def _eye_band(gray: np.ndarray, kps: np.ndarray) -> tuple[np.ndarray | None, float]:
    """Grey crop around both eyes (brows to lower lids): where photographers check focus."""
    le, re = kps[0], kps[1]
    d = float(np.linalg.norm(re - le))
    if d < 6:
        return None, d
    c = (le + re) / 2
    h, w = gray.shape
    x0, x1 = int(max(0, c[0] - d)), int(min(w, c[0] + d))
    y0, y1 = int(max(0, c[1] - 0.55 * d)), int(min(h, c[1] + 0.55 * d))
    if x1 - x0 < 4 or y1 - y0 < 4:
        return None, d
    return gray[y0:y1, x0:x1].astype(np.float32), d


def _lapvar(img: np.ndarray) -> float:
    return float(np.log10(1 + cv2.Laplacian(img, cv2.CV_32F).var()))


def face_focus(gray: np.ndarray, kps: np.ndarray) -> tuple[float | None, float | None]:
    """(scale-normalized focus, native focus). Calibrated on public portraits with synthetic defocus:
    sharp eyes are typically 1.4 to 3.2, Gaussian sigma 3 px drops a face by about 1.0. Faces differ a lot
    in texture, so comparisons between frames of the same face are far more reliable than any cutoff."""
    band, d = _eye_band(gray, kps)
    if band is None:
        return None, None
    native = _lapvar(band)
    if d > FOCUS_EYE_PX:
        s = FOCUS_EYE_PX / d
        band = cv2.resize(band, (max(4, int(band.shape[1] * s)), max(4, int(band.shape[0] * s))), interpolation=cv2.INTER_AREA)
    return _lapvar(band), native


def face_exposure(rgb: np.ndarray, box: np.ndarray) -> tuple[float, float, float] | None:
    """(mean luma, blown fraction, crushed fraction) over the face centre (skips hair and background)."""
    x1, y1, x2, y2 = box
    bw, bh = x2 - x1, y2 - y1
    a, b = int(x1 + 0.2 * bw), int(y1 + 0.15 * bh)
    c, d = int(x2 - 0.2 * bw), int(y2 - 0.15 * bh)
    if c - a < 3 or d - b < 3:
        return None
    patch = rgb[b:d, a:c]
    g = cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY)
    # blown = every channel clipped (pure white). Red alone saturates on warm skin in good light, which
    # flagged a third of well-exposed public portraits, so it is not counted.
    return float(g.mean() / 255), float((patch.min(axis=2) >= 245).mean()), float((g <= 8).mean())


def measure_face(rgb: np.ndarray, gray: np.ndarray, f: Face, expr: "Expressions | None") -> None:
    """Fill the per-face quality fields. Best-effort: a failure leaves fields as None."""
    try:
        f.focus, f.focus_n = face_focus(gray, f.kps)
        ex = face_exposure(rgb, f.box)
        if ex:
            f.luma, f.clip, f.dark = ex
    except Exception as e:  # noqa: BLE001
        log.debug("face measure failed: %s", type(e).__name__)
    if expr is not None and f.size_px >= 40:
        try:
            expr.apply(rgb, f)
        except Exception as e:  # noqa: BLE001 - expression is best-effort
            log.debug("expression failed: %s", type(e).__name__)
