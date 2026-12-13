"""Local web server. Binds to 127.0.0.1 only, serves the bundled UI, no external resources."""

from __future__ import annotations

import logging
import mimetypes
import os
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import (
    api_cull,
    api_events,
    api_people,
    api_retouch,
    api_selection,
    config,
    cull,
    selection,
)
from .catalog import Catalog
from .media import thumb_job

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).parent / "web"
IMMUTABLE = {"Cache-Control": "public, max-age=31536000, immutable"}
CSP = (
    "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; connect-src 'self'; font-src 'self'; object-src 'none'; frame-ancestors 'none'"
)
# Windows takes these from the registry, where another program may have set .js to text/plain; the browser then
# refuses to run the UI (we send nosniff) and the page stays blank.
for _ext, _type in ((".js", "text/javascript"), (".css", "text/css"), (".svg", "image/svg+xml"), (".woff2", "font/woff2")):
    mimetypes.add_type(_type, _ext)
FOLDER_ROLES = {"auto", "event", "camera", "person", "none", "ignore"}


class MarkBody(BaseModel):
    ids: list[int]
    rating: int | None = None
    flag: int | None = None


class FolderBody(BaseModel):
    role: str | None = None
    label: str | None = None


def _display_name(first_file: dict[int, str], r) -> str:
    """'DSC01234.JPG + ARW' for a pair with one stem, both names when stems differ, else the one name."""
    j = first_file.get(r["jpeg_asset_id"]) if r["jpeg_asset_id"] else None
    w = first_file.get(r["raw_asset_id"]) if r["raw_asset_id"] else None
    o = first_file.get(r["other_asset_id"]) if r["other_asset_id"] else None
    if j and w:
        js, _, _ = j.rpartition(".")
        ws, _, wx = w.rpartition(".")
        return f"{j} + {wx}" if js == ws else f"{j} + {w}"
    return j or w or o or ""


