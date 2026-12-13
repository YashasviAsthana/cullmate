"""Analysis pass: reads each photo once (JPEG preferred, else RAW preview), then
 - writes the large preview cache (so the loupe is instant),
 - measures global sharpness and exposure,
 - detects faces, embeds them, scores eyes/smile/face sharpness.

Runs on a thread pool sharing one GPU face engine: decoders, OpenCV and ONNX Runtime release the GIL.
Logs carry shot IDs and counts only.
"""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

import cv2
import numpy as np

from .catalog import Catalog
from .faces import FX_VERSION, Expressions, Face, FaceEngine, measure_face
from .log import scrub
from .media import open_oriented, save_jpeg

log = logging.getLogger(__name__)

ANALYSIS_VERSION = 1
ANALYSIS_SIDE = 2560


@dataclass
class AnalyzeReport:
    pending: int = 0
    ok: int = 0
    failed: int = 0
    faces: int = 0
    previews_written: int = 0
    secs: float = 0.0
    stage_secs: dict[str, float] = field(default_factory=dict)


def image_quality(rgb: np.ndarray) -> dict[str, float]:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    h, w = gray.shape
    s = 1024 / max(h, w)
    if s < 1:
        gray = cv2.resize(gray, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
    lap = cv2.Laplacian(gray, cv2.CV_32F)
    th, tw = lap.shape[0] // 8, lap.shape[1] // 8
    tiles = lap[: th * 8, : tw * 8].reshape(8, th, 8, tw).transpose(0, 2, 1, 3).reshape(64, -1)
    sharp = float(np.percentile(tiles.var(axis=1), 90))
    return {
        "sharpness": float(np.log10(1 + sharp)),
        "dark": float((gray < 8).mean()),
        "bright": float((gray > 247).mean()),
        "luma": float(gray.mean() / 255),
        "contrast": float(gray.std() / 255),
    }


def _face_row(shot_id: int, f: Face, w: int, h: int) -> tuple:
    x1, y1, x2, y2 = (float(v) for v in f.box)
    kps = [[round(float(px) / w, 5), round(float(py) / h, 5)] for px, py in f.kps]
    return (
        shot_id, x1 / w, y1 / h, (x2 - x1) / w, (y2 - y1) / h, json.dumps(kps), f.score, f.size_px,
        f.sharpness, f.yaw, f.blink_l, f.blink_r, f.smile,
        f.emb.astype(np.float16).tobytes() if f.emb is not None else None,
    )


def _iou(a: tuple, b: tuple) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    return inter / max(aw * ah + bw * bh - inter, 1e-9)


def _extra_row(face_id: int, f: Face) -> tuple:
    return (
        face_id, FX_VERSION, f.focus, f.focus_n, f.luma, f.clip, f.dark, f.look_down, f.jaw_open, f.squint,
        f.blink_l, f.blink_r, f.smile, f.bshapes.tobytes() if f.bshapes is not None else None,
    )


def _write_extras(con, rows: list[tuple]) -> None:
    con.executemany(
        "INSERT OR REPLACE INTO face_extra(face_id, v, focus, focus_n, luma, clip, dark, look_down, jaw_open, squint,"
        " blink_l, blink_r, smile, bshapes) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        rows,
    )


def _replace_faces(con, sid: int, rows: list[tuple]) -> list[int]:
    """Replace a shot's faces, carrying user decisions (manual/cleared) over to the matching new box.
    Returns the new face ids in input order."""
    kept = con.execute(
        "SELECT x, y, w, h, person_id, assign FROM faces WHERE shot_id=? AND assign<>'auto'", (sid,)
    ).fetchall()
    con.execute("DELETE FROM face_extra WHERE face_id IN (SELECT id FROM faces WHERE shot_id=?)", (sid,))
    con.execute("DELETE FROM faces WHERE shot_id=?", (sid,))
    ids: list[int] = []
    for row in rows:
        cur = con.execute(
            "INSERT INTO faces(shot_id, x, y, w, h, kps, score, size_px, sharpness, yaw, blink_l, blink_r,"
            " smile, emb) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            row,
        )
        ids.append(cur.lastrowid)
        for k in kept:
            if _iou(row[1:5], (k["x"], k["y"], k["w"], k["h"])) > 0.5:
                con.execute("UPDATE faces SET person_id=?, assign=? WHERE id=?", (k["person_id"], k["assign"], cur.lastrowid))
                break
    return ids


def analyze(cat: Catalog, workers: int = 12, limit: int | None = None, retry_failed: bool = False,
            progress: Callable[[str, int, int], None] | None = None) -> AnalyzeReport:
    rep = AnalyzeReport()
    t_start = time.perf_counter()
    roots = {rid: p for rid, p in cat.roots()}
    con = cat.connect()
    where = "an.shot_id IS NULL OR an.version < ?" + (" OR an.error IS NOT NULL" if retry_failed else "")
    rows = con.execute(
        "SELECT s.id AS sid, a.id AS aid, a.fp, a.kind, f.root_id, f.relpath FROM shots s"
        " JOIN assets a ON a.id = s.preview_asset_id"
        " JOIN files f ON f.id = (SELECT MIN(id) FROM files WHERE asset_id=a.id AND missing=0)"
        " LEFT JOIN analysis an ON an.shot_id = s.id"
        f" WHERE s.kind='photo' AND ({where}) ORDER BY s.taken_at",
        (ANALYSIS_VERSION,),
    ).fetchall()
    rows = [r for r in rows if r["root_id"] in roots]
    if limit:
        rows = rows[:limit]
    rep.pending = len(rows)
    log.info("analyze: %d photos pending (workers=%d)", rep.pending, workers)
    if not rows:
        con.close()
        return rep

    engine = FaceEngine()
    timing = {"decode": 0.0, "preview": 0.0, "quality": 0.0, "faces": 0.0}

    def job(r) -> dict:
        path = Catalog.join(roots[r["root_id"]], r["relpath"])
        out = {"sid": r["sid"]}
        try:
            t0 = time.perf_counter()
            im, _dims, src = open_oriented(path, r["kind"], ANALYSIS_SIDE)
            t1 = time.perf_counter()
            pv = cat.preview_path(r["fp"])
            wrote = False
            if not pv.exists():
                save_jpeg(im, pv, 85)
                wrote = True
            t2 = time.perf_counter()
            rgb = np.asarray(im)
            q = image_quality(rgb)
            t3 = time.perf_counter()
            faces = engine.analyze(rgb)
            t4 = time.perf_counter()
            out.update(ok=True, src=src, w=rgb.shape[1], h=rgb.shape[0], q=q, faces=faces, wrote=wrote,
                       secs=t4 - t0, t=(t1 - t0, t2 - t1, t3 - t2, t4 - t3))
        except Exception as e:  # noqa: BLE001 - one bad file must not stop the pass
            out.update(ok=False, err=f"{type(e).__name__}: {scrub(str(e), path)}")
        return out

    done = 0
    last_log = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(job, rows):
            done += 1
            sid = res["sid"]
            now = time.time()
            if not res["ok"]:
                rep.failed += 1
                con.execute(
                    "INSERT OR REPLACE INTO analysis(shot_id, version, error, analyzed_at) VALUES(?,?,?,?)",
                    (sid, ANALYSIS_VERSION, res["err"], now),
                )
                log.warning("analysis failed for shot %d: %s", sid, res["err"])
            else:
                rep.ok += 1
                faces: list[Face] = res["faces"]
                rep.faces += len(faces)
                rep.previews_written += int(res["wrote"])
                for k, v in zip(("decode", "preview", "quality", "faces"), res["t"]):
                    timing[k] += v
                q = res["q"]
                con.execute(
                    "INSERT OR REPLACE INTO analysis(shot_id, version, source, width, height, sharpness, dark, bright,"
                    " luma, n_faces, secs, error, analyzed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL,?)",
                    (sid, ANALYSIS_VERSION, res["src"], res["w"], res["h"], q["sharpness"], q["dark"], q["bright"],
                     q["luma"], len(faces), res["secs"], now),
                )
                fids = _replace_faces(con, sid, [_face_row(sid, f, res["w"], res["h"]) for f in faces])
                _write_extras(con, [_extra_row(fid, f) for fid, f in zip(fids, faces)])
                con.execute("INSERT OR REPLACE INTO shot_extra(shot_id, v, contrast) VALUES(?,?,?)",
                            (sid, FX_VERSION, q["contrast"]))
                log.debug("shot %d: %d faces in %.0fms", sid, len(faces), res["secs"] * 1000)
            if progress:
                progress("analyze", done, rep.pending)
            con.commit()  # per photo: the write lock must stay free for someone browsing meanwhile (WAL: cheap)
            if time.perf_counter() - last_log > 10 or done == rep.pending:
                last_log = time.perf_counter()
                el = time.perf_counter() - t_start
                log.info("analyze %d/%d (%.1f photos/s, %d faces so far, %d failed)", done, rep.pending,
                         done / el, rep.faces, rep.failed)
    con.commit()
    con.close()
    rep.secs = time.perf_counter() - t_start
    rep.stage_secs = {k: round(v, 1) for k, v in timing.items()}
    log.info("analyze done: ok=%d failed=%d faces=%d previews=%d in %.1fs; summed per-stage secs %s",
             rep.ok, rep.failed, rep.faces, rep.previews_written, rep.secs, rep.stage_secs)
    return rep



def enrich(cat: Catalog, workers: int = 12) -> dict:
    """Fill v5 quality extras for faces analyzed by an older version, IN PLACE: faces keep their ids, so
    names, merges and manual fixes are untouched. Reads the preview cache (falls back to the original,
    read-only). Logs carry counts only."""
    t0 = time.perf_counter()
    roots = {rid: p for rid, p in cat.roots()}
    con = cat.connect()
    gone = con.execute("DELETE FROM face_extra WHERE face_id NOT IN (SELECT id FROM faces)").rowcount
    con.execute("DELETE FROM shot_extra WHERE shot_id NOT IN (SELECT shot_id FROM analysis)")
    rows = con.execute(
        "SELECT s.id AS sid, a.fp, a.kind, f.root_id, f.relpath FROM shots s"
        " JOIN analysis an ON an.shot_id = s.id AND an.error IS NULL"
        " JOIN assets a ON a.id = s.preview_asset_id"
        " LEFT JOIN files f ON f.id = (SELECT MIN(id) FROM files WHERE asset_id=a.id AND missing=0)"
        " WHERE s.kind='photo' AND ("
        "  NOT EXISTS (SELECT 1 FROM shot_extra x WHERE x.shot_id=s.id AND x.v>=?)"
        "  OR EXISTS (SELECT 1 FROM faces fc LEFT JOIN face_extra fx ON fx.face_id=fc.id"
        "             WHERE fc.shot_id=s.id AND (fx.face_id IS NULL OR fx.v<?)))",
        (FX_VERSION, FX_VERSION),
    ).fetchall()
    faces_of: dict[int, list] = {}
    if rows:
        want = {r["sid"] for r in rows}
        for fr in con.execute("SELECT id, shot_id, x, y, w, h, kps FROM faces"):
            if fr["shot_id"] in want:
                faces_of.setdefault(fr["shot_id"], []).append(fr)
    log.info("enrich: %d photos need quality extras (%d stale rows dropped)", len(rows), gone)
    if not rows:
        con.commit()
        con.close()
        return {"photos": 0, "faces": 0, "secs": 0.0}

    expr = Expressions()

    def job(r) -> dict:
        sid = r["sid"]
        try:
            pv = cat.preview_path(r["fp"])
            if pv.exists():
                im, _d, _src = open_oriented(str(pv), "jpeg", ANALYSIS_SIDE)
            elif r["root_id"] in roots:
                im, _d, _src = open_oriented(Catalog.join(roots[r["root_id"]], r["relpath"]), r["kind"], ANALYSIS_SIDE)
            else:
                return {"sid": sid, "ok": False, "err": "offline"}
            rgb = np.asarray(im)
            gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
            h, w = gray.shape
            out = []
            for fr in faces_of.get(sid, []):
                kps = np.array(json.loads(fr["kps"]), dtype=np.float32) * np.array([w, h], dtype=np.float32)
                box = np.array([fr["x"] * w, fr["y"] * h, (fr["x"] + fr["w"]) * w, (fr["y"] + fr["h"]) * h], dtype=np.float32)
                f = Face(box=box, kps=kps, score=1.0)
                measure_face(rgb, gray, f, expr)
                out.append(_extra_row(fr["id"], f))
            return {"sid": sid, "ok": True, "rows": out, "contrast": float(gray.std() / 255)}
        except Exception as e:  # noqa: BLE001 - one bad image must not stop the pass
            return {"sid": sid, "ok": False, "err": type(e).__name__}

    done = nfaces = failed = 0
    last = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(job, rows):
            done += 1
            if not res["ok"]:
                failed += 1
                log.warning("enrich failed for shot %d: %s", res["sid"], res["err"])
                continue
            _write_extras(con, res["rows"])
            nfaces += len(res["rows"])
            con.execute("INSERT OR REPLACE INTO shot_extra(shot_id, v, contrast) VALUES(?,?,?)",
                        (res["sid"], FX_VERSION, res["contrast"]))
            if done % 200 == 0:
                con.commit()
            if time.perf_counter() - last > 10:
                last = time.perf_counter()
                log.info("enrich %d/%d (%d faces)", done, len(rows), nfaces)
    con.commit()
    con.close()
    secs = time.perf_counter() - t0
    log.info("enrich done: %d photos, %d faces, %d failed in %.1fs", done - failed, nfaces, failed, secs)
    return {"photos": done - failed, "faces": nfaces, "failed": failed, "secs": round(secs, 1)}
