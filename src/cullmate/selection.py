"""Selections: draft N photos under rules, then review, swap, and export as symlinks.

Drafting is a greedy marginal-gain optimizer:
  gain(c) = quality(c)
          + unmet key-person minimums covered by c (scarcer people weigh more)
          + unmet "together" groups covered by c
          + under-filled event bonus (event shares ~ sqrt of event size by default)
          - redundancy with photos already chosen in the same event (scene similarity)
with hard constraints: one photo per burst stack (optional), user exclusions, locked/manual items kept.
"""

from __future__ import annotations

import csv
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import tempfile
import time
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Callable

import numpy as np

from . import config, listmatch, print_export, quality, scenes
from .catalog import Catalog
from .safety import check_write, is_inside, protected_roots

log = logging.getLogger(__name__)

DEFAULT_RULES: dict = {
    "pool": {"exclude_rejects": True, "picks_only": False, "min_rating": 0, "eyes_open": True, "skip_blurry": True,
             "skip_culled": True, "events": []},
    "people": [],          # [{"id": pid, "min": n}]
    "together": [],        # [{"ids": [pid, pid], "min": n}]
    "event_balance": "balanced",   # balanced (sqrt of size) | proportional | equal | ignore
    "one_per_stack": True,
    "diversity": 1.0,
}
W_PERSON, W_TOGETHER, W_EVENT, W_EVENT_OVER = 0.8, 1.0, 1.0, 1.5
EXPORT_MARKER = ".cullmate-export.json"


def default_rules(con: sqlite3.Connection, target: int) -> dict:
    rules = json.loads(json.dumps(DEFAULT_RULES))
    keys = [r[0] for r in con.execute("SELECT id FROM persons WHERE key=1 AND hidden=0 ORDER BY id")]
    rules["people"] = [{"id": pid, "min": max(1, round(target * 0.1))} for pid in keys]
    if len(keys) >= 2:
        rules["together"] = [{"ids": keys[:2], "min": max(1, round(target * 0.15))}]
    return rules


def _merge_rules(rules: dict | None) -> dict:
    out = json.loads(json.dumps(DEFAULT_RULES))
    for k, v in (rules or {}).items():
        if k == "pool" and isinstance(v, dict):
            out["pool"].update(v)
        else:
            out[k] = v
    return out


def get_selection(con: sqlite3.Connection, sel_id: int) -> dict:
    r = con.execute("SELECT * FROM selections WHERE id=?", (sel_id,)).fetchone()
    if r is None:
        raise KeyError(sel_id)
    d = dict(r)
    d["rules"] = _merge_rules(json.loads(r["rules"] or "{}"))
    return d


def create(con: sqlite3.Connection, name: str, target: int, rules: dict | None = None) -> int:
    now = time.time()
    rules = _merge_rules(rules) if rules else default_rules(con, target)
    cur = con.execute(
        "INSERT INTO selections(name, target, rules, created_at, updated_at) VALUES(?,?,?,?,?)",
        (name.strip() or "Selection", int(target), json.dumps(rules), now, now),
    )
    con.commit()
    log.info("selection %d created (target %d, %d person rules)", cur.lastrowid, target, len(rules["people"]))
    return int(cur.lastrowid)


# --------------------------------------------------------------------------------------------
# drafting


def _event_quotas(sizes: dict[int, int], target: int, mode: str) -> dict[int, float]:
    if not sizes or mode == "ignore":
        return {}
    if mode == "proportional":
        w = {e: float(n) for e, n in sizes.items()}
    elif mode == "equal":
        w = {e: 1.0 for e in sizes}
    else:
        w = {e: math.sqrt(n) for e, n in sizes.items()}
    tot = sum(w.values())
    q = {e: target * v / tot for e, v in w.items()}
    return {e: min(v, float(sizes[e])) for e, v in q.items()}


