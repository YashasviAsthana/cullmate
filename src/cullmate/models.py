"""Local model registry. Weights are downloaded once (checksum-pinned), then everything runs offline.

Downloads are the only network access cullmate ever makes: `cullmate models` (and, for skin retouch, the
one-time "download the retouch model" button). No image data or metadata is ever sent anywhere, and
netguard blocks every other outgoing connection from the cullmate process.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import config, netguard

log = logging.getLogger(__name__)
Progress = Callable[[str, int, int], None]   # (stage, bytes done, bytes total)

# Never let ML libraries phone home or fetch anything at runtime.
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("GLOG_minloglevel", "2")
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")


@dataclass(frozen=True)
class Bundle:
    name: str
    url: str
    sha256: str
    files: dict[str, str]  # member in archive (or "" for a single file) -> local filename
    license_note: str


@dataclass(frozen=True)
class FileSet:
    """Several individually downloaded files (e.g. a Hugging Face repo), each checksum-pinned."""
    name: str
    base_url: str
    files: dict[str, tuple[str, str]]  # remote path -> (local filename, sha256)
    license_note: str


FILESETS = [
    FileSet(
        name="siglip2-vit-b16",
        base_url="https://huggingface.co/immich-app/ViT-B-16-SigLIP2__webli/resolve/main",
        files={
            "visual/model.onnx": ("siglip2_visual.onnx", "fee10c729875dd203d94f396ac3d664e301d39c977ef6d92e7f467a2a716f0b0"),
            "textual/model.onnx": ("siglip2_textual.onnx", "fc9991b415d7d0fac7ed540e875fd08a647c8a1abba99f12542531b004c4b68f"),
            "textual/tokenizer.json": ("siglip2_tokenizer.json", "220c63d496e0c14e63eb656c91e0215e926202e4c74b1f089e09f1920d779b04"),
        },
        license_note="SigLIP 2 (Google) via Immich ONNX export: Apache-2.0.",
    ),
    FileSet(
        name="retouch-lama",
        base_url="https://huggingface.co/Carve/LaMa-ONNX/resolve/main",
        files={
            "lama_fp32.onnx": ("lama_fp32.onnx", "1faef5301d78db7dda502fe59966957ec4b79dd64e16f03ed96913c7a4eb68d6"),
        },
        license_note="LaMa big-lama ONNX (Carve export of advimman/lama): Apache-2.0. Used only to fill tiny raised spots.",
    ),
]

BUNDLES = [
    Bundle(
        name="insightface-buffalo_l",
        url="https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip",
        sha256="80ffe37d8a5940d59a7384c201a2a38d4741f2f3c51eef46ebb28218a7b0ca2f",
        files={"det_10g.onnx": "scrfd_10g.onnx", "w600k_r50.onnx": "arcface_w600k_r50.onnx"},
        license_note="InsightFace pretrained weights: non-commercial research use only.",
    ),
    Bundle(
        name="mediapipe-face_landmarker",
        url="https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task",
        sha256="64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff",
        files={"": "face_landmarker.task"},
        license_note="MediaPipe Face Landmarker: Apache-2.0.",
    ),
]


def models_dir() -> Path:
    d = Path(os.environ["CULLMATE_MODELS"]) if os.environ.get("CULLMATE_MODELS") else config.data_dir() / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def model_path(filename: str) -> Path:
    p = models_dir() / filename
    if not p.exists():
        raise FileNotFoundError(f"model '{filename}' missing; run: cullmate models")
    return p


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def missing() -> list[Bundle]:
    return [b for b in BUNDLES if not all((models_dir() / f).exists() for f in b.files.values())]


def _download(url: str, tmp: Path, sha256: str, label: str, progress: Progress | None) -> None:
    """Fetch `url` into `tmp` and verify it; a file that does not match its pinned checksum is deleted."""
    req = urllib.request.Request(url, headers={"User-Agent": "cullmate-model-fetch"})
    with netguard.allow_downloads(), urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total, done = int(r.headers.get("Content-Length") or 0), 0
        while block := r.read(1 << 20):
            f.write(block)
            done += len(block)
            if progress:
                progress("download", done, total)
    if _sha256(tmp) != sha256:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"checksum mismatch for {label}: refusing to use it")


def _fetch(url: str, dest: Path, sha256: str, label: str, progress: Progress | None = None) -> None:
    tmp = dest.with_name(f".{dest.name}.download")
    _download(url, tmp, sha256, label, progress)
    os.replace(tmp, dest)


def ensure_fileset(name: str, progress: Progress | None = None) -> None:
    fs = next(f for f in FILESETS if f.name == name)
    for remote, (local, sha) in fs.files.items():
        dest = models_dir() / local
        if dest.exists():
            continue
        log.info("downloading model file %s/%s (one time)", fs.name, remote)
        _fetch(f"{fs.base_url}/{remote}", dest, sha, f"{fs.name}/{remote}", progress)
    log.debug("model fileset %s ready (%s)", fs.name, fs.license_note)


def fileset_missing(name: str) -> bool:
    fs = next(f for f in FILESETS if f.name == name)
    return not all((models_dir() / local).exists() for local, _ in fs.files.values())


def ensure_models(progress: Progress | None = None) -> None:
    for b in missing():
        tmp = models_dir() / f".{b.name}.download"
        log.info("downloading model bundle %s (one time)", b.name)
        _download(b.url, tmp, b.sha256, b.name, progress)
        if "" in b.files:
            os.replace(tmp, models_dir() / b.files[""])
        else:
            with zipfile.ZipFile(tmp) as z:
                for member, local in b.files.items():
                    with z.open(member) as src, open(models_dir() / local, "wb") as dst:
                        shutil.copyfileobj(src, dst)
            tmp.unlink()
        log.info("model bundle %s ready (%s)", b.name, b.license_note)
