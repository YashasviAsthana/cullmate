"""Catalog database (SQLite, WAL). One catalog per event/library, stored in the data dir."""

from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path

log = logging.getLogger(__name__)

SCHEMA_VERSION = 9

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS roots(
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,
  label TEXT,
  added_at REAL
);

-- role: auto | event | camera | person | none (meaningless) | ignore (exclude from catalog views)
CREATE TABLE IF NOT EXISTS folders(
  id INTEGER PRIMARY KEY,
  root_id INTEGER NOT NULL REFERENCES roots(id),
  relpath TEXT NOT NULL,
  parent_id INTEGER,
  name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'auto',
  label TEXT,
  UNIQUE(root_id, relpath)
);

-- One row per unique content. Exact duplicate files share an asset.
CREATE TABLE IF NOT EXISTS assets(
  id INTEGER PRIMARY KEY,
  fp TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL,
  size INTEGER,
  width INTEGER,
  height INTEGER,
  orientation INTEGER,
  taken_at REAL,
  taken_at_raw TEXT,
  subsec TEXT,
  camera_make TEXT,
  camera_model TEXT,
  camera_serial TEXT,
  lens TEXT,
  iso INTEGER,
  exposure REAL,
  fnumber REAL,
  focal REAL,
  meta_state INTEGER NOT NULL DEFAULT 0,  -- 0 pending, 1 ok, 2 failed
  thumb_state INTEGER NOT NULL DEFAULT 0, -- 0 pending, 1 ok, 2 failed
  shot_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_assets_shot ON assets(shot_id);

CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY,
  root_id INTEGER NOT NULL REFERENCES roots(id),
  folder_id INTEGER NOT NULL REFERENCES folders(id),
  relpath TEXT NOT NULL,
  name TEXT NOT NULL,
  stem TEXT NOT NULL,
  ext TEXT NOT NULL,
  kind TEXT NOT NULL,
  size INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL,
  qfp TEXT,
  ffp TEXT,
  asset_id INTEGER REFERENCES assets(id),
  scan_id INTEGER,
  missing INTEGER NOT NULL DEFAULT 0,
  UNIQUE(root_id, relpath)
);
CREATE INDEX IF NOT EXISTS idx_files_asset ON files(asset_id);
CREATE INDEX IF NOT EXISTS idx_files_folder ON files(folder_id);

-- A shot is one moment as the user thinks of it: RAW + JPEG pair, a lone JPEG/RAW, or a video.
CREATE TABLE IF NOT EXISTS shots(
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,                 -- photo | video
  jpeg_asset_id INTEGER,
  raw_asset_id INTEGER,
  other_asset_id INTEGER,             -- video or non-jpeg image
  preview_asset_id INTEGER NOT NULL,  -- asset rendered for thumbnails/previews
  folder_id INTEGER,
  taken_at REAL,
  camera_key TEXT,
  rating INTEGER NOT NULL DEFAULT 0,
  flag INTEGER NOT NULL DEFAULT 0,    -- 1 pick, -1 reject, 0 none
  updated_at REAL
);
CREATE INDEX IF NOT EXISTS idx_shots_time ON shots(taken_at);
CREATE INDEX IF NOT EXISTS idx_shots_folder ON shots(folder_id);

-- v2: local image analysis, faces, people
CREATE TABLE IF NOT EXISTS analysis(
  shot_id INTEGER PRIMARY KEY,
  version INTEGER NOT NULL,
  source TEXT,
  width INTEGER,
  height INTEGER,
  sharpness REAL,          -- log10(1 + 90th percentile tile Laplacian variance)
  dark REAL,               -- fraction of crushed shadows
  bright REAL,             -- fraction of clipped highlights
  luma REAL,
  n_faces INTEGER,
  secs REAL,
  error TEXT,
  analyzed_at REAL
);

CREATE TABLE IF NOT EXISTS persons(
  id INTEGER PRIMARY KEY,
  name TEXT,
  key INTEGER NOT NULL DEFAULT 0,     -- user marked as a key person (bride, groom, parents...)
  hidden INTEGER NOT NULL DEFAULT 0,  -- strangers / background people
  cover_face_id INTEGER,
  created_at REAL
);

