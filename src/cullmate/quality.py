"""Per-shot keeper signals shared by the grid, burst stacking, auto-cull and selection drafting.

Only *main* faces are judged: faces at least half the size of the largest face in the frame (named or key
people count down to 30%). A guest blinking in the background does not mark down a couple portrait.
Thresholds were calibrated on public portraits (see docs/RESEARCH.md); none of them look at your photos.
"""

from __future__ import annotations

import logging
import sqlite3
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

log = logging.getLogger(__name__)

EYES_CLOSED = 0.55      # both MediaPipe eyeBlink scores above this = eyes closed
EYES_MIN_FACE = 60      # only judge eyes/smiles on faces at least this big (analysis-image px)
LAUGH_SMILE = 0.6       # closed eyes with a big smile is laughing, not a blink
MAIN_REL = 0.5          # main subjects: at least this fraction of the largest face's size
KEY_REL = 0.3           # named / key people count as main down to this fraction
MAIN_MIN_PX = 40        # faces smaller than this are never judged
SOFT_ABS = 0.75         # eye focus below this is very soft on any face (sharp faces measure about 1.4 to 3.2)
SOFT_MIN_FACE = 60      # only call a face "very soft" when it is big enough to judge
AWAY_YAW = 1.2          # |yaw| on the -2..2 landmark scale: roughly a profile view
MOUTH_JAW, MOUTH_SMILE = 0.45, 0.25   # jaw open without a smile: caught mid-word
BLOWN = (0.30, 0.60)    # blown fraction of the face centre: JPEG-only, RAW-backed (RAW has highlight headroom)
DARK = (0.10, 0.04)     # face centre brightness below this: JPEG-only, RAW-backed (RAW lifts shadows well)
EDGE = 0.003            # face box this close to the frame edge = face cut off
SMILE_ON = 0.25         # mouthSmile at or above this counts as smiling (or upper lip raised >= UPPER_ON)
UPPER_ON = 0.5
WIDE_GRIN = 0.55        # grin width (0..1, see grin_of) at or above this = very wide grin; the UI has a slider
BLUR_ABS = 1.05         # whole-frame sharpness (log10) below this with no sharp face = blurry frame
ACC_LUMA, ACC_CONTRAST, ACC_SHARP = 0.05, 0.035, 0.6   # accidental frames (lens cap, ground, black)

# Defects that make a photo "weaker" when a better frame of the same moment exists. Looking away and a face
# touching the frame edge are often deliberate (candid profiles, tight crops): shown as notes, never a reason.
DEFECTS = {"closed", "soft", "softer", "mouth", "blown", "dark"}
REJECTS = {"accidental", "blurry", "allsoft"}
EXPR_UNKNOWN, EXPR_NONE, EXPR_SMILE, EXPR_WIDE = 0, 1, 2, 3


@dataclass
class MainFace:
    face_id: int
    person_id: int | None
    size: float
    focus: float | None
    focus_n: float | None
    issues: list[str] = field(default_factory=list)


@dataclass
class ShotSignals:
    shot_id: int
    sharp: float | None = None
    sharp_pct: float = 0.5
    n_faces: int = 0
    closed: int = 0
    smile: float = 0.0
    people: list[int] = field(default_factory=list)
    rating: int = 0
    flag: int = 0
    score: float = 0.0
    raw: bool = False
    expr: int = EXPR_UNKNOWN
    grin: float = 0.0       # widest grin among main faces, 0..1
    focus_pct: float | None = None
    main: list[MainFace] = field(default_factory=list)
    issues: list[tuple[str, int | None]] = field(default_factory=list)

    @property
    def reject(self) -> bool:
        return any(c in REJECTS for c, _ in self.issues)

    @property
    def defects(self) -> list[tuple[str, int | None]]:
        return [i for i in self.issues if i[0] in DEFECTS]


def _face_rows(con: sqlite3.Connection):
    return con.execute(
        "SELECT f.id, f.shot_id, f.person_id, f.size_px, f.x, f.y, f.w, f.h, f.yaw,"
        " COALESCE(x.blink_l, f.blink_l) AS bl, COALESCE(x.blink_r, f.blink_r) AS br,"
        " COALESCE(x.smile, f.smile) AS smile, x.focus, x.focus_n, x.luma, x.clip, x.look_down, x.jaw_open, x.bshapes"
        " FROM faces f LEFT JOIN face_extra x ON x.face_id = f.id"
    ).fetchall()


