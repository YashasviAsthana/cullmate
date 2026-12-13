"""The home screen (what cullmate.exe opens) on a synthetic library: no AI models, no network, no browser."""

from __future__ import annotations

import socket
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from cullmate import home as H
from cullmate import selection
from cullmate.faces import _DmlSession

HDR = {"x-cullmate": "1"}


def _photos(folder, n, colour):
    folder.mkdir(parents=True)
    for i in range(n):
        ex = Image.Exif()
        ex[0x9003] = f"2026:06:01 10:00:{i:02d}"
        Image.new("RGB", (640, 480), (colour, 40 + i * 20, 90)).save(folder / f"IMG {i:04d}.JPG", exif=ex)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CULLMATE_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("CULLMATE_PROTECTED_ROOTS", "")
    _photos(tmp_path / "Card 1", 4, 200)
    _photos(tmp_path / "Card 2", 3, 20)
    return TestClient(H.Home(), base_url="http://127.0.0.1", headers=HDR)


def _wait(client):
    for _ in range(600):
        s = client.get("/api/home/job").json()
        if not s["running"]:
            return s
        time.sleep(0.1)
    raise AssertionError("the job did not finish")


def _library(client, tmp_path, name, card):
    r = client.post("/api/home/libraries", json={"name": name, "roots": [f'"{tmp_path / card}"']})
    assert r.status_code == 200, r.text
    n = r.json()["name"]
    assert client.post(f"/api/home/libraries/{n}/run", json={"analyze": False}).status_code == 200
    return n, _wait(client)


def test_create_scan_open_close(client, tmp_path):
    n, job = _library(client, tmp_path, "Anna & Tom, June 2026", "Card 1")
    assert n == "Anna-Tom-June-2026"
    assert job["error"] is None and job["photos"] == 4
    lib = client.get("/api/home").json()["libraries"][0]
    assert lib["photos"] == 4 and lib["analyzed"] == 0 and lib["roots"][0]["online"]

    assert client.get("/api/catalog").status_code == 404  # nothing open yet
    assert client.post(f"/api/home/libraries/{n}/open").status_code == 200
    cat = client.get("/api/catalog").json()
    assert cat["name"] == n and cat["counts"]["photos"] == 4
    assert client.get("/api/home").json()["open"] == n
    assert client.post("/api/home/close").status_code == 200
    assert client.get("/api/catalog").status_code == 404


def test_tab_of_another_library_cannot_write(client, tmp_path):
    a, _ = _library(client, tmp_path, "a", "Card 1")
    b, _ = _library(client, tmp_path, "b", "Card 2")
    client.post(f"/api/home/libraries/{a}/open")
    key_a = client.get("/api/catalog").json()["key"]
    sid = client.get("/api/shots").json()["id"][0]
    client.post(f"/api/home/libraries/{b}/open")
    key_b = client.get("/api/catalog").json()["key"]
    assert key_a != key_b

    body = {"ids": [sid], "rating": 5}
    assert client.post("/api/shots/mark", json=body, headers={"x-cullmate-library": key_a}).status_code == 409
    assert client.get(f"/img/thumb/1?lib={key_a}").status_code == 409
    assert max(client.get("/api/shots").json()["rating"]) == 0
    assert client.post("/api/shots/mark", json=body, headers={"x-cullmate-library": key_b}).status_code == 200
    assert client.get(f"/img/thumb/1?lib={key_b}").status_code == 200


def test_bad_input_is_refused_and_leaves_nothing(client, tmp_path):
    r = client.post("/api/home/libraries", json={"name": "x", "roots": [str(tmp_path / "nope")]})
    assert r.status_code == 400 and "not connected" in r.json()["detail"]
    r = client.post("/api/home/libraries", json={"name": "x", "roots": [" "]})
    assert r.status_code == 400
    # the data folder inside a library folder: refused, and no half-made library stays behind
    r = client.post("/api/home/libraries", json={"name": "x", "roots": [str(tmp_path)]})
    assert r.status_code == 400
    assert client.get("/api/home").json()["libraries"] == []
    _library(client, tmp_path, "Trip", "Card 1")
    r = client.post("/api/home/libraries", json={"name": "trip", "roots": [str(tmp_path / "Card 2")]})
    assert r.status_code == 409
    assert client.post("/api/home/libraries/..%5Cx/open").status_code == 404


def test_empty_folder_says_so(client, tmp_path):
    (tmp_path / "empty").mkdir()
    _n, job = _library(client, tmp_path, "nothing", "empty")
    assert "no photos" in job["error"]


def test_cross_site_writes_are_blocked(client):
    r = TestClient(client.app, base_url="http://127.0.0.1").post("/api/home/quit")
    assert r.status_code == 403
    assert TestClient(client.app, base_url="http://evil.example").get("/api/home").status_code == 400


def test_library_names():
    assert H.library_name("  Goa trip!! ") == "Goa-trip"
    assert H.library_name("शादी") == "library"
    assert len(H.library_name("x" * 200)) == 64
    assert H.config.validate_catalog_name(H.library_name("..\\..\\etc"))


def test_port_in_use_is_not_shared():
    s = H.listen(0)
    port = s.getsockname()[1]
    try:
        with pytest.raises(OSError):
            H.listen(port)
    finally:
        s.close()
    assert not H.is_running(port)


def test_scripts_are_served_as_javascript():
    import mimetypes

    assert mimetypes.guess_type("index.js")[0] == "text/javascript"


def test_copy_is_the_default_when_links_are_not_allowed(tmp_path, monkeypatch):
    monkeypatch.setenv("CULLMATE_HOME", str(tmp_path))

    def no_link(*_a, **_k):
        raise OSError(1314, "A required privilege is not held by the client")

    monkeypatch.setattr(selection.os, "symlink", no_link)
    selection.links_supported.cache_clear()
    try:
        assert selection.links_supported() is False
    finally:
        selection.links_supported.cache_clear()
    assert [p for p in tmp_path.iterdir() if p.name.startswith(".linktest")] == []


def test_directml_failure_continues_on_the_cpu():
    class Gpu:
        def run(self, *_a):
            raise RuntimeError("887A0005 device removed")

    class Cpu:
        def run(self, names, feed):
            return ["cpu", feed]

        def get_providers(self):
            return ["CPUExecutionProvider"]

    s = _DmlSession(Gpu(), Cpu)
    assert s.run(None, 1) == ["cpu", 1]
    assert s.run(None, 2) == ["cpu", 2]
    assert s.get_providers() == ["CPUExecutionProvider"]


def test_socket_constant_for_windows():
    # listen() needs it on Windows only; make sure the name is right where it exists
    assert hasattr(socket, "SO_EXCLUSIVEADDRUSE") == (H.sys.platform == "win32")
