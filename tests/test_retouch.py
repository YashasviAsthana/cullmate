"""Retouch safety and behaviour tests on synthetic images only (no real photos)."""

from __future__ import annotations

import json
import os
import socket
import threading
from pathlib import Path

import cv2
import numpy as np
import pytest

from cullmate import netguard, safety
from cullmate.retouch import correct as cr
from cullmate.retouch import service


def skin_patch(h=400, w=400, seed=0) -> np.ndarray:
    """Float RGB skin-like texture: base tone, gentle shading, pores (fine noise)."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[:h, :w].astype(np.float32)
    base = np.array([0.80, 0.62, 0.52], np.float32)
    shade = 1.0 + 0.04 * np.sin(xx / 90.0) * np.cos(yy / 120.0)
    img = base * shade[..., None]
    img += rng.normal(0, 0.012, (h, w, 1)).astype(np.float32)  # pores / grain (luma)
    return np.clip(img, 0, 1)


def add_lab(img, cx, cy, r, dL=0.0, da=0.0, db=0.0):
    """Add a smooth Lab bump (a pimple: redder and darker) of radius r."""
    lab = cv2.cvtColor(img, cv2.COLOR_RGB2Lab)
    yy, xx = np.mgrid[: img.shape[0], : img.shape[1]].astype(np.float32)
    g = np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * (r / 1.5) ** 2))
    lab[..., 0] += dL * g
    lab[..., 1] += da * g
    lab[..., 2] += db * g
    return np.clip(cv2.cvtColor(lab, cv2.COLOR_Lab2RGB), 0, 1)


def lab_of(img):
    return cv2.cvtColor(img.astype(np.float32), cv2.COLOR_RGB2Lab)


# -- correction ---------------------------------------------------------------------------------

def test_even_tone_removes_redness_but_keeps_texture():
    clean = skin_patch()
    spot = add_lab(clean, 200, 200, 14, dL=-6, da=14)
    out = cr.even_tone(spot, 200, 200, 14, skin=np.ones(spot.shape[:2], bool))
    a_before = lab_of(spot)[190:211, 190:211, 1].mean() - lab_of(clean)[190:211, 190:211, 1].mean()
    a_after = lab_of(out)[190:211, 190:211, 1].mean() - lab_of(clean)[190:211, 190:211, 1].mean()
    # the approved Natural look removes most of the excess but not all: the correction is a smooth field so
    # that pores keep their contrast (docs/RETOUCH_RESEARCH.md section 7)
    assert a_before > 8 and a_after < 0.45 * a_before
    # fine texture (pores) inside the spot is kept: high-pass energy within 15% of the clean skin's
    hp = lambda x: x[..., 0] - cv2.GaussianBlur(x[..., 0], (0, 0), 1.0)  # noqa: E731
    e_out, e_clean = hp(lab_of(out))[185:216, 185:216].std(), hp(lab_of(clean))[185:216, 185:216].std()
    assert abs(e_out / e_clean - 1) < 0.15


def test_even_tone_never_edits_outside_skin():
    img = add_lab(skin_patch(), 200, 200, 14, dL=-6, da=14)
    skin = np.ones(img.shape[:2], bool)
    skin[:, 205:] = False  # right half of the spot is "not skin" (say, a lip or an eye)
    out = cr.even_tone(img, 200, 200, 14, skin=skin)
    assert np.array_equal(out[:, 210:], img[:, 210:])


def test_even_tone_leaves_dark_but_not_red_alone():
    """Beard, stubble and shadows are darker but not redder: never lightened."""
    img = add_lab(skin_patch(), 200, 200, 14, dL=-15, da=0.0)
    out = cr.even_tone(img, 200, 200, 14, skin=np.ones(img.shape[:2], bool))
    assert np.abs(lab_of(out) - lab_of(img)).max() < 0.5


def test_even_tone_keeps_highlights():
    img = add_lab(skin_patch(), 200, 200, 14, dL=+12, da=10)  # a red spot with a shiny top
    out = cr.even_tone(img, 200, 200, 14, skin=np.ones(img.shape[:2], bool))
    assert (lab_of(out)[..., 0] - lab_of(img)[..., 0]).min() > -0.5   # brightness never lowered


def test_head_mask_finds_whitehead_not_hair():
    img = add_lab(skin_patch(), 200, 200, 14, dL=-4, da=10)
    img = add_lab(img, 203, 198, 3, dL=+25, db=+25)        # yellow-white head
    hair = img.copy()
    cv2.line(hair, (120, 100), (170, 150), (0.25, 0.2, 0.18), 2)  # a dark stubble hair, not red
    m = cr.head_mask(img, 200, 200, 14)
    assert m.any() and m[198, 203]
    m2 = cr.head_mask(hair, 145, 125, 14)
    assert not m2.any()


# -- network guard -------------------------------------------------------------------------------

def test_netguard_blocks_outgoing_but_not_loopback():
    netguard.install()
    with pytest.raises(PermissionError):
        socket.getaddrinfo("example.com", 443)
    s = socket.socket()
    s.settimeout(0.2)
    with pytest.raises(PermissionError):
        s.connect(("93.184.216.34", 443))
    s.close()
    # loopback is fine (the local UI)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    c = socket.socket()
    c.connect(srv.getsockname())
    c.close()
    srv.close()


def test_netguard_allows_only_the_downloading_thread():
    netguard.install()
    seen = {}

    def other():
        try:
            socket.getaddrinfo("example.com", 443)
            seen["other"] = "allowed"
        except PermissionError:
            seen["other"] = "blocked"
        except OSError:
            seen["other"] = "allowed"   # no network in the test box: the guard did not stop it

    with netguard.allow_downloads():
        t = threading.Thread(target=other)
        t.start()
        t.join()
    assert seen["other"] == "blocked"


# -- output folder safety ------------------------------------------------------------------------

def test_render_refuses_library_and_foreign_folders(tmp_path: Path, monkeypatch):
    lib = tmp_path / "library"
    lib.mkdir()
    monkeypatch.setenv("CULLMATE_PROTECTED_ROOTS", "")
    safety.protect(lib)
    with pytest.raises(PermissionError):
        service._check_dest(lib / "retouched")
    foreign = tmp_path / "someone-elses"
    foreign.mkdir()
    (foreign / "holiday.jpg").write_bytes(b"x")
    with pytest.raises(FileExistsError):
        service._check_dest(foreign)
    ours = tmp_path / "ours"
    assert service._check_dest(ours) == {"created": []}
    (ours / service.OUT_MARKER).write_text(json.dumps({"created": ["a.jpg"]}))
    (ours / "a.jpg").write_bytes(b"x")
    assert service._check_dest(ours)["created"] == ["a.jpg"]
    with pytest.raises(safety.UnsafeWriteError):
        safety.check_write(lib / "x.jpg")


def test_retouched_copy_next_to_original_is_the_only_library_write(tmp_path: Path, monkeypatch):
    """the user's choice: the copy goes to <photo folder>/retouched/<same name>; nothing else in the library"""
    lib = tmp_path / "library"
    (lib / "day1").mkdir(parents=True)
    orig = lib / "day1" / "DSC0001.JPG"
    orig.write_bytes(b"original")
    monkeypatch.setenv("CULLMATE_PROTECTED_ROOTS", "")
    safety.protect(lib)
    d = service.library_dest(str(orig))
    assert d == lib / "day1" / "retouched"
    safety.check_retouch_write(d / "DSC0001.JPG")  # allowed
    for bad in (orig, lib / "day1" / "x.jpg", d / "notes.txt", lib / "day1" / "other" / "DSC0001.JPG"):
        with pytest.raises(safety.UnsafeWriteError):
            safety.check_retouch_write(bad)
    with pytest.raises(safety.UnsafeWriteError):
        safety.check_write(d / "DSC0001.JPG")  # the general guard is unchanged
    assert service._check_library_dest(d) == {"created": []}
    # a file cullmate did not create is never deleted, even in the retouched folder
    (d / "DSC0002.JPG").write_bytes(b"theirs")
    assert not service._delete_own_copy(d / "DSC0002.JPG") and (d / "DSC0002.JPG").exists()
    (d / "DSC0001.JPG").write_bytes(b"ours")
    (d / service.OUT_MARKER).write_text(json.dumps({"created": ["DSC0001.JPG"]}))
    from cullmate import scanner
    assert scanner._own_retouched(str(d)) == {"DSC0001.JPG"}  # the scan skips it, but not the user's DSC0002
    assert service._delete_own_copy(d / "DSC0001.JPG") and not (d / "DSC0001.JPG").exists()
    assert orig.read_bytes() == b"original"