-- assign: auto (from clustering) | manual (user confirmed) | cleared (user said "not this person")
CREATE TABLE IF NOT EXISTS faces(
  id INTEGER PRIMARY KEY,
  shot_id INTEGER NOT NULL,
  x REAL, y REAL, w REAL, h REAL,     -- normalized box in the oriented image
  kps TEXT,
  score REAL,
  size_px REAL,
  sharpness REAL,
  yaw REAL,
  blink_l REAL,
  blink_r REAL,
  smile REAL,
  emb BLOB,
  person_id INTEGER,
  assign TEXT NOT NULL DEFAULT 'auto',
  sim REAL
);
CREATE INDEX IF NOT EXISTS idx_faces_shot ON faces(shot_id);
CREATE INDEX IF NOT EXISTS idx_faces_person ON faces(person_id);

-- v3: scenes, cameras, events, bursts/similar stacks, selections
CREATE TABLE IF NOT EXISTS scene(
  shot_id INTEGER PRIMARY KEY,
  emb BLOB,            -- SigLIP 2 image embedding, float16
  dhash INTEGER        -- 64-bit perceptual hash
);

CREATE TABLE IF NOT EXISTS cameras(
  key TEXT PRIMARY KEY,
  label TEXT,
  shots INTEGER,
  offset_auto REAL NOT NULL DEFAULT 0,   -- seconds to add to this camera's clock
  offset_user REAL,                      -- user override (wins when set)
  confidence REAL,
  pairs INTEGER
);

CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY,
  name TEXT,           -- user-given name (wins)
  auto_name TEXT,
  label_guess TEXT,
  start REAL,
  end REAL,
  n INTEGER,
  folder_id INTEGER,
  created_at REAL
);

-- user boundary edits, re-applied on every re-organize
CREATE TABLE IF NOT EXISTS event_edits(
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,  -- split | join
  t REAL NOT NULL,
  created_at REAL
);

CREATE TABLE IF NOT EXISTS shot_groups(
  shot_id INTEGER PRIMARY KEY,
  t_eff REAL,          -- capture time corrected by camera clock offset
  event_id INTEGER,
  stack_id INTEGER,    -- burst / near-duplicate stack (NULL when alone)
  stack_size INTEGER,
  stack_best INTEGER
);
CREATE INDEX IF NOT EXISTS idx_groups_event ON shot_groups(event_id);

CREATE TABLE IF NOT EXISTS selections(
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  target INTEGER,
  rules TEXT,          -- JSON
  created_at REAL,
  updated_at REAL
);

-- source: auto (drafted) | manual (user added or imported from a list); locked items survive re-drafting
CREATE TABLE IF NOT EXISTS selection_items(
  selection_id INTEGER NOT NULL,
  shot_id INTEGER NOT NULL,
  source TEXT NOT NULL DEFAULT 'auto',
  locked INTEGER NOT NULL DEFAULT 0,
  reason TEXT,
  added_at REAL,
  PRIMARY KEY(selection_id, shot_id)
);

-- v4: person pairs the user said are different people (a < b): never suggested or auto-merged
CREATE TABLE IF NOT EXISTS person_not_same(
  a INTEGER NOT NULL,
  b INTEGER NOT NULL,
  created_at REAL,
  PRIMARY KEY(a, b)
);

-- shots the user removed from a selection: never re-drafted into it
CREATE TABLE IF NOT EXISTS selection_excluded(
  selection_id INTEGER NOT NULL,
  shot_id INTEGER NOT NULL,
  PRIMARY KEY(selection_id, shot_id)
);

-- v5: per-face quality extras (filled inline by analyze, or in place by enrich for older catalogs)
CREATE TABLE IF NOT EXISTS face_extra(
  face_id INTEGER PRIMARY KEY,
  v INTEGER NOT NULL,
  focus REAL,          -- eye-band sharpness at a fixed face scale (log10 Laplacian variance)
  focus_n REAL,        -- same at native resolution
  luma REAL,           -- face centre brightness 0..1
  clip REAL,           -- blown fraction of the face centre
  dark REAL,           -- crushed fraction of the face centre
  look_down REAL,
  jaw_open REAL,
  squint REAL,
  blink_l REAL,
  blink_r REAL,
  smile REAL,
  bshapes BLOB         -- all 52 MediaPipe blendshapes, float16
);
CREATE TABLE IF NOT EXISTS shot_extra(
  shot_id INTEGER PRIMARY KEY,
  v INTEGER NOT NULL,
  contrast REAL        -- grey standard deviation 0..1 (near 0 = featureless frame)
);

