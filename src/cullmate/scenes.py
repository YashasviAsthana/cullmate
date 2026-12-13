"""Scene understanding with SigLIP 2 (local ONNX): image embeddings, text search, zero-shot labels.

Embeddings are computed from the cached previews on the internal disk, so this pass never touches
the source drive. Text queries are embedded locally too; nothing leaves the machine.
"""

from __future__ import annotations

import logging
import re
import string
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

import numpy as np
from PIL import Image

from . import models
from .catalog import Catalog
from .faces import make_session

log = logging.getLogger(__name__)

IMG_SIZE = 224
CONTEXT = 64
EMB_DIM = 768

# Zero-shot vocabulary for naming events. Keys are display labels; prompts describe the scene.
SCENE_LABELS: dict[str, str] = {
    "Haldi": "a haldi ceremony with yellow turmeric paste and yellow clothes",
    "Mehendi": "a mehendi ceremony with henna designs on hands",
    "Sangeet": "a sangeet night with a dance performance on stage",
    "Pheras": "a hindu wedding ceremony around the sacred fire under a mandap",
    "Varmala": "bride and groom exchanging flower garlands",
    "Baraat": "a baraat groom procession with dancing and a horse",
    "Reception": "a wedding reception with the couple on stage greeting guests",
    "Engagement": "an engagement ceremony exchanging rings",
    "Cocktail party": "a cocktail party at night with drinks and dancing",
    "Getting ready": "a bride getting ready with makeup and jewellery",
    "Couple shoot": "a romantic couple portrait photoshoot",
    "Family portraits": "a posed family group photo",
    "Cake cutting": "cutting a wedding cake",
    "Dinner": "guests eating dinner at a buffet",
    "Decor": "wedding venue decoration and flowers without people",
}


def canonicalize(text: str) -> str:
    """open_clip 'canonicalize' cleaning used by SigLIP: lowercase, strip punctuation."""
    text = text.replace("_", " ").translate(str.maketrans("", "", string.punctuation)).lower()
    return re.sub(r"\s+", " ", text).strip()


class SceneEngine:
    def __init__(self, use_gpu: bool = True):
        t0 = time.perf_counter()
        models.ensure_fileset("siglip2-vit-b16")
        self.vis = make_session(str(models.model_path("siglip2_visual.onnx")), use_gpu)
        self.vis_in = self.vis.get_inputs()[0].name
        self.vis_batch1 = self.vis.get_inputs()[0].shape[0] == 1  # Immich exports use a fixed batch of 1
        self._txt = None
        self._tok = None
        self._lock = threading.Lock()
        log.info("scene engine ready on %s in %.1fs", self.vis.get_providers()[0], time.perf_counter() - t0)

    @staticmethod
    def preprocess(im: Image.Image) -> np.ndarray:
        im = im.convert("RGB").resize((IMG_SIZE, IMG_SIZE), Image.Resampling.BICUBIC)  # "squash", no crop
        a = np.asarray(im, dtype=np.float32) / 255.0
        return ((a - 0.5) / 0.5).transpose(2, 0, 1)

    def embed_images(self, batch: list[np.ndarray]) -> np.ndarray:
        if self.vis_batch1:
            out = np.concatenate([self.vis.run(None, {self.vis_in: b[None]})[0] for b in batch])
        else:
            out = self.vis.run(None, {self.vis_in: np.stack(batch)})[0]
        return out / np.linalg.norm(out, axis=1, keepdims=True).clip(1e-6)

    def _text_model(self):
        with self._lock:
            if self._txt is None:
                from tokenizers import Tokenizer

                t0 = time.perf_counter()
                self._txt = make_session(str(models.model_path("siglip2_textual.onnx")), True)
                tok = Tokenizer.from_file(str(models.model_path("siglip2_tokenizer.json")))
                pad_id = tok.token_to_id("<pad>")
                tok.enable_padding(length=CONTEXT, pad_id=pad_id, pad_token="<pad>")
                tok.enable_truncation(max_length=CONTEXT)
                self._tok = tok
                log.info("scene text model loaded in %.1fs", time.perf_counter() - t0)
        return self._txt, self._tok

    def embed_texts(self, texts: list[str]) -> np.ndarray:
        sess, tok = self._text_model()
        inp = sess.get_inputs()[0]
        dtype = np.int64 if "int64" in inp.type else np.int32
        ids = np.array([tok.encode(canonicalize(t)).ids for t in texts], dtype=dtype)
        if inp.shape[0] == 1:
            out = np.concatenate([sess.run(None, {inp.name: row[None]})[0] for row in ids])
        else:
            out = sess.run(None, {inp.name: ids})[0]
        return out / np.linalg.norm(out, axis=1, keepdims=True).clip(1e-6)