def test_even_tone_dark_mode_evens_a_marked_dark_spot():
    """A spot the user clicked may be dark without being red (a scab): with dark=True it is evened."""
    img = add_lab(skin_patch(), 200, 200, 12, dL=-14, da=0.0)
    skin = np.ones(img.shape[:2], bool)
    auto = cr.even_tone(img, 200, 200, 12, skin=skin)
    marked = cr.even_tone(img, 200, 200, 12, skin=skin, dark=True)
    d_auto = lab_of(auto)[200, 200, 0] - lab_of(img)[200, 200, 0]
    d_marked = lab_of(marked)[200, 200, 0] - lab_of(img)[200, 200, 0]
    assert d_auto < 0.5 and d_marked > 4.0


def test_face_filter_only_touches_skin_and_keeps_pores():
    img = skin_patch()
    img = add_lab(img, 150, 200, 30, da=6)          # a blotch
    skin = np.zeros(img.shape[:2], bool)
    skin[60:340, 60:300] = True
    out = cr.face_filter(img, skin, iod=260.0, strength=1.0)
    assert np.array_equal(out[:, 320:], img[:, 320:])            # outside the skin: bit-identical
    hp = lambda x: x[..., 0] - cv2.GaussianBlur(x[..., 0], (0, 0), 1.0)  # noqa: E731
    ratio = hp(lab_of(out))[120:280, 100:260].std() / hp(lab_of(img))[120:280, 100:260].std()
    assert 0.6 < ratio < 1.0                                      # pores softened a little, never removed
    blotch = lambda x: lab_of(x)[190:210, 140:160, 1].mean() - lab_of(x)[190:210, 250:270, 1].mean()  # noqa: E731
    assert blotch(out) < 0.75 * blotch(img)                       # blotchy colour evened
    assert np.array_equal(cr.face_filter(img, skin, 260.0, 0.0), img.astype(np.float32))


