"""Selection endpoints: create, draft, edit items, coverage, swap alternatives, export."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from typing import Callable, ContextManager

from fastapi import FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from . import quality, selection, upgrades
from .catalog import Catalog

log = logging.getLogger(__name__)


class CreateBody(BaseModel):
    name: str
    target: int
    rules: dict | None = None


class PatchBody(BaseModel):
    name: str | None = None
    target: int | None = None
    rules: dict | None = None


class ItemsBody(BaseModel):
    add: list[int] = []
    remove: list[int] = []
    lock: list[int] = []
    unlock: list[int] = []
    swap_out: int | None = None
    swap_in: int | None = None
    unexclude: list[int] = []   # undo of a removal: forget that the user removed these


class ImportBody(BaseModel):
    text: str
    name: str | None = None
    selection_id: int | None = None


class SkipBody(BaseModel):
    ids: list[int]
    on: bool = True


class ExportBody(BaseModel):
    dest: str | None = None
    files: str = "jpeg"      # jpeg | raw | both
    layout: str = "flat"     # flat | by_event
    mode: str = "symlink"    # symlink | copy | print (full-quality JPEG files to send for printing)
    edited: bool = True      # photos retouched in cullmate: export the retouched copy instead of the camera JPEG
    zip: bool = True         # print mode: also one zip of the photos, ready to send


def register(app: FastAPI, cat: Catalog, db: Callable[[], ContextManager[sqlite3.Connection]]) -> None:
    def detail(con: sqlite3.Connection, sid: int) -> dict:
        try:
            sel = selection.get_selection(con, sid)
        except KeyError:
            raise HTTPException(404, "selection not found") from None
        items = con.execute(
            "SELECT shot_id, source, locked, reason FROM selection_items WHERE selection_id=?", (sid,)
        ).fetchall()
        sel["items"] = [dict(r) for r in items]
        sel["excluded"] = [r[0] for r in con.execute("SELECT shot_id FROM selection_excluded WHERE selection_id=?", (sid,))]
        sig = quality.shot_signals(con)
        sel["coverage"] = selection.coverage(con, sid, sig)
        sel["upgrades"] = upgrades.suggest(con, sid, sig)
        sel["upgrade_skipped"] = [r[0] for r in con.execute(
            "SELECT shot_id FROM selection_upgrade_skip WHERE selection_id=?", (sid,))]
        sel["default_dest"] = str(selection.default_export_dir(cat, sel["name"]))
        return sel

    @app.get("/api/selections")
    def list_selections():
        with db() as con:
            rows = con.execute(
                "SELECT s.id, s.name, s.target, s.updated_at, COUNT(i.shot_id) AS n FROM selections s"
                " LEFT JOIN selection_items i ON i.selection_id=s.id GROUP BY s.id ORDER BY s.updated_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    @app.post("/api/selections")
    async def create(body: CreateBody):
        if body.target < 1 or body.target > 100000:
            raise HTTPException(400, "target must be 1..100000")

        def run():
            with db() as con:
                sid = selection.create(con, body.name, body.target, body.rules)
                selection.draft(con, sid)
                return detail(con, sid)

        return await run_in_threadpool(run)

    @app.post("/api/selections/import")
    async def import_list(body: ImportBody):
        if not body.text.strip():
            raise HTTPException(400, "paste at least one file name")
        if len(body.text) > 5_000_000:
            raise HTTPException(400, "list is too long")

        def run():
            with db() as con:
                try:
                    report = selection.import_list(con, body.text, body.name, body.selection_id)
                except KeyError:
                    raise HTTPException(404, "selection not found") from None
                return {"selection": detail(con, report["selection"]), "report": report}

        return await run_in_threadpool(run)

    @app.post("/api/selections/{sid}/upgrades/skip")
    def skip_upgrades(sid: int, body: SkipBody):
        with db() as con:
            upgrades.skip(con, sid, body.ids, body.on)
            return detail(con, sid)

    @app.get("/api/selections/{sid}")
    def get(sid: int):
        with db() as con:
            return detail(con, sid)

    @app.patch("/api/selections/{sid}")
    def patch(sid: int, body: PatchBody):
        with db() as con:
            sel = selection.get_selection(con, sid)
            name = body.name.strip() if body.name is not None and body.name.strip() else sel["name"]
            target = body.target if body.target is not None else sel["target"]
            rules = selection._merge_rules(body.rules) if body.rules is not None else sel["rules"]
            con.execute("UPDATE selections SET name=?, target=?, rules=?, updated_at=? WHERE id=?",
                        (name, target, json.dumps(rules), time.time(), sid))
            con.commit()
            log.info("selection %d updated (target=%s, rules_changed=%s)", sid, target, body.rules is not None)
            return detail(con, sid)

    @app.post("/api/selections/{sid}/draft")
    async def redraft(sid: int):
        def run():
            with db() as con:
                stats = selection.draft(con, sid)
                d = detail(con, sid)
                d["draft_stats"] = stats
                return d

        return await run_in_threadpool(run)

    @app.post("/api/selections/{sid}/items")
    def items(sid: int, body: ItemsBody):
        now = time.time()
        with db() as con:
            selection.get_selection(con, sid)
            # a swapped-in frame takes over the lock of the photo it replaces
            row = con.execute("SELECT locked FROM selection_items WHERE selection_id=? AND shot_id=?",
                              (sid, body.swap_out)).fetchone() if body.swap_out is not None else None
            was_locked = bool(row and row[0])
            add = list(body.add) + ([body.swap_in] if body.swap_in else [])
            remove = list(body.remove) + ([body.swap_out] if body.swap_out else [])
            selection.add_items(con, sid, add)
            for shot in remove:
                con.execute("DELETE FROM selection_items WHERE selection_id=? AND shot_id=?", (sid, shot))
                con.execute("INSERT OR IGNORE INTO selection_excluded(selection_id, shot_id) VALUES(?,?)", (sid, shot))
            for shot in body.lock:
                con.execute("UPDATE selection_items SET locked=1 WHERE selection_id=? AND shot_id=?", (sid, shot))
            for shot in body.unlock:
                con.execute("UPDATE selection_items SET locked=0 WHERE selection_id=? AND shot_id=?", (sid, shot))
            if body.swap_in and was_locked:
                con.execute("UPDATE selection_items SET locked=1 WHERE selection_id=? AND shot_id=?", (sid, body.swap_in))
            for shot in body.unexclude:
                con.execute("DELETE FROM selection_excluded WHERE selection_id=? AND shot_id=?", (sid, shot))
            con.execute("UPDATE selections SET updated_at=? WHERE id=?", (now, sid))
            con.commit()
            log.info("selection %d items: +%d -%d lock %d unlock %d unexclude %d%s", sid, len(add), len(remove), len(body.lock),
                     len(body.unlock), len(body.unexclude), " (swap keeps the lock)" if body.swap_in and was_locked else "")
            return detail(con, sid)

    @app.get("/api/selections/{sid}/frames/{shot_id}")
    def frames(sid: int, shot_id: int):
        """every other frame of this photo's moment, judged as a replacement, plus similar photos of the event"""
        with db() as con:
            try:
                selection.get_selection(con, sid)
            except KeyError:
                raise HTTPException(404, "selection not found") from None
            return upgrades.frames(con, sid, shot_id)

    @app.get("/api/selections/{sid}/alternatives/{shot_id}")
    def alts(sid: int, shot_id: int):
        with db() as con:
            return selection.alternatives(con, sid, shot_id)

    export_progress: dict[int, dict] = {}   # selection id -> {"done", "total"} while an export runs

    @app.post("/api/selections/{sid}/export")
    async def do_export(sid: int, body: ExportBody):
        modes = ("symlink", "copy", "print")
        if body.files not in ("jpeg", "raw", "both") or body.layout not in ("flat", "by_event") or body.mode not in modes:
            raise HTTPException(400, "bad export options")
        if sid in export_progress:
            raise HTTPException(409, "this selection is already being exported")

        def tick(done: int, total: int) -> None:
            export_progress[sid] = {"done": done, "total": total}

        def run():
            with db() as con:
                return selection.export(cat, con, sid, body.dest, body.files, body.layout, body.mode, body.edited,
                                        make_zip=body.zip, progress=tick)

        export_progress[sid] = {"done": 0, "total": 0}
        try:
            return await run_in_threadpool(run)
        except (PermissionError, FileExistsError, OSError) as e:
            msg = str(e)
            raise HTTPException(400, msg if ("symlink" in msg or "free space" in msg) else msg.split(":")[0]) from e
        finally:
            export_progress.pop(sid, None)

    @app.get("/api/selections/{sid}/export/progress")
    def export_status(sid: int):
        return export_progress.get(sid) or {"done": 0, "total": 0, "idle": True}

    @app.delete("/api/selections/{sid}")
    def delete(sid: int):
        with db() as con:
            con.execute("DELETE FROM selection_items WHERE selection_id=?", (sid,))
            con.execute("DELETE FROM selection_excluded WHERE selection_id=?", (sid,))
            con.execute("DELETE FROM selection_upgrade_skip WHERE selection_id=?", (sid,))
            con.execute("DELETE FROM selections WHERE id=?", (sid,))
            con.commit()
        log.info("selection %d deleted (exported folders, if any, are left alone)", sid)
        return {"ok": True}
