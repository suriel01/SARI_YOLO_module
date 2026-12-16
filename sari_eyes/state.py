"""Mutable node state shared by the inference loop, the MQTT command thread and PTZ control."""
from __future__ import annotations

import threading
from typing import Optional, Tuple


class NodeState:
    def __init__(self, tracking: bool = False, confidence: float = 0.70) -> None:
        self._lock = threading.Lock()
        self._tracking = tracking
        self._confidence = confidence
        self._pan = 0
        self._tilt = 0
        self._zoom = 0
        self._motion_epoch = 0  # +1 each time the camera starts moving (pan, tilt or zoom)
        self._zones: tuple = ()
        self._config_version: Optional[int] = None

    @property
    def tracking_enabled(self) -> bool:
        with self._lock:
            return self._tracking

    def set_tracking(self, enabled: bool) -> None:
        with self._lock:
            self._tracking = bool(enabled)

    @property
    def confidence_threshold(self) -> float:
        with self._lock:
            return self._confidence

    def set_confidence(self, value: float) -> None:
        with self._lock:
            self._confidence = float(value)

    def set_ptz(self, pan: int, tilt: int, zoom: int = 0) -> None:
        with self._lock:
            was_still = self._pan == 0 and self._tilt == 0 and self._zoom == 0
            if was_still and (pan or tilt or zoom):
                self._motion_epoch += 1
            self._pan, self._tilt, self._zoom = pan, tilt, zoom

    @property
    def is_moving(self) -> bool:
        with self._lock:
            return bool(self._pan or self._tilt or self._zoom)

    @property
    def motion_epoch(self) -> int:
        with self._lock:
            return self._motion_epoch

    def ptz(self) -> Tuple[int, int]:
        with self._lock:
            return self._pan, self._tilt

    def set_zones(self, zones: tuple, version: Optional[int] = None) -> None:
        """Replace the whole zone set at once, so readers never see half of an update."""
        with self._lock:
            self._zones = tuple(zones)
            if version is not None:
                self._config_version = version

    def zone_config(self) -> Tuple[tuple, Optional[int]]:
        with self._lock:
            return self._zones, self._config_version

    def snapshot(self) -> dict:
        with self._lock:
            return {"auto_tracking": self._tracking, "confidence_threshold": self._confidence,
                    "pan": self._pan, "tilt": self._tilt}