def test_spec_is_validated():
    sp = service.clean_spec({"marks": [{"x": 10.04, "y": 5, "r": 0.5}, {"x": float("nan"), "y": 1, "r": 3}], "filter": 3,
                             "look": "natural"})
    assert sp == {"marks": [{"x": 10.0, "y": 5.0, "r": 2.0}], "filter": 1.0, "look": "natural"}
    with pytest.raises(ValueError):
        service.clean_spec({"look": "plastic"})


# -- RAW photos ----------------------------------------------------------------------------------

def _camera_look(lin: np.ndarray) -> np.ndarray:
    """A made-up camera rendering of linear RGB: exposure gain, an S-curve and extra saturation."""
    from cullmate.retouch import raw_render as rr

    e = rr._oetf(np.clip(lin * 1.6, 0, 1))
    e = e + 0.12 * np.sin(2 * np.pi * e) / (2 * np.pi) * -1.0      # contrast (monotone)
    grey = e.mean(axis=2, keepdims=True)
    return np.clip(grey + 1.25 * (e - grey), 0, 1).astype(np.float32)


def _scene(seed: int, h=270, w=404) -> np.ndarray:
    """Smooth random linear RGB picture (large even areas, like a real photo after shrinking)."""
    rng = np.random.default_rng(seed)
    small = rng.uniform(0.0, 0.6, (9, 13, 3)).astype(np.float32) ** 1.8
    return np.clip(cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC), 0, 1)


