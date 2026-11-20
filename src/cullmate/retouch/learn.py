"""Retouch suggestions that learn from what you keep.

A suggestion is a spot you fixed before on this person, placed on another photo of them (service.suggest).
What you keep when you save a photo is the answer: a suggested spot with one of your final marks on it was
kept, one without was skipped. From those answers, per catalog:

* one circle per spot: several remembered spots that land on the same blemish are shown once;
* each remembered spot has a record (kept / skipped), weighted toward photos taken around the same time
  (a blemish comes and goes; makeup changes per event). A spot is shown while the chance you keep it is at
  least P_MIN; a spot you skip keeps getting quieter, and fixing it yourself brings it back;
* a contrast bar: the faint end of the suggestions is cut where you skip more than you keep (missing a
  spot you would keep costs MISS_COST times an extra circle).

Hidden suggestions are still measured, so the record keeps learning, and the editor can show them on request.
Tuned on replays of real saves (docs/RETOUCH_RESEARCH.md, section 11). Logs carry counts only.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import time
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

MIN_CONTRAST = 2.0       # never offered below this (Lab units, see engine.snap)
MEASURE_MIN = 0.5        # candidates are measured (and learned from) down to this
P_MIN = 0.3              # show a spot while the learned chance you keep it is at least this
PRIOR_KEEP, PRIOR_SKIP = 1.0, 1.0   # a new spot starts at 50 %
TAU_S = 12 * 3600        # answers on photos taken this close in time count most
FLOOR = 0.25             # ... and answers from far away still count this much
MISS_COST = 2.0          # contrast bar: hiding a spot you keep costs this many extra circles
MIN_ANSWERS = 30         # the bar moves only after this many answered spots
BAR_MAX = 15.0
MATCH = 1.5              # a final mark within this many radii of a suggestion means it was kept
MAX_SHOWN = 12


@dataclass
class Candidate:
    k: int                      # index on this photo
    tids: list[int]             # remembered spots that land here
    person_id: int
    x: float
    y: float
    r: float
    contrast: float
    p: float = 0.5              # learned chance you keep it
    shown: bool = True
    why: str = ""               # why it is hidden: "skipped" | "faint"

    def public(self) -> dict:
        return dict(k=self.k, target_id=self.tids[0], target_ids=self.tids, person_id=self.person_id,
                    x=round(self.x, 1), y=round(self.y, 1), r=round(self.r, 1), contrast=round(self.contrast, 1),
                    p=round(self.p, 2), shown=self.shown, why=self.why)


def cluster(raw: list[tuple[int, int, float, float, float, float]]) -> list[Candidate]:
    """(target id, person id, x, y, r, contrast) placed on a photo -> one candidate per spot. Remembered spots
    that snap onto the same blemish become one, the most visible first."""
    out: list[Candidate] = []
    for tid, pid, x, y, r, c in sorted(raw, key=lambda t: -t[5]):
        if c < MEASURE_MIN:
            continue
        for cd in out:
            if cd.person_id == pid and math.hypot(cd.x - x, cd.y - y) < max(cd.r, r):
                cd.tids.append(tid)
                break
        else:
            out.append(Candidate(len(out), [tid], pid, x, y, r, c))
    return out


def match(cands: list[Candidate], marks: list[dict]) -> list[bool]:
    """Which candidates the final marks kept (each mark answers for at most one candidate, nearest first)."""
    pairs = sorted(
        (math.hypot(m["x"] - c.x, m["y"] - c.y), i, j)
        for i, c in enumerate(cands) for j, m in enumerate(marks)
        if math.hypot(m["x"] - c.x, m["y"] - c.y) < MATCH * max(float(m.get("r", 0)), c.r)
    )
    kept, used = [False] * len(cands), set()
    for _d, i, j in pairs:
        if not kept[i] and j not in used:
            kept[i] = True
            used.add(j)
    return kept


@dataclass
class Model:
    bar: float = MIN_CONTRAST
    answers: int = 0
    photos: int = 0
    by_target: dict[int, list[tuple[bool, float]]] = field(default_factory=dict)

    def p(self, tids: list[int], taken: float | None) -> float:
        best = 0.0
        for t in tids:
            k = n = 0.0
            for kept, at in self.by_target.get(t, ()):
                w = 1.0 if taken is None or at is None else FLOOR + (1 - FLOOR) * math.exp(-abs(taken - at) / TAU_S)
                k += w * kept
                n += w
            best = max(best, (k + PRIOR_KEEP) / (n + PRIOR_KEEP + PRIOR_SKIP))
        return best

    def rank(self, cands: list[Candidate], taken: float | None) -> list[Candidate]:
        """Decide what to show (sets p, shown, why); most likely first."""
        for c in cands:
            c.p = self.p(c.tids, taken)
            c.shown, c.why = True, ""
            if c.contrast < max(MIN_CONTRAST, self.bar):
                c.shown, c.why = False, "faint"
            elif c.p < P_MIN:
                c.shown, c.why = False, "skipped"
        cands.sort(key=lambda c: (-c.shown, -c.p * c.contrast))
        for c in [c for c in cands if c.shown][MAX_SHOWN:]:
            c.shown, c.why = False, "skipped"
        return cands

    def quiet(self) -> int:
        """Remembered spots you mostly skip (ignoring time)."""
        return sum(1 for t in self.by_target if self.p([t], None) < P_MIN)

    def summary(self) -> dict:
        return dict(photos=self.photos, answers=self.answers, bar=round(self.bar, 1), quiet=self.quiet())


def learn_bar(rows: list[tuple[float, bool]]) -> float:
    """Contrast bar from answered spots: (contrast, kept). Minimises skipped-but-shown + MISS_COST x kept-but-hidden."""
    if len(rows) < MIN_ANSWERS or not any(k for _c, k in rows) or all(k for _c, k in rows):
        return MIN_CONTRAST
    grid = sorted({MIN_CONTRAST} | {round(c, 1) for c, _k in rows if MIN_CONTRAST < c <= BAR_MAX})
    best, bar = None, MIN_CONTRAST
    for t in grid:
        cost = sum(1 for c, k in rows if c >= t and not k) + MISS_COST * sum(1 for c, k in rows if c < t and k)
        if best is None or cost < best:
            best, bar = cost, t
    return bar


def load(con: sqlite3.Connection) -> Model:
    m = Model()
    spots: dict[tuple[int, int], tuple[float, bool]] = {}
    shots = set()
    for r in con.execute("SELECT shot_id, k, target_id, kept, contrast, taken_at FROM retouch_feedback"):
        m.by_target.setdefault(r["target_id"], []).append((bool(r["kept"]), r["taken_at"]))
        spots[(r["shot_id"], r["k"])] = (r["contrast"] or 0.0, bool(r["kept"]))
        shots.add(r["shot_id"])
    m.answers, m.photos = len(spots), len(shots)
    m.bar = learn_bar(list(spots.values()))
    return m


# -- recording ---------------------------------------------------------------------------------

def save_offers(con: sqlite3.Connection, sid: int, cands: list[Candidate]) -> None:
    """What was measured on this photo the last time its suggestions were asked for (shown or not)."""
    con.execute("DELETE FROM retouch_offer WHERE shot_id=?", (sid,))
    now = time.time()
    con.executemany(
        "INSERT INTO retouch_offer(shot_id, k, tids, person_id, x, y, r, contrast, p, shown, at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        [(sid, c.k, json.dumps(c.tids), c.person_id, c.x, c.y, c.r, c.contrast, c.p, int(c.shown), now) for c in cands])


def _offers(con: sqlite3.Connection, sid: int) -> list[Candidate]:
    return [Candidate(r["k"], json.loads(r["tids"]), r["person_id"], r["x"], r["y"], r["r"], r["contrast"], r["p"] or 0.5,
                      bool(r["shown"]))
            for r in con.execute("SELECT * FROM retouch_offer WHERE shot_id=? ORDER BY k", (sid,))]


def _taken(con: sqlite3.Connection, sid: int) -> float | None:
    r = con.execute("SELECT taken_at FROM shots WHERE id=?", (sid,)).fetchone()
    return r[0] if r else None


def write_answers(con: sqlite3.Connection, sid: int, cands: list[Candidate], kept: list[bool], source: str) -> dict:
    """Replace this photo's answers (a re-save answers again; it never counts twice)."""
    taken = _taken(con, sid)
    now = time.time()
    con.execute("DELETE FROM retouch_feedback WHERE shot_id=?", (sid,))
    con.executemany(
        "INSERT INTO retouch_feedback(shot_id, k, target_id, kept, contrast, taken_at, shown, source, at) VALUES(?,?,?,?,?,?,?,?,?)",
        [(sid, c.k, t, int(k), c.contrast, taken, int(c.shown), source, now) for c, k in zip(cands, kept, strict=True) for t in c.tids])
    shown = [k for c, k in zip(cands, kept, strict=True) if c.shown]
    st = dict(shown=len(shown), kept_shown=sum(shown), kept_hidden=sum(k for c, k in zip(cands, kept, strict=True) if not c.shown),
              measured=len(cands))
    log.info("retouch learn: shot %d (%s): %d shown, %d of them kept; %d hidden were fixed by hand; %d spots measured",
             sid, source, st["shown"], st["kept_shown"], st["kept_hidden"], st["measured"])
    return st


def record_save(con: sqlite3.Connection, sid: int, marks: list[dict]) -> dict | None:
    """The photo was saved with these marks: answer every spot measured on it."""
    cands = _offers(con, sid)
    if not cands:
        return None
    return write_answers(con, sid, cands, match(cands, marks), "save")


def record_dismiss(con: sqlite3.Connection, sid: int) -> int:
    """"Ignore" on the suggestions of a photo that was not saved: every shown spot was skipped."""
    if con.execute("SELECT 1 FROM retouch_feedback WHERE shot_id=? AND source IN ('save', 'history') LIMIT 1", (sid,)).fetchone():
        return 0   # its saved answer stands
    cands = [c for c in _offers(con, sid) if c.shown]
    if cands:
        write_answers(con, sid, cands, [False] * len(cands), "dismiss")
    return len(cands)


def forget(con: sqlite3.Connection, target_id: int) -> None:
    con.execute("DELETE FROM retouch_feedback WHERE target_id=?", (target_id,))
