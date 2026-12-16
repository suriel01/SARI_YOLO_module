"""Per-camera zones and lines configured by the brain, in normalized image coordinates (0..1).

Polygons mark areas (entry and loitering rules), lines mark tripwires (crossing rules). A person
is placed at the bottom centre of their box (where the feet touch the ground). Pure module: no
I/O; invalid lists raise CommandError so the whole config message is rejected.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

from .commands import CommandError

Point = Tuple[float, float]

MAX_ZONES = 16
MAX_VERTICES = 32
DWELL_MIN_S = 1.0
DWELL_MAX_S = 3600.0
KINDS = {"polygon", "line"}
DIRECTIONS = {"any", "a_to_b", "b_to_a"}
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")  # always fullmatch: "$" would accept a trailing newline


@dataclass(frozen=True)
class Zone:
    zone_id: str
    kind: str  # polygon | line
    points: Tuple[Point, ...]
    dwell_s: Optional[float] = None  # polygons only: loitering threshold
    direction: str = "any"           # lines only
    enabled: bool = True


MIN_AREA = 1e-6  # normalized units; anything smaller can never contain a person


def _area(points) -> float:
    """Shoelace area of a polygon."""
    return abs(sum(points[i][0] * points[(i + 1) % len(points)][1] - points[(i + 1) % len(points)][0] * points[i][1]
                   for i in range(len(points)))) / 2


def _coordinate(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CommandError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        raise CommandError(f"{name} must be within 0..1")
    return number


def _points(raw, zone_id: str) -> Tuple[Point, ...]:
    if not isinstance(raw, list):
        raise CommandError(f"zone {zone_id}: points must be a list")
    points = []
    for i, p in enumerate(raw):
        if not isinstance(p, list) or len(p) != 2:
            raise CommandError(f"zone {zone_id}: point {i} must be [x, y]")
        points.append((_coordinate(p[0], f"zone {zone_id} x"), _coordinate(p[1], f"zone {zone_id} y")))
    return tuple(points)


def _zone(raw) -> Zone:
    if not isinstance(raw, dict):
        raise CommandError("each zone must be a JSON object")
    zone_id = raw.get("id")
    if not isinstance(zone_id, str) or not _ID.fullmatch(zone_id):
        raise CommandError("zone id must be a lowercase slug of 1-32 characters")
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise CommandError(f"zone {zone_id}: kind must be polygon or line")
    points = _points(raw.get("points"), zone_id)
    if kind == "polygon" and not 3 <= len(points) <= MAX_VERTICES:
        raise CommandError(f"zone {zone_id}: a polygon needs 3-{MAX_VERTICES} points")
    if kind == "line" and len(points) != 2:
        raise CommandError(f"zone {zone_id}: a line needs exactly 2 points")
    if kind == "line" and points[0] == points[1]:
        raise CommandError(f"zone {zone_id}: a line needs two different points")
    if kind == "polygon" and _area(points) < MIN_AREA:
        raise CommandError(f"zone {zone_id}: the polygon has no area")

    dwell = raw.get("dwell_s")
    if dwell is not None:
        if kind != "polygon":
            raise CommandError(f"zone {zone_id}: dwell_s applies to polygons only")
        if isinstance(dwell, bool) or not isinstance(dwell, (int, float)) or not math.isfinite(dwell) \
                or not DWELL_MIN_S <= dwell <= DWELL_MAX_S:
            raise CommandError(f"zone {zone_id}: dwell_s must be within {DWELL_MIN_S:g}-{DWELL_MAX_S:g} s")
        dwell = float(dwell)

    direction = raw.get("direction", "any")
    if not isinstance(direction, str) or direction not in DIRECTIONS or (kind != "line" and direction != "any"):
        raise CommandError(f"zone {zone_id}: direction must be one of {', '.join(sorted(DIRECTIONS))} (lines only)")

    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise CommandError(f"zone {zone_id}: enabled must be true or false")
    return Zone(zone_id, kind, points, dwell_s=dwell, direction=direction, enabled=enabled)


def parse_zones(raw) -> Tuple[Zone, ...]:
    """Validate the brain's zone list. Unknown keys inside a zone are ignored (forward compatible)."""
    if not isinstance(raw, list):
        raise CommandError("zones must be a list")
    if len(raw) > MAX_ZONES:
        raise CommandError(f"at most {MAX_ZONES} zones per camera")
    zones = tuple(_zone(z) for z in raw)
    ids = [z.zone_id for z in zones]
    if len(set(ids)) != len(ids):
        raise CommandError("zone ids must be unique")
    return zones


# --- geometry ---------------------------------------------------------------------------------------
def anchor_point(bbox: Tuple[int, int, int, int], width: int, height: int) -> Point:
    """Bottom centre of a box, normalized: where the person stands."""
    x1, _, x2, y2 = bbox
    return ((x1 + x2) / 2 / width, y2 / height)


def point_in_polygon(point: Point, polygon: Sequence[Point]) -> bool:
    """Ray casting; points exactly on an edge may fall either way."""
    x, y = point
    inside = False
    j = len(polygon) - 1
    for i in range(len(polygon)):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def line_side(point: Point, a: Point, b: Point) -> float:
    """Signed area: >0 on one side of a→b, <0 on the other, 0 on the line."""
    return (b[0] - a[0]) * (point[1] - a[1]) - (b[1] - a[1]) * (point[0] - a[0])