def draft(con: sqlite3.Connection, sel_id: int) -> dict:
    t0 = time.perf_counter()
    sel = get_selection(con, sel_id)
    rules, target = sel["rules"], int(sel["target"] or 0)
    pool = rules["pool"]
    sig = quality.shot_signals(con)
    groups = {r[0]: (r[1], r[2]) for r in con.execute("SELECT shot_id, event_id, stack_id FROM shot_groups")}
    excluded = {r[0] for r in con.execute("SELECT shot_id FROM selection_excluded WHERE selection_id=?", (sel_id,))}
    keep = {r[0]: r for r in con.execute(
        "SELECT shot_id, source, locked FROM selection_items WHERE selection_id=? AND (locked=1 OR source='manual')", (sel_id,))}
    culled: set[int] = set()
    if pool.get("skip_culled", True):
        kept_c = {r[0] for r in con.execute("SELECT shot_id FROM cull_keep")}
        culled = {r[0] for r in con.execute("SELECT shot_id FROM cull WHERE verdict IS NOT NULL")} - kept_c
    blur_codes = {"blurry", "allsoft", "accidental", "soft"}
    ev_filter = set(pool.get("events") or [])

    cands: list[int] = []
    for sid, s in sig.items():
        if sid in excluded or sid in keep:
            continue
        if pool.get("exclude_rejects", True) and s.flag == -1:
            continue
        if pool.get("picks_only") and s.flag != 1:
            continue
        if s.rating < int(pool.get("min_rating") or 0):
            continue
        if pool.get("eyes_open", True) and s.closed:
            continue
        if pool.get("skip_blurry") and any(c in blur_codes for c, _ in s.issues):
            continue
        if sid in culled:
            continue
        ev = groups.get(sid, (None, None))[0]
        if ev_filter and ev not in ev_filter:
            continue
        cands.append(sid)

    chosen: list[int] = list(keep)
    reasons: dict[int, str] = {sid: ("locked" if keep[sid]["locked"] else "added by you") for sid in keep}
    need_n = max(0, target - len(chosen))

    # event sizes over the eligible pool (plus kept items) for quotas
    ev_sizes = Counter(groups.get(sid, (None,))[0] for sid in cands + chosen)
    ev_sizes.pop(None, None)
    quotas = _event_quotas(dict(ev_sizes), target, rules.get("event_balance", "balanced"))
    ev_count = Counter(groups.get(sid, (None,))[0] for sid in chosen)

    person_min = {int(p["id"]): int(p.get("min", 0)) for p in rules.get("people", []) if int(p.get("min", 0)) > 0}
    together = [(frozenset(int(i) for i in g["ids"]), int(g.get("min", 0))) for g in rules.get("together", []) if g.get("ids")]
    have_p = Counter(p for sid in chosen for p in sig[sid].people if p in person_min) if chosen else Counter()
    have_t = [sum(1 for sid in chosen if g <= set(sig[sid].people)) for g, _ in together]
    supply_p = Counter(p for sid in cands for p in sig[sid].people if p in person_min)

    used_stacks = {groups.get(sid, (None, None))[1] for sid in chosen} - {None}
    ids, emb, _ = scenes.load_scene(con)
    row_of = {sid: i for i, sid in enumerate(ids)}
    n = len(cands)
    cand_ev = [groups.get(sid, (None, None))[0] for sid in cands]
    cand_stack = [groups.get(sid, (None, None))[1] for sid in cands]
    q = np.array([sig[sid].score for sid in cands], dtype=np.float32)
    has_emb = np.array([sid in row_of for sid in cands])
    E = np.zeros((n, emb.shape[1] if len(ids) else 1), np.float32)
    if len(ids):
        E[has_emb] = emb[[row_of[sid] for sid in cands if sid in row_of]]
    maxsim = np.zeros(n, np.float32)
    ev_arr = np.array([-1 if e is None else e for e in cand_ev])
    for sid in chosen:  # redundancy against kept items
        if sid in row_of:
            e_s = emb[row_of[sid]]
            same = ev_arr == (groups.get(sid, (None,))[0] or -2)
            maxsim = np.where(same, np.maximum(maxsim, E @ e_s), maxsim)
    alive = np.ones(n, dtype=bool)
    if rules.get("one_per_stack", True):
        for i, st in enumerate(cand_stack):
            if st is not None and st in used_stacks:
                alive[i] = False
    div_w = float(rules.get("diversity", 1.0))
    people_of = [set(sig[sid].people) for sid in cands]

    for _ in range(need_n):
        if not alive.any():
            break
        gain = q.copy()
        for p, m in person_min.items():
            short = m - have_p[p]
            if short <= 0:
                continue
            scarcity = 1.0 + short / max(1, supply_p[p])
            bonus = W_PERSON * scarcity
            gain += np.array([bonus if p in ps else 0.0 for ps in people_of], dtype=np.float32)
        for gi, (g, m) in enumerate(together):
            if have_t[gi] < m:
                gain += np.array([W_TOGETHER if g <= ps else 0.0 for ps in people_of], dtype=np.float32)
        if quotas:
            # Under-filled events pull (up to W_EVENT); events at or past their share push back, harder the
            # further over they are, so person minimums cannot drain one ceremony at the others' expense.
            fill = np.array([
                0.0 if e is None or e not in quotas else
                (W_EVENT * (quotas[e] - ev_count[e]) / max(quotas[e], 1e-6) if ev_count[e] < quotas[e]
                 else -W_EVENT_OVER * (ev_count[e] - quotas[e] + 1) / max(quotas[e], 1.0))
                for e in cand_ev
            ], dtype=np.float32)
            gain += fill
        gain -= div_w * np.clip((maxsim - 0.80) / 0.20, 0, 1)
        gain[~alive] = -np.inf
        i = int(np.argmax(gain))
        if not np.isfinite(gain[i]):
            break
        sid = cands[i]
        chosen.append(sid)
        alive[i] = False
        why = []
        for p in person_min:
            if p in people_of[i] and have_p[p] < person_min[p]:
                why.append(f"p{p}")
            if p in people_of[i]:
                have_p[p] += 1
        for gi, (g, m) in enumerate(together):
            if g <= people_of[i]:
                if have_t[gi] < m:
                    why.append("together")
                have_t[gi] += 1
        e = cand_ev[i]
        if e is not None:
            if quotas and ev_count[e] < quotas.get(e, 0):
                why.append(f"e{e}")
            ev_count[e] += 1
        if (sig[sid].focus_pct if sig[sid].focus_pct is not None else sig[sid].sharp_pct) >= 0.7:
            why.append("sharp")
        if sig[sid].smile >= 0.6:
            why.append("smiles")
        reasons[sid] = ",".join(why) or "quality"
        st = cand_stack[i]
        if st is not None and rules.get("one_per_stack", True):
            alive &= np.array([s != st for s in cand_stack])
        if has_emb[i]:
            same = ev_arr == (e if e is not None else -2)
            maxsim = np.where(same, np.maximum(maxsim, E @ E[i]), maxsim)

    now = time.time()
    con.execute("DELETE FROM selection_items WHERE selection_id=? AND locked=0 AND source='auto'", (sel_id,))
    con.executemany(
        "INSERT OR IGNORE INTO selection_items(selection_id, shot_id, source, locked, reason, added_at) VALUES(?,?,?,?,?,?)",
        [(sel_id, sid, "auto", 0, reasons.get(sid), now) for sid in chosen if sid not in keep],
    )
    con.execute("UPDATE selections SET updated_at=? WHERE id=?", (now, sel_id))
    con.commit()
    stats = {
        "selection": sel_id, "target": target, "chosen": len(chosen), "kept": len(keep), "candidates": n,
        "unmet_people": {p: m - have_p[p] for p, m in person_min.items() if have_p[p] < m},
        "unmet_together": [m - have_t[i] for i, (_, m) in enumerate(together) if have_t[i] < m],
        "secs": round(time.perf_counter() - t0, 2),
    }
    log.info("draft: %s", stats)
    return stats