def test_raw_look_fit_matches_the_camera_rendering():
    from cullmate.retouch import raw_render as rr

    lin = _scene(1)
    ref = _camera_look(lin)
    plain = rr.tone_de(rr._oetf(lin), ref)
    lut, st = rr.fit_look(lin, ref)
    assert lut.shape == (rr.LUT_N,) * 3 + (3,)
    assert plain > 5 and st["tone_de"] < 1.0                       # a plain development is far off, the fit is not
    # a camera table fitted on other pictures already gets close on a new one, and the per-photo fit closes in
    parts = [rr.samples(_scene(s), _camera_look(_scene(s)), 20_000) for s in (2, 3, 4, 5)]
    cam = rr.fit_samples(*(np.concatenate([p[i] for p in parts]) for i in range(3)), None, lam=5.0)
    assert rr.tone_de(rr._lut_eval(cam, rr._oetf(lin) * (rr.LUT_N - 1)), ref) < 2.5
    _lut2, st2 = rr.fit_look(lin, ref, cam)
    assert st2["tone_de"] < 1.0


def test_raw_look_table_is_applied_at_full_precision():
    from cullmate.retouch import raw_render as rr

    lin = _scene(7, 120, 200)
    lut, _st = rr.fit_look(_scene(1), _camera_look(_scene(1)))
    lin16 = np.round(lin * 65535).astype(np.uint16)
    out = rr.apply_lut(lin16, lut)
    want = rr._lut_eval(lut, rr._oetf(lin16.astype(np.float32) / 65535) * (rr.LUT_N - 1))
    assert out.dtype == np.uint8 and np.abs(out.astype(np.float32) - want * 255).max() <= 1.0
    # the identity table is plain sRGB encoding
    ident = rr.apply_lut(lin16, rr.identity_lut())
    assert np.abs(ident.astype(np.float32) - rr._oetf(lin16.astype(np.float32) / 65535) * 255).max() <= 1.0


def test_de2000_reference_values():
    from cullmate.retouch import raw_render as rr

    # pairs from Sharma, Wu, Dalal (2005), "The CIEDE2000 color-difference formula", table 1
    a = np.array([[50.0, 2.6772, -79.7751], [50.0, -1.3802, -84.2814], [50.0, 2.5, 0.0], [60.2574, -34.0099, 36.2677]])
    b = np.array([[50.0, 0.0, -82.7485], [50.0, 0.0, -82.7485], [50.0, 0.0, -2.5], [60.4626, -34.1751, 39.4387]])
    assert np.allclose(rr.de2000(a, b), [2.0425, 1.0000, 4.3065, 1.2644], atol=2e-4)


def test_raw_copy_is_a_jpeg_and_the_embedded_camera_jpeg_is_spliced(tmp_path: Path):
    """RAW-only photo with the camera's full-size JPEG inside: saved by splice, identical outside the edit.
    Without one (developed): a single quality 95 encode. The "RAW" itself is never written."""
    import io

    from PIL import Image

    from cullmate.retouch import raw_render as rr

    rgb = (skin_patch(480, 640) * 255).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(rgb).save(buf, "JPEG", quality=85, subsampling=1)
    cam = buf.getvalue()
    base = np.asarray(Image.open(io.BytesIO(cam)).convert("RGB"))
    raw = tmp_path / "DSC0001.ARW"
    raw.write_bytes(b"not really a raw file")
    edited = base.copy()
    edited[200:230, 300:340] = (200, 150, 130)
    changed = np.any(edited != base, axis=2)

    src = rr.Source("embedded", base, cam, flip=0, servable=True)
    assert rr.base_jpeg(src) == cam                                 # the browser gets the camera JPEG as it is
    out = tmp_path / "retouched" / "DSC0001.jpg"
    st = rr.write(str(raw), src, edited, changed, str(out))
    got = np.asarray(Image.open(out).convert("RGB"))
    far = np.ones(changed.shape, bool)
    far[168:264, 264:376] = False
    assert st["mode"] == "raw-embedded-splice" and np.array_equal(got[far], base[far])
    assert np.abs(got[205:225, 305:335].astype(int) - edited[205:225, 305:335]).mean() < 6

    # a photo taken upright: the camera JPEG is stored sideways (LibRaw flip 5 or 6). The editor works on the
    # upright picture; the copy is spliced in the stored orientation, so it is still identical outside the edit
    for flip in (5, 6, 3):
        up = rr._rotate(base, flip)
        ed = up.copy()
        ed[300:340, 200:230] = (200, 150, 130)
        ch = np.any(ed != up, axis=2)
        o = tmp_path / "retouched" / f"DSC000{flip}.jpg"
        st = rr.write(str(raw), rr.Source("embedded", up, cam, flip=flip, servable=True), ed, ch, str(o))
        stored = np.asarray(Image.open(o).convert("RGB"))
        assert st["mode"] == "raw-embedded-splice" and stored.shape == base.shape
        back = rr._rotate(stored, flip)                              # what a viewer shows after the EXIF turn
        near = cv2.dilate(ch.astype(np.uint8), np.ones((97, 97), np.uint8)) > 0
        assert np.array_equal(back[~near], up[~near]) and np.abs(back[ch].astype(int) - ed[ch]).mean() < 6

    dev = rr.Source("developed", base, icc=rr.srgb_icc())
    out2 = tmp_path / "retouched" / "DSC0002.jpg"
    st2 = rr.write(str(raw), dev, edited, changed, str(out2))
    with Image.open(out2) as im:
        assert st2["mode"] == "raw-developed-q95-444" and im.size == (640, 480) and im.info.get("icc_profile")
    assert Image.open(io.BytesIO(rr.base_jpeg(dev))).size == (640, 480)
    assert raw.read_bytes() == b"not really a raw file"


