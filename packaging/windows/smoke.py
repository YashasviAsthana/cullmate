"""Drive a built cullmate like a person would: add a folder, analyze it, browse, export, retouch, quit.

    python packaging/windows/smoke.py --face portrait.png -- dist/cullmate/cullmate.exe

Uses a temporary data folder. CULLMATE_MODELS may point at already downloaded models. A face photo is needed
to run every AI library; without one the face checks are skipped.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

PORT = 8811
URL = f"http://127.0.0.1:{PORT}"


def call(path: str, body: dict | None = None):
    req = urllib.request.Request(URL + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"x-cullmate": "1", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data, kind = r.read(), r.headers["content-type"]
    except urllib.error.HTTPError as e:
        raise SystemExit(f"FAILED {path}: {e.code} {e.read()[:300]!r}") from None
    return json.loads(data) if "json" in kind else (data, kind)


def check(what: str, ok, detail: object = "") -> None:
    print(f"{'ok    ' if ok else 'FAILED'} {what} {detail}", flush=True)
    if not ok:
        raise SystemExit(1)


def make_photos(folder: Path, face: str | None) -> None:
    folder.mkdir(parents=True)
    for i in range(8):
        ex = Image.Exif()
        ex[0x010F], ex[0x0110] = "SONY", "ILCE-7M4"
        ex.get_ifd(0x8769)[0x9003] = f"2026:06:01 10:{i:02d}:00"
        if face and i < 4:  # a few frames of one person, so that a person comes out of the grouping
            im = Image.open(face).convert("RGB").resize((1536 + 64 * i, 1536 + 64 * i))
        else:
            im = Image.linear_gradient("L").resize((1600, 1200)).rotate(i * 40).convert("RGB")
        im.save(folder / f"DSC {i:05d} \u00e9 \u0926\u0940.JPG", quality=92, exif=ex)  # a space and an accent, as in real folders
    (folder / "broken.ARW").write_bytes(b"not a raw file" * 1000)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--face")
    ap.add_argument("command", nargs="+")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
        # names as real people have them: an accent, and Hindi, which no Western code page can spell
        tmp = Path(t).resolve() / "Jos\u00e9 \u0936\u093e\u0926\u0940"
        (tmp / "temp").mkdir(parents=True)
        env = {**os.environ, "CULLMATE_HOME": str(tmp / "data"), "TEMP": str(tmp / "temp"), "TMP": str(tmp / "temp"),
               "TMPDIR": str(tmp / "temp")}
        photos = tmp / "Goa trip \u0936\u093e\u0926\u0940" / "Card 1"
        make_photos(photos, a.face)
        before = {p.name: p.read_bytes() for p in photos.iterdir()}

        out = subprocess.run([*a.command, "--version"], env=env, capture_output=True, text=True, timeout=120)
        check("--version", out.returncode == 0 and out.stdout.startswith("cullmate "), out.stdout.strip() + out.stderr[-500:])

        with open(tmp / "console.txt", "w") as console:
            app = subprocess.Popen([*a.command, "app", "--no-browser", "--port", str(PORT)], env=env,
                                   stdout=console, stderr=console)
            try:
                run(app, Path(a.command[0]), tmp, photos, a.face)
                app.wait(30)
                check("quit", app.returncode == 0, app.returncode)
            except BaseException:
                f = tmp / "data" / "logs" / "cullmate.log"
                print("---- console\n" + (tmp / "console.txt").read_text(errors="replace")[-4000:])
                print("---- log\n" + (f.read_text(encoding="utf-8", errors="replace")[-8000:] if f.exists() else "none"))
                raise
            finally:
                app.kill()
        check("originals untouched", all((photos / n).read_bytes() == b for n, b in before.items()))


def folder_dialog() -> None:
    """The system's folder dialog opens from the packaged app; close it like a person pressing Cancel."""
    import ctypes

    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = ctypes.c_void_p
    with ThreadPoolExecutor(1) as ex:
        answer = ex.submit(call, "/api/home/pick-folder", {})
        hwnd = None
        for _ in range(120):
            hwnd = user32.FindWindowW(None, "Choose a folder with photos")
            if hwnd or answer.done():
                break
            time.sleep(0.5)
        check("folder dialog opens", hwnd)
        time.sleep(1)
        user32.PostMessageW(ctypes.c_void_p(hwnd), 0x0010, 0, 0)  # WM_CLOSE
        check("folder dialog cancelled", answer.result(60) == {"path": None, "supported": True})


