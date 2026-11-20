"""Opt-in retouch of one photo at a time: the user opens a photo, clicks blemishes and/or turns on the face
filter, sees a full-size before | after, and saves a NEW JPEG in a "retouched" folder next to the original.
Originals are only ever read. A RAW-only photo is retouched on the camera's own full-size JPEG stored inside
the RAW, or, when the RAW only holds a small preview, on a development matched to the camera's look
(raw_render.py); the copy is a JPEG either way. Spots the user fixed on a person are remembered on the
canonical face so they can be OFFERED (never applied) when another photo of that person is opened. Logs carry
ids, counts and timings only."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import NamedTuple

import numpy as np
from PIL import Image

from .. import config, safety
from ..catalog import Catalog
from . import engine as en
from . import learn
from . import raw_render as rr

log = logging.getLogger(__name__)

OUT_MARKER = safety.RETOUCH_MARKER
SAME_TARGET_IOD = 0.04       # a fixed spot within this distance of a remembered one updates it
MAX_MARKS = 60
EDIT_NAME = re.compile(r"^edit_\d+_[0-9a-f]{16}$")


# -- small caches (the editor re-renders after every click) --------------------------------------

class _LRU:
    def __init__(self, n: int):
        self.n, self.d, self.lock = n, OrderedDict(), threading.Lock()

    def get(self, k):
        with self.lock:
            if k in self.d:
                self.d.move_to_end(k)
                return self.d[k]
        return None

    def put(self, k, v):
        with self.lock:
            self.d[k] = v
            self.d.move_to_end(k)
            while len(self.d) > self.n:
                self.d.popitem(last=False)


_IMG = _LRU(2)      # asset_id -> full-res upright RGB
_RAW = _LRU(2)      # asset_id -> raw_render.Source (RAW-only photos: the picture, and how to save it)
_PROBE = _LRU(64)   # asset_id -> (mode, w, h) of a RAW, read without developing it
_ICC = _LRU(16)     # asset_id -> embedded colour profile (so preview patches render exactly like the original)
_GEO = _LRU(24)     # face_id -> (geom, skin) or None


def _source_path(con: sqlite3.Connection, asset_id: int | None) -> str | None:
    if not asset_id:
        return None
    for r in con.execute("SELECT r.path AS root, f.relpath FROM files f JOIN roots r ON r.id=f.root_id"
                         " WHERE f.asset_id=? AND f.missing=0 ORDER BY f.id", (asset_id,)):
        p = Catalog.join(r["root"], r["relpath"])
        if os.path.exists(p):
            return p
    return None


class _Shot(NamedTuple):
    asset_id: int   # the file the retouch works on: the camera JPEG, or the RAW of a RAW-only photo
    raw: bool


def _image(cat: Catalog, con: sqlite3.Connection, s: _Shot) -> tuple[np.ndarray, str]:
    asset_id = s.asset_id
    src = _source_path(con, asset_id)
    if src is None:
        raise FileNotFoundError("the photo is offline (is the drive connected?)")
    rgb = _IMG.get(asset_id)
    if rgb is None or (s.raw and _RAW.get(asset_id) is None):
        t0 = time.perf_counter()
        if s.raw:
            source = rr.load(src, _camera_look(cat, con, asset_id, src))
            _RAW.put(asset_id, source)
            rgb = source.rgb
            _ICC.put(asset_id, source.icc)
        else:
            rgb = en.load_oriented(src)
            with Image.open(src) as im:
                _ICC.put(asset_id, im.info.get("icc_profile") or b"")
        _IMG.put(asset_id, rgb)
        log.debug("retouch: decoded asset %d (%s) in %.2fs", asset_id, "raw" if s.raw else "jpeg", time.perf_counter() - t0)
    return rgb, src


_LOOKS: dict[str, np.ndarray | None] = {}   # camera -> per-camera look table (None: could not be fitted)
CAMERA_LOOK_RAWS = 12


def _camera_look(cat: Catalog, con: sqlite3.Connection, asset_id: int, src: str) -> np.ndarray | None:
    """Per-camera look table for RAWs that have to be developed: fitted once per camera on a few of its RAWs
    spread over the shoot, then kept in the catalog's cache. None when the RAW brings its own full-size JPEG."""
    pr = _probe(asset_id, src)
    if pr[0] != "developed":
        return None
    a = con.execute("SELECT camera_make, camera_model FROM assets WHERE id=?", (asset_id,)).fetchone()
    cam = re.sub(r"[^a-z0-9]+", "-", f"{a['camera_make'] or ''} {a['camera_model'] or ''}".lower()).strip("-") or "camera"
    if cam in _LOOKS:
        return _LOOKS[cam]
    p = cat.dir / "cache" / "retouch" / f"look_{cam}_v{rr.VERSION}.npy"
    lut = None
    try:
        if p.exists():
            lut = np.load(p)
            if lut.shape != (rr.LUT_N, rr.LUT_N, rr.LUT_N, 3):
                lut = None
    except (OSError, ValueError):
        lut = None
    if lut is None:
        ids = [r[0] for r in con.execute(
            "SELECT id FROM assets WHERE kind='raw' AND COALESCE(camera_make,'')=? AND COALESCE(camera_model,'')=?"
            " ORDER BY taken_at, id", (a["camera_make"] or "", a["camera_model"] or ""))]
        step = max(1, len(ids) // CAMERA_LOOK_RAWS)
        paths = [q for q in (_source_path(con, i) for i in ids[step // 2::step][:CAMERA_LOOK_RAWS]) if q]
        log.info("retouch: fitting the look of camera '%s' on %d of its %d RAWs", cam, len(paths), len(ids))
        lut = rr.fit_camera(paths)
        if lut is not None:
            safety.check_write(p)
            p.parent.mkdir(parents=True, exist_ok=True)
            np.save(p, lut)
    _LOOKS[cam] = lut
    return lut


def raw_export_jpeg(cat: Catalog, con: sqlite3.Connection, asset_id: int, src: str, out_path: str) -> dict:
    """Full-quality JPEG of a RAW-only photo for a print export (outside the library): the same picture the
    editor would start from, with the camera's look."""
    return rr.export_jpeg(src, out_path, _camera_look(cat, con, asset_id, src))


def _probe(asset_id: int, src: str) -> tuple[str, int, int]:
    pr = _PROBE.get(asset_id)
    if pr is None:
        pr = rr.probe(src)
        _PROBE.put(asset_id, pr)
    return pr


def _shot(con: sqlite3.Connection, sid: int) -> _Shot:
    s = con.execute("SELECT id, jpeg_asset_id, raw_asset_id FROM shots WHERE id=?", (sid,)).fetchone()
    if s is None:
        raise LookupError("photo not found")
    if s["jpeg_asset_id"]:
        return _Shot(s["jpeg_asset_id"], False)
    if s["raw_asset_id"]:
        return _Shot(s["raw_asset_id"], True)
    raise ValueError("only photos can be retouched (JPEG or RAW)")


def _faces(con: sqlite3.Connection, sid: int, W: int, H: int) -> list[dict]:
    out = []
    for r in con.execute("SELECT id, person_id, x, y, w, h, kps FROM faces WHERE shot_id=?", (sid,)):
        kps = None
        try:
            k = json.loads(r["kps"]) if r["kps"] else None
            if k and len(k) >= 3:
                kps = np.array(k, np.float32)[:5] * np.array([W, H], np.float32)
        except (ValueError, TypeError):
            kps = None
        out.append(dict(face_id=r["id"], person_id=r["person_id"],
                        box=[r["x"] * W, r["y"] * H, (r["x"] + r["w"]) * W, (r["y"] + r["h"]) * H], kps=kps))
    return out


def _geo(rgb: np.ndarray, f: dict):
    hit = _GEO.get(f["face_id"])
    if hit is not None:
        return hit or None
    g = en.landmarks(rgb, tuple(f["box"]), f["kps"])
    val = (g, en.face_skin(rgb, g)) if g is not None else False
    _GEO.put(f["face_id"], val)
    return val or None


def _oriented_size(con: sqlite3.Connection, s: _Shot) -> tuple[int, int]:
    """Upright (width, height) of the picture the editor shows."""
    if s.raw:
        src = _source_path(con, s.asset_id)
        if src is None:
            raise FileNotFoundError("the photo is offline (is the drive connected?)")
        return _probe(s.asset_id, src)[1:]
    # the catalog stores the upright size (the scanner measures it after applying the EXIF orientation)
    a = con.execute("SELECT width, height FROM assets WHERE id=?", (s.asset_id,)).fetchone()
    if a["width"] and a["height"]:
        return a["width"], a["height"]
    src = _source_path(con, s.asset_id)
    if src is None:
        raise FileNotFoundError("the photo is offline (is the drive connected?)")
    with Image.open(src) as im:
        w, h = im.size
        return (h, w) if im.getexif().get(0x0112, 1) in (5, 6, 7, 8) else (w, h)


# -- spec --------------------------------------------------------------------------------------

def clean_spec(spec: dict) -> dict:
    """{marks: [{x, y, r}], filter: 0..1, look}: validated and rounded (it is also the cache key)."""
    marks = []
    for m in (spec.get("marks") or [])[:MAX_MARKS]:
        x, y, r = float(m["x"]), float(m["y"]), float(m["r"])
        if not all(math.isfinite(v) for v in (x, y, r)) or r <= 0:
            continue
        marks.append({"x": round(x, 1), "y": round(y, 1), "r": round(min(max(r, 2.0), 400.0), 1)})
    flt = float(spec.get("filter") or 0.0)
    lk = spec.get("look") or "natural"
    en.look(lk)
    return {"marks": marks, "filter": round(min(max(flt, 0.0), 1.0), 2), "look": lk}


def _key(sid: int, spec: dict, raw: bool = False) -> str:
    parts = [sid, spec, en.LAMA_FILE, 3] + (["raw", rr.VERSION] if raw else [])
    h = hashlib.sha1(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]
    return f"edit_{sid}_{h}"


def _edits(rgb: np.ndarray, faces: list[dict], spec: dict) -> tuple[list[en.FaceEdit], list[dict], int]:
    """FaceEdits for this spec. Each click goes to the face it is on (snapped onto the blemish nearby);
    clicks off every face are skipped. The filter applies to every face big enough to matter."""
    edits: dict[int, en.FaceEdit] = {}
    applied, skipped = [], 0

    def edit_for(f):
        if f["face_id"] not in edits:
            geo = _geo(rgb, f)
            if geo is None:
                return None
            edits[f["face_id"]] = en.FaceEdit(geom=geo[0], skin=geo[1])
        return edits[f["face_id"]]

    for m in spec["marks"]:
        cands = []
        for f in faces:
            x0, y0, x1, y1 = f["box"]
            mx, my = 0.15 * (x1 - x0), 0.25 * (y1 - y0)
            if x0 - mx <= m["x"] <= x1 + mx and y0 - my <= m["y"] <= y1 + my:
                cands.append((math.hypot(m["x"] - (x0 + x1) / 2, m["y"] - (y0 + y1) / 2), f))
        e = None
        for _d, f in sorted(cands, key=lambda t: t[0]):
            e = edit_for(f)
            if e is not None:
                fid = f["face_id"]
                break
        if e is None:
            skipped += 1
            continue
        mk = en.Mark(m["x"], m["y"], m["r"], m["r"] / max(e.geom.iod, 1.0))
        mk, contrast = en.snap(rgb, mk, e.geom.iod)
        e.marks.append(mk)
        applied.append({"x": round(mk.x, 1), "y": round(mk.y, 1), "r": mk.r, "face_id": fid, "contrast": round(contrast, 1)})
    if spec["filter"] > 0:
        for f in faces:
            if f["box"][2] - f["box"][0] >= en.MIN_FACE_PX:
                e = edit_for(f)
                if e is not None:
                    e.filter = spec["filter"]
    return list(edits.values()), applied, skipped


# -- editor API ----------------------------------------------------------------------------------

def shot_info(cat: Catalog, con: sqlite3.Connection, sid: int) -> dict:
    s = _shot(con, sid)
    W, H = _oriented_size(con, s)
    source = _probe(s.asset_id, _source_path(con, s.asset_id))[0] if s.raw else "jpeg"
    faces = _faces(con, sid, W, H)
    ed = con.execute("SELECT spec, saved_at FROM retouch_edit WHERE shot_id=?", (sid,)).fetchone()
    out = con.execute("SELECT path, rendered_at FROM retouch_output WHERE shot_id=?", (sid,)).fetchone()
    persons = {f["person_id"] for f in faces if f["person_id"]}
    n_rem = con.execute(f"SELECT COUNT(*) FROM retouch_target WHERE person_id IN ({','.join('?' * len(persons))})",
                        tuple(persons)).fetchone()[0] if persons else 0
    log.info("retouch: opened shot %d (source %s, %dx%d, %d faces)", sid, source, W, H, len(faces))
    return dict(shot_id=sid, asset_id=s.asset_id, w=W, h=H, source=source,
                base=f"/img/retouch-base/{sid}" if s.raw else f"/img/original/{s.asset_id}",
                faces=[dict(face_id=f["face_id"], person_id=f["person_id"], box=[round(v, 1) for v in f["box"]]) for f in faces],
                edit=json.loads(ed["spec"]) if ed else None, saved_at=ed["saved_at"] if ed else None,
                output=dict(path=out["path"], at=out["rendered_at"]) if out and os.path.exists(out["path"]) else None,
                remembered=n_rem, model_ready=en.lama_ready(), dest=str(_dest_for(cat, con, s.asset_id)))


def base_jpeg(cat: Catalog, con: sqlite3.Connection, sid: int) -> bytes:
    """The "before" picture of a RAW-only photo, as a JPEG the browser can show: exactly the pixels the
    edits are computed on (the camera's embedded JPEG, or the development)."""
    s = _shot(con, sid)
    if not s.raw:
        raise LookupError("this photo has a camera JPEG")
    _image(cat, con, s)
    return rr.base_jpeg(_RAW.get(s.asset_id))


def _candidates(cat: Catalog, con: sqlite3.Connection, sid: int, created_before: float | None = None) -> list[learn.Candidate]:
    """Spots fixed before on the people in this photo, placed on this photo and measured there (one per spot:
    remembered spots that land on the same blemish are merged)."""
    s = _shot(con, sid)
    rgb, _src = _image(cat, con, s)
    H, W = rgb.shape[:2]
    raw = []
    for f in _faces(con, sid, W, H):
        if not f["person_id"]:
            continue
        q = "SELECT id, u, v, r_iod FROM retouch_target WHERE person_id=?"
        args: tuple = (f["person_id"],)
        if created_before is not None:
            q, args = q + " AND created_at < ?", args + (created_before,)
        targets = con.execute(q, args).fetchall()
        if not targets:
            continue
        geo = _geo(rgb, f)
        if geo is None:
            continue
        g = geo[0]
        for t in targets:
            m = en.place(g, t["u"], t["v"], t["r_iod"])
            if m is None:
                continue
            m, c = en.snap(rgb, m, g.iod)
            raw.append((t["id"], f["person_id"], m.x, m.y, m.r, c))
    return learn.cluster(raw)


def suggest(cat: Catalog, con: sqlite3.Connection, sid: int) -> dict:
    """Spots fixed before on the people in this photo, placed on this photo, filtered by what you kept on
    earlier saves (learn.py). Offered to the user; never applied without a click. Hidden ones come back too,
    so the editor can show them on request."""
    t0 = time.perf_counter()
    cands = _candidates(cat, con, sid)
    model = learn.load(con)
    r = con.execute("SELECT taken_at FROM shots WHERE id=?", (sid,)).fetchone()
    model.rank(cands, r[0] if r else None)
    learn.save_offers(con, sid, cands)
    con.commit()
    shown = [c.public() for c in cands if c.shown]
    hidden = [c.public() for c in cands if not c.shown and c.contrast >= learn.MIN_CONTRAST]
    log.info("retouch: shot %d: %d spots offered, %d hidden (%d skipped before, %d faint; bar %.1f from %d answers on "
             "%d photos) in %.2fs", sid, len(shown), len(hidden), sum(1 for h in hidden if h["why"] == "skipped"),
             sum(1 for h in hidden if h["why"] == "faint"), model.bar, model.answers, model.photos, time.perf_counter() - t0)
    return dict(suggestions=shown, hidden=hidden, learned=model.summary())


def dismiss(con: sqlite3.Connection, sid: int) -> int:
    """"Ignore" pressed on this photo's suggestions."""
    n = learn.record_dismiss(con, sid)
    con.commit()
    return n


def history_pending(con: sqlite3.Connection) -> bool:
    """Saves made before cullmate learned from them, not yet replayed."""
    if con.execute("SELECT 1 FROM meta WHERE key='retouch_history_learned'").fetchone():
        return False
    return bool(con.execute("SELECT 1 FROM retouch_edit WHERE saved_at IS NOT NULL LIMIT 1").fetchone())


def learn_from_history(cat: Catalog, db, lock: threading.Lock | None = None) -> dict:
    """Replay saves made before suggestions learned: for each saved photo, in save order, measure the spots
    that were remembered before it was saved and answer them with the marks it was saved with. Photos that
    already have an answer are skipped; offline ones are tried again next time."""
    t0 = time.perf_counter()
    with db() as con:
        saves = [(r["shot_id"], r["spec"], r["saved_at"]) for r in con.execute(
            "SELECT shot_id, spec, saved_at FROM retouch_edit WHERE saved_at IS NOT NULL ORDER BY saved_at")]
        done = {r[0] for r in con.execute("SELECT DISTINCT shot_id FROM retouch_feedback")}
    st = dict(photos=len(saves), replayed=0, offline=0, skipped=0, already=0)
    for sid, spec, saved_at in saves:
        if sid in done:
            st["already"] += 1
            continue
        try:
            with (lock or threading.Lock()), db() as con:
                cands = _candidates(cat, con, sid, created_before=saved_at - 2)
                if cands:
                    model = learn.load(con)
                    r = con.execute("SELECT taken_at FROM shots WHERE id=?", (sid,)).fetchone()
                    model.rank(cands, r[0] if r else None)   # what would have been shown: kept for the record
                    learn.write_answers(con, sid, cands, learn.match(cands, json.loads(spec).get("marks", [])), "history")
                    con.commit()
                st["replayed"] += 1
        except FileNotFoundError:
            st["offline"] += 1
        except (LookupError, ValueError, OSError) as e:
            log.debug("retouch learn: shot %d not replayed (%s)", sid, type(e).__name__)
            st["skipped"] += 1
    if not st["offline"]:
        with db() as con:
            con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('retouch_history_learned', ?)", (str(time.time()),))
            con.commit()
    log.info("retouch learn: replayed %d of %d earlier saves (%d already answered, %d offline, %d skipped) in %.1fs",
             st["replayed"], st["photos"], st["already"], st["offline"], st["skipped"], time.perf_counter() - t0)
    return st


def preview(cat: Catalog, con: sqlite3.Connection, sid: int, spec: dict) -> dict:
    """Render the edited region (full resolution) for the side-by-side view. Cached by the exact spec.
    The spec is also kept as a draft, so closing and reopening the photo keeps your clicks."""
    spec = clean_spec(spec)
    con.execute("INSERT INTO retouch_edit(shot_id, spec, updated_at) VALUES(?,?,?) ON CONFLICT(shot_id) DO UPDATE"
                " SET spec=excluded.spec, updated_at=excluded.updated_at", (sid, json.dumps(spec), time.time()))
    con.commit()
    s = _shot(con, sid)
    key = _key(sid, spec, s.raw)
    d = cat.dir / "cache" / "retouch"
    pj = d / f"{key}.json"
    if pj.exists() and (d / f"{key}.jpg").exists():
        return json.loads(pj.read_text())
    if not spec["marks"] and spec["filter"] <= 0:
        return dict(box=None, applied=[], skipped=0)
    t0 = time.perf_counter()
    rgb, _src = _image(cat, con, s)
    H, W = rgb.shape[:2]
    edits, applied, skipped = _edits(rgb, _faces(con, sid, W, H), spec)
    lama = en.lama_session() if spec["marks"] and en.lama_ready() else None
    out8, _ch = en.apply(rgb, edits, en.look(spec["look"]), lama)
    box = en.edit_box(rgb.shape, edits)
    info = dict(box=list(box) if box else None, applied=applied, skipped=skipped, key=key)
    if box:
        x0, y0, x1, y1 = box
        p = d / f"{key}.jpg"
        safety.check_write(p)
        d.mkdir(parents=True, exist_ok=True)
        icc = _ICC.get(s.asset_id) or None
        Image.fromarray(out8[y0:y1, x0:x1]).save(p, "JPEG", quality=93, subsampling=0, icc_profile=icc)
    safety.check_write(pj)
    d.mkdir(parents=True, exist_ok=True)  # also when nothing was drawn (every click off a face): the answer is cached
    pj.write_text(json.dumps(info))
    log.info("retouch preview shot %d: %d spots (%d off any face), filter %.2f, %d faces in %.2fs", sid, len(applied),
             skipped, spec["filter"], len(edits), time.perf_counter() - t0)
    return info


def edit_image(cat: Catalog, name: str) -> Path:
    if not EDIT_NAME.match(name):
        raise LookupError("bad name")
    p = cat.dir / "cache" / "retouch" / f"{name}.jpg"
    if not p.exists():
        raise LookupError("not rendered")
    return p


# -- saving --------------------------------------------------------------------------------------

def default_dest(cat: Catalog) -> Path:
    """where copies went before they were saved next to the originals (and still go when a folder is chosen)"""
    return config.default_export_dir(cat.name) / "retouched"


def library_dest(src: str) -> Path:
    """the "retouched" folder next to the original: the copy keeps the original's file name, so it is easy to find"""
    return Path(os.path.dirname(os.path.abspath(src))) / safety.RETOUCH_DIR


def _dest_for(cat: Catalog, con: sqlite3.Connection, asset_id: int | None) -> Path:
    src = _source_path(con, asset_id) if asset_id else None
    return library_dest(src) if src else default_dest(cat)


def _check_library_dest(d: Path) -> dict:
    """Make the "retouched" folder next to the original (only that one folder) and read cullmate's list of its files."""
    marker = d / OUT_MARKER
    safety.check_retouch_write(marker)  # refuses anything but a folder named "retouched"
    if os.path.islink(d) or (d.exists() and not d.is_dir()):
        raise FileExistsError("'retouched' next to this photo is not a plain folder; nothing was saved")
    d.mkdir(exist_ok=True)  # never parents: the photo's own folder must already exist
    return json.loads(marker.read_text(encoding="utf-8")) if marker.exists() else {"created": []}


def _delete_own_copy(p: Path) -> bool:
    """Delete a retouched copy only if cullmate created it (listed in the folder's marker); never anything else."""
    marker = p.parent / OUT_MARKER
    if not (p.exists() and marker.exists()):
        return False
    m = json.loads(marker.read_text(encoding="utf-8"))
    if p.name not in m.get("created", []):
        return False
    safety.check_retouch_write(p)
    p.unlink()
    m["created"] = [n for n in m.get("created", []) if n != p.name]
    safety.check_retouch_write(marker)
    marker.write_text(json.dumps(m), encoding="utf-8")
    return True


def _check_dest(d: Path) -> dict:
    d = Path(os.path.abspath(d.expanduser()))
    for root in safety.protected_roots():
        if safety.is_inside(d, root) or safety.is_inside(root, os.path.realpath(d)):
            raise PermissionError("the retouch folder must be outside your library folders")
    safety.check_write(d)
    marker = d / OUT_MARKER
    if d.exists() and any(d.iterdir()) and not marker.exists():
        raise FileExistsError("the retouch folder is not empty and was not created by cullmate; choose another")
    d.mkdir(parents=True, exist_ok=True)
    return json.loads(marker.read_text(encoding="utf-8")) if marker.exists() else {"created": []}


def save(cat: Catalog, con: sqlite3.Connection, sid: int, spec: dict, dest: str | None = None) -> dict:
    """Write the retouched copy and remember the fixed spots. By default the copy goes next to the original,
    in a "retouched" folder, under the original's file name; `dest` chooses another folder instead."""
    spec = clean_spec(spec)
    if not spec["marks"] and spec["filter"] <= 0:
        raise ValueError("nothing to save: click a blemish or turn on the face filter first")
    t0 = time.perf_counter()
    s = _shot(con, sid)
    rgb, src = _image(cat, con, s)
    # a RAW's copy is a JPEG: same name, .jpg in place of the RAW's extension
    stem, ext = os.path.splitext(os.path.basename(src))
    if s.raw:
        ext = ".JPG" if ext.isupper() else ".jpg"
    in_library = not dest
    d = library_dest(src) if in_library else Path(os.path.abspath(Path(dest).expanduser()))
    marker = _check_library_dest(d) if in_library else _check_dest(d)
    created = set(marker.get("created", []))
    H, W = rgb.shape[:2]
    faces = _faces(con, sid, W, H)
    edits, applied, _skipped = _edits(rgb, faces, spec)
    lama = en.lama_session() if spec["marks"] and en.lama_ready() else None
    out8, changed = en.apply(rgb, edits, en.look(spec["look"]), lama)
    if not changed.any():
        raise ValueError("nothing changed in this photo")
    prev = con.execute("SELECT path FROM retouch_output WHERE shot_id=?", (sid,)).fetchone()
    if in_library:
        name = stem + ext
        if s.raw and con.execute("SELECT 1 FROM retouch_output WHERE shot_id<>? AND path=?", (sid, str(d / name))).fetchone():
            name = f"{stem}_raw{ext}"  # another photo's copy already has this name (a JPEG with the RAW's name)
        if (d / name).exists() and name not in created:
            raise FileExistsError("the 'retouched' folder already has a file with this name that cullmate did not make; "
                                  "it was left alone and nothing was saved")
    elif prev and os.path.dirname(prev["path"]) == str(d):
        name = os.path.basename(prev["path"])
    else:
        taken = {os.path.basename(r["path"]).lower() for r in con.execute(
            "SELECT path FROM retouch_output WHERE shot_id<>?", (sid,)) if os.path.dirname(r["path"]) == str(d)}
        name, k = stem + ext, 2
        while name.lower() in taken or (name not in created and (d / name).exists()):
            name, k = f"{stem}_{k}{ext}", k + 1
    if s.raw:
        wr = rr.write(src, _RAW.get(s.asset_id), out8, changed, str(d / name))
    else:
        wr = en.write_jpeg(src, out8, changed, str(d / name))
    created.add(name)
    safety.check_retouch_write(d / OUT_MARKER)
    (d / OUT_MARKER).write_text(json.dumps({"created": sorted(created), "catalog": cat.name}), encoding="utf-8")
    if prev and os.path.abspath(prev["path"]) != os.path.abspath(d / name) and _delete_own_copy(Path(prev["path"])):
        log.info("retouch: shot %d copy moved to its new place, the old copy cullmate made was removed", sid)
    now = time.time()
    con.execute("INSERT OR REPLACE INTO retouch_output(shot_id, path, mode, faces, rendered_at) VALUES(?,?,?,?,?)",
                (sid, str(d / name), wr["mode"], json.dumps([e.stats for e in edits]), now))
    con.execute("INSERT INTO retouch_edit(shot_id, spec, updated_at, saved_at) VALUES(?,?,?,?) ON CONFLICT(shot_id) DO UPDATE"
                " SET spec=excluded.spec, updated_at=excluded.updated_at, saved_at=excluded.saved_at",
                (sid, json.dumps(spec), now, now))
    learn.record_save(con, sid, spec["marks"])   # before _remember: answers the spots offered on this photo
    n_rem = _remember(con, faces, edits, applied)
    con.commit()
    log.info("retouch saved shot %d (%s, %d spots, filter %.2f, %d remembered) in %.2fs", sid, wr["mode"], len(applied),
             spec["filter"], n_rem, time.perf_counter() - t0)
    return dict(path=str(d / name), dest=str(d), mode=wr["mode"], spots=len(applied), remembered=n_rem)


def _remember(con: sqlite3.Connection, faces: list[dict], edits: list[en.FaceEdit], applied: list[dict]) -> int:
    """Store each fixed spot on the person's canonical face (so it can be offered on their other photos)."""
    person = {f["face_id"]: f["person_id"] for f in faces}
    geo = {f["face_id"]: _GEO.get(f["face_id"]) for f in faces}
    n = 0
    for a in applied:
        pid = person.get(a["face_id"])
        g = geo.get(a["face_id"])
        if not pid or not g:
            continue
        c = en.to_canonical(g[0], en.Mark(a["x"], a["y"], a["r"]))
        if c is None:
            continue
        u, v, r_iod = c
        eps = SAME_TARGET_IOD * en.fm.iod_in_uv()
        near = [t for t in con.execute("SELECT id, u, v FROM retouch_target WHERE person_id=?", (pid,))
                if math.hypot(t["u"] - u, t["v"] - v) < eps]
        if near:
            con.execute("UPDATE retouch_target SET r_iod=?, updated_at=? WHERE id=?", (r_iod, time.time(), near[0]["id"]))
        else:
            con.execute("INSERT INTO retouch_target(person_id, u, v, r_iod, created_at, updated_at) VALUES(?,?,?,?,?,?)",
                        (pid, u, v, r_iod, time.time(), time.time()))
            n += 1
    return n


def forget(con: sqlite3.Connection, target_id: int) -> None:
    con.execute("DELETE FROM retouch_target WHERE id=?", (target_id,))
    learn.forget(con, target_id)
    con.commit()


def remove_copy(cat: Catalog, con: sqlite3.Connection, sid: int) -> bool:
    """Delete cullmate's own retouched copy of this photo (only a file cullmate wrote, never an original)."""
    r = con.execute("SELECT path FROM retouch_output WHERE shot_id=?", (sid,)).fetchone()
    if r is None:
        return False
    _delete_own_copy(Path(r["path"]))
    con.execute("DELETE FROM retouch_output WHERE shot_id=?", (sid,))
    con.execute("UPDATE retouch_edit SET saved_at=NULL WHERE shot_id=?", (sid,))
    con.commit()
    log.info("retouch: removed the retouched copy of shot %d", sid)
    return True