def coverage(con: sqlite3.Connection, sel_id: int, sig: dict[int, quality.ShotSignals] | None = None) -> dict:
    sel = get_selection(con, sel_id)
    rules = sel["rules"]
    items = [r[0] for r in con.execute("SELECT shot_id FROM selection_items WHERE selection_id=?", (sel_id,))]
    sig = sig if sig is not None else quality.shot_signals(con)
    groups = {r[0]: r[1] for r in con.execute("SELECT shot_id, event_id FROM shot_groups")}
    ev_all = Counter(groups.values())
    ev_all.pop(None, None)
    quotas = _event_quotas(dict(ev_all), int(sel["target"] or 0), rules.get("event_balance", "balanced"))
    ev_sel = Counter(groups.get(s) for s in items)
    people = Counter(p for s in items if s in sig for p in sig[s].people)
    return {
        "count": len(items),
        "people": [{"id": int(p["id"]), "min": int(p.get("min", 0)), "have": people.get(int(p["id"]), 0)} for p in rules.get("people", [])],
        "together": [
            {"ids": g["ids"], "min": int(g.get("min", 0)),
             "have": sum(1 for s in items if s in sig and set(int(i) for i in g["ids"]) <= set(sig[s].people))}
            for g in rules.get("together", [])
        ],
        "events": [{"id": e, "have": ev_sel.get(e, 0), "quota": round(quotas.get(e, 0), 1)} for e in sorted(ev_all)],
        "top_people": people.most_common(12),
    }


