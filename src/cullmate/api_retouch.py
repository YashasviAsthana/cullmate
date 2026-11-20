"""Opt-in retouch API (all local): open one photo (JPEG or RAW), click blemishes and/or set the face filter, see
the full-size before | after, save a NEW JPEG in a "retouched" folder next to the original. Plus the one-time
model download."""

from __future__ import annotations

import io
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Callable, ContextManager

from fastapi import FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from . import models
from .catalog import Catalog
from .retouch import engine, service

log = logging.getLogger(__name__)

IMMUTABLE = {"Cache-Control": "public, max-age=31536000, immutable"}
LAMA_MB = 208


class Spec(BaseModel):
    marks: list[dict] = []
    filter: float = 0.0
    look: str = "natural"


class SaveBody(BaseModel):
    spec: Spec
    dest: str | None = None


def _http(e: Exception) -> HTTPException:
    if isinstance(e, LookupError):
        return HTTPException(404, str(e))
    if isinstance(e, (ValueError, PermissionError, FileExistsError)):
        return HTTPException(400, str(e).split(":")[0] if not isinstance(e, ValueError) else str(e))
    if isinstance(e, FileNotFoundError):
        return HTTPException(404, str(e).split(":")[0])
    return HTTPException(500, f"retouch failed ({type(e).__name__})")