_engine: SceneEngine | None = None
_engine_lock = threading.Lock()


def engine() -> SceneEngine:
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = SceneEngine()
    return _engine


def dhash(im: Image.Image) -> int:
    g = np.asarray(im.convert("L").resize((9, 8), Image.Resampling.BILINEAR), dtype=np.int16)
    bits = (g[:, 1:] > g[:, :-1]).flatten()
    v = 0
    for b in bits:
        v = (v << 1) | int(b)
    return v - (1 << 63)  # fit SQLite signed 64-bit


def embed_catalog(cat: Catalog, workers: int = 8, progress: Callable[[str, int, int], None] | None = None) -> dict:
    """Embed every analyzed photo that has a cached preview. Reads only the internal-disk cache."""
    con = cat.connect()
    rows = con.execute(
        "SELECT s.id AS sid, a.fp FROM shots s JOIN assets a ON a.id = s.preview_asset_id"
        " LEFT JOIN scene sc ON sc.shot_id = s.id WHERE s.kind='photo' AND sc.shot_id IS NULL"
    ).fetchall()
    jobs = [(r["sid"], cat.preview_path(r["fp"])) for r in rows]
    jobs = [(sid, p) for sid, p in jobs if p.exists()]
    log.info("scene embeddings: %d photos pending (%d without preview skipped)", len(jobs), len(rows) - len(jobs))
    if not jobs:
        con.close()
        return {"embedded": 0}
    eng = engine()
    t0 = time.perf_counter()

    def work(job):
        sid, p = job
        with Image.open(p) as im:
            im.draft("RGB", (IMG_SIZE * 2, IMG_SIZE * 2))
            im = im.convert("RGB")
            emb = eng.embed_images([SceneEngine.preprocess(im)])[0]
            return sid, emb, dhash(im)

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i in range(0, len(jobs), 256):
            part = list(ex.map(work, jobs[i : i + 256]))
            con.executemany(
                "INSERT OR REPLACE INTO scene(shot_id, emb, dhash) VALUES(?,?,?)",
                [(sid, e.astype(np.float16).tobytes(), dh) for sid, e, dh in part],
            )
            con.commit()
            done += len(part)
            if progress:
                progress("scenes", done, len(jobs))
            log.info("scene embeddings %d/%d (%.0f/s)", done, len(jobs), done / (time.perf_counter() - t0))
    con.close()
    return {"embedded": done, "secs": round(time.perf_counter() - t0, 1)}


def load_scene(con) -> tuple[list[int], np.ndarray, np.ndarray]:
    rows = con.execute("SELECT shot_id, emb, dhash FROM scene ORDER BY shot_id").fetchall()
    if not rows:
        return [], np.zeros((0, EMB_DIM), np.float32), np.zeros(0, np.int64)
    ids = [r["shot_id"] for r in rows]
    e = np.frombuffer(b"".join(r["emb"] for r in rows), dtype=np.float16).reshape(-1, EMB_DIM).astype(np.float32)
    e /= np.linalg.norm(e, axis=1, keepdims=True).clip(1e-6)
    return ids, e, np.array([r["dhash"] for r in rows], dtype=np.int64)


def search(con, query: str, limit: int = 400) -> list[dict]:
    ids, e, _ = load_scene(con)
    if not ids or not query.strip():
        return []
    q = engine().embed_texts([query])[0]
    s = e @ q
    order = np.argsort(-s)[:limit]
    # Keep results meaningfully above the library's typical score for this query.
    cutoff = float(np.percentile(s, 90))
    return [{"shot_id": ids[i], "score": round(float(s[i]), 4)} for i in order if s[i] >= cutoff]


def zero_shot(e: np.ndarray) -> tuple[list[str], np.ndarray]:
    labels = list(SCENE_LABELS)
    t = engine().embed_texts([SCENE_LABELS[k] for k in labels])
    return labels, e @ t.T
