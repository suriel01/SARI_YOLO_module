"""Per-track rules over the brain's zones: zone entry, line crossing and loitering (dwell time).

Needs tracker ids: detections without ``track_id`` are ignored. The node only reports these events;
the brain decides whether the siren sounds. The caller suspends evaluation while the camera moves
(zones are drawn for one fixed view) and calls ``reset`` when it does.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .detector import Detection
from .zones import Zone, anchor_point, line_side, point_in_polygon

TRACK_TTL_S = 3.0     # forget a track not seen for this long
REARM_S = 30.0        # the same track, zone and rule fire at most once per this window
SIDE_EPSILON = 0.01   # normalized distance from a line that still counts as "on the line"


@dataclass(frozen=True)
class RuleEvent:
    rule: str  # zone_entry | line_crossing | loitering
    zone_id: str
    track_id: int
    confidence: float
    dwell_s: Optional[float] = None
    direction: Optional[str] = None  # a_to_b | b_to_a for line crossings


@dataclass
class _Track:
    last_seen: float
    side: Dict[str, int] = field(default_factory=dict)            # line id -> +1 / -1
    inside_since: Dict[str, float] = field(default_factory=dict)  # polygon id -> entry time


def _segment_side(point, a, b) -> Tuple[int, bool]:
    """(+1/-1/0 side of the line a→b, whether the point lies alongside the segment)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length == 0:
        return 0, False
    distance = line_side(point, a, b) / length
    t = ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / (length * length)
    side = 1 if distance > SIDE_EPSILON else -1 if distance < -SIDE_EPSILON else 0
    return side, 0.0 <= t <= 1.0


class RuleEngine:
    def __init__(self, track_ttl_s: float = TRACK_TTL_S, rearm_s: float = REARM_S) -> None:
        self.track_ttl_s = track_ttl_s
        self.rearm_s = rearm_s
        self._tracks: Dict[int, _Track] = {}
        # (track, zone, rule) -> last time it fired; kept for rearm_s even after the track is pruned,
        # so a person whose confidence dips below the threshold does not alert again on return.
        self._fired: Dict[Tuple[int, str, str], float] = {}

    def reset(self) -> None:
        self._tracks.clear()
        self._fired.clear()

    def _fire(self, track_id: int, zone_id: str, rule: str, now: float) -> bool:
        key = (track_id, zone_id, rule)
        last = self._fired.get(key)
        if last is not None and now - last < self.rearm_s:
            return False
        self._fired[key] = now
        return True

    def evaluate(self, detections: Sequence[Detection], zones: Sequence[Zone], width: int, height: int,
                 now: float) -> List[RuleEvent]:
        self._tracks = {tid: t for tid, t in self._tracks.items() if now - t.last_seen <= self.track_ttl_s}
        self._fired = {k: t for k, t in self._fired.items() if now - t < self.rearm_s}
        events: List[RuleEvent] = []
        for d in detections:
            if d.track_id is None:
                continue
            track = self._tracks.setdefault(d.track_id, _Track(last_seen=now))
            track.last_seen = now
            anchor = anchor_point(d.bbox, width, height)
            for zone in zones:
                if not zone.enabled:
                    continue
                if zone.kind == "polygon":
                    events += self._polygon(track, d, zone, anchor, now)
                elif zone.kind == "line":
                    events += self._line(track, d, zone, anchor, now)
        return events

    def _polygon(self, track: _Track, d: Detection, zone: Zone, anchor, now: float) -> List[RuleEvent]:
        if not point_in_polygon(anchor, zone.points):
            track.inside_since.pop(zone.zone_id, None)
            return []
        entered = zone.zone_id not in track.inside_since
        since = track.inside_since.setdefault(zone.zone_id, now)
        if zone.dwell_s is None:
            if entered and self._fire(d.track_id, zone.zone_id, "zone_entry", now):
                return [RuleEvent("zone_entry", zone.zone_id, d.track_id, d.confidence)]
            return []
        dwell = now - since
        if dwell >= zone.dwell_s and self._fire(d.track_id, zone.zone_id, "loitering", now):
            return [RuleEvent("loitering", zone.zone_id, d.track_id, d.confidence, dwell_s=round(dwell, 1))]
        return []

    def _line(self, track: _Track, d: Detection, zone: Zone, anchor, now: float) -> List[RuleEvent]:
        side, alongside = _segment_side(anchor, *zone.points)
        if side == 0:
            return []  # on the line: keep the last known side (no jitter crossings)
        previous = track.side.get(zone.zone_id)
        track.side[zone.zone_id] = side
        if previous is None or previous == side or not alongside:
            return []
        direction = "a_to_b" if previous > 0 else "b_to_a"
        if zone.direction not in ("any", direction) or not self._fire(d.track_id, zone.zone_id, f"line_crossing:{direction}", now):
            return []
        return [RuleEvent("line_crossing", zone.zone_id, d.track_id, d.confidence, direction=direction)]
