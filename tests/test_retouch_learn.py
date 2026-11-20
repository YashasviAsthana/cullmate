"""Retouch suggestions learn from what you keep (retouch/learn.py). Synthetic numbers only."""

from __future__ import annotations

import sqlite3

import pytest

from cullmate import db
from cullmate.retouch import learn

DAY = 24 * 3600


@pytest.fixture()
def con() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(db.SCHEMA)
    for sid in range(1, 40):
        c.execute("INSERT INTO shots(id, kind, preview_asset_id, taken_at) VALUES(?, 'photo', 0, ?)", (sid, 1000.0 + sid * 600))
    return c


def _cands(*spots):
    """spots: (target id, x, contrast)"""
    return learn.cluster([(t, 7, x, 100.0, 6.0, c) for t, x, c in spots])


def _answer(con, sid, spots, kept_tids, source="save"):
    cands = _cands(*spots)
    learn.save_offers(con, sid, learn.load(con).rank(cands, None))
    marks = [{"x": c.x, "y": c.y, "r": c.r} for c in cands if set(c.tids) & set(kept_tids)]
    return learn.record_save(con, sid, marks)


def test_spots_landing_on_the_same_blemish_show_once():
    cands = learn.cluster([(1, 7, 100, 100, 6, 5.0), (2, 7, 103, 101, 6, 4.0), (3, 7, 300, 100, 6, 3.0),
                           (4, 8, 101, 100, 6, 9.0), (5, 7, 500, 100, 6, 0.2)])
    assert [sorted(c.tids) for c in cands] == [[4], [1, 2], [3]]   # other person kept apart, unmeasurable dropped


def test_each_final_mark_answers_one_suggestion():
    cands = _cands((1, 100, 5.0), (2, 200, 5.0), (3, 400, 5.0))
    assert learn.match(cands, [{"x": 102, "y": 100, "r": 6}, {"x": 104, "y": 100, "r": 6}]) == [True, False, False]
    assert learn.match(cands, [{"x": 199, "y": 101, "r": 6}]) == [False, True, False]


def test_a_spot_you_keep_skipping_goes_quiet_and_fixing_it_brings_it_back(con):
    spots = [(1, 100, 6.0), (2, 300, 6.0)]
    for sid in (1, 2, 3):
        _answer(con, sid, spots, kept_tids=[1])           # you fix spot 1, never spot 2
    ranked = {c.tids[0]: c for c in learn.load(con).rank(_cands(*spots), None)}
    assert ranked[1].shown and not ranked[2].shown and ranked[2].why == "skipped"
    for sid in (4, 5, 6):
        _answer(con, sid, spots, kept_tids=[1, 2])        # spot 2 needs fixing after all: you click it yourself
    assert all(c.shown for c in learn.load(con).rank(_cands(*spots), None))


def test_skips_count_most_on_photos_taken_around_the_same_time(con):
    for sid in (1, 2, 3):
        _answer(con, sid, [(1, 100, 6.0)], kept_tids=[])
    m = learn.load(con)
    same_day, days_later = m.p([1], 1000.0 + 2 * 600), m.p([1], 1000.0 + 5 * DAY)
    assert same_day < learn.P_MIN < days_later   # a pimple on Friday says little about Sunday


def test_contrast_bar_follows_what_you_keep():
    assert learn.learn_bar([(3.0, False)] * 10) == learn.MIN_CONTRAST          # too few answers: no change
    rows = [(2.5, False)] * 20 + [(3.2, False)] * 10 + [(6.0, True)] * 15 + [(3.0, True)] * 2 + [(7.0, False)] * 3
    bar = learn.learn_bar(rows)
    assert 3.2 < bar <= 6.0
    m = learn.Model(bar=bar)
    ranked = m.rank(learn.cluster([(1, 7, 100, 100, 6, 2.8), (2, 7, 300, 100, 6, 8.0)]), None)
    assert [(c.tids[0], c.shown, c.why) for c in ranked] == [(2, True, ""), (1, False, "faint")]


def test_a_resave_answers_again_and_ignore_never_overrides_a_save(con):
    spots = [(1, 100, 6.0), (2, 300, 6.0)]
    _answer(con, 1, spots, kept_tids=[1])
    _answer(con, 1, spots, kept_tids=[1, 2])
    rows = con.execute("SELECT target_id, kept FROM retouch_feedback WHERE shot_id=1 ORDER BY target_id").fetchall()
    assert [tuple(r) for r in rows] == [(1, 1), (2, 1)]
    assert learn.record_dismiss(con, 1) == 0                                  # the save stands
    learn.save_offers(con, 9, learn.load(con).rank(_cands(*spots), None))
    assert learn.record_dismiss(con, 9) == 2                                  # unsaved photo: Ignore = skipped
    assert {r[0] for r in con.execute("SELECT kept FROM retouch_feedback WHERE shot_id=9")} == {0}
    assert learn.record_save(con, 10, []) is None                             # nothing was offered there
    learn.forget(con, 2)
    assert not con.execute("SELECT 1 FROM retouch_feedback WHERE target_id=2").fetchone()


def test_learning_summary_counts_photos_answers_and_quiet_spots(con):
    for sid in range(1, 12):
        _answer(con, sid, [(1, 100, 6.0), (2, 300, 3.0)], kept_tids=[1])
    s = learn.load(con).summary()
    assert s["photos"] == 11 and s["answers"] == 22 and s["quiet"] == 1


def test_earlier_saves_are_replayed_once_and_offline_ones_retried(tmp_path, monkeypatch):
    """Saves made before learning existed are answered in save order; an offline photo keeps the replay pending."""
    import json
    from contextlib import contextmanager

    from cullmate.retouch import service

    path = tmp_path / "c.db"
    c = db.connect(path)
    c.executescript(db.SCHEMA)
    for sid in (1, 2):
        c.execute("INSERT INTO shots(id, kind, preview_asset_id, taken_at) VALUES(?, 'photo', 0, ?)", (sid, float(sid)))
        c.execute("INSERT INTO retouch_edit(shot_id, spec, updated_at, saved_at) VALUES(?,?,?,?)",
                  (sid, json.dumps({"marks": [{"x": 100, "y": 100, "r": 6}]}), 0, 100.0 * sid))
    c.commit()

    @contextmanager
    def factory():
        con = db.connect(path)
        try:
            yield con
        finally:
            con.close()

    offline = {2}
    seen = []

    def fake(cat, con, sid, created_before=None):
        seen.append((sid, created_before))
        if sid in offline:
            raise FileNotFoundError("the photo is offline")
        return _cands((1, 100, 6.0), (2, 300, 6.0))

    monkeypatch.setattr(service, "_candidates", fake)
    with factory() as con:
        assert service.history_pending(con)
    st = service.learn_from_history(None, factory)
    assert st["replayed"] == 1 and st["offline"] == 1 and seen == [(1, 98.0), (2, 198.0)]
    with factory() as con:
        assert service.history_pending(con)            # tried again next time
        assert {tuple(r) for r in con.execute("SELECT target_id, kept FROM retouch_feedback")} == {(1, 1), (2, 0)}
    offline.clear()
    st = service.learn_from_history(None, factory)
    assert st["replayed"] == 1 and st["already"] == 1
    with factory() as con:
        assert not service.history_pending(con)
