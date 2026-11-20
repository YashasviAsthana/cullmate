"""Auto-cull endpoints: compute suggestions, summary, keep (dismiss). Rejecting goes through the normal
/api/shots/mark flag, so it is undoable and never touches files."""

from __future__ import annotations

import logging
import sqlite3
from typing import Callable, ContextManager

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from . import cull
from .catalog import Catalog

log = logging.getLogger(__name__)


class KeepBody(BaseModel):
    ids: list[int]
    keep: bool = True


def register(app: FastAPI, cat: Catalog, db: Callable[[], ContextManager[sqlite3.Connection]]) -> None:
    @app.get("/api/cull")
    def cull_summary():
        with db() as con:
            return cull.summary(con)

    @app.post("/api/cull/run")
    async def cull_run():
        """Measure any faces that lack the newer quality readings (in place, from the preview cache), then
        recompute suggestions. The first run on an older catalog takes a little while."""
        def work():
            from .analyze import enrich

            enrich(cat)
            with db() as con:
                st = cull.run(con)
                return st | {"summary": cull.summary(con)}
        return await run_in_threadpool(work)

    @app.post("/api/cull/keep")
    def cull_keep(body: KeepBody):
        with db() as con:
            n = cull.keep(con, body.ids, body.keep)
            return {"updated": n, "summary": cull.summary(con)}
