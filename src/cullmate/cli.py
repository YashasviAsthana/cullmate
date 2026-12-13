"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import logging
import sys

from . import __version__, config
from .catalog import Catalog
from .log import setup_logging

log = logging.getLogger("cullmate")


def _cmd_init(a: argparse.Namespace) -> int:
    cat = Catalog.create(a.catalog)
    for r in a.root or []:
        cat.add_root(r)
    print(f"catalog '{cat.name}' ready with {len(cat.roots())} root(s). Next: cullmate scan {cat.name}")
    return 0


def _cmd_add_root(a: argparse.Namespace) -> int:
    cat = Catalog.open(a.catalog)
    cat.add_root(a.path)
    return 0


def _cmd_scan(a: argparse.Namespace) -> int:
    from .scanner import scan

    cat = Catalog.open(a.catalog)
    rep = scan(cat, workers=a.workers, thumbnails=not a.no_thumbs)
    summary = {k: v for k, v in rep.__dict__.items() if k != "timings"}
    summary["timings_s"] = {k: round(v, 2) for k, v in rep.timings.items()}
    log.info("scan summary: %s", json.dumps(summary))
    return 0


def _cmd_models(a: argparse.Namespace) -> int:
    from .models import BUNDLES, FILESETS, ensure_fileset, ensure_models, missing

    ensure_models()
    for b in BUNDLES:
        log.info("model %s: %s", b.name, b.license_note)
    # everything analyze/organize needs, so no download happens later; retouch only on request
    wanted = ["siglip2-vit-b16"] + (["retouch-lama"] if a.retouch else [])
    for name in wanted:
        ensure_fileset(name)
        log.info("model %s: %s", name, next(f for f in FILESETS if f.name == name).license_note)
    log.info("all models present (%d bundles missing, filesets %s)", len(missing()), wanted)
    return 0


def _cmd_analyze(a: argparse.Namespace) -> int:
    from .analyze import analyze
    from .people import recluster

    cat = Catalog.open(a.catalog)
    rep = analyze(cat, workers=a.workers, limit=a.limit, retry_failed=a.retry_failed)
    con = cat.connect()
    try:
        recluster(con)
    finally:
        con.close()
    _organize(cat)
    _cull(cat)
    log.info("analyze summary: %s", json.dumps(rep.__dict__))
    return 0


def _cull(cat: Catalog) -> dict:
    from .analyze import enrich
    from .cull import run

    enrich(cat)
    con = cat.connect()
    try:
        return run(con)
    finally:
        con.close()


def _cmd_cull(a: argparse.Namespace) -> int:
    _cull(Catalog.open(a.catalog))
    return 0


def _organize(cat: Catalog) -> None:
    from .events import organize
    from .scenes import embed_catalog

    embed_catalog(cat)
    con = cat.connect()
    try:
        organize(con)
    finally:
        con.close()


def _cmd_organize(a: argparse.Namespace) -> int:
    _organize(Catalog.open(a.catalog))
    return 0


def _cmd_people(a: argparse.Namespace) -> int:
    from .people import recluster

    cat = Catalog.open(a.catalog)
    con = cat.connect()
    try:
        recluster(con)
    finally:
        con.close()
    return 0


def _cmd_stats(a: argparse.Namespace) -> int:
    """Counts only, safe to share."""
    cat = Catalog.open(a.catalog)
    con = cat.connect()
    q = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
    out = {
        "roots": q("SELECT COUNT(*) FROM roots"),
        "folders": q("SELECT COUNT(*) FROM folders"),
        "files": q("SELECT COUNT(*) FROM files WHERE missing=0"),
        "files_missing": q("SELECT COUNT(*) FROM files WHERE missing=1"),
        "files_by_kind": dict(con.execute("SELECT kind, COUNT(*) FROM files WHERE missing=0 GROUP BY kind").fetchall()),
        "assets": q("SELECT COUNT(*) FROM assets"),
        "duplicate_files": q("SELECT COUNT(*) - COUNT(DISTINCT asset_id) FROM files WHERE missing=0 AND asset_id IS NOT NULL"),
        "meta_state": dict(con.execute("SELECT meta_state, COUNT(*) FROM assets GROUP BY meta_state").fetchall()),
        "assets_without_time": q("SELECT COUNT(*) FROM assets WHERE taken_at IS NULL AND meta_state=1"),
        "thumb_state": dict(con.execute("SELECT thumb_state, COUNT(*) FROM assets WHERE kind<>'video' GROUP BY thumb_state").fetchall()),
        "shots": dict(con.execute("SELECT kind, COUNT(*) FROM shots GROUP BY kind").fetchall()),
        "raw_jpeg_pairs": q("SELECT COUNT(*) FROM shots WHERE jpeg_asset_id IS NOT NULL AND raw_asset_id IS NOT NULL"),
        "jpeg_only": q("SELECT COUNT(*) FROM shots WHERE jpeg_asset_id IS NOT NULL AND raw_asset_id IS NULL"),
        "raw_only": q("SELECT COUNT(*) FROM shots WHERE raw_asset_id IS NOT NULL AND jpeg_asset_id IS NULL"),
        "distinct_cameras": q("SELECT COUNT(DISTINCT camera_key) FROM shots WHERE kind='photo'"),
        "analyzed": q("SELECT COUNT(*) FROM analysis WHERE error IS NULL"),
        "analysis_failed": q("SELECT COUNT(*) FROM analysis WHERE error IS NOT NULL"),
        "faces": q("SELECT COUNT(*) FROM faces"),
        "faces_assigned": q("SELECT COUNT(*) FROM faces WHERE person_id IS NOT NULL"),
        "persons": q("SELECT COUNT(*) FROM persons"),
        "persons_named": q("SELECT COUNT(*) FROM persons WHERE name IS NOT NULL"),
        "shots_with_faces": q("SELECT COUNT(*) FROM analysis WHERE n_faces > 0"),
        "scene_embedded": q("SELECT COUNT(*) FROM scene"),
        "events": q("SELECT COUNT(*) FROM events WHERE n > 0"),
        "stacks": q("SELECT COUNT(DISTINCT stack_id) FROM shot_groups WHERE stack_id IS NOT NULL"),
        "photos_in_stacks": q("SELECT COUNT(*) FROM shot_groups WHERE stack_id IS NOT NULL"),
        "selections": q("SELECT COUNT(*) FROM selections"),
        "faces_with_quality_extras": q("SELECT COUNT(*) FROM face_extra"),
        "cull_unusable": q("SELECT COUNT(*) FROM cull WHERE verdict='reject'"),
        "cull_weaker": q("SELECT COUNT(*) FROM cull WHERE verdict='weak'"),
        "cull_kept_by_user": q("SELECT COUNT(*) FROM cull_keep"),
    }
    con.close()
    print(json.dumps(out, indent=2))
    return 0