def register(app: FastAPI, cat: Catalog, db: Callable[[], ContextManager[sqlite3.Connection]]) -> None:
    dl = {"running": False}
    dl_lock = threading.Lock()
    # one render at a time: the editor fires after each click, and each render already uses the GPU / all cores
    render_lock = threading.Lock()

    def gpu() -> bool:
        try:
            import onnxruntime as ort

            return "CUDAExecutionProvider" in ort.get_available_providers()
        except Exception:  # noqa: BLE001
            return False

    @app.get("/api/retouch/status")
    def status():
        with dl_lock:
            d = dict(dl)
        return {"model_ready": engine.lama_ready(), "model_mb": LAMA_MB, "gpu": gpu(), "download": d,
                "dest": str(service.default_dest(cat)), "looks": list(engine.LOOKS)}

    @app.post("/api/retouch/model")
    def download_model():
        with dl_lock:
            if engine.lama_ready() or dl["running"]:
                return {"ready": engine.lama_ready(), "download": dict(dl)}
            dl.clear()
            dl.update(running=True, started=time.time())

        def run():
            try:
                models.ensure_fileset("retouch-lama")  # checksum-pinned; the only network use; nothing is uploaded
                with dl_lock:
                    dl.update(running=False, done=True)
            except Exception as e:  # noqa: BLE001
                log.error("retouch model download failed: %s", type(e).__name__)
                with dl_lock:
                    dl.update(running=False, error=f"download failed ({type(e).__name__})")

        threading.Thread(target=run, name="retouch-model", daemon=True).start()
        return {"ready": False, "download": {"running": True}}

    @app.get("/api/retouch/shots/{sid}")
    async def shot(sid: int):
        def run():
            with db() as con:
                return service.shot_info(cat, con, sid)

        try:
            return await run_in_threadpool(run)
        except Exception as e:  # noqa: BLE001
            raise _http(e) from e

    @app.get("/api/retouch/shots/{sid}/suggest")
    async def suggest(sid: int):
        def run():
            with render_lock, db() as con:
                return service.suggest(cat, con, sid)

        try:
            return await run_in_threadpool(run)
        except Exception as e:  # noqa: BLE001
            raise _http(e) from e

    @app.post("/api/retouch/shots/{sid}/dismiss")
    def dismiss(sid: int):
        with db() as con:
            return {"skipped": service.dismiss(con, sid)}

    # saves made before suggestions learned from them: replayed once, in the background
    def learn_history() -> None:
        try:
            with db() as con:
                if not service.history_pending(con):
                    return
            service.learn_from_history(cat, db, render_lock)
        except Exception as e:  # noqa: BLE001 - learning is best effort; the editor works without it
            log.warning("retouch learn: replaying earlier saves failed (%s)", type(e).__name__)

    threading.Thread(target=learn_history, name="retouch-learn", daemon=True).start()

    @app.post("/api/retouch/shots/{sid}/preview")
    async def preview(sid: int, spec: Spec):
        def run():
            with render_lock, db() as con:
                return service.preview(cat, con, sid, spec.model_dump())

        try:
            return await run_in_threadpool(run)
        except Exception as e:  # noqa: BLE001
            raise _http(e) from e

    @app.get("/img/retouch/{name}.jpg")
    def edit_image(name: str):
        try:
            return FileResponse(service.edit_image(cat, name), media_type="image/jpeg", headers=IMMUTABLE)
        except LookupError as e:
            raise HTTPException(404, str(e)) from e

    @app.get("/img/retouch-base/{sid}")
    async def base_image(sid: int):
        """the "before" picture of a RAW-only photo (the camera JPEG inside the RAW, or the development)"""
        def run():
            with render_lock, db() as con:
                return service.base_jpeg(cat, con, sid)

        try:
            data = await run_in_threadpool(run)
        except Exception as e:  # noqa: BLE001
            log.warning("retouch base of shot %d failed (%s)", sid, type(e).__name__)
            raise _http(e) from e
        # never cached by the browser: the previews laid over it are computed from exactly these pixels
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.post("/api/retouch/shots/{sid}/save")
    async def save(sid: int, body: SaveBody):
        def run():
            with render_lock, db() as con:
                return service.save(cat, con, sid, body.spec.model_dump(), body.dest)

        try:
            return await run_in_threadpool(run)
        except Exception as e:  # noqa: BLE001
            raise _http(e) from e

    # -- retouched copies shown in place of the original (selection page, chooser, grid) ---------------
    edited_cache: OrderedDict[tuple, bytes] = OrderedDict()

    @app.get("/api/edits")
    def edits():
        """cullmate's own retouched copies that still exist on disk: shot id -> when it was saved"""
        with db() as con:
            rows = con.execute("SELECT shot_id, path, rendered_at FROM retouch_output").fetchall()
        out = [{"shot_id": r["shot_id"], "at": r["rendered_at"] or 0} for r in rows if os.path.exists(r["path"])]
        log.info("edits: %d retouched copies on disk (%d recorded)", len(out), len(rows))
        return out

    @app.get("/img/edited/{sid}")
    async def edited_image(sid: int, s: int = 480):
        """the retouched copy, downscaled to s pixels (s=0: the full file). It lives outside the library."""
        with db() as con:
            r = con.execute("SELECT path, rendered_at FROM retouch_output WHERE shot_id=?", (sid,)).fetchone()
        if not r or not os.path.exists(r["path"]):
            raise HTTPException(404, "no retouched copy")
        if s <= 0:
            return FileResponse(r["path"], media_type="image/jpeg", headers=IMMUTABLE)
        s = min(4096, max(64, s))
        key = (sid, s, r["rendered_at"])
        if key in edited_cache:
            edited_cache.move_to_end(key)
            return Response(edited_cache[key], media_type="image/jpeg", headers=IMMUTABLE)

        def run() -> bytes:
            from PIL import Image, ImageOps

            with Image.open(r["path"]) as im:
                im.draft("RGB", (s, s))  # fast JPEG downscale while decoding
                out = ImageOps.exif_transpose(im).convert("RGB")
            out.thumbnail((s, s), Image.LANCZOS)
            buf = io.BytesIO()
            out.save(buf, "JPEG", quality=88)
            return buf.getvalue()

        t0 = time.perf_counter()
        data = await run_in_threadpool(run)
        edited_cache[key] = data
        while len(edited_cache) > 96:
            edited_cache.popitem(last=False)
        log.debug("edited image: shot %d at %dpx in %.2fs", sid, s, time.perf_counter() - t0)
        return Response(data, media_type="image/jpeg", headers=IMMUTABLE)

    @app.post("/api/retouch/shots/{sid}/remove-copy")
    def remove_copy(sid: int):
        with db() as con:
            return {"removed": service.remove_copy(cat, con, sid)}

    @app.post("/api/retouch/targets/{tid}/forget")
    def forget(tid: int):
        with db() as con:
            service.forget(con, tid)
        return {"ok": True}

    @app.post("/api/retouch/reveal")
    def reveal(sid: int | None = None):
        """open the folder holding this photo's retouched copy (next to the original), else the old copies folder"""
        d = service.default_dest(cat)
        if sid is not None:
            with db() as con:
                r = con.execute("SELECT path FROM retouch_output WHERE shot_id=?", (sid,)).fetchone()
            if r and os.path.exists(r["path"]):
                d = Path(os.path.dirname(r["path"]))
        if not d.is_dir():
            raise HTTPException(404, "nothing saved yet")
        try:
            if sys.platform.startswith("win"):
                subprocess.Popen(["explorer", str(Path(d))])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(d)])
            else:
                subprocess.Popen(["xdg-open", str(d)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            raise HTTPException(500, f"could not open the file manager ({type(e).__name__})") from e
        return {"ok": True}
