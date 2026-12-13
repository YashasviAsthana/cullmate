"""The home screen: create a library, add folders, scan and analyze with progress, open a library.

This is what `cullmate` without a command starts, and so what a double-click on cullmate.exe opens: everything
the command line does, for people who never use one. One server hosts the home API and, once a library is open,
that library's own app behind the same address.
"""

from __future__ import annotations

import json
import logging
import multiprocessing
import os
import queue
import re
import shutil
import socket
import sys
import threading
import time
import webbrowser
from http.client import HTTPConnection
from http.client import HTTPException as HTTPClientError
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import __version__, config, models
from .catalog import Catalog
from .log import scrub
from .server import create_app, mount_ui, secure_app

log = logging.getLogger(__name__)

SCENE_MODEL = "siglip2-vit-b16"
MODELS_MB = 1830                   # what a first analysis downloads
MODELS_FREE = 3_000_000_000        # free space to ask for: the face models arrive as a zip
PORT_TRIES = 20
STAGES = ("scan", "models", "analyze", "group")


class LibraryBody(BaseModel):
    name: str
    roots: list[str]


class RootBody(BaseModel):
    path: str


class RunBody(BaseModel):
    analyze: bool = True


def library_name(text: str) -> str:
    """'Anna & Tom, June 2026' -> 'Anna-Tom-June-2026': library names are folder names on every system."""
    s = re.sub(r"[^A-Za-z0-9_.-]+", "-", text.strip()).strip("-._")[:64].rstrip("-._")
    return s or "library"


# -- folder dialog -----------------------------------------------------------------------------------------


def _ask_folder(out: Any) -> None:
    """Child process: Tk wants a main thread of its own, and a crash in a system dialog must not stop the server."""
    if sys.platform == "win32":
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # a sharp dialog on high-DPI screens
        except (AttributeError, OSError):
            pass
    import tkinter
    from tkinter import filedialog

    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)  # in front of the browser, which keeps the focus otherwise
    root.update()
    out.put(filedialog.askdirectory(parent=root, title="Choose a folder with photos", mustexist=True) or "")


_dialog = threading.Lock()


def pick_folder() -> str | None:
    """The system's folder dialog. Returns the folder, '' when cancelled, None when no dialog can be shown."""
    if not _dialog.acquire(blocking=False):
        return ""  # one is open already
    try:
        ctx = multiprocessing.get_context("spawn")
        q = ctx.Queue()
        p = ctx.Process(target=_ask_folder, args=(q,), daemon=True)
        p.start()
        while True:
            try:
                return q.get(timeout=0.3)
            except queue.Empty:
                if not p.is_alive():
                    try:
                        return q.get(timeout=0.3)  # it may have answered right before it ended
                    except queue.Empty:
                        log.warning("no folder dialog on this system (exit code %s)", p.exitcode)
                        return None
    finally:
        _dialog.release()


# -- the job: scan, download models, analyze ---------------------------------------------------------------


