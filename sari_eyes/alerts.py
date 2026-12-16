"""Alert payloads sent from the Eyes node to the brain.

The brain decides whether to sound the siren (spec 001): the node only reports evidence.
"""
from __future__ import annotations

import base64
import time
from typing import Optional

import cv2


def encode_snapshot(frame, max_width: int = 1280, quality: int = 80) -> Optional[str]:
    """JPEG-encode a frame (downscaled to max_width) as plain base64, or None on failure."""
    try:
        h, w = frame.shape[:2]
        if w > max_width:
            frame = cv2.resize(frame, (max_width, int(h * max_width / w)))
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    except Exception:
        return None
    return base64.b64encode(buf.tobytes()).decode("ascii") if ok else None


def build_alert_payload(
    *,
    node_id: str,
    camera_id: str,
    reason: str,
    duration: float,
    confidence: float,
    snapshot_b64: Optional[str],
    event_type: str = "intrusion",
    severity: str = "high",
    message: Optional[str] = None,
) -> dict:
    """One payload shape for REST and MQTT, carrying the snapshot exactly once."""
    duration = round(float(duration), 1)
    confidence = round(float(confidence), 2)
    return {
        "node_id": node_id,
        "module_name": node_id,
        "camara_id": camera_id,
        "event_type": event_type,
        "severity": severity,
        "reason": reason,
        "message": message or f"{event_type} ({reason}) for {duration}s at {int(confidence * 100)}% confidence",
        "confidence": confidence,
        "duration": duration,
        "timestamp": time.time(),
        "snapshot": snapshot_b64,
    }


def build_tamper_payload(*, node_id: str, camera_id: str, reason: str, snapshot_b64: Optional[str]) -> dict:
    """Camera tamper (RTSP loss, black, frozen or occluded frame) reported as its own event type."""
    return build_alert_payload(
        node_id=node_id,
        camera_id=camera_id,
        reason=reason,
        duration=0.0,
        confidence=1.0,
        snapshot_b64=snapshot_b64,
        event_type="tamper",
        message=f"Camera tamper detected on {camera_id}: {reason}",
    )


def build_rule_payload(*, node_id: str, camera_id: str, event, snapshot_b64: Optional[str]) -> dict:
    """A zone rule (entry, line crossing, loitering) reported as an intrusion with its zone context.

    ``event`` is a ``rules.RuleEvent``. The brain decides whether it sounds the siren.
    """
    dwell = round(float(event.dwell_s), 1) if event.dwell_s is not None else None
    payload = build_alert_payload(
        node_id=node_id, camera_id=camera_id, reason=event.rule, duration=dwell or 0.0,
        confidence=event.confidence, snapshot_b64=snapshot_b64,
        message=f"{event.rule} in zone {event.zone_id} (track {event.track_id})"
                + (f", {event.direction}" if event.direction else "")
                + (f", {dwell}s" if dwell is not None else ""),
    )
    payload.update(rule=event.rule, zone_id=event.zone_id, track_id=event.track_id, dwell_s=dwell,
                   direction=event.direction)
    return payload
