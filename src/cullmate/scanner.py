"""Library scan: walk -> fingerprint -> dedupe into assets -> metadata -> shots -> thumbnails.

Every stage is incremental: unchanged files (same size and mtime) are skipped on rescans.
Logs reference opaque IDs and counts only.
"""

from __future__ import annotations

import json
import logging
import multiprocessing
import os
import sqlite3
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

import xxhash

from . import config, safety
from .catalog import Catalog
from .media import thumb_job
from .meta import meta_job

log = logging.getLogger(__name__)

CHUNK = 64 * 1024
# spawn: LibRaw uses OpenMP, which can deadlock after fork; spawn is also what Windows uses.
MP = multiprocessing.get_context("spawn")
Progress = Callable[[str, int, int], None]


@dataclass
class ScanReport:
    roots_scanned: int = 0
    roots_unavailable: int = 0
    files_seen: int = 0
    files_new: int = 0
    files_changed: int = 0
    files_missing: int = 0
    skipped_hidden: int = 0
    skipped_retouched: int = 0   # cullmate's own retouched copies (in "retouched" folders): not photos to catalog
    skipped_unknown_ext: int = 0
    assets_new: int = 0
    duplicate_files: int = 0
    fp_collisions_verified: int = 0
    meta_ok: int = 0
    meta_failed: int = 0
    shots_new: int = 0
    pairs_new: int = 0
    thumbs_ok: int = 0
    thumbs_failed: int = 0
    timings: dict[str, float] = field(default_factory=dict)


def _noop(stage: str, done: int, total: int) -> None:
    pass


# --------------------------------------------------------------------------------------------
# fingerprints