def test_raw_only_shots_are_retouched_on_the_raw():
    import sqlite3

    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE shots(id INTEGER PRIMARY KEY, jpeg_asset_id INTEGER, raw_asset_id INTEGER)")
    con.execute("CREATE TABLE assets(id INTEGER PRIMARY KEY, width INTEGER, height INTEGER, orientation INTEGER)")
    con.executemany("INSERT INTO shots VALUES(?,?,?)", [(1, 10, 11), (2, None, 12), (3, None, None)])
    # the catalog stores the upright size: a portrait camera JPEG (EXIF orientation 8) is 4000 wide, 6000 high
    con.execute("INSERT INTO assets VALUES(10, 4000, 6000, 8)")
    assert service._shot(con, 1) == (10, False)                     # a pair: the camera JPEG
    assert service._shot(con, 2) == (12, True)                      # RAW only: the RAW
    with pytest.raises(ValueError):
        service._shot(con, 3)
    with pytest.raises(LookupError):
        service._shot(con, 4)
    assert service._oriented_size(con, service._shot(con, 1)) == (4000, 6000)
    assert service._key(2, {"marks": []}, raw=True) != service._key(2, {"marks": []})


def test_library_stays_protected_under_both_its_names(tmp_path: Path, monkeypatch):
    """A library reached through another name (a link, or a mapped network drive on Windows): the guard refuses both,
    also when the name only starts to resolve after the library was opened."""
    lib = tmp_path / "Library"
    lib.mkdir()
    alias = tmp_path / "alias"
    monkeypatch.setenv("CULLMATE_PROTECTED_ROOTS", "")
    safety.protect(alias)  # opened while the drive is away: the name does not lead anywhere yet
    try:
        alias.symlink_to(lib, target_is_directory=True)
    except OSError:
        pytest.skip("no symlinks here")
    with pytest.raises(safety.UnsafeWriteError):
        safety.check_write(alias / "x.jpg")
    safety.protect(alias)
    for p in (alias / "x.jpg", lib / "x.jpg", lib / "sub" / ".." / "x.jpg"):
        with pytest.raises(safety.UnsafeWriteError):
            safety.check_write(p)
    safety.check_write(tmp_path / "Library 2" / "x.jpg")  # a neighbour with a longer name is not the library


def test_library_with_a_path_separator_in_its_name_is_protected(tmp_path: Path, monkeypatch):
    lib = tmp_path / ("Trip;10" if os.name == "nt" else "Trip 10:30")
    lib.mkdir()
    monkeypatch.setenv("CULLMATE_PROTECTED_ROOTS", "")
    safety.protect(lib)
    with pytest.raises(safety.UnsafeWriteError):
        safety.check_write(lib / "x.jpg")
