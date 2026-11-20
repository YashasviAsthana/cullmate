"""People / faces API: list and edit persons, assign faces, merge, person finder, face crops."""

from __future__ import annotations

import logging
import sqlite3
import time
from typing import Callable, ContextManager

from fastapi import FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from PIL import Image
from pydantic import BaseModel

from . import cull, people, quality
from .catalog import Catalog
from .media import save_jpeg

log = logging.getLogger(__name__)

IMMUTABLE = {"Cache-Control": "public, max-age=31536000, immutable"}
EYES_CLOSED = quality.EYES_CLOSED
EYES_MIN_FACE = quality.EYES_MIN_FACE


class PersonPatch(BaseModel):
    name: str | None = None
    key: bool | None = None
    hidden: bool | None = None


class MergeBody(BaseModel):
    ids: list[int]
    into: int


class PairBody(BaseModel):
    a: int
    b: int


class AssignBody(BaseModel):
    face_ids: list[int]
    person_id: int | None = None   # None + new_person False = "not this person" (cleared)
    new_person: bool = False
    name: str | None = None


def shot_people_columns(con: sqlite3.Connection) -> dict[int, dict]:
    return quality.people_columns(con)


def register(app: FastAPI, cat: Catalog, db: Callable[[], ContextManager[sqlite3.Connection]]) -> None:
    faces_dir = cat.dir / "cache" / "faces"

    @app.get("/api/people")
    def list_people():
        with db() as con:
            rows = con.execute(
                "SELECT p.id, p.name, p.key, p.hidden, p.cover_face_id,"
                " COUNT(f.id) AS faces, COUNT(DISTINCT f.shot_id) AS shots"
                " FROM persons p LEFT JOIN faces f ON f.person_id = p.id GROUP BY p.id"
                " ORDER BY p.key DESC, shots DESC"
            ).fetchall()
            return [dict(r) for r in rows if r["faces"] > 0 or r["name"]]

    @app.patch("/api/people/{pid}")
    def patch_person(pid: int, body: PersonPatch):
        with db() as con:
            if con.execute("SELECT 1 FROM persons WHERE id=?", (pid,)).fetchone() is None:
                raise HTTPException(404)
            if body.name is not None:
                con.execute("UPDATE persons SET name=? WHERE id=?", (body.name.strip() or None, pid))
            if body.key is not None:
                con.execute("UPDATE persons SET key=? WHERE id=?", (int(body.key), pid))
            if body.hidden is not None:
                con.execute("UPDATE persons SET hidden=? WHERE id=?", (int(body.hidden), pid))
            con.commit()
        log.info("person %d updated (name_set=%s key=%s hidden=%s)", pid, body.name is not None, body.key, body.hidden)
        return {"ok": True}

    @app.post("/api/people/merge")
    def merge(body: MergeBody):
        src = [i for i in body.ids if i != body.into]
        if not src:
            return {"merged": 0}
        with db() as con:
            target = con.execute("SELECT * FROM persons WHERE id=?", (body.into,)).fetchone()
            if target is None:
                raise HTTPException(404, "target person not found")
            q = ",".join("?" * len(src))
            # Merging is an explicit user decision: the moved faces become confirmed for the target.
            con.execute(f"UPDATE faces SET person_id=?, assign='manual' WHERE person_id IN ({q})", (body.into, *src))
            if not target["name"]:
                named = con.execute(f"SELECT name FROM persons WHERE id IN ({q}) AND name IS NOT NULL LIMIT 1", src).fetchone()
                if named:
                    con.execute("UPDATE persons SET name=? WHERE id=?", (named["name"], body.into))
            con.execute(f"UPDATE persons SET key=MAX(key, (SELECT MAX(key) FROM persons WHERE id IN ({q}))) WHERE id=?", (*src, body.into))
            con.execute(f"DELETE FROM persons WHERE id IN ({q})", src)
            # Confirm the target's own auto faces too, so the merged identity is anchored.
            con.execute("UPDATE faces SET assign='manual' WHERE person_id=? AND assign='auto'", (body.into,))
            people.refresh_covers(con, [body.into])
            con.commit()
        log.info("merged %d persons into %d", len(src), body.into)
        return {"merged": len(src)}

    @app.get("/api/people/suggestions")
    def suggestions():
        with db() as con:
            return people.merge_suggestions(con)

    @app.post("/api/people/recluster")
    async def recluster_api():
        def run():
            with db() as con:
                st = people.recluster(con)
                cull.run(con)  # people moved: "same people in a better frame" changes
                return st
        return await run_in_threadpool(run)

    @app.post("/api/people/not-same")
    def not_same(body: PairBody):
        a, b = sorted((body.a, body.b))
        if a == b:
            raise HTTPException(400, "same id")
        with db() as con:
            con.execute("INSERT OR IGNORE INTO person_not_same(a, b, created_at) VALUES(?,?,?)", (a, b, time.time()))
            con.commit()
        log.info("persons %d and %d marked as different people", a, b)
        return {"ok": True}

    @app.get("/api/people/{pid}/best-faces")
    def person_best_faces(pid: int, n: int = 9):
        with db() as con:
            return people.best_faces(con, pid, max(1, min(n, 30)))

    @app.get("/api/people/{pid}/faces")
    def person_faces(pid: int):
        with db() as con:
            rows = con.execute(
                "SELECT id, shot_id, sim, assign, size_px, score FROM faces WHERE person_id=?"
                " ORDER BY (assign='manual') DESC, sim DESC", (pid,)
            ).fetchall()
            return [dict(r) for r in rows]

    @app.post("/api/faces/assign")
    def assign(body: AssignBody):
        if not body.face_ids:
            return {"updated": 0}
        with db() as con:
            pid = body.person_id
            if body.new_person:
                cur = con.execute("INSERT INTO persons(name, created_at) VALUES(?, ?)", ((body.name or "").strip() or None, time.time()))
                pid = int(cur.lastrowid)
            q = ",".join("?" * len(body.face_ids))
            if pid is None:
                con.execute(f"UPDATE faces SET person_id=NULL, assign='cleared', sim=NULL WHERE id IN ({q})", body.face_ids)
            else:
                if con.execute("SELECT 1 FROM persons WHERE id=?", (pid,)).fetchone() is None:
                    raise HTTPException(404, "person not found")
                con.execute(f"UPDATE faces SET person_id=?, assign='manual' WHERE id IN ({q})", (pid, *body.face_ids))
            people.refresh_covers(con)
            con.commit()
        log.info("assign: %d faces -> %s", len(body.face_ids), "cleared" if pid is None else f"person {pid}")
        return {"updated": len(body.face_ids), "person_id": pid}

    @app.get("/api/shots/{sid}/faces")
    def shot_faces(sid: int):
        with db() as con:
            rows = con.execute(
                "SELECT f.id, f.x, f.y, f.w, f.h, f.score, f.size_px, COALESCE(x.blink_l, f.blink_l) AS blink_l,"
                " COALESCE(x.blink_r, f.blink_r) AS blink_r, COALESCE(x.smile, f.smile) AS smile, f.yaw,"
                " f.sharpness, f.person_id, f.assign, f.sim, p.name, p.hidden FROM faces f"
                " LEFT JOIN face_extra x ON x.face_id = f.id"
                " LEFT JOIN persons p ON p.id = f.person_id WHERE f.shot_id=? ORDER BY f.x", (sid,)
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["closed"] = bool(
                    r["size_px"] >= EYES_MIN_FACE and r["blink_l"] is not None and r["blink_r"] is not None
                    and min(r["blink_l"], r["blink_r"]) >= EYES_CLOSED
                    and not (r["smile"] is not None and r["smile"] >= quality.LAUGH_SMILE)  # same rule as auto-cull
                )
                out.append(d)
            return out

    @app.get("/api/faces/{fid}/similar")
    def similar(fid: int):
        with db() as con:
            return people.similar_faces(con, fid)

    @app.get("/img/face/{fid}")
    async def face_crop(fid: int, s: int = 192):
        size = 384 if s > 192 else 192
        with db() as con:
            r = con.execute(
                "SELECT f.x, f.y, f.w, f.h, a.fp FROM faces f JOIN shots s ON s.id=f.shot_id"
                " JOIN assets a ON a.id=s.preview_asset_id WHERE f.id=?", (fid,)
            ).fetchone()
        if r is None:
            raise HTTPException(404)
        out = faces_dir / f"{fid}_{int(r['x'] * 1e4)}_{int(r['y'] * 1e4)}{'' if size == 192 else '_l'}.jpg"
        if not out.exists():
            src = cat.preview_path(r["fp"])
            if not src.exists():
                raise HTTPException(404, "preview not cached yet; run analyze")

            def render():
                with Image.open(src) as im:
                    w, h = im.size
                    cx, cy = (r["x"] + r["w"] / 2) * w, (r["y"] + r["h"] / 2) * h
                    half = max(r["w"] * w, r["h"] * h) * 0.75
                    box = (int(max(0, cx - half)), int(max(0, cy - half)), int(min(w, cx + half)), int(min(h, cy + half)))
                    crop = im.crop(box).convert("RGB")
                    crop.thumbnail((size, size), Image.Resampling.LANCZOS)
                    save_jpeg(crop, out, 88)

            await run_in_threadpool(render)
        return FileResponse(out, media_type="image/jpeg", headers=IMMUTABLE)