def run(app: subprocess.Popen, exe: Path, tmp: Path, photos: Path, face: str | None) -> None:
    t0 = time.time()
    while True:
        try:
            home = call("/api/home")
            break
        except OSError:
            if app.poll() is not None or time.time() - t0 > 120:
                raise SystemExit("FAILED the app did not start") from None
            time.sleep(0.5)
    check("started", home["app"] == "cullmate", f"in {time.time() - t0:.1f}s")

    page, kind = call("/")
    check("page", b'<div id="app">' in page and "html" in kind)
    js = next(p for p in page.decode().split('"') if p.endswith(".js"))
    check("script type", "javascript" in call(js)[1])

    if sys.platform == "win32":
        folder_dialog()

    name = call("/api/home/libraries", {"name": "smoke test", "roots": [str(photos.parent)]})["name"]
    call(f"/api/home/libraries/{name}/run", {"analyze": True})
    last = None
    while (job := call("/api/home/job"))["running"]:
        if job["stage"] != last:
            last = job["stage"]
            print(f"       {last} ({time.time() - t0:.0f}s)", flush=True)
        time.sleep(1)
    check("read and analyzed", job["error"] is None, job["error"] or f"{job['photos']} photos, {time.time() - t0:.0f}s")

    call(f"/api/home/libraries/{name}/open", {})
    cat = call("/api/catalog")
    shots = call("/api/shots")
    # the 8 good photos, plus the broken RAW, which is listed but cannot be analyzed
    check("library", cat["counts"]["photos"] == 9 and sum(shots["an"]) >= 8, cat["counts"])
    img, kind = call(f"/img/thumb/{next(p for p, t in zip(shots['p'], shots['thumb']) if t == 1)}")
    check("thumbnail", kind == "image/jpeg" and img[:2] == b"\xff\xd8")
    check("scene search", isinstance(call("/api/search?q=a%20person%20smiling"), list))

    logs = (tmp / "data" / "logs" / "cullmate.log").read_text(encoding="utf-8")
    raw = [x for x in logs.splitlines() if "thumbnail failed" in x]
    check("RAW decoder", len(raw) == 1 and "LibRaw" in raw[0], raw)
    gpu = [x for x in logs.splitlines() if "engine ready" in x or "DirectML" in x]
    print("       " + "\n       ".join(gpu))
    if sys.platform == "win32" and exe.suffix == ".exe":
        check("DirectML is packaged", any(exe.parent.rglob("DirectML.dll")))
        # build machines have no graphics card: then DirectML itself must have said so, not a library that is missing
        check("GPU tried", any("on DmlExecutionProvider" in x or "DirectML is not usable" in x for x in gpu))
    check("logs hide names", "Goa" not in logs and "DSC 0" not in logs)

    if face:
        sid = next(s for s, n in zip(shots["id"], shots["nf"]) if n)
        faces = call(f"/api/shots/{sid}/faces")
        check("face and expression", faces and faces[0]["blink_l"] is not None, f"smile {faces[0]['smile']:.2f}")
        check("people", len(call("/api/people")) == 1)
        saved = call(f"/api/retouch/shots/{sid}/save", {"spec": {"marks": [], "filter": 0.5, "look": "natural"}})
        check("retouched copy", Path(saved["path"]).is_file() and Path(saved["path"]).parent.name == "retouched")

    sel = call("/api/selections", {"name": "Album", "target": 4})["id"]
    call(f"/api/selections/{sel}/items", {"add": shots["id"][:4]})
    for mode in ["copy", "print"] + (["symlink"] if cat["links"] else []):
        r = call(f"/api/selections/{sel}/export", {"dest": str(tmp / f"out-{mode}"), "mode": mode})
        check(f"export {mode}", r["created"] >= 3, r["created"])
    call("/api/home/quit", {})


if __name__ == "__main__":
    sys.exit(main())