def alternatives(con: sqlite3.Connection, sel_id: int, shot_id: int, limit: int = 24,
                 sig: dict[int, quality.ShotSignals] | None = None) -> list[dict]:
    """Swap candidates for a shot: same event, sharing its people or scene, not already selected."""
    sig = sig if sig is not None else quality.shot_signals(con)
    groups = {r[0]: (r[1], r[2]) for r in con.execute("SELECT shot_id, event_id, stack_id FROM shot_groups")}
    inside = {r[0] for r in con.execute("SELECT shot_id FROM selection_items WHERE selection_id=?", (sel_id,))}
    excluded = {r[0] for r in con.execute("SELECT shot_id FROM selection_excluded WHERE selection_id=?", (sel_id,))}
    ev, st = groups.get(shot_id, (None, None))
    ids, emb, _ = scenes.load_scene(con)
    row_of = {sid: i for i, sid in enumerate(ids)}
    base_people = set(sig[shot_id].people) if shot_id in sig else set()
    kept = {r[0] for r in con.execute("SELECT shot_id FROM cull_keep")}
    weak = {r[0] for r in con.execute("SELECT shot_id FROM cull WHERE verdict IS NOT NULL")} - kept
    out = []
    for sid, s in sig.items():
        if sid == shot_id or sid in inside or sid in excluded or s.flag == -1 or sid in weak:
            continue  # never offer a photo auto-cull suggests rejecting
        e2, st2 = groups.get(sid, (None, None))
        if ev is not None and e2 != ev:
            continue
        sim = float(emb[row_of[sid]] @ emb[row_of[shot_id]]) if sid in row_of and shot_id in row_of else 0.0
        overlap = len(base_people & set(s.people)) / max(1, len(base_people | set(s.people))) if base_people else 0.0
        rel = 0.6 * sim + 0.6 * overlap + (0.5 if st is not None and st2 == st else 0.0)
        out.append({"shot_id": sid, "score": round(rel + 0.5 * s.score, 3), "same_stack": st is not None and st2 == st})
    out.sort(key=lambda d: -d["score"])
    return out[:limit]


# --------------------------------------------------------------------------------------------
# import a list of file names


def add_items(con: sqlite3.Connection, sel_id: int, ids: list[int], reason: str = "added by you") -> None:
    """Add photos as the user's own choices: kept on re-draft, and no longer excluded."""
    now = time.time()
    for shot in ids:
        con.execute("DELETE FROM selection_excluded WHERE selection_id=? AND shot_id=?", (sel_id, shot))
        con.execute(
            "INSERT INTO selection_items(selection_id, shot_id, source, locked, reason, added_at) VALUES(?,?,?,?,?,?)"
            " ON CONFLICT(selection_id, shot_id) DO UPDATE SET source='manual'",
            (sel_id, shot, "manual", 0, reason, now),
        )
    con.execute("UPDATE selections SET updated_at=? WHERE id=?", (now, sel_id))


