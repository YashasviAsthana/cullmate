"""Match a pasted list of file names (e.g. Windows "Copy as path" output) to shots in the catalog.

Only base names are used: the folders in such a list usually point at copies elsewhere (another drive, an
album folder), so "D:\\Album\\DSC0123.JPG" matches DSC0123.JPG or DSC0123.ARW anywhere in the catalog.

Cameras reuse file names (counter resets, two bodies of the same model), so one name can match several shots.
Those are resolved from the rest of the list: the candidate whose folders hold the most other photos of the
same list wins, then the one closest in time to its list neighbours with the same name prefix.
Renamed copies ("_DSC0012_1", "_DSC00121", "DSC0012 (2)") fall back to the closest real name and are
marked as guessed so the user can check them.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from . import config

log = logging.getLogger(__name__)

_KNOWN = config.RAW_EXTS | config.JPEG_EXTS | config.IMAGE_EXTS | config.VIDEO_EXTS
_EXT_RE = re.compile(r"\.(%s)\b" % "|".join(sorted(_KNOWN, key=len, reverse=True)), re.I)
_COPY_RE = re.compile(r"(?:\s*\(\d+\)|[_-]\d{1,2}|\s*-\s*copy(?:\s*\(\d+\))?|\s+copy)$", re.I)
_NUM_RE = re.compile(r"^(\D*)(\d+)$")


def parse_names(text: str) -> list[str]:
    """Base file names from pasted text: one per line, quoted paths, or several per line. Duplicates dropped."""
    toks: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        quoted = re.findall(r'"([^"]+)"', line)
        if quoted:
            toks += quoted
            rest = re.sub(r'"[^"]*"', " ", line).strip(' ,;"')
            if rest:
                toks.append(rest)
        elif len(_EXT_RE.findall(line)) > 1:
            # several names on one line: split after each extension
            toks += [m.group(0) for m in re.finditer(r"[^,;\t]*?%s(?=$|[\s,;])" % _EXT_RE.pattern, line, re.I)]
        else:
            toks.append(line)
    out: list[str] = []
    seen: set[str] = set()
    for tok in toks:
        base = re.split(r"[\\/]", tok.strip().strip("\"'").strip())[-1].strip().strip(",;")
        if base and base.lower() not in seen:
            seen.add(base.lower())
            out.append(base)
    return out


def _split(name: str) -> tuple[str, str]:
    stem, dot, ext = name.rpartition(".")
    if dot and ext.lower() in _KNOWN:
        return stem, ext.lower()
    return name, ""


@dataclass
class _Cand:
    shot_id: int
    exts: set[str] = field(default_factory=set)
    folders: set[int] = field(default_factory=set)
    t: float | None = None


@dataclass
class Match:
    name: str
    shot_id: int | None
    how: str = "none"        # exact | stem | renamed | none
    guessed: bool = False    # renamed, or several photos had this name and the list gave no clear answer
    options: int = 0         # how many catalog photos it could have been


def match_names(con: sqlite3.Connection, names: list[str]) -> list[Match]:
    idx: dict[str, dict[int, _Cand]] = defaultdict(dict)
    digits_by_prefix: dict[str, Counter] = defaultdict(Counter)
    times = {r[0]: r[1] for r in con.execute(
        "SELECT s.id, COALESCE(g.t_eff, s.taken_at) FROM shots s LEFT JOIN shot_groups g ON g.shot_id=s.id")}
    for stem, ext, shot, folder in con.execute(
        "SELECT f.stem, f.ext, a.shot_id, f.folder_id FROM files f JOIN assets a ON a.id=f.asset_id"
        " WHERE a.shot_id IS NOT NULL"
    ):
        k = stem.lower()
        c = idx[k].setdefault(shot, _Cand(shot, t=times.get(shot)))
        c.exts.add(ext.lower())
        c.folders.add(folder)
        m = _NUM_RE.match(k)
        if m:
            digits_by_prefix[m.group(1)][len(m.group(2))] += 1

    def variants(stem: str) -> list[str]:
        """real names a renamed copy may have come from"""
        out = []
        s = _COPY_RE.sub("", stem)
        if s and s != stem:
            out.append(s)
        m = _NUM_RE.match(stem)
        if m and digits_by_prefix.get(m.group(1)):
            usual = digits_by_prefix[m.group(1)].most_common(1)[0][0]
            extra = len(m.group(2)) - usual
            if 0 < extra <= 2:
                out.append(m.group(1) + m.group(2)[:usual])    # digit(s) appended: _DSC99151 -> _DSC9915
                out.append(m.group(1) + m.group(2)[extra:])    # digit(s) prepended
        return [v for v in dict.fromkeys(out) if v in idx]

    raw: list[tuple[str, str, str, dict[int, _Cand], str]] = []   # name, stem, ext, candidates, how
    for name in names:
        stem, ext = _split(name)
        k = stem.lower()
        cands = idx.get(k, {})
        how = "stem"
        if cands and ext and any(ext in c.exts for c in cands.values()):
            how = "exact"
        if not cands:
            merged: dict[int, _Cand] = {}
            for v in variants(k):
                merged.update(idx[v])
            cands, how = merged, ("renamed" if merged else "none")
        raw.append((name, k, ext, cands, how))

    # context from the names that matched one photo only
    support: Counter = Counter()
    sure_by_prefix: dict[str, list[tuple[int, float]]] = defaultdict(list)
    for _name, k, _ext, cands, how in raw:
        if len(cands) == 1 and how != "renamed":
            c = next(iter(cands.values()))
            for f in c.folders:
                support[f] += 1
            m = _NUM_RE.match(k)
            if m and c.t is not None:
                sure_by_prefix[m.group(1)].append((int(m.group(2)), c.t))

    def near_time(k: str) -> float | None:
        m = _NUM_RE.match(k)
        if not m:
            return None
        num = int(m.group(2))
        near = sorted(sure_by_prefix.get(m.group(1), []), key=lambda x: abs(x[0] - num))[:4]
        if not near:
            return None
        ts = sorted(t for _, t in near)
        return ts[len(ts) // 2]

    out: list[Match] = []
    stats = Counter()
    for name, k, ext, cands, how in raw:
        if not cands:
            out.append(Match(name, None, "none"))
            stats["none"] += 1
            continue
        if len(cands) == 1:
            sid = next(iter(cands))
            out.append(Match(name, sid, how, guessed=how == "renamed", options=1))
            stats[how] += 1
            continue
        t_ref = near_time(k)

        def rank(c: _Cand) -> tuple:
            dt = abs(c.t - t_ref) if (t_ref is not None and c.t is not None) else float("inf")
            return (sum(support[f] for f in c.folders), int(bool(ext) and ext in c.exts), -dt)

        ranked = sorted(cands.values(), key=rank, reverse=True)
        top, second = rank(ranked[0]), rank(ranked[1])
        clear = top[0] >= 2 and top[0] >= 3 * max(1, second[0])
        out.append(Match(name, ranked[0].shot_id, how, guessed=not clear or how == "renamed", options=len(cands)))
        stats["ambiguous_folder" if clear else "ambiguous_time"] += 1
        log.debug("listmatch: %d options, support %s vs %s, clear=%s", len(cands), top[0], second[0], clear)
    log.info("listmatch: %d names -> %s", len(names), dict(stats))
    return out
