"""Better-frame suggestions for the photos in a selection, and every frame of a moment for choosing by hand.

For each selected photo, the other frames of the same moment (auto-cull moments: consecutive frames that look
alike, plus burst stacks) are judged as a replacement:
  - "better": it shows at least the same people, none of them has a defect there (eyes closed, soft, mid-word,
    blown out or too dark), auto-cull does not suggest rejecting it, and either it fixes a defect of the
    selected photo, or swaps a very wide grin for a normal smile (the user's stated taste) without being weaker
    overall, or its keeper score is clearly higher for a concrete reason (sharper, smiling, your pick...);
  - "close": clean, and about as good;
  - "insel": already in the selection too (the user may keep several frames of one moment);
  - "other": everything else, with the reasons it is not suggested (eyes closed, removed by you, ...).
suggest() lists the selected photos that have at least one "better" frame; frames() returns all of them for one
photo so the user can pick, swap back, or add several. Nothing changes until they act. "Keep mine" stops the
suggestion for that photo in that selection.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections import defaultdict
from dataclasses import dataclass

from . import cull, quality, selection

log = logging.getLogger(__name__)

MARGIN = 0.2          # keeper-score lead needed when the selected photo has no defect of its own
MAX_CHOICES = 8       # frames offered per selected photo: the better ones first, then ones about as good
CLOSE = -0.05         # "about as good": keeper score at most this far below the selected photo
SHARPER_PCT = 0.25    # face-focus percentile lead that counts as "sharper"
MORE = 24             # other photos of the same event offered under the frames of the moment
_SOFT = {"soft", "softer", "allsoft", "blurry"}
_FIXABLE = quality.DEFECTS | quality.REJECTS
_RANK = {"better": 0, "close": 1, "insel": 2, "other": 3}


def _reasons(a: quality.ShotSignals, b: quality.ShotSignals, ia: set[str], ib: set[str]) -> list[str]:
    why = []
    if "closed" in ia and "closed" not in ib:
        why.append("eyes open")
    fa = a.focus_pct if a.focus_pct is not None else a.sharp_pct
    fb = b.focus_pct if b.focus_pct is not None else b.sharp_pct
    if (ia & _SOFT and not ib & _SOFT) or fb - fa >= SHARPER_PCT:
        why.append("sharper")
    if a.expr == quality.EXPR_WIDE and b.expr == quality.EXPR_SMILE:
        why.append("normal smile, not a wide grin")
    elif a.expr == quality.EXPR_NONE and b.expr == quality.EXPR_SMILE:
        why.append("smiling")
    if "mouth" in ia and "mouth" not in ib:
        why.append("not mid-word")
    if ia & {"blown", "dark"} and not ib & {"blown", "dark"}:
        why.append("better exposed")
    if "cut" in ia and "cut" not in ib:
        why.append("face not cut off")
    if "away" in ia and "away" not in ib:
        why.append("facing the camera")
    if b.flag == 1 and a.flag != 1:
        why.append("your pick")
    elif b.rating > a.rating:
        why.append("rated higher")
    return why


@dataclass
class _Ctx:
    sig: dict[int, quality.ShotSignals]
    items: list[int]
    inside: set[int]
    excluded: set[int]
    skipped: set[int]
    flagged: set[int]
    issues: dict[int, list[tuple[str, int | None]]]
    moment: dict[int, int]
    stack: dict[int, int]
    by_moment: dict[int, list[int]]
    by_stack: dict[int, list[int]]

    def pool(self, a: int) -> set[int]:
        """the other frames of a's moment and burst"""
        p = set(self.by_moment.get(self.moment.get(a, -1), [])) | set(self.by_stack.get(self.stack.get(a, -1), []))
        p.discard(a)
        return p


