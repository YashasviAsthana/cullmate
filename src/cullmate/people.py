"""People: cluster face embeddings into persons, keeping user decisions sticky across re-runs.

User decisions always win:
 - faces with assign='manual' keep their person; clusters containing them map onto that person,
 - faces with assign='cleared' are never auto-assigned again,
 - named / key / hidden persons are never deleted by re-clustering.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections import Counter, defaultdict

import numpy as np

log = logging.getLogger(__name__)

CLUSTER_SIM = 0.50       # neighbour edge threshold for clustering (conservative: siblings look alike)
MATCH_SIM = 0.50         # map a new cluster onto an existing anchored person by centroid similarity
ATTACH_SIM = 0.45        # attach a stray face to the nearest person centroid
ATTACH_SIM_SMALL = 0.52  # stricter for small / turned faces, whose embeddings are noisier
ATTACH_MARGIN = 0.05     # best person must beat the runner-up by this much
SUGGEST_SIM = 0.38       # persons this similar are offered as merge suggestions
AUTO_MERGE_SIM = 0.75    # same-person clusters split by a change of look (outfit, makeup, light) ...
AUTO_MERGE_COOC = 0.01   # ... are merged only if they (almost) never appear in the same photo
MIN_CLUSTER = 3
K = 40
EMB_DIM = 512


def _good(size_px: float, score: float, yaw: float) -> bool:
    return size_px >= 40 and score >= 0.6 and abs(yaw) <= 1.0


def not_same_pairs(con: sqlite3.Connection) -> set[frozenset[int]]:
    return {frozenset((r[0], r[1])) for r in con.execute("SELECT a, b FROM person_not_same")}


def load_embeddings(con: sqlite3.Connection) -> tuple[list[sqlite3.Row], np.ndarray]:
    rows = con.execute(
        "SELECT id, shot_id, size_px, score, yaw, sharpness, person_id, assign, emb FROM faces WHERE emb IS NOT NULL ORDER BY id"
    ).fetchall()
    if not rows:
        return rows, np.zeros((0, EMB_DIM), np.float32)
    e = np.frombuffer(b"".join(r["emb"] for r in rows), dtype=np.float16).reshape(-1, EMB_DIM).astype(np.float32)
    e /= np.linalg.norm(e, axis=1, keepdims=True).clip(1e-6)
    return rows, e


def _knn(x: np.ndarray, k: int, thresh: float) -> tuple[list[np.ndarray], list[np.ndarray]]:
    n = len(x)
    nbrs: list[np.ndarray] = []
    sims: list[np.ndarray] = []
    kk = min(k + 1, n)
    for s in range(0, n, 2048):
        sm = x[s : s + 2048] @ x.T
        idx = np.argpartition(-sm, kk - 1, axis=1)[:, :kk]
        for r in range(sm.shape[0]):
            i = s + r
            cand = idx[r][idx[r] != i]
            cs = sm[r, cand]
            m = cs >= thresh
            nbrs.append(cand[m])
            sims.append(cs[m])
    return nbrs, sims


def _chinese_whispers(nbrs: list[np.ndarray], sims: list[np.ndarray], iters: int = 30, seed: int = 0) -> np.ndarray:
    n = len(nbrs)
    labels = np.arange(n)
    rng = np.random.default_rng(seed)
    for it in range(iters):
        changed = 0
        for i in rng.permutation(n):
            nb = nbrs[i]
            if nb.size == 0:
                continue
            uniq, inv = np.unique(labels[nb], return_inverse=True)
            best = uniq[np.bincount(inv, weights=sims[i]).argmax()]
            if best != labels[i]:
                labels[i] = best
                changed += 1
        log.debug("chinese whispers iter %d: %d label changes", it, changed)
        if changed <= max(1, n // 2000):
            break
    return labels


def _centroid(e: np.ndarray) -> np.ndarray:
    c = e.mean(axis=0)
    return c / max(np.linalg.norm(c), 1e-6)


def _cover_score(r: sqlite3.Row) -> float:
    return min(r["size_px"], 220) * r["score"] * max(0.2, 1 - abs(r["yaw"]) / 1.5) * min(1.0, (r["sharpness"] or 0) / 150 + 0.3)


def recluster(con: sqlite3.Connection) -> dict:
    t0 = time.perf_counter()
    rows, e = load_embeddings(con)
    n = len(rows)
    if n == 0:
        log.info("people: no faces yet")
        return {"faces": 0}

    persons = {r["id"]: dict(r) for r in con.execute("SELECT * FROM persons")}
    manual_by_person: dict[int, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        if r["assign"] == "manual" and r["person_id"] is not None:
            manual_by_person[r["person_id"]].append(i)
    no_pairs = not_same_pairs(con)
    in_no_pairs = {x for pr in no_pairs for x in pr}
    anchored = {
        pid for pid, p in persons.items()
        if p["name"] or p["key"] or p["hidden"] or manual_by_person.get(pid) or pid in in_no_pairs
    }
    # Previous auto membership, used to keep unnamed person IDs stable across runs.
    old_members: dict[int, set[int]] = defaultdict(set)
    for i, r in enumerate(rows):
        if r["person_id"] is not None:
            old_members[r["person_id"]].add(i)

    anchor_centroids: dict[int, np.ndarray] = {}
    for pid in anchored:
        idx = manual_by_person.get(pid) or list(old_members.get(pid, ()))
        if idx:
            anchor_centroids[pid] = _centroid(e[idx])

    good = np.array([_good(r["size_px"], r["score"], r["yaw"]) and r["assign"] != "cleared" for r in rows])
    gidx = np.where(good)[0]
    t1 = time.perf_counter()
    nbrs, sims = _knn(e[gidx], K, CLUSTER_SIM)
    labels = _chinese_whispers(nbrs, sims)
    t2 = time.perf_counter()
    clusters: dict[int, list[int]] = defaultdict(list)
    for j, lab in enumerate(labels):
        clusters[int(lab)].append(int(gidx[j]))
    big = sorted((m for m in clusters.values() if len(m) >= MIN_CLUSTER), key=len, reverse=True)

    assign_pid = np.full(n, -1, dtype=np.int64)
    assign_sim = np.zeros(n, dtype=np.float32)
    used_unnamed: set[int] = set()
    now = time.time()
    created = 0
    mapped_to_anchor = 0
    for members in big:
        c = _centroid(e[members])
        votes = Counter(rows[i]["person_id"] for i in members if rows[i]["assign"] == "manual" and rows[i]["person_id"])
        target = None
        if votes:
            pid, cnt = votes.most_common(1)[0]
            if cnt * 2 >= sum(votes.values()):
                target = pid
        if target is None and anchor_centroids:
            pids = list(anchor_centroids)
            s = np.array([anchor_centroids[p] @ c for p in pids])
            if s.max() >= MATCH_SIM:
                target = pids[int(s.argmax())]
        if target is not None:
            mapped_to_anchor += 1
        else:
            ms = set(members)
            best, best_j = None, 0.3
            for pid, old in old_members.items():
                if pid in anchored or pid in used_unnamed or pid not in persons:
                    continue
                j = len(ms & old) / len(ms | old)
                if j > best_j:
                    best, best_j = pid, j
            if best is None:
                cur = con.execute("INSERT INTO persons(created_at) VALUES(?)", (now,))
                best = int(cur.lastrowid)
                persons[best] = {"id": best, "name": None, "key": 0, "hidden": 0}
                created += 1
            used_unnamed.add(best)
            target = best
        for i in members:
            old = rows[i]["person_id"]
            if old is not None and old != target and old in persons and frozenset((old, target)) in no_pairs:
                assign_pid[i] = old  # the user said these two are different people: keep the face where it was
            else:
                assign_pid[i] = target
            assign_sim[i] = float(e[i] @ c)

    # Merge clusters of the same person split by a change of look: very similar centroids and (almost) never
    # in the same photo. Two user-anchored persons are never merged automatically.
    auto_merged = _auto_merge(rows, e, assign_pid, anchored, no_pairs)

    # Centroids of all persons after clustering, to attach stray and small faces.
    final_members: dict[int, list[int]] = defaultdict(list)
    for i in range(n):
        if rows[i]["assign"] == "manual" and rows[i]["person_id"] is not None:
            final_members[rows[i]["person_id"]].append(i)
        elif assign_pid[i] >= 0:
            final_members[int(assign_pid[i])].append(i)
    pids = [p for p, m in final_members.items() if m]
    attached = 0
    if pids:
        cents = np.stack([_centroid(e[final_members[p]]) for p in pids])
        stray = [i for i in range(n) if assign_pid[i] < 0 and rows[i]["assign"] == "auto"]
        if stray:
            s = e[stray] @ cents.T
            order = np.argsort(-s, axis=1)
            for row_i, i in enumerate(stray):
                b = order[row_i, 0]
                best = s[row_i, b]
                second = s[row_i, order[row_i, 1]] if len(pids) > 1 else -1.0
                need = ATTACH_SIM if good[i] else ATTACH_SIM_SMALL
                old = rows[i]["person_id"]
                if old is not None and frozenset((old, pids[b])) in no_pairs:
                    continue  # never hand a face to someone the user said is a different person
                if best >= need and best - second >= ATTACH_MARGIN:
                    assign_pid[i] = pids[b]
                    assign_sim[i] = float(best)
                    attached += 1

    updates = []
    for i, r in enumerate(rows):
        if r["assign"] != "auto":
            continue
        pid = int(assign_pid[i]) if assign_pid[i] >= 0 else None
        updates.append((pid, float(assign_sim[i]) if pid else None, r["id"]))
    con.executemany("UPDATE faces SET person_id=?, sim=? WHERE id=?", updates)

    # Drop unnamed, untouched persons that ended up empty; refresh covers.
    counts = Counter(r[0] for r in con.execute("SELECT person_id FROM faces WHERE person_id IS NOT NULL"))
    removed = 0
    for pid, p in list(persons.items()):
        if counts.get(pid, 0) == 0 and pid not in anchored:
            con.execute("DELETE FROM persons WHERE id=?", (pid,))
            removed += 1
    refresh_covers(con)
    con.commit()
    assigned = sum(1 for i in range(n) if assign_pid[i] >= 0 or rows[i]["assign"] == "manual")
    stats = {
        "faces": n, "clusterable": int(good.sum()), "clusters": len(big), "persons_created": created,
        "persons_removed": removed, "mapped_to_named": mapped_to_anchor, "auto_merged": auto_merged,
        "stray_attached": attached,
        "assigned_pct": round(100 * assigned / n, 1),
        "secs": {"knn+cw": round(t2 - t1, 1), "total": round(time.perf_counter() - t0, 1)},
    }
    log.info("people recluster: %s", stats)
    return stats


def _auto_merge(rows: list[sqlite3.Row], e: np.ndarray, assign_pid: np.ndarray, anchored: set[int],
                no_pairs: set[frozenset[int]] | None = None) -> int:
    no_pairs = no_pairs or set()
    members: dict[int, list[int]] = defaultdict(list)
    for i, pid in enumerate(assign_pid):
        if pid >= 0:
            members[int(pid)].append(i)
    pids = [p for p, m in members.items() if len(m) >= MIN_CLUSTER]
    if len(pids) < 2:
        return 0
    cents = np.stack([_centroid(e[members[p]]) for p in pids])
    shots = {p: {rows[i]["shot_id"] for i in members[p]} for p in pids}
    sims = cents @ cents.T
    parent = {p: p for p in pids}

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    pairs = sorted(((sims[i, j], pids[i], pids[j]) for i in range(len(pids)) for j in range(i + 1, len(pids))
                    if sims[i, j] >= AUTO_MERGE_SIM), reverse=True)
    merged = 0
    group_shots = {p: set(shots[p]) for p in pids}
    group_ids = {p: {p} for p in pids}
    for sim, a, b in pairs:
        ra, rb = find(a), find(b)
        if ra == rb or (ra in anchored and rb in anchored):
            continue
        if any(frozenset((x, y)) in no_pairs for x in group_ids[ra] for y in group_ids[rb]):
            continue  # the user said these are different people
        cooc = len(group_shots[ra] & group_shots[rb])
        if cooc > max(1, AUTO_MERGE_COOC * min(len(group_shots[ra]), len(group_shots[rb]))):
            continue
        keep, drop = (ra, rb) if (ra in anchored or (rb not in anchored and len(group_shots[ra]) >= len(group_shots[rb]))) else (rb, ra)
        parent[drop] = keep
        group_shots[keep] |= group_shots.pop(drop)
        group_ids[keep] |= group_ids.pop(drop)
        merged += 1
        log.debug("auto-merged two person clusters (sim %.2f, shared photos %d)", sim, cooc)
    if merged:
        remap = {p: find(p) for p in pids}
        for i, pid in enumerate(assign_pid):
            if pid >= 0 and int(pid) in remap:
                assign_pid[i] = remap[int(pid)]
    return merged


def refresh_covers(con: sqlite3.Connection, only: list[int] | None = None) -> None:
    q = "SELECT id, person_id, size_px, score, yaw, sharpness, assign FROM faces WHERE person_id IS NOT NULL"
    best: dict[int, tuple[float, int]] = {}
    for r in con.execute(q):
        if only is not None and r["person_id"] not in only:
            continue
        s = _cover_score(r) * (1.3 if r["assign"] == "manual" else 1.0)
        if r["person_id"] not in best or s > best[r["person_id"]][0]:
            best[r["person_id"]] = (s, r["id"])
    con.executemany("UPDATE persons SET cover_face_id=? WHERE id=?", [(fid, pid) for pid, (_s, fid) in best.items()])


def merge_suggestions(con: sqlite3.Connection, limit: int = 30) -> list[dict]:
    rows, e = load_embeddings(con)
    members: dict[int, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        if r["person_id"] is not None:
            members[r["person_id"]].append(i)
    hidden = {r[0] for r in con.execute("SELECT id FROM persons WHERE hidden=1")}
    no_pairs = not_same_pairs(con)
    pids = [p for p in members if p not in hidden]
    if len(pids) < 2:
        return []
    cents = np.stack([_centroid(e[members[p]]) for p in pids])
    s = cents @ cents.T
    out = []
    for a in range(len(pids)):
        for b in range(a + 1, len(pids)):
            if SUGGEST_SIM <= s[a, b] < 0.99 and frozenset((pids[a], pids[b])) not in no_pairs:
                out.append({"a": pids[a], "b": pids[b], "sim": round(float(s[a, b]), 3)})
    out.sort(key=lambda d: -d["sim"])
    return out[:limit]


def best_faces(con: sqlite3.Connection, pid: int, n: int = 9) -> list[dict]:
    """The clearest faces of a person (large, frontal, sharp), spread across different photos."""
    rows = con.execute(
        "SELECT id, shot_id, x, y, w, h, size_px, score, yaw, sharpness, assign FROM faces WHERE person_id=?", (pid,)
    ).fetchall()
    ranked = sorted(rows, key=lambda r: -_cover_score(r) * (1.2 if r["assign"] == "manual" else 1.0))
    out, seen = [], set()
    for r in ranked:
        if r["shot_id"] in seen:
            continue
        seen.add(r["shot_id"])
        out.append({k: r[k] for k in ("id", "shot_id", "x", "y", "w", "h", "size_px", "score")})
        if len(out) >= n:
            break
    return out


def similar_faces(con: sqlite3.Connection, face_id: int, limit: int = 300, min_sim: float = 0.35) -> list[dict]:
    rows, e = load_embeddings(con)
    pos = next((i for i, r in enumerate(rows) if r["id"] == face_id), None)
    if pos is None:
        return []
    s = e @ e[pos]
    order = np.argsort(-s)
    best_by_shot: dict[int, tuple[float, int]] = {}
    for i in order:
        if s[i] < min_sim:
            break
        sid = rows[i]["shot_id"]
        if sid not in best_by_shot:
            best_by_shot[sid] = (float(s[i]), rows[i]["id"])
        if len(best_by_shot) >= limit:
            break
    return [{"shot_id": sid, "face_id": fid, "sim": round(sim, 3)} for sid, (sim, fid) in best_by_shot.items()]