-- v5: auto-cull suggestions (recomputed; never applied without the user)
CREATE TABLE IF NOT EXISTS cull(
  shot_id INTEGER PRIMARY KEY,
  verdict TEXT,        -- reject | weak | NULL
  issues TEXT,         -- JSON [[code, person_id|null], ...]
  score REAL,
  better INTEGER,      -- for weak: the better frame of the same moment
  moment INTEGER,
  expr INTEGER         -- main-face expression: 0 unknown, 1 no smile, 2 smile, 3 wide grin
);
-- suggestions the user dismissed ("keep"): never suggested again
CREATE TABLE IF NOT EXISTS cull_keep(
  shot_id INTEGER PRIMARY KEY,
  created_at REAL
);

-- v6: selection photos whose better-frame suggestion the user turned down ("keep mine")
CREATE TABLE IF NOT EXISTS selection_upgrade_skip(
  selection_id INTEGER NOT NULL,
  shot_id INTEGER NOT NULL,
  created_at REAL,
  PRIMARY KEY(selection_id, shot_id)
);

-- v8: opt-in retouch of one photo at a time (all local). Coordinates: full-resolution upright pixels.
-- the user's clicks and face filter for a photo (a draft until saved)
CREATE TABLE IF NOT EXISTS retouch_edit(
  shot_id INTEGER PRIMARY KEY,
  spec TEXT NOT NULL,              -- {"marks": [{"x","y","r"}], "filter": 0..1, "look": "natural"}
  updated_at REAL,
  saved_at REAL
);
-- spots the user fixed on a person, on the canonical face map: offered (never applied) on their other photos
CREATE TABLE IF NOT EXISTS retouch_target(
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL,
  u REAL NOT NULL, v REAL NOT NULL, r_iod REAL NOT NULL,
  created_at REAL, updated_at REAL
);
CREATE INDEX IF NOT EXISTS idx_retouch_target_person ON retouch_target(person_id);
-- cullmate's own retouched files (outside the library); one per photo, re-saved in place
-- v9: suggestions that learn from what you keep (retouch/learn.py). retouch_offer: what was measured on a
-- photo the last time its suggestions were asked for; retouch_feedback: kept or skipped, per remembered spot,
-- answered when the photo is saved (one answer per photo: a re-save replaces it)
CREATE TABLE IF NOT EXISTS retouch_offer(
  shot_id INTEGER NOT NULL,
  k INTEGER NOT NULL,
  tids TEXT NOT NULL,
  person_id INTEGER,
  x REAL, y REAL, r REAL, contrast REAL, p REAL,
  shown INTEGER NOT NULL,
  at REAL,
  PRIMARY KEY(shot_id, k)
);
CREATE TABLE IF NOT EXISTS retouch_feedback(
  id INTEGER PRIMARY KEY,
  shot_id INTEGER NOT NULL,
  k INTEGER NOT NULL,
  target_id INTEGER NOT NULL,
  kept INTEGER NOT NULL,
  contrast REAL,
  taken_at REAL,
  shown INTEGER,
  source TEXT,             -- save | dismiss | history
  at REAL
);
CREATE INDEX IF NOT EXISTS idx_retouch_feedback_shot ON retouch_feedback(shot_id);
CREATE INDEX IF NOT EXISTS idx_retouch_feedback_target ON retouch_feedback(target_id);
CREATE TABLE IF NOT EXISTS retouch_output(
  shot_id INTEGER PRIMARY KEY,
  path TEXT NOT NULL,
  mode TEXT,
  faces TEXT,
  rendered_at REAL
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(db_path, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA temp_store=MEMORY")
    return con


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = connect(db_path)
    con.executescript(SCHEMA)
    cur = con.execute("SELECT value FROM meta WHERE key='schema_version'")
    row = cur.fetchone()
    if row is None:
        con.execute(
            "INSERT INTO meta(key, value) VALUES('schema_version', ?), ('created_at', ?)",
            (str(SCHEMA_VERSION), str(time.time())),
        )
        con.commit()
        log.info("initialized new catalog db schema v%d", SCHEMA_VERSION)
    elif int(row["value"]) < SCHEMA_VERSION:
        if int(row["value"]) == 7:
            # v7 had an automatic, person-wide retouch; v8 is opt-in per photo. Its analysis was cullmate's own data.
            con.executescript("DROP TABLE IF EXISTS retouch_face; DROP TABLE IF EXISTS retouch_keep;"
                              " DROP TABLE IF EXISTS retouch_choice;")
        con.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(SCHEMA_VERSION),))
        con.commit()
        log.info("catalog schema upgraded v%s -> v%d", row["value"], SCHEMA_VERSION)
    elif int(row["value"]) > SCHEMA_VERSION:
        log.warning("catalog schema v%s is newer than this code (v%d)", row["value"], SCHEMA_VERSION)
    return con