def secure_app() -> FastAPI:
    """A FastAPI app with the rules every cullmate page follows: local host names only, no cross-site writes, CSP."""
    app = FastAPI(title="cullmate", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method not in ("GET", "HEAD") and request.headers.get("x-cullmate") != "1":
            # Custom header forces a CORS preflight, which we never grant: blocks cross-site writes.
            return JSONResponse({"detail": "missing x-cullmate header"}, status_code=403)
        t0 = time.perf_counter()
        resp = await call_next(request)
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        dt = (time.perf_counter() - t0) * 1000
        if request.url.path.startswith("/api/") and dt > 200:
            log.info("slow request %s %s %.0fms", request.method, request.url.path, dt)
        return resp

    return app


def mount_ui(app: FastAPI) -> None:
    """Serve the built UI on /. Call last: it answers every path that has no route."""
    if (WEB_DIR / "index.html").exists():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    else:
        @app.get("/")
        def no_ui():
            return Response("UI not built. Run: cd frontend && npm install && npm run build", media_type="text/plain")


def create_app(cat: Catalog) -> FastAPI:
    app = secure_app()

    @contextmanager
    def db() -> Iterator[sqlite3.Connection]:
        con = cat.connect()
        try:
            yield con
        finally:
            con.close()

    api_people.register(app, cat, db)
    api_events.register(app, db)
    api_selection.register(app, cat, db)
    api_cull.register(app, cat, db)
    api_retouch.register(app, cat, db)

    def asset_source(con: sqlite3.Connection, asset_id: int) -> tuple[str, str, str]:
        row = con.execute(
            "SELECT a.fp, a.kind, r.path AS root, f.relpath FROM assets a"
            " JOIN files f ON f.id = (SELECT MIN(id) FROM files WHERE asset_id=a.id AND missing=0)"
            " JOIN roots r ON r.id = f.root_id WHERE a.id=?",
            (asset_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "asset not found or offline")
        return row["fp"], row["kind"], Catalog.join(row["root"], row["relpath"])

    # -- API -------------------------------------------------------------------------------

    @app.get("/api/catalog")
    def catalog_info():
        with db() as con:
            q = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
            return {
                "name": cat.name,
                "key": cat.key(),
                "links": selection.links_supported(),
                "roots": [{"id": rid, "path": p, "online": Path(p).is_dir()} for rid, p in cat.roots()],
                "counts": {
                    "files": q("SELECT COUNT(*) FROM files WHERE missing=0"),
                    "shots": q("SELECT COUNT(*) FROM shots"),
                    "photos": q("SELECT COUNT(*) FROM shots WHERE kind='photo'"),
                    "videos": q("SELECT COUNT(*) FROM shots WHERE kind='video'"),
                    "pairs": q("SELECT COUNT(*) FROM shots WHERE jpeg_asset_id IS NOT NULL AND raw_asset_id IS NOT NULL"),
                    "duplicate_files": q(
                        "SELECT COUNT(*) - COUNT(DISTINCT asset_id) FROM files WHERE missing=0 AND asset_id IS NOT NULL"
                    ),
                    "picks": q("SELECT COUNT(*) FROM shots WHERE flag=1"),
                    "rejects": q("SELECT COUNT(*) FROM shots WHERE flag=-1"),
                },
            }

    @app.get("/api/folders")
    def folders():
        with db() as con:
            counts = defaultdict(int)
            for r in con.execute("SELECT folder_id, COUNT(*) AS n FROM shots GROUP BY folder_id"):
                counts[r["folder_id"]] = r["n"]
            rows = con.execute(
                "SELECT id, root_id, relpath, parent_id, name, role, label FROM folders ORDER BY root_id, relpath"
            ).fetchall()
            return [dict(r) | {"shots": counts.get(r["id"], 0)} for r in rows]

    @app.patch("/api/folders/{folder_id}")
    def update_folder(folder_id: int, body: FolderBody):
        if body.role is not None and body.role not in FOLDER_ROLES:
            raise HTTPException(400, "bad role")
        with db() as con:
            if body.role is not None:
                con.execute("UPDATE folders SET role=? WHERE id=?", (body.role, folder_id))
            if body.label is not None:
                con.execute("UPDATE folders SET label=? WHERE id=?", (body.label.strip() or None, folder_id))
            con.commit()
        log.info("folder %d updated (role=%s, label_set=%s)", folder_id, body.role, body.label is not None)
        return {"ok": True}

    @app.get("/api/shots")
    def shots():
        """All shots as compact columns; the client filters/sorts in memory (fast for 100k)."""
        t0 = time.perf_counter()
        with db() as con:
            nfiles = {
                r["asset_id"]: r["n"]
                for r in con.execute(
                    "SELECT asset_id, COUNT(*) AS n FROM files WHERE missing=0 AND asset_id IS NOT NULL GROUP BY asset_id"
                )
            }
            rows = con.execute(
                "SELECT s.id, s.kind, s.folder_id, s.taken_at, s.rating, s.flag, s.jpeg_asset_id, s.raw_asset_id,"
                " s.other_asset_id, s.preview_asset_id, a.thumb_state, a.width, a.height"
                " FROM shots s JOIN assets a ON a.id = s.preview_asset_id"
                " LEFT JOIN shot_groups sg ON sg.shot_id = s.id"
                " ORDER BY COALESCE(sg.t_eff, s.taken_at, 1e18), s.id"
            ).fetchall()
            first_file = {
                r[0]: r[1].replace("\\", "/").rsplit("/", 1)[-1]
                for r in con.execute(
                    "SELECT asset_id, relpath FROM files WHERE id IN"
                    " (SELECT MIN(id) FROM files WHERE missing=0 AND asset_id IS NOT NULL GROUP BY asset_id)"
                )
            }
            in_folders: dict[int, list[int]] = defaultdict(list)
            for r in con.execute(
                "SELECT DISTINCT a.shot_id AS sid, f.folder_id AS fid FROM files f JOIN assets a ON a.id=f.asset_id"
                " WHERE f.missing=0 AND a.shot_id IS NOT NULL"
            ):
                in_folders[r["sid"]].append(r["fid"])
            analysis = {
                r["shot_id"]: (r["sharpness"], r["n_faces"])
                for r in con.execute("SELECT shot_id, sharpness, n_faces FROM analysis WHERE error IS NULL")
            }
            ppl = api_people.shot_people_columns(con)
            culled = cull.grid_columns(con)
            groups = {
                r[0]: (r[1], r[2], r[3], r[4], r[5])
                for r in con.execute("SELECT shot_id, t_eff, event_id, stack_id, stack_size, stack_best FROM shot_groups")
            }
            out = {k: [] for k in ("id", "kind", "folder", "folders", "t", "rating", "flag", "raw", "jpeg", "dup", "p",
                                   "thumb", "w", "h", "an", "sharp", "nf", "people", "closed", "smile",
                                   "te", "ev", "st", "sn", "sb", "name", "ex", "gr", "cv", "ci", "cb", "ck", "q")}
            for r in rows:
                assets = [a for a in (r["jpeg_asset_id"], r["raw_asset_id"], r["other_asset_id"]) if a]
                dup = sum(max(0, nfiles.get(a, 1) - 1) for a in assets)
                out["id"].append(r["id"])
                out["kind"].append(r["kind"])
                out["folder"].append(r["folder_id"])
                out["folders"].append(in_folders.get(r["id"]) or ([r["folder_id"]] if r["folder_id"] else []))
                out["t"].append(r["taken_at"])
                out["rating"].append(r["rating"])
                out["flag"].append(r["flag"])
                out["raw"].append(1 if r["raw_asset_id"] else 0)
                out["jpeg"].append(1 if r["jpeg_asset_id"] else 0)
                out["dup"].append(dup)
                out["p"].append(r["preview_asset_id"])
                out["thumb"].append(r["thumb_state"])
                out["w"].append(r["width"])
                out["h"].append(r["height"])
                an = analysis.get(r["id"])
                pp = ppl.get(r["id"])
                out["an"].append(1 if an else 0)
                out["sharp"].append(round(an[0], 3) if an and an[0] is not None else None)
                out["nf"].append(an[1] if an else 0)
                out["people"].append(pp["people"] if pp else [])
                out["closed"].append(pp["closed"] if pp else 0)
                out["smile"].append(round(pp["smile"], 2) if pp else 0)
                g = groups.get(r["id"])
                out["te"].append(g[0] if g else r["taken_at"])
                out["ev"].append(g[1] if g else None)
                out["st"].append(g[2] if g else None)
                out["sn"].append(g[3] if g else 1)
                out["sb"].append(g[4] if g else 1)
                out["name"].append(_display_name(first_file, r))
                out["ex"].append(pp["expr"] if pp else 0)
                out["gr"].append(round(pp["grin"], 2) if pp else 0)
                cu = culled.get(r["id"])
                out["cv"].append(cu[0] if cu else 0)
                out["ci"].append(cu[1] if cu else [])
                out["cb"].append(cu[2] if cu else None)
                out["ck"].append(cu[3] if cu else 0)
                out["q"].append(cu[4] if cu else None)
        log.debug("shots list: %d rows in %.0fms", len(out["id"]), (time.perf_counter() - t0) * 1000)
        return out

    @app.get("/api/shots/{shot_id}")
    def shot_detail(shot_id: int):
        with db() as con:
            s = con.execute("SELECT * FROM shots WHERE id=?", (shot_id,)).fetchone()
            if s is None:
                raise HTTPException(404)
            assets = []
            for role in ("jpeg_asset_id", "raw_asset_id", "other_asset_id"):
                aid = s[role]
                if not aid:
                    continue
                a = con.execute("SELECT * FROM assets WHERE id=?", (aid,)).fetchone()
                files = con.execute(
                    "SELECT f.id, f.relpath, f.size, f.missing, r.path AS root FROM files f"
                    " JOIN roots r ON r.id=f.root_id WHERE f.asset_id=? ORDER BY f.id",
                    (aid,),
                ).fetchall()
                assets.append(
                    {
                        "role": role.split("_")[0],
                        "asset": {k: a[k] for k in a.keys() if k not in ("fp",)},
                        "files": [
                            {"id": f["id"], "path": Catalog.join(f["root"], f["relpath"]), "size": f["size"],
                             "missing": bool(f["missing"])}
                            for f in files
                        ],
                    }
                )
            return {"shot": dict(s), "assets": assets}

    @app.post("/api/shots/{shot_id}/reveal")
    def reveal(shot_id: int):
        """Open the folder holding this photo in the system file manager (read-only: nothing is changed)."""
        with db() as con:
            rows = con.execute(
                "SELECT f.relpath, r.path AS root FROM shots s JOIN files f ON f.asset_id IN"
                " (s.jpeg_asset_id, s.raw_asset_id, s.other_asset_id) JOIN roots r ON r.id=f.root_id"
                " WHERE s.id=? AND f.missing=0 ORDER BY f.id",
                (shot_id,),
            ).fetchall()
        path = next((p for p in (Catalog.join(r["root"], r["relpath"]) for r in rows) if Path(p).exists()), None)
        if path is None:
            raise HTTPException(404, "file is offline or missing (is the drive connected?)")
        try:
            if sys.platform.startswith("win"):
                subprocess.Popen(["explorer", "/select,", str(Path(path))])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", path])
            else:
                subprocess.Popen(["xdg-open", str(Path(path).parent)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            raise HTTPException(500, f"could not open the file manager ({type(e).__name__})") from e
        log.info("revealed folder of shot %d in the file manager", shot_id)
        return {"ok": True}

    @app.post("/api/shots/mark")
    def mark(body: MarkBody):
        if not body.ids:
            return {"updated": 0}
        sets, vals = [], []
        if body.rating is not None:
            if not 0 <= body.rating <= 5:
                raise HTTPException(400, "rating must be 0..5")
            sets.append("rating=?")
            vals.append(body.rating)
        if body.flag is not None:
            if body.flag not in (-1, 0, 1):
                raise HTTPException(400, "flag must be -1, 0, 1")
            sets.append("flag=?")
            vals.append(body.flag)
        if not sets:
            raise HTTPException(400, "nothing to update")
        sets.append("updated_at=?")
        vals.append(time.time())
        n = 0
        with db() as con:
            for i in range(0, len(body.ids), 900):
                batch = body.ids[i : i + 900]
                cur = con.execute(
                    f"UPDATE shots SET {', '.join(sets)} WHERE id IN ({','.join('?' * len(batch))})", (*vals, *batch)
                )
                n += cur.rowcount
            con.commit()
        log.info("mark: %d shots (rating=%s flag=%s)", n, body.rating, body.flag)
        return {"updated": n}

    # -- images ----------------------------------------------------------------------------

    async def _render(asset_id: int, preview: bool) -> Path:
        with db() as con:
            fp, kind, src = asset_source(con, asset_id)
        if kind == "video":
            raise HTTPException(404, "videos have no thumbnail in v1")
        out = cat.preview_path(fp) if preview else cat.thumb_path(fp)
        if out.exists():
            return out
        side, quality = (config.PREVIEW_SIDE, 85) if preview else (config.THUMB_SIDE, 80)
        aid, ok, secs, *_rest, err = await run_in_threadpool(thumb_job, (asset_id, src, kind, str(out), side, quality))
        if not ok:
            log.warning("on-demand render failed for asset %d: %s", asset_id, err)
            raise HTTPException(500, "render failed")
        log.debug("rendered %s for asset %d in %.0fms", "preview" if preview else "thumb", asset_id, secs * 1000)
        return out

    @app.get("/img/thumb/{asset_id}")
    async def thumb(asset_id: int):
        return FileResponse(await _render(asset_id, False), media_type="image/jpeg", headers=IMMUTABLE)

    @app.get("/img/preview/{asset_id}")
    async def preview(asset_id: int):
        return FileResponse(await _render(asset_id, True), media_type="image/jpeg", headers=IMMUTABLE)

    @app.get("/img/original/{asset_id}")
    def original(asset_id: int):
        with db() as con:
            _fp, kind, src = asset_source(con, asset_id)
        if kind != "jpeg":
            raise HTTPException(415, "only JPEG originals are served")
        if not os.path.isfile(src):
            # the drive or folder that holds the library is not connected: say so instead of a 500
            log.warning("original of asset %d is not on disk (library folder offline?)", asset_id)
            raise HTTPException(404, "original is offline")
        return FileResponse(src, media_type="image/jpeg")

    mount_ui(app)
    return app