def _context(con: sqlite3.Connection, sel_id: int, sig: dict[int, quality.ShotSignals] | None = None) -> _Ctx:
    sig = sig if sig is not None else quality.shot_signals(con)
    items = [r[0] for r in con.execute("SELECT shot_id FROM selection_items WHERE selection_id=?", (sel_id,))]
    excluded = {r[0] for r in con.execute("SELECT shot_id FROM selection_excluded WHERE selection_id=?", (sel_id,))}
    skipped = {r[0] for r in con.execute("SELECT shot_id FROM selection_upgrade_skip WHERE selection_id=?", (sel_id,))}
    kept = {r[0] for r in con.execute("SELECT shot_id FROM cull_keep")}
    rows = con.execute("SELECT shot_id, verdict, issues, moment FROM cull").fetchall()
    if rows:
        moment = {r["shot_id"]: r["moment"] for r in rows if r["moment"] is not None}
        issues = {r["shot_id"]: [tuple(x) for x in json.loads(r["issues"])] if r["issues"] else [] for r in rows}
        flagged = {r["shot_id"] for r in rows if r["verdict"]} - kept
    else:  # auto-cull not run yet: compute moments on the fly, frame defects only
        moment = cull._moments(con, {sid for sid, s in sig.items() if s.sharp is not None})
        issues = {sid: list(s.issues) for sid, s in sig.items()}
        flagged = set()
    stack = {r[0]: r[1] for r in con.execute("SELECT shot_id, stack_id FROM shot_groups WHERE stack_id IS NOT NULL")}
    by_moment: dict[int, list[int]] = defaultdict(list)
    for sid, m in moment.items():
        by_moment[m].append(sid)
    by_stack: dict[int, list[int]] = defaultdict(list)
    for sid, st in stack.items():
        by_stack[st].append(sid)
    return _Ctx(sig, items, set(items), excluded, skipped, flagged, issues, moment, stack, by_moment, by_stack)


def _judge(ctx: _Ctx, a: int, b: int) -> dict | None:
    """b as a replacement for the selected photo a: its group, what it does better, and what holds it back"""
    sa, sb = ctx.sig.get(a), ctx.sig.get(b)
    if sa is None or sb is None:
        return None
    ia_all = ctx.issues.get(a, [])
    ia = {c for c, _ in ia_all}
    mine = [c for c, _ in ia_all if c in _FIXABLE]
    my_people = {m.person_id for m in sa.main if m.person_id is not None}
    unknown_main = sum(m.person_id is None for m in sa.main)
    ib_all = ctx.issues.get(b, [])
    ib = {c for c, _ in ib_all}

    cons: list[tuple[str, int | None]] = []
    if b in ctx.excluded:
        cons.append(("removed", None))
    if sb.flag == -1:
        cons.append(("rejected", None))
    elif b in ctx.flagged:
        cons.append(("suggested", None))
    cons += [(c, p) for c, p in ib_all if c in quality.REJECTS]
    if not sa.main and sb.main:
        cons.append(("extra", None))  # a scene without faces is not improved by a frame with someone in it
    their = {m.person_id for m in sb.main if m.person_id is not None}
    if not my_people <= their:
        cons.append(("missing", None))
    bd = [(c, p) for c, p in ib_all if c in quality.DEFECTS]
    cons += [(c, p) for c, p in bd if p is not None and p in my_people]
    if unknown_main:
        unknown_defects = [(c, p) for c, p in bd if p is None]
        if unknown_defects:
            cons += unknown_defects
        elif sum(m.person_id is None for m in sb.main) < unknown_main:
            cons.append(("missing", None))
    cons = list(dict.fromkeys(cons))

    gain = sb.score - sa.score
    why = _reasons(sa, sb, ia, ib)
    taste = sa.expr == quality.EXPR_WIDE and sb.expr == quality.EXPR_SMILE
    ok = not cons and (((mine or taste) and gain >= 0) or (gain >= MARGIN and bool(why)))
    if b in ctx.inside:
        group = "insel"
    elif ok:
        group = "better"
    elif not cons and gain >= CLOSE:
        group = "close"
    else:
        group = "other"
        if not cons:
            cons.append(("weaker", None))
    return {"shot_id": b, "group": group, "gain": round(gain, 3), "why": why, "cons": cons,
            "in_sel": b in ctx.inside, "fix": bool(mine) and group == "better"}