# MediaPipe blendshape indices
_SMILE, _UPPER, _LOWER, _STRETCH, _JAW = (44, 45), (48, 49), (34, 35), (46, 47), 25


def grin_of(bshapes: bytes | None) -> tuple[bool, float] | None:
    """(smiling, grin width 0..1) from the 52 blendshapes, or None when unmeasured.

    Calibrated by eye on public smiling portraits: a very wide grin differs from a normal toothy smile by the
    lower lip dropping (lower teeth showing), the lips stretching and the mouth opening, on top of the smile
    itself. jawOpen alone stays near zero for most grins. Normal smiles with teeth scored 0.28 to 0.48, broad
    full-teeth smiles 0.54 to 0.61, wide open grins and laughs 0.66 and up."""
    if not bshapes:
        return None
    b = np.frombuffer(bshapes, dtype=np.float16).astype(np.float32)
    if b.size < 52:
        return None
    smile = float(b[list(_SMILE)].mean())
    upper = float(b[list(_UPPER)].mean())
    if smile < SMILE_ON and upper < UPPER_ON:
        return False, 0.0
    raw = max(smile, upper) + float(b[list(_LOWER)].mean()) + float(b[_JAW]) + 0.5 * float(b[list(_STRETCH)].mean())
    return True, float(min(1.0, max(0.0, (raw - 0.5) / 1.5)))


def _expr_of(r) -> tuple[int, float]:
    g = grin_of(r["bshapes"])
    if g is None:
        sm = r["smile"]
        if sm is None:
            return EXPR_UNKNOWN, 0.0
        return (EXPR_SMILE if sm >= SMILE_ON else EXPR_NONE), 0.0
    smiling, width = g
    if not smiling:
        return EXPR_NONE, 0.0
    return (EXPR_WIDE if width >= WIDE_GRIN else EXPR_SMILE), width


def _face_issues(r, raw: bool) -> list[str]:
    out = []
    size = r["size_px"] or 0
    bl, br, sm = r["bl"], r["br"], r["smile"]
    # eyeLookDown is NOT used to excuse a blink: on public photos it reads 0.73 to 0.84 for closed eyes (the iris
    # is hidden), while people genuinely looking down mostly stay under 0.35 blink anyway.
    if size >= EYES_MIN_FACE and bl is not None and br is not None and min(bl, br) >= EYES_CLOSED:
        if not (sm is not None and sm >= LAUGH_SMILE):
            out.append("closed")
    if size >= SOFT_MIN_FACE and r["focus"] is not None and r["focus"] < SOFT_ABS:
        out.append("soft")
    if r["yaw"] is not None and abs(r["yaw"]) >= AWAY_YAW:
        out.append("away")
    if r["jaw_open"] is not None and r["jaw_open"] >= MOUTH_JAW and (sm or 0) < MOUTH_SMILE:
        out.append("mouth")
    if r["clip"] is not None and r["clip"] >= BLOWN[1 if raw else 0]:
        out.append("blown")
    if r["luma"] is not None and r["luma"] < DARK[1 if raw else 0]:
        out.append("dark")
    x, y, w, h = r["x"], r["y"], r["w"], r["h"]
    if x is not None and (x <= EDGE or y <= EDGE or x + w >= 1 - EDGE or y + h >= 1 - EDGE):
        out.append("cut")
    return out


def score_of(s: ShotSignals, important: set[int]) -> float:
    fq = s.focus_pct if s.focus_pct is not None else s.sharp_pct
    sc = fq
    sc += {EXPR_SMILE: 0.2, EXPR_WIDE: 0.1}.get(s.expr, 0.0)
    if s.main:
        closed = [m for m in s.main if "closed" in m.issues]
        if any(m.person_id in important for m in closed):
            sc -= 0.6
        elif closed:
            sc -= 0.4 * len(closed) / len(s.main)
        codes = {c for m in s.main for c in m.issues}
        sc -= 0.1 * ("away" in codes) + 0.1 * ("mouth" in codes) + 0.2 * ("cut" in codes)
        sc -= 0.3 * bool(codes & {"blown", "dark"}) + 0.4 * ("soft" in codes)
    codes = {c for c, _ in s.issues}
    sc -= 1.0 * bool(codes & {"blurry", "allsoft"}) + 2.0 * ("accidental" in codes)
    sc += 0.05 * s.rating + (0.15 if s.flag == 1 else 0.0) - (1.0 if s.flag == -1 else 0.0)
    return sc