class Job:
    """One scan and analysis at a time, on a thread. `state()` is what the UI polls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._s: dict[str, Any] = {"running": False}

    def state(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._s)

    def _set(self, **kw: Any) -> None:
        with self._lock:
            self._s.update(kw)

    def start(self, cat: Catalog, analyze: bool) -> None:
        with self._lock:
            if self._s["running"]:
                raise HTTPException(409, "cullmate is still working on a library; wait until it is done")
            self._s = {"running": True, "library": cat.name, "stages": list(STAGES if analyze else STAGES[:1]),
                       "stage": "scan", "step": "files", "done": 0, "total": 0, "started": time.time(),
                       "error": None, "offline": 0, "photos": 0}
        log.info("job started (analyze=%s)", analyze)
        threading.Thread(target=self._run, args=(cat, analyze), name="library-job", daemon=True).start()

    def _run(self, cat: Catalog, analyze: bool) -> None:
        t0 = time.perf_counter()
        try:
            self._work(cat, analyze)
            self._set(running=False, finished=time.time())
            log.info("job done in %.1fs", time.perf_counter() - t0)
        except Exception as e:  # noqa: BLE001 - shown in the UI; everything finished so far is saved
            log.exception("job failed in stage %s", self.state().get("stage"))
            self._set(running=False, finished=time.time(), error=self._explain(e))

    def _explain(self, e: Exception) -> str:
        if self.state().get("stage") == "models" and isinstance(e, (OSError, HTTPClientError)):
            return f"The download of the AI models did not finish. Check the internet connection and try again. ({type(e).__name__})"
        return f"{type(e).__name__}: {e}"

    def _tick(self, step: str, done: int, total: int) -> None:
        self._set(step=step, done=done, total=total)

    def _stage(self, stage: str, step: str) -> None:
        log.info("job stage: %s", stage)
        self._set(stage=stage, step=step, done=0, total=0)

    def _work(self, cat: Catalog, analyze: bool) -> None:
        from .scanner import scan

        rep = scan(cat, progress=self._tick)
        con = cat.connect()
        try:
            photos = con.execute("SELECT COUNT(*) FROM shots").fetchone()[0]
        finally:
            con.close()
        self._set(offline=rep.roots_unavailable, photos=photos)
        if not photos:
            raise ValueError("no photos were found in these folders")
        if not analyze:
            return

        self._stage("models", "download")
        ensure_models(self._tick)

        self._stage("analyze", "analyze")
        from . import cull
        from .analyze import analyze as run_analyze
        from .analyze import enrich
        from .events import organize
        from .people import recluster
        from .scenes import embed_catalog

        run_analyze(cat, workers=min(12, os.cpu_count() or 4), progress=self._tick)
        self._stage("group", "people")
        con = cat.connect()
        try:
            recluster(con)
            embed_catalog(cat, progress=self._tick)
            organize(con)
            self._tick("cull", 0, 0)
            enrich(cat)
            cull.run(con)
        finally:
            con.close()


def models_ready() -> bool:
    return not models.missing() and not models.fileset_missing(SCENE_MODEL)


def ensure_models(progress: Callable[[str, int, int], None]) -> None:
    if models_ready():
        return
    free = shutil.disk_usage(models.models_dir()).free
    if free < MODELS_FREE:
        raise ValueError(f"the AI models need about 3 GB of free space and this disk has {free / 1e9:.1f} GB")
    models.ensure_models(progress)
    models.ensure_fileset(SCENE_MODEL, progress)


# -- the server ---------------------------------------------------------------------------------------------


def library_info(name: str) -> dict[str, Any]:
    cat = Catalog(name)
    con = cat.connect()
    try:
        q = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "name": name,
            "roots": [{"path": r["path"], "online": os.path.isdir(r["path"])}
                      for r in con.execute("SELECT path FROM roots ORDER BY id")],
            "photos": q("SELECT COUNT(*) FROM shots"),
            "analyzed": q("SELECT COUNT(*) FROM analysis"),
            "used_at": os.path.getmtime(cat.db_path),
        }
    finally:
        con.close()


class Home:
    """ASGI app: /api/home is always the home API; everything else goes to the open library, if there is one."""

    def __init__(self) -> None:
        self.job = Job()
        self.open_name: str | None = None
        self.open_key = ""
        self._library_app: Any = None
        self.stop: Callable[[], None] = lambda: None
        self._home_app = self._build()

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or self._library_app is None or path.startswith("/api/home"):
            await self._home_app(scope, receive, send)
            return
        # A tab that still shows another library must never read from, or write ratings to, this one.
        lib = next((v.decode("latin-1") for k, v in scope["headers"] if k == b"x-cullmate-library"), None)
        if lib is None:
            lib = parse_qs(scope.get("query_string", b"").decode("latin-1")).get("lib", [None])[0]
        if lib and lib != self.open_key and path.startswith(("/api/", "/img/")):
            log.warning("refused a request from a tab that shows another library")
            await JSONResponse({"detail": "this tab shows a library that is no longer open; reload the page"},
                               status_code=409, headers={"Cache-Control": "no-store"})(scope, receive, send)
            return
        await self._library_app(scope, receive, send)

    def _open(self, name: str) -> None:
        st = self.job.state()
        if st["running"] and st["library"] == name and st["stage"] == "scan":
            raise HTTPException(409, "this library is still being read; it opens in a moment")
        cat = Catalog.open(name)
        self._library_app, self.open_key, self.open_name = create_app(cat), cat.key(), cat.name
        log.info("library opened")

    def _build(self) -> Any:
        app = secure_app()

        def known(name: str) -> str:
            if name not in config.list_catalogs():
                raise HTTPException(404, "there is no library with this name")
            return name

        def add_roots(cat: Catalog, paths: list[str]) -> None:
            for p in paths:
                try:
                    cat.add_root(p)
                except NotADirectoryError:
                    raise HTTPException(400, f"this folder does not exist or is not connected: {p}") from None
                except ValueError as e:
                    raise HTTPException(400, str(e)) from None

        def clean(paths: list[str]) -> list[str]:
            # "Copy as path" in Windows Explorer adds quotes
            out = [p.strip().strip('"').strip() for p in paths]
            out = [p for p in out if p]
            bad = next((p for p in out if not Path(p).expanduser().is_dir()), None)
            if bad is not None:
                raise HTTPException(400, f"this folder does not exist or is not connected: {bad}")
            if not out:
                raise HTTPException(400, "choose at least one folder with photos")
            return out

        @app.get("/api/home")
        def home():
            libs = []
            for n in config.list_catalogs():
                try:
                    libs.append(library_info(n))
                except Exception as e:  # noqa: BLE001 - one damaged library must not hide the others
                    log.warning("a library could not be read (%s)", type(e).__name__)
            libs.sort(key=lambda x: -x["used_at"])
            return {"app": "cullmate", "version": __version__, "open": self.open_name, "libraries": libs,
                    "models_ready": models_ready(), "models_mb": MODELS_MB, "job": self.job.state()}

        @app.get("/api/home/job")
        def job():
            return self.job.state()

        @app.post("/api/home/pick-folder")
        async def pick():
            path = await run_in_threadpool(pick_folder)
            return {"path": path or None, "supported": path is not None}

        @app.post("/api/home/libraries")
        def create(body: LibraryBody):
            name = library_name(body.name)
            # compared without case: the same folder on Windows
            if name.lower() in (n.lower() for n in config.list_catalogs()):
                raise HTTPException(409, f"there is already a library called {name}")
            roots = clean(body.roots)
            cat = Catalog.create(name)
            try:
                add_roots(cat, roots)
            except HTTPException:
                shutil.rmtree(cat.dir, ignore_errors=True)  # created a moment ago and still empty
                raise
            return {"name": name}

        @app.post("/api/home/libraries/{name}/roots")
        def add_root(name: str, body: RootBody):
            add_roots(Catalog.open(known(name)), clean([body.path]))
            return {"ok": True}

        @app.post("/api/home/libraries/{name}/run")
        def run(name: str, body: RunBody):
            self.job.start(Catalog.open(known(name)), body.analyze)
            return self.job.state()

        @app.post("/api/home/libraries/{name}/open")
        def open_library(name: str):
            try:
                self._open(known(name))
            except ValueError as e:
                raise HTTPException(400, scrub(str(e), name)) from None
            return {"ok": True}

        @app.post("/api/home/close")
        def close():
            self._library_app, self.open_key, self.open_name = None, "", None
            log.info("library closed")
            return {"ok": True}

        @app.post("/api/home/quit")
        def quit_app():
            log.info("quit from the UI")
            self.stop()
            return {"ok": True}

        mount_ui(app)
        return app


# -- starting ------------------------------------------------------------------------------------------------


def listen(port: int) -> socket.socket:
    """A listening socket on 127.0.0.1. Listening before the browser opens means it never finds a closed door."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # SO_REUSEADDR would share the port there
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        s.listen(128)
        return s
    except OSError:
        s.close()
        raise


