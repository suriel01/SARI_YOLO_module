"""Zone entry, line crossing and loitering per track (S4), in normalized image coordinates."""
from sari_eyes.detector import Detection
from sari_eyes.rules import RuleEngine
from sari_eyes.zones import Zone

W, H = 1000, 1000
AREA = Zone("door", "polygon", ((0.2, 0.2), (0.8, 0.2), (0.8, 0.8), (0.2, 0.8)))
LOITER = Zone("yard", "polygon", ((0.2, 0.2), (0.8, 0.2), (0.8, 0.8), (0.2, 0.8)), dwell_s=10.0)
LINE = Zone("fence", "line", ((0.0, 0.5), (1.0, 0.5)), direction="any")


def person(x, y, track_id=1, conf=0.9):
    """A box whose bottom centre (the anchor) is at normalized (x, y)."""
    px, py = int(x * W), int(y * H)
    return Detection(conf, (px - 20, py - 100, px + 20, py), track_id=track_id)


def run(engine, zones, steps):
    out = []
    for t, dets in steps:
        out += engine.evaluate(dets, zones, W, H, now=float(t))
    return out


def test_entry_fires_once_per_stay_and_rearms_after_the_cooldown():
    e = RuleEngine(rearm_s=30.0)
    events = run(e, [AREA], [(0, [person(0.1, 0.5)]), (1, [person(0.5, 0.5)]), (2, [person(0.5, 0.6)])])
    assert [(ev.rule, ev.zone_id, ev.track_id) for ev in events] == [("zone_entry", "door", 1)]
    assert events[0].confidence == 0.9
    # leaves and comes back quickly: no repeat; after the cooldown: fires again
    assert run(e, [AREA], [(3, [person(0.1, 0.5)]), (4, [person(0.5, 0.5)])]) == []
    assert [ev.rule for ev in run(e, [AREA], [(40, [person(0.1, 0.5)]), (41, [person(0.5, 0.5)])])] == ["zone_entry"]


def test_appearing_inside_counts_as_entry():
    assert [ev.rule for ev in run(RuleEngine(), [AREA], [(0, [person(0.5, 0.5)])])] == ["zone_entry"]


def test_loitering_fires_after_dwell_and_resets_when_the_person_leaves():
    e = RuleEngine()
    steps = [(t, [person(0.5, 0.5)]) for t in range(0, 10)]
    assert run(e, [LOITER], steps) == []  # 9 s inside: not yet, and no entry event on a dwell zone
    events = run(e, [LOITER], [(10, [person(0.5, 0.5)])])
    assert [(ev.rule, ev.dwell_s) for ev in events] == [("loitering", 10.0)]
    e2 = RuleEngine()
    run(e2, [LOITER], [(0, [person(0.5, 0.5)]), (6, [person(0.1, 0.5)])])  # left after 6 s
    assert run(e2, [LOITER], [(7, [person(0.5, 0.5)]), (12, [person(0.5, 0.5)])]) == []  # counting restarted


def test_line_crossing_reports_the_direction():
    events = run(RuleEngine(), [LINE], [(0, [person(0.5, 0.3)]), (1, [person(0.5, 0.7)]), (2, [person(0.5, 0.3)])])
    assert [(ev.rule, ev.direction) for ev in events] == [("line_crossing", "b_to_a"), ("line_crossing", "a_to_b")]


def test_line_with_a_direction_ignores_the_other_way():
    one_way = Zone("fence", "line", LINE.points, direction="a_to_b")
    events = run(RuleEngine(), [one_way], [(0, [person(0.5, 0.3)]), (1, [person(0.5, 0.7)]),
                                           (2, [person(0.5, 0.3)])])
    assert [ev.direction for ev in events] == ["a_to_b"]


def test_jitter_on_the_line_is_not_a_crossing():
    steps = [(t, [person(0.5, 0.495 if t % 2 else 0.505)]) for t in range(6)]
    assert run(RuleEngine(), [LINE], [(0, [person(0.5, 0.3)])] + steps) == []


def test_crossing_beyond_the_end_of_a_segment_is_ignored():
    short = Zone("gate", "line", ((0.4, 0.5), (0.6, 0.5)))
    assert run(RuleEngine(), [short], [(0, [person(0.9, 0.3)]), (1, [person(0.9, 0.7)])]) == []


def test_detections_without_a_track_id_are_ignored():
    assert run(RuleEngine(), [AREA], [(0, [person(0.5, 0.5, track_id=None)])]) == []


def test_reset_forgets_every_track():
    e = RuleEngine()
    run(e, [LINE], [(0, [person(0.5, 0.3)])])
    e.reset()
    assert run(e, [LINE], [(1, [person(0.5, 0.7)])]) == []  # no remembered side: not a crossing


# --- verifier blockers ----------------------------------------------------------------------------
def test_rearm_survives_short_gaps_in_confident_detections():
    e = RuleEngine(track_ttl_s=3.0, rearm_s=30.0)
    events = []
    for cycle in range(4):  # seen, then hidden (below threshold) for 3.5 s, then seen again
        t0 = cycle * 4.0
        events += e.evaluate([person(0.5, 0.5)], [AREA], W, H, now=t0)
        events += e.evaluate([], [AREA], W, H, now=t0 + 3.5)
    assert [ev.rule for ev in events] == ["zone_entry"]


def test_opposite_crossings_are_rearmed_per_direction():
    events = run(RuleEngine(), [LINE], [(0, [person(0.5, 0.7)]), (1, [person(0.5, 0.3)]), (2, [person(0.5, 0.7)]),
                                        (3, [person(0.5, 0.3)])])
    assert [ev.direction for ev in events] == ["a_to_b", "b_to_a"]  # a second a_to_b within 30 s is suppressed
