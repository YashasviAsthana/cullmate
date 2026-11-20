"""Organize: camera clock sync, events (ceremonies), burst / near-duplicate stacks.

All derived from local signals: capture times, scene embeddings, people, folder roles and names.
User decisions win and are re-applied on every run: event names, split/join edits, camera offsets.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone

import numpy as np

from . import quality, scenes

log = logging.getLogger(__name__)

EVENT_GAP = 45 * 60         # a pause this long starts a new event
# Stacks are anchored (no chaining): calibrated on a real wedding where random same-day pairs score
# ~0.75 and consecutive burst frames ~0.965 in SigLIP space.
BURST_GAP = 2.0             # max seconds from the previous frame to continue a burst
BURST_SIM = 0.95            # ... and similarity to that previous frame
REPEAT_GAP = 20.0           # same composition repeated within this many seconds of the stack's first frame
REPEAT_SIM = 0.97
DHASH_NEAR = 5              # perceptual-hash bits: practically the same frame
MATCH_SIM = 0.80            # cross-camera "same moment" scene similarity for clock sync
SCENE_WINDOW = 40           # photos on each side when measuring a scene change
SCENE_PEAK = 4.0            # split where the change is this many times the event's median change
MIN_SEG_PHOTOS = 60
MIN_SEG_SECS = 20 * 60
LONG_EVENT_SECS = 2 * 3600
TINY_EVENT = 5              # events smaller than this merge into the nearer neighbour (if < 3 h away)

EVENT_WORDS = [
    "haldi", "mehendi", "mehndi", "sangeet", "wedding", "shaadi", "shadi", "phera", "pheras", "reception",
    "engagement", "ring", "roka", "tilak", "baraat", "barat", "cocktail", "mayra", "chooda", "chuda", "sagan",
    "shagun", "puja", "pooja", "vidaai", "vidai", "jaimala", "varmala", "jaymala", "prewedding", "pre-wedding",
    "cake", "party", "dinner", "lunch", "ceremony", "mandap", "nikah", "walima", "mehfil", "dholki", "ganesh",
    "kalash", "milni", "anand", "karaj", "church", "vows", "sangeeth", "muhurtham", "kanyadaan", "sindoor",
    "bidaai", "getting ready", "makeup", "portrait", "shoot", "family", "couple", "bride", "groom",
]
_MEANINGLESS = re.compile(
    r"^(dcim|\d{3}[a-z_]{5}|\d+|img|images?|photos?|pictures?|pics?|raw|raws|jpe?gs?|arw|cr[23w]|nef|dng|"
    r"videos?|mp4|clips?|private|m4root|avchd|card\s*[a-z]?\d*|cam(era)?\s*[a-z]?\d*|sd\s*\d*|backup\s*\d*|"
    r"new folder.*|untitled.*|copy.*|export(ed)?|edited|retouched|final|selects?|misc|other|temp|tmp|data|"
    r"\d{4}[-_. ]?\d{2}[-_. ]?\d{2}.*|[a-z]?\d{3,}|disk\s*\d*|drive\s*\d*)$",
    re.IGNORECASE,
)
_CAMERA_WORDS = re.compile(r"\b(cam(era)?|card|sd|a7|a1|r5|r6|z\d|nikon|canon|sony|fuji|drone|gopro|iphone)\b", re.I)


def folder_hint(name: str) -> tuple[str, str | None]:
    """Guess what a folder name means: ('event', label) | ('camera', None) | ('none', None)."""
    n = name.strip()
    if not n or _MEANINGLESS.match(n):
        return "none", None
    low = n.lower()
    words = [w for w in EVENT_WORDS if re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", low)]
    if words:
        best = max(words, key=len)
        return "event", best.title()
    if _CAMERA_WORDS.search(low) and len(low) <= 24:
        return "camera", None
    return "event", n  # a meaningful-looking name we cannot classify: use it as written


# --------------------------------------------------------------------------------------------
# camera clock sync


def _weighted_window(d: np.ndarray, w: np.ndarray, width: float) -> tuple[float, float]:
    """Centre and weight of the densest window of `width` seconds over offsets d."""
    order = np.argsort(d)
    d, w = d[order], w[order]
    cw = np.concatenate([[0.0], np.cumsum(w)])
    best_w, best_c = 0.0, 0.0
    j = 0
    for i in range(len(d)):
        while d[j] < d[i] - width:
            j += 1
        tot = cw[i + 1] - cw[j]
        if tot > best_w:
            sel = slice(j, i + 1)
            best_w = tot
            best_c = float(np.average(d[sel], weights=w[sel]))
    return best_c, best_w


def estimate_offsets(con: sqlite3.Connection, sig: dict[int, quality.ShotSignals]) -> dict[str, dict]:
    shots = con.execute("SELECT id, taken_at, camera_key FROM shots WHERE kind='photo' AND taken_at IS NOT NULL").fetchall()
    by_cam: dict[str, list[tuple[int, float]]] = defaultdict(list)
    for r in shots:
        by_cam[r["camera_key"] or ""].append((r["id"], r["taken_at"]))
    ids, e, _ = scenes.load_scene(con)
    row_of = {sid: i for i, sid in enumerate(ids)}
    if not by_cam:
        return {}
    ref = max(by_cam, key=lambda k: len(by_cam[k]))
    out = {ref: {"offset": 0.0, "confidence": 1.0, "pairs": 0, "shots": len(by_cam[ref]), "reference": True}}
    ref_items = [(sid, t) for sid, t in by_cam[ref] if sid in row_of]
    for cam, items in by_cam.items():
        if cam == ref:
            continue
        res = {"offset": 0.0, "confidence": 0.0, "pairs": 0, "shots": len(items), "reference": False}
        out[cam] = res
        mine = [(sid, t) for sid, t in items if sid in row_of]
        if len(mine) < 3 or len(ref_items) < 3:
            continue
        a_ids = np.array([sid for sid, _ in ref_items])
        a_t = np.array([t for _, t in ref_items])
        ea = e[[row_of[s] for s in a_ids]]
        ds, ws = [], []
        for sid, t in mine:
            s = ea @ e[row_of[sid]]
            top = np.argsort(-s)[:3]
            for k in top:
                if s[k] < MATCH_SIM:
                    break
                w = float(s[k] - MATCH_SIM + 0.02)
                pa, pb = set(sig[int(a_ids[k])].people) if int(a_ids[k]) in sig else set(), set(sig[sid].people) if sid in sig else set()
                if pa and pb and pa & pb:
                    w *= 1.5
                ds.append(a_t[k] - t)
                ws.append(w)
        if len(ds) < 4:
            continue
        d, w = np.array(ds), np.array(ws)
        centre, best_w = _weighted_window(d, w, 90.0)
        zero_w = float(w[np.abs(d) <= 45].sum())
        res["pairs"] = len(ds)
        res["confidence"] = round(best_w / w.sum(), 3)
        # Apply only when a clear, well-supported peak sits away from zero (about 10+ matching pairs).
        if abs(centre) > 60 and best_w >= 2 * max(zero_w, 1e-9) and best_w >= 10 * float(np.median(w)):
            res["offset"] = round(centre, 1)
        log.info("camera clock: cam#%d pairs=%d best_window=%.1f zero_window=%.1f -> offset %.0fs (conf %.2f)",
                 list(by_cam).index(cam), len(ds), best_w, zero_w, res["offset"], res["confidence"])
    return out


# --------------------------------------------------------------------------------------------
# events


def _day_label(t: float, first_day: datetime) -> str:
    d = datetime.fromtimestamp(t, tz=timezone.utc)
    return f"Day {(d.date() - first_day.date()).days + 1}"


def _hm(t: float) -> str:
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%H:%M")


def _scene_breaks(timed: list[dict], gap_breaks: list[int], e: np.ndarray, row_of: dict[int, int]) -> set[int]:
    """Indices where the scene clearly changes inside long, continuously shot stretches."""
    out: set[int] = set()
    bounds = [0, *gap_breaks, len(timed)]
    w = SCENE_WINDOW
    for k in range(len(bounds) - 1):
        a, b = bounds[k], bounds[k + 1]
        seg = timed[a:b]
        if len(seg) < 2 * MIN_SEG_PHOTOS or seg[-1]["t"] - seg[0]["t"] < LONG_EVENT_SECS:
            continue
        rows = [row_of.get(x["id"]) for x in seg]
        if any(r is None for r in rows):
            rows = [r for r in rows if r is not None]
            if len(rows) < len(seg) * 0.9:
                continue
            seg = [x for x in seg if x["id"] in row_of]
        emb = e[[row_of[x["id"]] for x in seg]]
        cs = np.concatenate([np.zeros((1, emb.shape[1]), np.float32), np.cumsum(emb, axis=0)])
        n = len(seg)
        score = np.zeros(n)
        for i in range(w, n - w):
            u, v = cs[i] - cs[i - w], cs[i + w] - cs[i]
            score[i] = 1 - float(u @ v) / max(float(np.linalg.norm(u) * np.linalg.norm(v)), 1e-9)
        med = float(np.median(score[w : n - w])) if n > 2 * w else 0.0
        if med <= 0:
            continue
        peaks = [i for i in range(w, n - w) if score[i] >= SCENE_PEAK * med and score[i] == score[max(0, i - w) : i + w].max()]
        chosen: list[int] = []
        for i in sorted(peaks, key=lambda i: -score[i]):
            cuts = sorted([0, *chosen, i, n])
            ok = all(
                cuts[j + 1] - cuts[j] >= MIN_SEG_PHOTOS and seg[cuts[j + 1] - 1]["t"] - seg[cuts[j]]["t"] >= MIN_SEG_SECS
                for j in range(len(cuts) - 1)
            )
            if ok:
                chosen.append(i)
        base = timed.index(seg[0])
        for i in chosen:
            out.add(timed.index(seg[i], base))
        log.debug("scene splits in a %d-photo stretch: %d (median change %.4f)", n, len(chosen), med)
    return out


def organize(con: sqlite3.Connection, recompute_offsets: bool = True) -> dict:
    t0 = time.perf_counter()
    sig = quality.shot_signals(con)

    # 1) camera offsets (user overrides win). Quick re-organizes (edits) reuse stored estimates.
    if recompute_offsets or not con.execute("SELECT 1 FROM cameras LIMIT 1").fetchone():
        offs = estimate_offsets(con, sig)
    else:
        offs = {
            r["key"]: {"offset": r["offset_auto"], "confidence": r["confidence"], "pairs": r["pairs"], "shots": r["shots"]}
            for r in con.execute("SELECT * FROM cameras")
        }
    existing = {r["key"]: r for r in con.execute("SELECT * FROM cameras")}
    for key, o in offs.items():
        if key in existing:
            con.execute("UPDATE cameras SET shots=?, offset_auto=?, confidence=?, pairs=? WHERE key=?",
                        (o["shots"], o["offset"], o["confidence"], o["pairs"], key))
        else:
            con.execute("INSERT INTO cameras(key, shots, offset_auto, confidence, pairs) VALUES(?,?,?,?,?)",
                        (key, o["shots"], o["offset"], o["confidence"], o["pairs"]))
    offset_of = {
        r["key"]: (r["offset_user"] if r["offset_user"] is not None else r["offset_auto"] or 0.0)
        for r in con.execute("SELECT key, offset_auto, offset_user FROM cameras")
    }

    # 2) effective times and folder membership
    folders = {r["id"]: dict(r) for r in con.execute("SELECT id, parent_id, name, role, label, relpath FROM folders")}

    def chain(fid: int | None):
        while fid is not None and fid in folders:
            yield folders[fid]
            fid = folders[fid]["parent_id"]

    shot_folders: dict[int, set[int]] = defaultdict(set)
    for r in con.execute(
        "SELECT DISTINCT a.shot_id, f.folder_id FROM files f JOIN assets a ON a.id=f.asset_id WHERE f.missing=0 AND a.shot_id IS NOT NULL"
    ):
        shot_folders[r[0]].add(r[1])
    rows = con.execute(
        "SELECT id, taken_at, camera_key, folder_id FROM shots WHERE kind='photo' AND taken_at IS NOT NULL"
    ).fetchall()
    items = []
    for r in rows:
        fchain = [f for fid in shot_folders.get(r["id"], {r["folder_id"]}) for f in chain(fid)]
        if fchain and all(any(f2["role"] == "ignore" for f2 in chain(fid)) for fid in shot_folders.get(r["id"], {r["folder_id"]})):
            continue  # every copy of this shot lives in an ignored folder
        forced = next((f for f in fchain if f["role"] == "event"), None)
        items.append({
            "id": r["id"], "t": r["taken_at"] + offset_of.get(r["camera_key"] or "", 0.0), "cam": r["camera_key"] or "",
            "forced": forced["id"] if forced else None, "chain": fchain,
        })
    items.sort(key=lambda x: x["t"])

    # 3) time-based groups: long pauses, then scene changes inside long events, then tiny-event merge,
    # then user edits (always last, so they win). Folder-forced events are kept as they are.
    ids, e, dh = scenes.load_scene(con)
    row_of = {sid: i for i, sid in enumerate(ids)}
    timed = [x for x in items if x["forced"] is None]
    edits = con.execute("SELECT kind, t FROM event_edits ORDER BY id").fetchall()
    breaks = {i for i in range(1, len(timed)) if timed[i]["t"] - timed[i - 1]["t"] > EVENT_GAP}
    scene_splits = _scene_breaks(timed, sorted(breaks), e, row_of)
    breaks |= scene_splits
    bl = sorted(breaks)
    bounds = [0, *bl, len(timed)]
    for k in range(len(bounds) - 1):
        a, b = bounds[k], bounds[k + 1]
        if b - a >= TINY_EVENT or len(bounds) <= 2:
            continue
        gap_before = timed[a]["t"] - timed[a - 1]["t"] if a > 0 else float("inf")
        gap_after = timed[b]["t"] - timed[b - 1]["t"] if b < len(timed) else float("inf")
        if min(gap_before, gap_after) < 3 * 3600:
            breaks.discard(a if gap_before <= gap_after else b)
    for ed in edits:
        idx = next((i for i, x in enumerate(timed) if x["t"] >= ed["t"]), None)
        if idx is None or idx == 0:
            continue
        if ed["kind"] == "split":
            breaks.add(idx)
        elif ed["kind"] == "join":
            breaks.discard(idx)
    groups: list[dict] = []
    cur: list[dict] = []
    for i, x in enumerate(timed):
        if i in breaks and cur:
            groups.append({"items": cur, "folder": None})
            cur = []
        cur.append(x)
    if cur:
        groups.append({"items": cur, "folder": None})
    forced_groups: dict[int, list[dict]] = defaultdict(list)
    for x in items:
        if x["forced"] is not None:
            forced_groups[x["forced"]].append(x)
    for fid, its in forced_groups.items():
        groups.append({"items": its, "folder": fid})
    groups.sort(key=lambda g: g["items"][0]["t"])

    # 4) names: user name (kept by overlap) > event folder > meaningful folder name > scene guess > time range
    labels, zs = (scenes.zero_shot(e) if len(ids) else ([], None))
    first_day = datetime.fromtimestamp(items[0]["t"], tz=timezone.utc) if items else datetime.now(timezone.utc)
    old = {r["id"]: dict(r) for r in con.execute("SELECT * FROM events")}
    old_members: dict[int, set[int]] = defaultdict(set)
    for r in con.execute("SELECT shot_id, event_id FROM shot_groups WHERE event_id IS NOT NULL"):
        old_members[r[1]].add(r[0])
    used_old: set[int] = set()
    now = time.time()
    event_of: dict[int, int] = {}
    named_by_folder = guessed = 0
    keep_ids: set[int] = set()
    for g in groups:
        members = {x["id"] for x in g["items"]}
        t_start, t_end = g["items"][0]["t"], g["items"][-1]["t"]
        auto = None
        if g["folder"] is not None:
            f = folders[g["folder"]]
            auto = f["label"] or f["name"]
        else:
            cnt: Counter = Counter()
            for x in g["items"]:
                for f in x["chain"]:
                    if f["role"] in ("auto", "event") and f["relpath"]:
                        kind, lab = folder_hint(f["label"] or f["name"])
                        if kind == "event" and lab:
                            cnt[lab] += 1
                            break
            if cnt:
                lab, c = cnt.most_common(1)[0]
                if c >= 0.6 * len(g["items"]):
                    auto = lab
                    named_by_folder += 1
        guess = None
        if zs is not None:
            rows_g = [row_of[m] for m in members if m in row_of]
            if rows_g:
                top = Counter(int(zs[r].argmax()) for r in rows_g).most_common(1)[0]
                if top[1] >= 0.35 * len(rows_g):
                    guess = labels[top[0]]
                    guessed += 1
        span = f"{_day_label(t_start, first_day)}, {_hm(t_start)}-{_hm(t_end)}"
        auto_name = f"{auto or guess or 'Event'} ({span})"
        # Stable identity: reuse the unused old event this group overlaps most, if the overlap is at least half
        # of either side. Groups come in time order, so after a split the earlier half keeps the old event
        # (and its name); after a merge the combined event keeps the bigger contributor.
        best, best_ov = None, 0
        for oid, om in old_members.items():
            if oid in used_old or oid not in old:
                continue
            ov = len(members & om)
            if ov and (ov * 2 >= len(members) or ov * 2 >= len(om)) and ov > best_ov:
                best, best_ov = oid, ov
        if best is None:
            cur_ = con.execute(
                "INSERT INTO events(auto_name, label_guess, start, end, n, folder_id, created_at) VALUES(?,?,?,?,?,?,?)",
                (auto_name, guess, t_start, t_end, len(members), g["folder"], now),
            )
            eid = int(cur_.lastrowid)
        else:
            eid = best
            used_old.add(best)
            con.execute("UPDATE events SET auto_name=?, label_guess=?, start=?, end=?, n=?, folder_id=? WHERE id=?",
                        (auto_name, guess, t_start, t_end, len(members), g["folder"], eid))
        keep_ids.add(eid)
        for m in members:
            event_of[m] = eid
    for oid, o in old.items():
        if oid not in keep_ids and not o["name"]:
            con.execute("DELETE FROM events WHERE id=?", (oid,))
        elif oid not in keep_ids:
            con.execute("UPDATE events SET n=0 WHERE id=?", (oid,))

    # 5) burst / near-duplicate stacks: per camera in time order; a frame joins the current stack if it
    # continues a tight burst, repeats the stack's first frame, or is practically the same image.
    def sim(a: int, b: int) -> float:
        return float(e[row_of[a]] @ e[row_of[b]])

    def ham(a: int, b: int) -> int:
        return bin((int(dh[row_of[a]]) ^ int(dh[row_of[b]])) & 0xFFFFFFFFFFFFFFFF).count("1")

    stacks: list[list[int]] = []
    by_cam: dict[str, list[dict]] = defaultdict(list)
    for x in items:
        by_cam[x["cam"]].append(x)
    for cam_items in by_cam.values():
        cur: list[dict] = []
        for x in cam_items:
            if cur and x["id"] in row_of and cur[0]["id"] in row_of and cur[-1]["id"] in row_of:
                a, p = cur[0], cur[-1]
                if ((x["t"] - p["t"] <= BURST_GAP and sim(p["id"], x["id"]) >= BURST_SIM)
                        or (x["t"] - a["t"] <= REPEAT_GAP and sim(a["id"], x["id"]) >= REPEAT_SIM)
                        or ham(a["id"], x["id"]) <= DHASH_NEAR):
                    cur.append(x)
                    continue
            if cur:
                stacks.append([y["id"] for y in cur])
            cur = [x]
        if cur:
            stacks.append([y["id"] for y in cur])

    t_of = {x["id"]: x["t"] for x in items}
    con.execute("DELETE FROM shot_groups")
    rows_out = []
    n_stacks = 0
    stacked = 0
    for members in stacks:
        if len(members) > 1:
            n_stacks += 1
            stacked += len(members)
            best = max(members, key=lambda m: sig[m].score if m in sig else 0)
            sid = min(members)
            for m in members:
                rows_out.append((m, t_of[m], event_of.get(m), sid, len(members), int(m == best)))
        else:
            m = members[0]
            rows_out.append((m, t_of[m], event_of.get(m), None, 1, 1))
    con.executemany(
        "INSERT INTO shot_groups(shot_id, t_eff, event_id, stack_id, stack_size, stack_best) VALUES(?,?,?,?,?,?)", rows_out
    )
    con.commit()
    stats = {
        "photos": len(items), "cameras": len(offs),
        "camera_offsets_s": sorted(round(o["offset"]) for o in offs.values()),
        "events": len(groups), "events_named_from_folders": named_by_folder, "events_with_scene_guess": guessed,
        "forced_folder_events": len(forced_groups), "scene_splits": len(scene_splits), "user_edits": len(edits),
        "stacks": n_stacks, "photos_in_stacks": stacked, "secs": round(time.perf_counter() - t0, 1),
    }
    log.info("organize: %s", stats)
    return stats