def _cmd_serve(a: argparse.Namespace) -> int:
    from .home import listen, serve
    from .server import create_app

    app = create_app(Catalog.open(a.catalog))
    try:
        sock = listen(a.port)
    except OSError:
        log.error("port %d is in use; choose another one with --port", a.port)
        return 2
    log.info("serving catalog on http://127.0.0.1:%d/ (local only)", a.port)
    serve(app, sock, browser=not a.no_browser)
    return 0


def _cmd_app(a: argparse.Namespace) -> int:
    from .home import run

    return run(a.port, browser=not a.no_browser)


def _cmd_list(_a: argparse.Namespace) -> int:
    for n in config.list_catalogs():
        print(n)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="cullmate", description="Local photo aggregator and selection helper",
                                epilog="Without a command, cullmate opens its home screen in the browser.")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging on the console")
    p.add_argument("-V", "--version", action="version", version=f"cullmate {__version__}")
    p.set_defaults(fn=_cmd_app, port=config.DEFAULT_PORT, no_browser=False)
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("app", help="open the home screen: libraries, adding photos, analysis (the default)")
    s.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(fn=_cmd_app)

    s = sub.add_parser("init", help="create a catalog")
    s.add_argument("catalog")
    s.add_argument("--root", action="append", help="source folder (repeatable)")
    s.set_defaults(fn=_cmd_init)

    s = sub.add_parser("add-root", help="add a source folder to a catalog")
    s.add_argument("catalog")
    s.add_argument("path")
    s.set_defaults(fn=_cmd_add_root)

    s = sub.add_parser("scan", help="index files, pair RAW+JPEG, build thumbnails")
    s.add_argument("catalog")
    s.add_argument("--workers", type=int, default=None)
    s.add_argument("--no-thumbs", action="store_true")
    s.set_defaults(fn=_cmd_scan)

    s = sub.add_parser("models", help="download local AI models once (checksum-pinned)")
    s.add_argument("--retouch", action="store_true", help="also the skin retouch model (LaMa, 208 MB)")
    s.set_defaults(fn=_cmd_models)

    s = sub.add_parser("analyze", help="local face/quality analysis, then group faces into people")
    s.add_argument("catalog")
    s.add_argument("--workers", type=int, default=12)
    s.add_argument("--limit", type=int, default=None, help="analyze at most N photos (testing)")
    s.add_argument("--retry-failed", action="store_true")
    s.set_defaults(fn=_cmd_analyze)

    s = sub.add_parser("organize", help="scene embeddings, camera clock sync, events, burst stacks")
    s.add_argument("catalog")
    s.set_defaults(fn=_cmd_organize)

    s = sub.add_parser("cull", help="measure photo quality and suggest rejects (never applied without you)")
    s.add_argument("catalog")
    s.set_defaults(fn=_cmd_cull)

    s = sub.add_parser("people", help="re-group faces into people (keeps your names and fixes)")
    s.add_argument("catalog")
    s.set_defaults(fn=_cmd_people)

    s = sub.add_parser("stats", help="privacy-safe counts")
    s.add_argument("catalog")
    s.set_defaults(fn=_cmd_stats)

    s = sub.add_parser("serve", help="open the UI (127.0.0.1 only)")
    s.add_argument("catalog")
    s.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(fn=_cmd_serve)

    s = sub.add_parser("list", help="list catalogs")
    s.set_defaults(fn=_cmd_list)

    a = p.parse_args(argv)
    setup_logging(config.data_dir() / "logs", verbose=a.verbose, quiet=a.fn is _cmd_app)
    # No outgoing network from this process, ever, except checksum-pinned model downloads.
    from . import netguard

    netguard.install()
    # Route any uncaught exception through the redacting log formatter, never raw stderr.
    sys.excepthook = lambda et, ev, tb: log.critical("uncaught error", exc_info=(et, ev, tb))
    try:
        return a.fn(a)
    except (FileNotFoundError, NotADirectoryError, ValueError) as e:
        log.error("%s", e)
        return 2
    except KeyboardInterrupt:
        log.info("interrupted; progress so far is saved, rerun to resume")
        return 130
    except Exception:
        log.exception("command failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
