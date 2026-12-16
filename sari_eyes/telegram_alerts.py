"""Alerts sent straight to Telegram by the node itself (ALERT_ROUTE=telegram or both).

The transport plugs into AlertDispatcher, so alerts persist on disk and are retried while Telegram is
unreachable. To avoid flooding the chat, at most one alert per event type is sent every
``min_interval_s``; the ones in between are dropped (logged) instead of retried.
"""
from __future__ import annotations

import base64
import binascii
import logging
import time
from typing import Callable, Dict, Optional

logger = logging.getLogger(__name__)

RULE_NAMES = {"zone_entry": "entrada a zona", "line_crossing": "cruce de línea", "loitering": "merodeo"}


def caption(node_id: str, payload: dict) -> str:
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(payload.get("timestamp") or time.time()))
    if payload.get("event_type") == "tamper":
        return f"⚠️ SARI · {node_id}\nCámara sin señal o manipulada: {payload.get('reason', '-')}\n{when}"
    confidence = int(round(float(payload.get("confidence") or 0) * 100))
    if payload.get("rule"):
        what = f"{RULE_NAMES.get(payload['rule'], payload['rule'])} en zona {payload.get('zone_id', '-')}"
    else:
        what = f"persona detectada durante {payload.get('duration', 0)} s"
    return f"🚨 SARI · {node_id}\n{what} · {confidence} %\n{when}"


def _jpeg(payload: dict) -> Optional[bytes]:
    snapshot = payload.get("snapshot")
    if not snapshot:
        return None
    try:
        return base64.b64decode(snapshot, validate=True)
    except (binascii.Error, ValueError):
        return None


class TelegramAlertTransport:
    """Callable(payload) -> bool for AlertDispatcher: True once Telegram accepted it (or it was rate-limited)."""

    def __init__(self, node_id: str, *, photo: Callable[[bytes, str], bool], text: Callable[[str], bool],
                 min_interval_s: float = 60.0, clock: Callable[[], float] = time.time) -> None:
        self.node_id = node_id
        self.photo = photo
        self.text = text
        self.min_interval_s = min_interval_s
        self.clock = clock
        self._last_sent: Dict[str, float] = {}

    def __call__(self, payload: dict) -> bool:
        kind = str(payload.get("event_type") or "alert")
        now = self.clock()
        last = self._last_sent.get(kind)
        if last is not None and now - last < self.min_interval_s:
            logger.info("Telegram %s alert skipped: one was sent %.0fs ago", kind, now - last)
            return True
        message = caption(self.node_id, payload)
        jpeg = _jpeg(payload)
        sent = self.photo(jpeg, message) if jpeg is not None else self.text(message)
        if sent:
            self._last_sent[kind] = now
        return bool(sent)