def is_running(port: int) -> bool:
    """Is a cullmate home screen already served on this port?"""
    con = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        con.request("GET", "/api/home")
        r = con.getresponse()
        return r.status == 200 and json.loads(r.read()).get("app") == "cullmate"
    except (OSError, ValueError, HTTPClientError):
        return False
    finally:
        con.close()


def serve(app: Any, sock: socket.socket, browser: bool) -> None:
    import uvicorn

    url = f"http://127.0.0.1:{sock.getsockname()[1]}/"
    # log_config=None keeps uvicorn on our root handlers, so its messages are redacted too.
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, log_config=None,
                                           timeout_graceful_shutdown=3))
    if isinstance(app, Home):
        app.stop = lambda: setattr(server, "should_exit", True)
    if browser:
        webbrowser.open(url)
    server.run(sockets=[sock])


def _prepare_console() -> None:
    """Windows: a click into the console window would freeze the app (QuickEdit pauses its output)."""
    if sys.platform != "win32":
        return
    import ctypes

    k = ctypes.windll.kernel32
    h, mode = k.GetStdHandle(-10), ctypes.c_uint32()
    if k.GetConsoleMode(h, ctypes.byref(mode)):
        k.SetConsoleMode(h, (mode.value & ~0x0040) | 0x0080)  # off: QUICK_EDIT, on: EXTENDED_FLAGS
        k.SetConsoleTitleW("cullmate")


def run(port: int = config.DEFAULT_PORT, browser: bool = True) -> int:
    sock = None
    for p in range(port, port + PORT_TRIES):
        try:
            sock = listen(p)
            break
        except OSError:
            if is_running(p):
                print(f"cullmate is already running: http://127.0.0.1:{p}/")
                if browser:
                    webbrowser.open(f"http://127.0.0.1:{p}/")
                return 0
            log.info("port %d is in use, trying the next one", p)
    if sock is None:
        raise ValueError(f"no free port between {port} and {port + PORT_TRIES - 1}")
    _prepare_console()
    home = Home()
    print(f"\n  cullmate {__version__} is running at http://127.0.0.1:{sock.getsockname()[1]}/\n\n"
          "  It opens in your browser. Keep this window open while you work;\n"
          "  close it (or press Ctrl+C) to stop cullmate.\n", flush=True)
    serve(home, sock, browser)
    if home.job.state()["running"]:
        # Its worker threads would keep the process alive until every photo is done. Finished photos are saved.
        log.info("stopping in the middle of a job; it continues from here next time")
        logging.shutdown()
        os._exit(0)
    return 0
