"""Events, cameras, scene search and organize endpoints."""

from __future__ import annotations

import logging
import sqlite3
import time
from typing import Callable, ContextManager

from fastapi import FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from . import cull, events, scenes

log = logging.getLogger(__name__)


class EventPatch(BaseModel):
    name: str | None = None


class SplitBody(BaseModel):
    shot_id: int


class CameraPatch(BaseModel):
    key: str
    offset_user: float | None = None
    clear_offset: bool = False
    label: str | None = None


def register(app: FastAPI, db: Callable[[], ContextManager[sqlite3.Connection]]) -> None:
    def reorganize(full: bool = False) -> dict:
        with db() as con:
            st = events.organize(con, recompute_offsets=full)
            cull.run(con)  # stacks and moments moved: refresh suggestions
            return st

    @app.get("/api/events")
    def list_events():
        with db() as con:
            rows = con.execute(
                "SELECT id, name, auto_name, label_guess, start, end, n, folder_id FROM events WHERE n > 0 ORDER BY start"
            ).fetchall()
            return [dict(r) for r in rows]

    @app.patch("/api/events/{eid}")
    def patch_event(eid: int, body: EventPatch):
        with db() as con:
            if con.execute("SELECT 1 FROM events WHERE id=?", (eid,)).fetchone() is None:
                raise HTTPException(404)
            con.execute("UPDATE events SET name=? WHERE id=?", ((body.name or "").strip() or None, eid))
            con.commit()
        log.info("event %d renamed (cleared=%s)", eid, not (body.name or "").strip())
        return {"ok": True}

    @app.post("/api/events/split")
    async def split(body: SplitBody):
        with db() as con:
            r = con.execute("SELECT t_eff FROM shot_groups WHERE shot_id=?", (body.shot_id,)).fetchone()
            if r is None or r["t_eff"] is None:
                raise HTTPException(400, "this photo has no capture time")
            con.execute("INSERT INTO event_edits(kind, t, created_at) VALUES('split', ?, ?)", (r["t_eff"], time.time()))
            con.commit()
        log.info("event split requested at shot %d", body.shot_id)
        return await run_in_threadpool(reorganize)

    @app.post("/api/events/{eid}/join-next")
    async def join_next(eid: int):
        with db() as con:
            cur = con.execute("SELECT end FROM events WHERE id=?", (eid,)).fetchone()
            if cur is None:
                raise HTTPException(404)
            nxt = con.execute(
                "SELECT MIN(g.t_eff) FROM shot_groups g JOIN events e ON e.id=g.event_id WHERE e.start > ? AND e.n > 0",
                (cur["end"],),
            ).fetchone()[0]
            if nxt is None:
                raise HTTPException(400, "no later event")
            # Drop an earlier split at that boundary, then record the join.
            con.execute("DELETE FROM event_edits WHERE kind='split' AND t=?", (nxt,))
            con.execute("INSERT INTO event_edits(kind, t, created_at) VALUES('join', ?, ?)", (nxt, time.time()))
            con.commit()
        log.info("event %d joined with the next one", eid)
        return await run_in_threadpool(reorganize)

    @app.post("/api/events/reset-edits")
    async def reset_edits():
        with db() as con:
            con.execute("DELETE FROM event_edits")
            con.commit()
        return await run_in_threadpool(reorganize)

    @app.get("/api/cameras")
    def cameras():
        with db() as con:
            rows = con.execute("SELECT * FROM cameras ORDER BY shots DESC").fetchall()
            return [dict(r) for r in rows]

    @app.patch("/api/cameras")
    async def patch_camera(body: CameraPatch):
        with db() as con:
            if con.execute("SELECT 1 FROM cameras WHERE key=?", (body.key,)).fetchone() is None:
                raise HTTPException(404)
            if body.clear_offset:
                con.execute("UPDATE cameras SET offset_user=NULL WHERE key=?", (body.key,))
            elif body.offset_user is not None:
                con.execute("UPDATE cameras SET offset_user=? WHERE key=?", (body.offset_user, body.key))
            if body.label is not None:
                con.execute("UPDATE cameras SET label=? WHERE key=?", (body.label.strip() or None, body.key))
            con.commit()
        log.info("camera updated (offset_set=%s cleared=%s)", body.offset_user is not None, body.clear_offset)
        return await run_in_threadpool(reorganize)

    @app.post("/api/organize")
    async def organize_all():
        return await run_in_threadpool(reorganize, True)

    @app.get("/api/search")
    async def search(q: str):
        def run():
            with db() as con:
                return scenes.search(con, q)

        t0 = time.perf_counter()
        res = await run_in_threadpool(run)
        log.info("scene search: %d results in %.0fms (query length %d)", len(res), (time.perf_counter() - t0) * 1000, len(q))
        return res