def _faces(s: quality.ShotSignals | None) -> list[dict]:
    if s is None:
        return []
    return [{"face_id": m.face_id, "person_id": m.person_id, "issues": m.issues}
            for m in sorted(s.main, key=lambda m: -m.size)]


def suggest(con: sqlite3.Connection, sel_id: int, sig: dict[int, quality.ShotSignals] | None = None) -> list[dict]:
    t0 = time.perf_counter()
    ctx = _context(con, sel_id, sig)
    out: list[dict] = []
    looked = 0
    for a in ctx.items:
        if a not in ctx.sig or a in ctx.skipped:
            continue
        pool = ctx.pool(a)
        if not pool:
            continue
        looked += 1
        judged = [j for b in pool if (j := _judge(ctx, a, b)) is not None]
        choices = sorted((j for j in judged if j["group"] == "better"), key=lambda j: -j["gain"])
        if not choices:
            continue
        close = sorted((j for j in judged if j["group"] == "close"), key=lambda j: -j["gain"])
        top = choices[0]
        out.append({
            "shot_id": a, "better": top["shot_id"], "gain": top["gain"], "why": top["why"],
            "fix": any(c in _FIXABLE for c, _ in ctx.issues.get(a, [])),
            "options": len(choices), "frames": len(pool),
            "choices": [{"shot_id": j["shot_id"], "gain": j["gain"], "why": j["why"] or ["about as good"],
                         "better": j["group"] == "better"} for j in choices + close][:MAX_CHOICES],
        })
    out.sort(key=lambda d: (-int(d["fix"]), -d["gain"]))
    log.info("upgrades: selection %d, %d items, %d with other frames, %d suggestions (%d fix a defect, %d with several choices),"
             " skipped %d, %.2fs", sel_id, len(ctx.items), looked, len(out), sum(d["fix"] for d in out),
             sum(d["options"] > 1 for d in out), len(ctx.skipped), time.perf_counter() - t0)
    return out


def frames(con: sqlite3.Connection, sel_id: int, shot_id: int, sig: dict[int, quality.ShotSignals] | None = None) -> dict:
    """Everything to choose from for one photo of the selection: every other frame of its moment (judged and
    ranked), plus other photos of the same event with the same people or scene."""
    t0 = time.perf_counter()
    sig = sig if sig is not None else quality.shot_signals(con)
    ctx = _context(con, sel_id, sig)
    pool = ctx.pool(shot_id)
    judged = [j for b in pool if (j := _judge(ctx, shot_id, b)) is not None]
    judged.sort(key=lambda j: (_RANK[j["group"]], -j["gain"]))
    for j in judged:
        j["faces"] = _faces(ctx.sig.get(j["shot_id"]))
    more = [m for m in selection.alternatives(con, sel_id, shot_id, limit=MORE + len(pool), sig=sig)
            if m["shot_id"] not in pool][:MORE]
    groups = defaultdict(int)
    for j in judged:
        groups[j["group"]] += 1
    log.info("frames: selection %d, shot %d: %d frames %s, %d more from the event, %.2fs",
             sel_id, shot_id, len(judged), dict(groups), len(more), time.perf_counter() - t0)
    return {
        "shot_id": shot_id,
        "in_sel": shot_id in ctx.inside,
        "skipped": shot_id in ctx.skipped,
        "issues": ctx.issues.get(shot_id, []),
        "faces": _faces(ctx.sig.get(shot_id)),
        "frames": judged,
        "more": more,
    }


def skip(con: sqlite3.Connection, sel_id: int, ids: list[int], on: bool) -> None:
    if on:
        con.executemany("INSERT OR IGNORE INTO selection_upgrade_skip(selection_id, shot_id, created_at) VALUES(?,?,?)",
                        [(sel_id, i, time.time()) for i in ids])
    else:
        con.executemany("DELETE FROM selection_upgrade_skip WHERE selection_id=? AND shot_id=?", [(sel_id, i) for i in ids])
    con.commit()
    log.info("upgrades: selection %d keep-mine=%s on %d photos", sel_id, on, len(ids))
