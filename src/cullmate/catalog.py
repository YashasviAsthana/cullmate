"""A catalog = one library (e.g. one wedding) made of one or more source roots."""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import time
from pathlib import Path

from . import config, db
from .log import register_private_root
from .safety import _norm, is_inside, protect

log = logging.getLogger(__name__)


def fp_filename(fp: str) -> str:
    return fp.replace(":", "_")


class Catalog:
    def __init__(self, name: str):
        self.name = config.validate_catalog_name(name)
        self.dir = config.catalog_dir(name)
        self.db_path = self.dir / "catalog.db"
        self.thumbs_dir = self.dir / "cache" / "thumbs"
        self.previews_dir = self.dir / "cache" / "previews"

    # -- lifecycle -------------------------------------------------------------------------

    @classmethod
    def create(cls, name: str) -> "Catalog":
        cat = cls(name)
        cat.dir.mkdir(parents=True, exist_ok=True)
        db.init_db(cat.db_path).close()
        log.info("catalog created")
        return cat

    @classmethod
    def open(cls, name: str) -> "Catalog":
        cat = cls(name)
        if not cat.db_path.exists():
            raise FileNotFoundError(f"catalog '{name}' does not exist; run: cullmate init {name} --root <folder>")
        db.init_db(cat.db_path).close()
        for _, path in cat.roots():
            register_private_root(path)
            protect(path)
            cat._check_layout(path)
        return cat

    def _check_layout(self, root: str | Path) -> None:
        """The catalog/cache must never live inside a library root (or the reverse)."""
        r = _norm(root)
        if is_inside(self.dir, r) or is_inside(root, _norm(self.dir)):
            raise ValueError("the cullmate data folder and a library folder overlap; set CULLMATE_HOME elsewhere")

    def connect(self) -> sqlite3.Connection:
        return db.connect(self.db_path)

    def key(self) -> str:
        """Identifies this very catalog (also after another one with the same name replaced it). Photo ids start at
        1 in every catalog, so the browser needs this to never mix up cached images or edits of two libraries."""
        con = self.connect()
        try:
            row = con.execute("SELECT value FROM meta WHERE key='created_at'").fetchone()
        finally:
            con.close()
        return hashlib.sha256(f"{self.name}|{row['value'] if row else ''}".encode()).hexdigest()[:12]

    # -- roots -----------------------------------------------------------------------------

    def roots(self) -> list[tuple[int, str]]:
        con = self.connect()
        try:
            return [(r["id"], r["path"]) for r in con.execute("SELECT id, path FROM roots ORDER BY id")]
        finally:
            con.close()

    def add_root(self, path: str | Path) -> int:
        p = Path(path).expanduser().resolve()
        if not p.is_dir():
            raise NotADirectoryError("root is not a directory")
        register_private_root(p)
        self._check_layout(p)
        protect(p)
        con = self.connect()
        try:
            cur = con.execute("SELECT id FROM roots WHERE path=?", (str(p),))
            row = cur.fetchone()
            if row:
                log.info("root %d already present", row["id"])
                return row["id"]
            cur = con.execute("INSERT INTO roots(path, added_at) VALUES(?, ?)", (str(p), time.time()))
            con.commit()
            log.info("root %d added", cur.lastrowid)
            return int(cur.lastrowid)
        finally:
            con.close()

    # -- paths -----------------------------------------------------------------------------

    @staticmethod
    def join(root_path: str, relpath: str) -> str:
        return os.path.join(root_path, *relpath.split("/"))

    def thumb_path(self, fp: str) -> Path:
        n = fp_filename(fp)
        return self.thumbs_dir / n[:2] / f"{n}.jpg"

    def preview_path(self, fp: str) -> Path:
        n = fp_filename(fp)
        return self.previews_dir / n[:2] / f"{n}.jpg"
