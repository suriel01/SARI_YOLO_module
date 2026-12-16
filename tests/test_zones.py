"""Per-camera zones and lines sent by the brain (S3): validation and geometry, normalized 0..1 coordinates."""
import math

import pytest

from sari_eyes.commands import CommandError
from sari_eyes.zones import (MAX_ZONES, MAX_VERTICES, Zone, anchor_point, line_side, parse_zones,
                             point_in_polygon)

SQUARE = [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]]


def poly(zone_id="door", **kw):
    return {"id": zone_id, "kind": "polygon", "points": SQUARE, **kw}


def test_parse_valid_polygon_and_line():
    zones = parse_zones([poly(dwell_s=10), {"id": "fence", "kind": "line", "points": [[0, 0.5], [1, 0.5]],
                                            "direction": "a_to_b"}])
    assert zones[0] == Zone("door", "polygon", tuple(map(tuple, SQUARE)), dwell_s=10.0)
    assert zones[1].kind == "line" and zones[1].direction == "a_to_b" and zones[1].dwell_s is None
    assert all(z.enabled for z in zones)


def test_empty_list_clears_zones():
    assert parse_zones([]) == ()


def test_unknown_keys_inside_a_zone_are_ignored():
    assert parse_zones([poly(alarm_zone="entry", label="Front door")])[0].zone_id == "door"


@pytest.mark.parametrize("bad", [
    "not a list",
    [poly(), poly()],                                              # duplicate id
    [poly(zone_id="Bad Id!")],                                     # id must be a slug
    [poly(zone_id="")],
    [poly(zone_id="x" * 33)],
    [{"id": "a", "kind": "circle", "points": SQUARE}],
    [{"id": "a", "kind": "polygon", "points": SQUARE[:2]}],        # fewer than 3 vertices
    [{"id": "a", "kind": "polygon", "points": [[0.1, 0.1]] * (MAX_VERTICES + 1)}],
    [{"id": "a", "kind": "line", "points": SQUARE[:3]}],           # a line has exactly 2 points
    [{"id": "a", "kind": "polygon", "points": [[0.1, 0.1], [1.2, 0.1], [0.5, 0.5]]}],  # outside 0..1
    [{"id": "a", "kind": "polygon", "points": [[0.1, 0.1], [math.nan, 0.1], [0.5, 0.5]]}],
    [{"id": "a", "kind": "polygon", "points": [[0.1, 0.1], [True, 0.1], [0.5, 0.5]]}],
    [{"id": "a", "kind": "polygon", "points": [[0.1], [0.2, 0.1], [0.5, 0.5]]}],
    [poly(dwell_s=0)], [poly(dwell_s=3601)], [poly(dwell_s="10")],
    [{"id": "a", "kind": "line", "points": [[0, 0.5], [1, 0.5]], "direction": "sideways"}],
    [{"id": "a", "kind": "line", "points": [[0, 0.5], [1, 0.5]], "dwell_s": 5}],  # dwell is for areas
    [poly(enabled="yes")],
    [poly(zone_id=f"z{i}") for i in range(MAX_ZONES + 1)],
])
def test_invalid_zone_lists_are_rejected_whole(bad):
    with pytest.raises(CommandError):
        parse_zones(bad)


def test_point_in_polygon():
    square = tuple(map(tuple, SQUARE))
    assert point_in_polygon((0.5, 0.5), square)
    assert not point_in_polygon((0.1, 0.5), square)
    assert not point_in_polygon((0.9, 0.9), square)


def test_line_side_sign_flips_across_the_line():
    a, b = (0.0, 0.5), (1.0, 0.5)
    assert line_side((0.5, 0.4), a, b) * line_side((0.5, 0.6), a, b) < 0
    assert line_side((0.5, 0.5), a, b) == 0


def test_anchor_is_the_bottom_centre_of_the_box_normalized():
    assert anchor_point((100, 50, 300, 250), width=400, height=500) == (0.5, 0.5)


@pytest.mark.parametrize("bad", [
    [{"id": "a", "kind": "line", "points": [[0.5, 0.5], [0.5, 0.5]]}],                    # zero length
    [{"id": "a", "kind": "polygon", "points": [[0.1, 0.1], [0.5, 0.5], [0.9, 0.9]]}],      # zero area
])
def test_degenerate_shapes_are_rejected(bad):
    with pytest.raises(CommandError):
        parse_zones(bad)


@pytest.mark.parametrize("bad", [
    [{"id": "door\n", "kind": "line", "points": [[0, 0], [1, 1]]}],              # "$" matched before a newline
    [{"id": "a", "kind": ["line"], "points": [[0, 0], [1, 1]]}],                 # unhashable kind
    [{"id": "a", "kind": "line", "points": [[0, 0], [1, 1]], "direction": {}}],  # unhashable direction
])
def test_odd_ids_and_unhashable_values_are_config_errors(bad):
    with pytest.raises(CommandError):
        parse_zones(bad)