def shot_signals(con: sqlite3.Connection) -> dict[int, ShotSignals]:
    rows = con.execute(
        "SELECT s.id, s.rating, s.flag, s.raw_asset_id, an.sharpness, an.n_faces, an.luma, x.contrast FROM shots s"
        " LEFT JOIN analysis an ON an.shot_id = s.id AND an.error IS NULL"
        " LEFT JOIN shot_extra x ON x.shot_id = s.id WHERE s.kind='photo'"
    ).fetchall()
    sharps = sorted(r["sharpness"] for r in rows if r["sharpness"] is not None)
    persons = con.execute("SELECT id, name, key, hidden FROM persons").fetchall()
    hidden = {p["id"] for p in persons if p["hidden"]}
    important = {p["id"] for p in persons if not p["hidden"] and (p["key"] or p["name"])}

    by_shot: dict[int, list] = defaultdict(list)
    for r in _face_rows(con):
        by_shot[r["shot_id"]].append(r)

    out: dict[int, ShotSignals] = {}
    main_focus: list[float] = []
    for r in rows:
        sid = r["id"]
        sharp = r["sharpness"]
        sig = ShotSignals(
            shot_id=sid, sharp=sharp, rating=r["rating"], flag=r["flag"], n_faces=r["n_faces"] or 0,
            raw=r["raw_asset_id"] is not None,
            sharp_pct=bisect_left(sharps, sharp) / len(sharps) if sharp is not None and sharps else 0.5,
        )
        faces = by_shot.get(sid, [])
        visible = [f for f in faces if f["person_id"] not in hidden]
        for f in visible:
            if f["person_id"] is not None and f["person_id"] not in sig.people:
                sig.people.append(f["person_id"])
        big = max((f["size_px"] or 0 for f in visible), default=0)
        mains = [
            f for f in visible
            if (f["size_px"] or 0) >= MAIN_MIN_PX
            and ((f["size_px"] or 0) >= MAIN_REL * big or (f["person_id"] in important and (f["size_px"] or 0) >= KEY_REL * big))
        ]
        exprs = []
        for f in mains:
            iss = _face_issues(f, sig.raw)
            sig.main.append(MainFace(f["id"], f["person_id"], f["size_px"] or 0, f["focus"], f["focus_n"], iss))
            sig.issues += [(c, f["person_id"]) for c in iss]
            if (f["size_px"] or 0) >= EYES_MIN_FACE:
                ex, width = _expr_of(f)
                exprs.append(ex)
                sig.grin = max(sig.grin, width)
                if f["smile"] is not None:
                    sig.smile = max(sig.smile, f["smile"])
            if f["focus"] is not None:
                main_focus.append(f["focus"])
        sig.closed = sum("closed" in m.issues for m in sig.main)
        known = [e for e in exprs if e != EXPR_UNKNOWN]
        if known:
            sig.expr = EXPR_WIDE if EXPR_WIDE in known else EXPR_SMILE if EXPR_SMILE in known else EXPR_NONE
        # whole-frame problems
        judged = [m for m in sig.main if m.size >= SOFT_MIN_FACE and m.focus is not None]
        if judged and all("soft" in m.issues for m in judged):
            sig.issues.append(("allsoft", None))
        if sharp is not None:
            sharp_face = any(m.focus is not None and m.focus >= SOFT_ABS for m in sig.main)
            if not sig.n_faces and (
                (r["luma"] is not None and r["luma"] < ACC_LUMA)
                or (r["contrast"] is not None and r["contrast"] < ACC_CONTRAST)
                or sharp < ACC_SHARP
            ):
                sig.issues.append(("accidental", None))
            elif sharp < BLUR_ABS and not sharp_face:
                sig.issues.append(("blurry", None))
        out[sid] = sig

    main_focus.sort()
    for sig in out.values():
        vals = [m.focus for m in sig.main if m.focus is not None]
        if vals and main_focus:
            sig.focus_pct = sum(bisect_left(main_focus, v) for v in vals) / len(vals) / len(main_focus)
        sig.score = score_of(sig, important)
    return out


def people_columns(con: sqlite3.Connection) -> dict[int, dict]:
    """Per-shot visible people + expression summary (main faces only)."""
    return {
        sid: {"people": s.people, "closed": s.closed, "smile": s.smile, "expr": s.expr, "grin": s.grin}
        for sid, s in shot_signals(con).items()
    }
