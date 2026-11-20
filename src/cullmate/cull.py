"""Auto-cull: suggest rejects with reasons. Nothing is ever applied: the user reviews and decides, and
suggestions only live in the catalog (originals are never touched).

Two tiers:
  reject  unusable on its own: accidental frame, blurry frame, every main face very soft
  weak    has a defect (eyes closed, softer face, mid-word, face blown out or too dark) AND a
          better frame of the same moment exists that shows the same people without that problem

A photo with a defect but no better alternative is NOT suggested (it may be the only record of that moment);
its issues are still shown as tags. Picks and photos the user kept are never suggested.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections import Counter, defaultdict

import numpy as np

from . import quality, scenes

log = logging.getLogger(__name__)

MOMENT_GAP = 45.0     # seconds between consecutive frames of one moment
MOMENT_SPAN = 180.0   # a moment never lasts longer than this
MOMENT_SIM = 0.86     # SigLIP 2 similarity to one of the last few frames (bursts are 0.95+)
SOFTER_REL = 0.6      # log10 eye detail below another frame of the same face. Measured noise between near-identical
                      # burst frames on a real shoot: median 0.10, 90th pct 0.41, 95th 0.57; synthetic defocus of
                      # sigma 2.5 px drops a face by about 1.3
SIZE_RATIO = 1.5      # compare native focus only between faces of similar size, else the scale-normalized one


def _moments(con: sqlite3.Connection, sids: set[int]) -> dict[int, int]:
    groups = {r[0]: (r[1], r[2], r[3]) for r in con.execute("SELECT shot_id, t_eff, event_id, stack_id FROM shot_groups")}
    ids, emb, _ = scenes.load_scene(con)
    row = {sid: i for i, sid in enumerate(ids)}
    timed = sorted((g[1] if g[1] is not None else -1, g[0], sid) for sid, g in groups.items() if sid in sids and g[0] is not None)  # (event, t, sid)
    moment: dict[int, int] = {}
    mid = 0
    cur: list[int] = []
    start = prev_t = None
    prev_ev = None
    for ev, t, sid in timed:
        same = False
        if cur and ev == prev_ev and t - prev_t <= MOMENT_GAP and t - start <= MOMENT_SPAN:
            if sid in row:
                e = emb[row[sid]]
                same = any(o in row and float(emb[row[o]] @ e) >= MOMENT_SIM for o in cur[-3:])
        if not same:
            mid += 1
            cur, start = [], t
        cur.append(sid)
        moment[sid] = mid
        prev_t, prev_ev = t, ev
    # burst stacks always share a moment
    first_of_stack: dict[int, int] = {}
    for sid in sorted(moment, key=lambda s: groups[s][0]):
        st = groups[sid][2]
        if st is not None:
            moment[sid] = first_of_stack.setdefault(st, moment[sid])
    for sid in sids:
        if sid not in moment:
            mid += 1
            moment[sid] = mid
    return moment


def _softer(sig: dict[int, quality.ShotSignals], members: list[int]) -> dict[int, list[int]]:
    """person ids whose eyes are clearly softer here than in the typical frame of the same moment.

    The reference is the UPPER QUARTILE of that person's other frames: the sharpest one is far above the rest
    by chance alone in a long moment (it flagged a third of a real shoot), while the median gets dragged
    down when several frames are soft (it missed a clearly soft frame in a three-frame test burst)."""
    out: dict[int, list[int]] = defaultdict(list)
    by_person: dict[int, list[tuple[int, quality.MainFace]]] = defaultdict(list)
    for sid in members:
        for m in sig[sid].main:
            if m.person_id is not None and m.focus is not None:
                by_person[m.person_id].append((sid, m))
    for pid, faces in by_person.items():
        if len(faces) < 2:
            continue
        sizes = [m.size for _, m in faces]
        native = max(sizes) <= SIZE_RATIO * max(1.0, min(sizes)) and all(m.focus_n is not None for _, m in faces)
        vals = [(m.focus_n if native else m.focus) for _, m in faces]
        for i, (sid, _m) in enumerate(faces):
            others = [v for j, v in enumerate(vals) if j != i]
            ref = float(np.percentile(others, 75))
            if ref - vals[i] >= SOFTER_REL:
                out[sid].append(pid)
    return out


def run(con: sqlite3.Connection) -> dict:
    t0 = time.perf_counter()
    sig = quality.shot_signals(con)
    analyzed = {sid for sid, s in sig.items() if s.sharp is not None}
    kept = {r[0] for r in con.execute("SELECT shot_id FROM cull_keep")}
    moment = _moments(con, analyzed)
    members: dict[int, list[int]] = defaultdict(list)
    for sid, m in moment.items():
        members[m].append(sid)

    issues: dict[int, list[tuple[str, int | None]]] = {sid: list(sig[sid].issues) for sid in analyzed}
    for mem in members.values():
        if len(mem) > 1:
            for sid, pids in _softer(sig, mem).items():
                issues[sid] += [("softer", p) for p in pids]

    def defects(sid: int) -> list[tuple[str, int | None]]:
        return [i for i in issues[sid] if i[0] in quality.DEFECTS]

    verdict: dict[int, str | None] = {}
    better: dict[int, int | None] = {}
    for sid in analyzed:
        s = sig[sid]
        verdict[sid], better[sid] = None, None
        if s.flag == 1 or sid in kept:
            continue
        if any(c in quality.REJECTS for c, _ in issues[sid]):
            verdict[sid] = "reject"
            continue
        mine = defects(sid)
        if not mine:
            continue
        my_people = {m.person_id for m in s.main if m.person_id is not None}
        unknown_main = sum(m.person_id is None for m in s.main)
        best, best_score = None, s.score
        for o in members[moment[sid]]:
            if o == sid:
                continue
            os_ = sig[o]
            if os_.flag == -1 or any(c in quality.REJECTS for c, _ in issues[o]):
                continue
            their_people = {m.person_id for m in os_.main if m.person_id is not None}
            if not my_people <= their_people:
                continue
            od = defects(o)
            if any(p in my_people for _, p in od if p is not None):
                continue  # the alternative has its own problem on these people
            if unknown_main and (any(p is None for _, p in od) or sum(m.person_id is None for m in os_.main) < unknown_main):
                continue
            if os_.score >= best_score:
                best, best_score = o, os_.score
        if best is not None:
            verdict[sid], better[sid] = "weak", best

    con.execute("DELETE FROM cull")
    con.executemany(
        "INSERT INTO cull(shot_id, verdict, issues, score, better, moment, expr) VALUES(?,?,?,?,?,?,?)",
        [
            (sid, verdict[sid], json.dumps(sorted(set(issues[sid]), key=str)) if issues[sid] else None,
             round(sig[sid].score, 4), better[sid], moment.get(sid), sig[sid].expr)
            for sid in analyzed
        ],
    )
    con.commit()
    v = Counter(x for x in verdict.values() if x)
    causal = quality.DEFECTS | quality.REJECTS
    reasons = Counter(c for sid in analyzed if verdict[sid] for c in {c for c, _ in issues[sid]} if c in causal)
    tagged = Counter(c for sid in analyzed for c in {c for c, _ in issues[sid]})
    sizes = Counter(len(m) for m in members.values())
    stats = {
        "photos": len(analyzed), "reject": v.get("reject", 0), "weak": v.get("weak", 0), "kept": len(kept),
        "moments": len(members), "multi_frame_moments": sum(n for k, n in sizes.items() if k > 1),
        "reasons": dict(reasons.most_common()), "tagged": dict(tagged.most_common()),
        "secs": round(time.perf_counter() - t0, 2),
    }
    log.info("cull: %s", json.dumps(stats))
    return stats


def summary(con: sqlite3.Connection) -> dict:
    kept = {r[0] for r in con.execute("SELECT shot_id FROM cull_keep")}
    rows = con.execute(
        "SELECT c.shot_id, c.verdict, c.issues, s.flag FROM cull c JOIN shots s ON s.id=c.shot_id WHERE c.verdict IS NOT NULL"
    ).fetchall()
    open_ = [r for r in rows if r["shot_id"] not in kept and r["flag"] == 0]
    causal = quality.DEFECTS | quality.REJECTS
    reasons = Counter(c for r in open_ for c in {i[0] for i in json.loads(r["issues"] or "[]")} if c in causal)
    return {
        "open": len(open_),
        "reject": sum(r["verdict"] == "reject" for r in open_),
        "weak": sum(r["verdict"] == "weak" for r in open_),
        "kept": len(kept),
        "reasons": dict(reasons.most_common()),
        "computed": bool(con.execute("SELECT 1 FROM cull LIMIT 1").fetchone()),
    }


def grid_columns(con: sqlite3.Connection) -> dict[int, tuple]:
    """shot_id -> (verdict code 0/1/2, issues, better, kept, keeper score) for the grid"""
    kept = {r[0] for r in con.execute("SELECT shot_id FROM cull_keep")}
    out = {}
    for r in con.execute("SELECT shot_id, verdict, issues, better, score FROM cull"):
        code = {"weak": 1, "reject": 2}.get(r["verdict"] or "", 0)
        out[r["shot_id"]] = (code, json.loads(r["issues"]) if r["issues"] else [], r["better"],
                             1 if r["shot_id"] in kept else 0, r["score"])
    return out


def keep(con: sqlite3.Connection, ids: list[int], on: bool) -> int:
    if on:
        con.executemany("INSERT OR IGNORE INTO cull_keep(shot_id, created_at) VALUES(?,?)", [(i, time.time()) for i in ids])
    else:
        con.executemany("DELETE FROM cull_keep WHERE shot_id=?", [(i,) for i in ids])
    con.commit()
    log.info("cull keep=%s on %d photos", on, len(ids))
    return len(ids)