def import_list(con: sqlite3.Connection, text: str, name: str | None = None, sel_id: int | None = None) -> dict:
    """Put the photos named in a pasted list into a selection (a new one unless sel_id is given).

    Nothing is drafted around them: the list is the user's own pick. The target grows to fit the list."""
    t0 = time.perf_counter()
    names = listmatch.parse_names(text)
    matches = listmatch.match_names(con, names)
    ids = list(dict.fromkeys(m.shot_id for m in matches if m.shot_id is not None))
    if sel_id is None:
        sel_id = create(con, (name or "").strip() or "Imported list", max(1, len(ids)))
    else:
        get_selection(con, sel_id)
    add_items(con, sel_id, ids, reason="imported")
    n = con.execute("SELECT COUNT(*) FROM selection_items WHERE selection_id=?", (sel_id,)).fetchone()[0]
    con.execute("UPDATE selections SET target=MAX(COALESCE(target, 0), ?) WHERE id=?", (n, sel_id))
    con.commit()
    shot_names = {}
    if ids:
        q = ",".join("?" * len(ids))
        for r in con.execute(
            f"SELECT a.shot_id, f.name FROM files f JOIN assets a ON a.id=f.asset_id WHERE a.shot_id IN ({q})"
            " ORDER BY f.kind='raw', f.id", ids
        ):
            shot_names.setdefault(r[0], r[1])
    report = {
        "selection": sel_id,
        "names": len(names),
        "matched": sum(m.shot_id is not None for m in matches),
        "photos": len(ids),
        "same_photo": sum(m.shot_id is not None for m in matches) - len(ids),
        "not_found": [m.name for m in matches if m.shot_id is None],
        "several": sum(m.options > 1 for m in matches),
        "guessed": [
            {"name": m.name, "shot_id": m.shot_id, "as": shot_names.get(m.shot_id), "how": m.how, "options": m.options}
            for m in matches if m.guessed
        ],
        "secs": round(time.perf_counter() - t0, 2),
    }
    log.info("import: selection %d, %d names, %d matched, %d photos, %d not found, %d with several options, %d guessed, %.2fs",
             sel_id, report["names"], report["matched"], report["photos"], len(report["not_found"]), report["several"],
             len(report["guessed"]), report["secs"])
    return report


# --------------------------------------------------------------------------------------------
# export


def _slug(s: str, n: int = 40) -> str:
    s = re.sub(r"[^\w\- ]+", "", s, flags=re.UNICODE).strip().replace(" ", "-")
    return (s or "x")[:n]


def _file_for(con: sqlite3.Connection, asset_id: int | None) -> str | None:
    if not asset_id:
        return None
    r = con.execute(
        "SELECT r.path, f.relpath FROM files f JOIN roots r ON r.id=f.root_id"
        " WHERE f.asset_id=? AND f.missing=0 ORDER BY f.id LIMIT 1", (asset_id,)
    ).fetchone()
    return Catalog.join(r["path"], r["relpath"]) if r else None


@lru_cache(maxsize=1)
def links_supported() -> bool:
    """Whether this account may create symlinks (Windows allows it only with Developer Mode or as administrator)."""
    with tempfile.TemporaryDirectory(dir=config.data_dir(), prefix=".linktest-") as t:
        try:
            os.symlink(os.path.join(t, "target"), os.path.join(t, "link"))
            return True
        except OSError as e:
            log.info("symlinks are not available (%s): exports default to copies", type(e).__name__)
            return False


def default_export_dir(cat: Catalog, name: str) -> Path:
    return config.default_export_dir(cat.name) / _slug(name, 60)