def quick_fp(path: str, size: int) -> str:
    h = xxhash.xxh3_128()
    h.update(size.to_bytes(8, "little"))
    with open(path, "rb") as f:
        if size <= 3 * CHUNK:
            h.update(f.read())
        else:
            h.update(f.read(CHUNK))
            f.seek(size // 2)
            h.update(f.read(CHUNK))
            f.seek(size - CHUNK)
            h.update(f.read(CHUNK))
    return h.hexdigest()


def full_fp(path: str) -> str:
    h = xxhash.xxh3_128()
    with open(path, "rb") as f:
        while True:
            b = f.read(4 * 1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


# --------------------------------------------------------------------------------------------
# stage 1: walk


def _own_retouched(abs_dir: str) -> set[str]:
    """files cullmate created in a "retouched" folder (listed in its marker); the user's own files there still count"""
    if os.path.basename(abs_dir).lower() != safety.RETOUCH_DIR:
        return set()
    try:
        with open(os.path.join(abs_dir, safety.RETOUCH_MARKER), encoding="utf-8") as f:
            return set(json.load(f).get("created", []))
    except (OSError, ValueError):
        return set()


def _walk_root(con: sqlite3.Connection, root_id: int, root_path: str, scan_id: int, rep: ScanReport) -> None:
    folders: dict[str, int] = {
        r["relpath"]: r["id"] for r in con.execute("SELECT id, relpath FROM folders WHERE root_id=?", (root_id,))
    }
    existing: dict[str, tuple[int, int, int]] = {
        r["relpath"]: (r["id"], r["size"], r["mtime_ns"])
        for r in con.execute("SELECT id, relpath, size, mtime_ns FROM files WHERE root_id=?", (root_id,))
    }

    def folder_id(rel: str) -> int:
        fid = folders.get(rel)
        if fid is not None:
            return fid
        parent = None
        if rel:
            parent = folder_id(rel.rsplit("/", 1)[0] if "/" in rel else "")
        name = rel.rsplit("/", 1)[-1] if rel else ""
        cur = con.execute(
            "INSERT INTO folders(root_id, relpath, parent_id, name) VALUES(?,?,?,?)", (root_id, rel, parent, name)
        )
        folders[rel] = int(cur.lastrowid)
        return folders[rel]

    unchanged_ids: list[int] = []
    stack = [""]
    while stack:
        rel_dir = stack.pop()
        abs_dir = Catalog.join(root_path, rel_dir) if rel_dir else root_path
        try:
            entries = list(os.scandir(abs_dir))
        except OSError as e:
            log.warning("cannot list a folder under root %d: %s", root_id, type(e).__name__)
            continue
        fid = folder_id(rel_dir)
        own = _own_retouched(abs_dir)
        for ent in entries:
            name = ent.name
            if ent.is_dir(follow_symlinks=False):
                if name.startswith(".") or name.lower() in config.SKIP_DIRS:
                    continue
                stack.append(f"{rel_dir}/{name}" if rel_dir else name)
                continue
            if not ent.is_file(follow_symlinks=False):
                continue
            if name.startswith("."):  # dotfiles, incl. macOS AppleDouble "._*" junk
                rep.skipped_hidden += 1
                continue
            if name in own:  # a retouched copy cullmate saved next to its original: a version, not another photo
                rep.skipped_retouched += 1
                continue
            stem, dot, ext = name.rpartition(".")
            kind = config.kind_for_ext(ext) if dot else None
            if kind is None:
                rep.skipped_unknown_ext += 1
                continue
            st = ent.stat(follow_symlinks=False)
            rel = f"{rel_dir}/{name}" if rel_dir else name
            rep.files_seen += 1
            prev = existing.get(rel)
            if prev is not None and prev[1] == st.st_size and prev[2] == st.st_mtime_ns:
                unchanged_ids.append(prev[0])
                continue
            if prev is None:
                rep.files_new += 1
                con.execute(
                    "INSERT INTO files(root_id, folder_id, relpath, name, stem, ext, kind, size, mtime_ns, scan_id)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (root_id, fid, rel, name, stem, ext.lower(), kind, st.st_size, st.st_mtime_ns, scan_id),
                )
            else:
                rep.files_changed += 1
                con.execute(
                    "UPDATE files SET size=?, mtime_ns=?, qfp=NULL, ffp=NULL, asset_id=NULL, missing=0, scan_id=?"
                    " WHERE id=?",
                    (st.st_size, st.st_mtime_ns, scan_id, prev[0]),
                )
    for i in range(0, len(unchanged_ids), 900):
        batch = unchanged_ids[i : i + 900]
        con.execute(
            f"UPDATE files SET scan_id=?, missing=0 WHERE id IN ({','.join('?' * len(batch))})", (scan_id, *batch)
        )
    cur = con.execute("UPDATE files SET missing=1 WHERE root_id=? AND scan_id<>? AND missing=0", (root_id, scan_id))
    rep.files_missing += cur.rowcount
    con.commit()


# --------------------------------------------------------------------------------------------
# stage 2: fingerprints and assets


def _fingerprint(con: sqlite3.Connection, roots: dict[int, str], rep: ScanReport, progress: Progress) -> None:
    rows = con.execute(
        "SELECT id, root_id, relpath, size FROM files WHERE qfp IS NULL AND missing=0 AND root_id IN (%s)"
        % ",".join(str(r) for r in roots)
    ).fetchall()
    total = len(rows)
    log.info("fingerprint: %d files pending", total)
    if not total:
        return

    def job(r: sqlite3.Row) -> tuple[int, str | None]:
        try:
            return r["id"], quick_fp(Catalog.join(roots[r["root_id"]], r["relpath"]), r["size"])
        except OSError as e:
            log.warning("fingerprint failed for file %d: %s", r["id"], type(e).__name__)
            return r["id"], None

    done = 0
    with ThreadPoolExecutor(max_workers=16) as ex:
        for fid, qfp in ex.map(job, rows):
            if qfp:
                con.execute("UPDATE files SET qfp=? WHERE id=?", (qfp, fid))
            done += 1
            progress("fingerprint", done, total)
            if done % 500 == 0 or done == total:
                con.commit()
                log.debug("fingerprint progress %d/%d", done, total)
    con.commit()


def _assign_assets(con: sqlite3.Connection, roots: dict[int, str], rep: ScanReport) -> None:
    pending = con.execute(
        "SELECT id, root_id, relpath, kind, size, qfp FROM files"
        " WHERE asset_id IS NULL AND qfp IS NOT NULL AND missing=0 ORDER BY id"
    ).fetchall()
    log.info("assets: %d files to assign", len(pending))

    def path_of(row) -> str:
        return Catalog.join(roots[row["root_id"]], row["relpath"])

    def ensure_ffp(file_row) -> str:
        if file_row["ffp"]:
            return file_row["ffp"]
        f = full_fp(path_of(file_row))
        con.execute("UPDATE files SET ffp=? WHERE id=?", (f, file_row["id"]))
        return f

    for r in pending:
        a = con.execute("SELECT id, kind FROM assets WHERE fp=?", (r["qfp"],)).fetchone()
        if a is None:
            cur = con.execute("INSERT INTO assets(fp, kind, size) VALUES(?,?,?)", (r["qfp"], r["kind"], r["size"]))
            con.execute("UPDATE files SET asset_id=? WHERE id=?", (cur.lastrowid, r["id"]))
            rep.assets_new += 1
            continue
        if r["kind"] == "video":
            # Videos are huge and only listed in v1; size + 3-chunk hash is trusted for identity.
            con.execute("UPDATE files SET asset_id=? WHERE id=?", (a["id"], r["id"]))
            rep.duplicate_files += 1
            continue
        other = con.execute(
            "SELECT id, root_id, relpath, ffp FROM files WHERE asset_id=? AND missing=0 AND id<>? LIMIT 1",
            (a["id"], r["id"]),
        ).fetchone()
        rep.fp_collisions_verified += 1
        try:
            new_full = ensure_ffp(dict(r) | {"ffp": None})
            same = other is None or ensure_ffp(other) == new_full
        except OSError as e:
            log.warning("full hash failed for file %d: %s", r["id"], type(e).__name__)
            continue
        if same:
            con.execute("UPDATE files SET asset_id=? WHERE id=?", (a["id"], r["id"]))
            rep.duplicate_files += 1
            log.debug("file %d is an exact duplicate of asset %d", r["id"], a["id"])
        else:
            fp2 = f"{r['qfp']}:{new_full[:16]}"
            b = con.execute("SELECT id FROM assets WHERE fp=?", (fp2,)).fetchone()
            if b is None:
                cur = con.execute("INSERT INTO assets(fp, kind, size) VALUES(?,?,?)", (fp2, r["kind"], r["size"]))
                aid = cur.lastrowid
                rep.assets_new += 1
            else:
                aid = b["id"]
            con.execute("UPDATE files SET asset_id=? WHERE id=?", (aid, r["id"]))
            log.info("quick-fp collision resolved by full hash for file %d", r["id"])
    con.commit()


# --------------------------------------------------------------------------------------------
# stage 3: metadata


def _asset_paths(con: sqlite3.Connection, roots: dict[int, str], where: str) -> list[tuple[int, str, str]]:
    rows = con.execute(
        "SELECT a.id AS aid, a.kind AS kind, f.root_id AS root_id, f.relpath AS relpath FROM assets a"
        " JOIN files f ON f.id = (SELECT MIN(id) FROM files WHERE asset_id=a.id AND missing=0)"
        f" WHERE {where}"
    ).fetchall()
    return [(r["aid"], Catalog.join(roots[r["root_id"]], r["relpath"]), r["kind"]) for r in rows if r["root_id"] in roots]


def _metadata(con: sqlite3.Connection, roots: dict[int, str], workers: int, rep: ScanReport, progress: Progress) -> None:
    jobs = _asset_paths(con, roots, "a.meta_state=0")
    total = len(jobs)
    log.info("metadata: %d assets pending", total)
    if not total:
        return
    cols = ("taken_at", "taken_at_raw", "subsec", "camera_make", "camera_model", "camera_serial",
            "lens", "iso", "exposure", "fnumber", "focal", "orientation", "width", "height")
    done = 0
    with ProcessPoolExecutor(max_workers=workers, mp_context=MP) as ex:
        for aid, meta, err in ex.map(meta_job, jobs, chunksize=16):
            done += 1
            if meta is None:
                rep.meta_failed += 1
                con.execute("UPDATE assets SET meta_state=2 WHERE id=?", (aid,))
                log.warning("metadata failed for asset %d: %s", aid, err)
            else:
                rep.meta_ok += 1
                present = [c for c in cols if c in meta]
                con.execute(
                    f"UPDATE assets SET {', '.join(f'{c}=?' for c in present)}, meta_state=1 WHERE id=?",
                    (*[meta[c] for c in present], aid),
                )
            progress("metadata", done, total)
            if done % 500 == 0 or done == total:
                con.commit()
                log.debug("metadata progress %d/%d", done, total)
    con.commit()


# --------------------------------------------------------------------------------------------
# stage 4: shots (RAW+JPEG pairing)


def _time_key(a: sqlite3.Row) -> str | None:
    if not a["taken_at_raw"]:
        return None
    return f"{a['taken_at_raw']}.{a['subsec'] or ''}"


def _camera_key(a: sqlite3.Row) -> str:
    return "|".join(x or "" for x in (a["camera_make"], a["camera_model"], a["camera_serial"]))


def _build_shots(con: sqlite3.Connection, rep: ScanReport) -> None:
    """Pair RAW and JPEG assets of the same capture. Never pairs on filename alone when a capture
    time exists, so files with colliding names from different cameras/cards stay separate."""
    assets = {r["id"]: r for r in con.execute("SELECT * FROM assets WHERE meta_state<>0")}
    files_by_asset: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for f in con.execute("SELECT id, asset_id, folder_id, stem FROM files WHERE missing=0 AND asset_id IS NOT NULL ORDER BY id"):
        files_by_asset[f["asset_id"]].append(f)

    def keys(a: sqlite3.Row) -> set[tuple]:
        tk = _time_key(a)
        out = set()
        for f in files_by_asset.get(a["id"], []):
            stem = f["stem"].lower()
            out.add(("t", stem, a["camera_model"] or "", tk) if tk else ("f", f["folder_id"], stem))
        return out

    shots = {r["id"]: dict(r) for r in con.execute("SELECT id, jpeg_asset_id, raw_asset_id FROM shots")}
    raw_index: dict[tuple, list[int]] = defaultdict(list)
    jpeg_index: dict[tuple, list[int]] = defaultdict(list)
    for a in assets.values():
        if a["kind"] == "raw":
            for k in keys(a):
                raw_index[k].append(a["id"])
        elif a["kind"] == "jpeg":
            for k in keys(a):
                jpeg_index[k].append(a["id"])

    now = time.time()
    shot_of: dict[int, int | None] = {aid: a["shot_id"] for aid, a in assets.items()}

    def first_folder(aid: int) -> int | None:
        fl = files_by_asset.get(aid)
        return fl[0]["folder_id"] if fl else None

    def new_shot(kind: str, jpeg: int | None, raw: int | None, other: int | None) -> int:
        base = assets[jpeg or raw or other]  # type: ignore[index]
        cur = con.execute(
            "INSERT INTO shots(kind, jpeg_asset_id, raw_asset_id, other_asset_id, preview_asset_id, folder_id,"
            " taken_at, camera_key, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (kind, jpeg, raw, other, jpeg or raw or other, first_folder(base["id"]), base["taken_at"],
             _camera_key(base), now),
        )
        sid = int(cur.lastrowid)
        for aid in (jpeg, raw, other):
            if aid:
                con.execute("UPDATE assets SET shot_id=? WHERE id=?", (sid, aid))
                shot_of[aid] = sid
        rep.shots_new += 1
        return sid

    # 1) pending JPEGs: pair with a RAW that is unassigned or sits in a shot missing its JPEG
    for aid, a in assets.items():
        if a["kind"] != "jpeg" or shot_of[aid] is not None or not files_by_asset.get(aid):
            continue
        partner = None
        for k in keys(a):
            for rid in raw_index.get(k, []):
                sid = shot_of.get(rid)
                if sid is None or (sid in shots and shots[sid]["jpeg_asset_id"] is None):
                    partner = rid
                    break
            if partner:
                break
        if partner is None:
            continue
        sid = shot_of.get(partner)
        if sid is None:
            new_shot("photo", aid, partner, None)
        else:
            con.execute(
                "UPDATE shots SET jpeg_asset_id=?, preview_asset_id=?, updated_at=? WHERE id=?", (aid, aid, now, sid)
            )
            con.execute("UPDATE assets SET shot_id=? WHERE id=?", (sid, aid))
            shot_of[aid] = sid
            shots[sid]["jpeg_asset_id"] = aid
        rep.pairs_new += 1

    # 2) pending RAWs: attach to a shot that has a matching JPEG but no RAW
    for aid, a in assets.items():
        if a["kind"] != "raw" or shot_of[aid] is not None or not files_by_asset.get(aid):
            continue
        attached = False
        for k in keys(a):
            for jid in jpeg_index.get(k, []):
                sid = shot_of.get(jid)
                if sid is not None and sid in shots and shots[sid]["raw_asset_id"] is None:
                    con.execute("UPDATE shots SET raw_asset_id=?, updated_at=? WHERE id=?", (aid, now, sid))
                    con.execute("UPDATE assets SET shot_id=? WHERE id=?", (sid, aid))
                    shot_of[aid] = sid
                    shots[sid]["raw_asset_id"] = aid
                    rep.pairs_new += 1
                    attached = True
                    break
            if attached:
                break

    # 3) everything else becomes a single shot
    for aid, a in assets.items():
        if shot_of[aid] is not None or not files_by_asset.get(aid):
            continue
        k = a["kind"]
        if k == "jpeg":
            new_shot("photo", aid, None, None)
        elif k == "raw":
            new_shot("photo", None, aid, None)
        elif k == "video":
            new_shot("video", None, None, aid)
        else:
            new_shot("photo", None, None, aid)
    con.commit()
    _refresh_shot_folders(con)


def _refresh_shot_folders(con: sqlite3.Connection) -> None:
    """Primary folder of a shot = the folder holding most of its files (so a RAW+JPEG pair in Card1
    wins over a lone backup copy elsewhere). Shots still appear under every folder they have files in."""
    best: dict[int, tuple[int, int]] = {}
    for r in con.execute(
        "SELECT a.shot_id AS sid, f.folder_id AS fid, COUNT(*) AS n FROM files f JOIN assets a ON a.id=f.asset_id"
        " WHERE f.missing=0 AND a.shot_id IS NOT NULL GROUP BY a.shot_id, f.folder_id ORDER BY a.shot_id, f.folder_id"
    ):
        cur = best.get(r["sid"])
        if cur is None or r["n"] > cur[1]:
            best[r["sid"]] = (r["fid"], r["n"])
    con.executemany("UPDATE shots SET folder_id=? WHERE id=? AND folder_id IS NOT ?",
                    [(fid, sid, fid) for sid, (fid, _n) in best.items()])
    con.commit()
    log.debug("shot primary folders refreshed for %d shots", len(best))


# --------------------------------------------------------------------------------------------
# stage 5: thumbnails


def _thumbnails(cat: Catalog, con: sqlite3.Connection, roots: dict[int, str], workers: int,
                rep: ScanReport, progress: Progress) -> None:
    rows = _asset_paths(
        con, roots,
        "a.thumb_state=0 AND a.kind<>'video' AND a.id IN (SELECT preview_asset_id FROM shots)",
    )
    fps = {r["id"]: r["fp"] for r in con.execute("SELECT id, fp FROM assets WHERE thumb_state=0")}
    jobs = []
    for aid, path, kind in rows:
        out = cat.thumb_path(fps[aid])
        if out.exists():
            con.execute("UPDATE assets SET thumb_state=1 WHERE id=?", (aid,))
            continue
        jobs.append((aid, path, kind, str(out), config.THUMB_SIDE, 80))
    con.commit()
    total = len(jobs)
    log.info("thumbnails: %d pending (workers=%d)", total, workers)
    if not total:
        return
    done = 0
    t0 = time.perf_counter()
    src_counts: dict[str, int] = defaultdict(int)
    slow = 0.0
    with ProcessPoolExecutor(max_workers=workers, mp_context=MP) as ex:
        for aid, ok, secs, w, h, src, err in ex.map(thumb_job, jobs, chunksize=4):
            done += 1
            slow = max(slow, secs)
            if ok:
                rep.thumbs_ok += 1
                src_counts[src] += 1
                con.execute(
                    "UPDATE assets SET thumb_state=1, width=COALESCE(width, ?), height=COALESCE(height, ?) WHERE id=?",
                    (w or None, h or None, aid),
                )
            else:
                rep.thumbs_failed += 1
                con.execute("UPDATE assets SET thumb_state=2 WHERE id=?", (aid,))
                log.warning("thumbnail failed for asset %d: %s", aid, err)
            progress("thumbnails", done, total)
            if done % 250 == 0 or done == total:
                con.commit()
                rate = done / max(time.perf_counter() - t0, 1e-6)
                log.info("thumbnails %d/%d (%.1f/s)", done, total, rate)
    con.commit()
    log.info("thumbnail sources: %s; slowest single job %.2fs", dict(src_counts), slow)


# --------------------------------------------------------------------------------------------


def scan(cat: Catalog, workers: int | None = None, progress: Progress | None = None,
         thumbnails: bool = True) -> ScanReport:
    progress = progress or _noop
    workers = min(workers or max(2, (os.cpu_count() or 4) - 2), 60)  # Windows allows 61 at most
    rep = ScanReport()
    con = cat.connect()
    scan_id = int(time.time() * 1000)
    try:
        roots: dict[int, str] = {}
        t = time.perf_counter()
        for rid, path in cat.roots():
            if not os.path.isdir(path):
                rep.roots_unavailable += 1
                log.warning("root %d unavailable (drive unplugged?); its files are left untouched", rid)
                continue
            roots[rid] = path
            _walk_root(con, rid, path, scan_id, rep)
            rep.roots_scanned += 1
        rep.timings["walk"] = time.perf_counter() - t
        log.info(
            "walk: roots=%d seen=%d new=%d changed=%d missing=%d hidden_skipped=%d retouched_skipped=%d unknown_ext=%d (%.1fs)",
            rep.roots_scanned, rep.files_seen, rep.files_new, rep.files_changed, rep.files_missing,
            rep.skipped_hidden, rep.skipped_retouched, rep.skipped_unknown_ext, rep.timings["walk"],
        )
        if not roots:
            return rep

        t = time.perf_counter()
        _fingerprint(con, roots, rep, progress)
        _assign_assets(con, roots, rep)
        rep.timings["fingerprint"] = time.perf_counter() - t
        log.info(
            "assets: new=%d duplicate_files=%d collisions_verified=%d (%.1fs)",
            rep.assets_new, rep.duplicate_files, rep.fp_collisions_verified, rep.timings["fingerprint"],
        )

        t = time.perf_counter()
        _metadata(con, roots, workers, rep, progress)
        rep.timings["metadata"] = time.perf_counter() - t
        log.info("metadata: ok=%d failed=%d (%.1fs)", rep.meta_ok, rep.meta_failed, rep.timings["metadata"])

        t = time.perf_counter()
        _build_shots(con, rep)
        rep.timings["shots"] = time.perf_counter() - t
        log.info("shots: new=%d raw+jpeg pairs=%d (%.2fs)", rep.shots_new, rep.pairs_new, rep.timings["shots"])

        if thumbnails:
            t = time.perf_counter()
            _thumbnails(cat, con, roots, workers, rep, progress)
            rep.timings["thumbnails"] = time.perf_counter() - t
            log.info("thumbnails: ok=%d failed=%d (%.1fs)", rep.thumbs_ok, rep.thumbs_failed, rep.timings["thumbnails"])
        return rep
    finally:
        con.close()