def export(cat: Catalog, con: sqlite3.Connection, sel_id: int, dest: str | None, files: str = "jpeg",
           layout: str = "flat", mode: str = "symlink", edited: bool = True, make_zip: bool = True,
           progress: Callable[[int, int], None] | None = None) -> dict:
    """Create links (or copies, only when asked) to the selected originals in a folder outside the library.
    With edited=True a photo retouched in cullmate is exported as its retouched copy instead of the camera JPEG.

    mode="print": real, full-quality JPEG files to send to a print lab or album designer (print_export.py):
    retouched copy or camera JPEG copied byte for byte, RAW-only photos turned into JPEGs, videos left out,
    plus print-check.csv and (make_zip) one zip of the photos. `progress(done, total)` is called per photo."""
    sel = get_selection(con, sel_id)
    d = Path(dest).expanduser() if dest else default_export_dir(cat, sel["name"])
    d = Path(os.path.abspath(d))
    for root in protected_roots():
        if is_inside(d, root) or is_inside(root, os.path.realpath(d)):
            raise PermissionError("the export folder must be outside your library folders")
    check_write(d)
    marker = d / EXPORT_MARKER
    if d.exists() and any(d.iterdir()) and not marker.exists():
        raise FileExistsError("the export folder is not empty and was not created by cullmate; choose another")
    printing = mode == "print"
    if printing:
        files = "jpeg"   # a print lab wants JPEGs; RAW-only photos are rendered to JPEG below
    # Remove only what a previous cullmate export created: symlinks (never their targets) and our own copies.
    if marker.exists():
        prev = json.loads(marker.read_text(encoding="utf-8"))
        base = os.path.normcase(os.path.abspath(d)) + os.sep
        for rel in prev.get("created", []) + prev.get("extra", []):
            p = d / rel
            # Lexical check on the link's own path: never resolve it (that would follow it into the library).
            if not os.path.normcase(os.path.abspath(p)).startswith(base):
                continue
            if os.path.islink(p):
                os.unlink(p)  # removes the link itself; the original it points to is untouched
            elif prev.get("mode") in ("copy", "print") and p.is_file():
                check_write(p)
                p.unlink()
        for sub in sorted((p for p in d.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
            try:
                sub.rmdir()  # only empty folders we made
            except OSError:
                pass
    d.mkdir(parents=True, exist_ok=True)

    rows = con.execute(
        "SELECT s.id, s.kind, s.jpeg_asset_id, s.raw_asset_id, s.other_asset_id, s.rating, s.flag, g.t_eff, g.event_id"
        " FROM selection_items i JOIN shots s ON s.id=i.shot_id LEFT JOIN shot_groups g ON g.shot_id=s.id"
        " WHERE i.selection_id=? ORDER BY COALESCE(g.t_eff, s.taken_at), s.id", (sel_id,)
    ).fetchall()
    ev_rows = con.execute("SELECT * FROM events ORDER BY start").fetchall()
    ev_names = {r["id"]: (r["name"] or r["auto_name"] or f"event-{r['id']}") for r in ev_rows}
    ev_dirs = {r["id"]: f"{i:02d}-{_slug((r['name'] or r['auto_name'] or 'event').split(' (')[0])}" for i, r in enumerate(ev_rows, 1)}
    pnames = {r["id"]: (r["name"] or f"Person {r['id']}") for r in con.execute("SELECT id, name FROM persons")}
    sig = quality.shot_signals(con)
    retouched = {r[0]: r[1] for r in con.execute("SELECT shot_id, path FROM retouch_output")} if edited else {}

    # What goes out, per shot: (seq, row, [(source path, is retouched copy, asset id)])
    plan: list[tuple[int, sqlite3.Row, list[tuple[str, bool, int | None]]]] = []
    n_edited = videos = 0
    for seq, r in enumerate(rows, 1):
        if printing and r["kind"] == "video":
            videos += 1
            continue
        jpg, raw = _file_for(con, r["jpeg_asset_id"]), _file_for(con, r["raw_asset_id"])
        other = _file_for(con, r["other_asset_id"])
        rt = retouched.get(r["id"])
        is_edit = bool(rt and os.path.exists(rt))
        if is_edit and files != "raw":
            jpg = rt  # the retouched copy stands in for the camera JPEG
            n_edited += 1
        aid = {jpg: r["jpeg_asset_id"], raw: r["raw_asset_id"], other: r["other_asset_id"]}
        if files == "both":
            srcs = [p for p in (jpg, raw, other) if p]
        elif files == "raw":
            srcs = [raw or jpg or other] if (raw or jpg or other) else []
        else:
            srcs = [jpg or other or raw] if (jpg or other or raw) else []
        plan.append((seq, r, [(p, is_edit and p == rt, aid.get(p)) for p in srcs]))

    if printing:
        need = sum(print_export.estimate_bytes(p) for _, _, ss in plan for p, _, _ in ss if os.path.exists(p))
        print_export.check_space(d, need * (2 if make_zip else 1))
        from .retouch import service as retouch_service
    elif mode == "copy":
        print_export.check_space(d, sum(os.path.getsize(p) for _, _, ss in plan for p, _, _ in ss if os.path.exists(p)))

    created: list[str] = []
    manifest_rows = []
    checks: list[dict] = []
    hows: Counter = Counter()
    missing = failed = 0
    total = sum(len(ss) for _, _, ss in plan)
    done = 0
    t0 = time.perf_counter()
    for seq, r, srcs in plan:
        ev_name = ev_names.get(r["event_id"], "no-event")
        sub = Path(ev_dirs.get(r["event_id"], "00-no-event")) if layout == "by_event" else Path()
        for src, is_rt, asset_id in srcs:
            done += 1
            if progress:
                progress(done, total)
            if not os.path.exists(src):
                missing += 1
                continue
            name = f"{seq:04d}_{os.path.basename(src)}"
            rel = sub / name
            target = d / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            check_write(target)
            how = ""
            if printing:
                stem = f"{seq:04d}_{os.path.splitext(os.path.basename(src))[0]}"

                def raw_writer(path: str, out: str, aid: int | None = asset_id) -> dict:
                    return retouch_service.raw_export_jpeg(cat, con, aid or 0, path, out)

                try:
                    written, how = print_export.write_photo(src, target.parent, stem, is_rt, raw_writer)
                except Exception as e:  # noqa: BLE001 - one unreadable file must not stop the whole export
                    failed += 1
                    log.warning("print export: photo %d of %d could not be written (%s)", done, total, type(e).__name__)
                    checks.append({"seq": seq, "file": str(sub / f"{stem}"), "version": "", "level": "failed",
                                   "issues": ["could not be read or written; export it again or check the original"]})
                    continue
                rel = written.relative_to(d)
                hows[how] += 1
                chk = print_export.inspect(written)
                checks.append({"seq": seq, "file": str(rel), "version": print_export.HOW_LABEL[how], **chk})
            elif mode == "copy":
                shutil.copy2(src, target)  # reads the original, writes only inside the export folder
            else:
                try:
                    os.symlink(src, target)
                except OSError as e:
                    raise OSError(
                        "could not create a symlink here. Choose copies instead, or a folder on your internal disk "
                        "(exFAT/FAT drives cannot hold symlinks; on Windows they also need Developer Mode)."
                    ) from e
            created.append(str(rel))
            manifest_rows.append({
                "seq": seq, "file": str(rel), "source": src, "edited": "retouched" if is_rt else "", "event": ev_name,
                "people": "; ".join(pnames.get(p, str(p)) for p in (sig[r["id"]].people if r["id"] in sig else [])),
                "rating": r["rating"], "flag": r["flag"],
            })
    man = d / "manifest.csv"
    check_write(man)
    with open(man, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["seq", "file", "source", "edited", "event", "people", "rating", "flag"])
        w.writeheader()
        w.writerows(manifest_rows)
    extra: list[str] = []
    out = {"dest": str(d), "created": len(created), "missing": missing, "mode": mode, "edited": n_edited}
    if printing:
        pc = d / "print-check.csv"
        check_write(pc)
        with open(pc, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["seq", "file", "version", "width", "height", f"max print at {print_export.PRINT_DPI} dpi (in)",
                        f"max print at {print_export.PRINT_DPI} dpi (cm)", "colour", "check", "notes"])
            for c in checks:
                w.writerow([c["seq"], c["file"], c.get("version", ""), c.get("width", ""), c.get("height", ""),
                            c.get("print_in", ""), c.get("print_cm", ""), c.get("colour", ""),
                            "ok" if not c["issues"] else "check", "; ".join(c["issues"])])
        extra.append(pc.name)
        zip_path = None
        if make_zip and created:
            zip_path = print_export.zip_photos(d, created, f"{_slug(d.name, 80) or 'photos'}.zip")
            extra.append(zip_path.name)
        levels = Counter(c["level"] for c in checks)
        flagged = [{"seq": c["seq"], "file": c["file"], "issues": c["issues"]} for c in checks if c["issues"]]
        out["print"] = {
            "zip": str(zip_path) if zip_path else None,
            "zip_bytes": zip_path.stat().st_size if zip_path else 0,
            "bytes": sum((d / c).stat().st_size for c in created),
            "versions": {print_export.HOW_LABEL[k]: v for k, v in hows.items()},
            "raw_rendered": hows["raw-camera-jpeg"] + hows["raw-developed"],
            "ok": levels["ok"], "small": levels["small"], "low": levels["low"], "failed": failed,
            "colour": sum(1 for c in checks if c.get("colour") not in ("sRGB", "", None)),
            "not_jpeg": hows["not-jpeg"], "videos_skipped": videos,
            "flagged": flagged[:300], "flagged_total": len(flagged),
            "secs": round(time.perf_counter() - t0, 1),
        }
        log.info("print export: %d photos (%s), %d failed, levels %s, %d colour warnings, %d videos left out, %.1fs",
                 len(created), dict(hows), failed, dict(levels), out["print"]["colour"], videos, out["print"]["secs"])
    check_write(marker)
    marker.write_text(json.dumps({"selection": sel_id, "mode": mode, "created": created, "extra": extra,
                                  "at": time.time()}), encoding="utf-8")
    log.info("export: selection %d -> %d %s(s), %d retouched copies used, %d sources missing, layout=%s files=%s",
             sel_id, len(created), mode, n_edited, missing, layout, files)
    return out
