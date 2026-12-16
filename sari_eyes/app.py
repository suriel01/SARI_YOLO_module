"""SARI Eyes node: wires capture, detection, PTZ tracking, alerts, commands and the stream.

Threads: RTSP reader, MQTT command listener, alert dispatcher, MJPEG server and PTZ senders.
None of them blocks the inference loop; shared state lives in NodeState and FrameBuffer.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Optional

import cv2
import numpy as np

from . import commands
from .alert_queue import AlertDispatcher, DiskAlertQueue
from .alerts import build_alert_payload, build_rule_payload, build_tamper_payload, encode_snapshot
from .capture import ThreadedVideoCapture, restore_aspect, waiting_frame
from .config import ConfigError, Settings, load_settings
from .detector import PersonDetector, load_model, pick_target
from .intrusion import IntrusionTimer
from .ptz import HikvisionPTZ, ManualPtz, tracking_speed
from .rules import RuleEngine
from .state import NodeState
from .stream import FrameBuffer, start_stream_server
from .tamper import TamperDetector
from .telegram import send_message, send_photo
from .telegram_alerts import TelegramAlertTransport
from .transport import mqtt as mqtt_transport
from .transport import rest as rest_transport

logger = logging.getLogger("sari_eyes")

CAMERA_ID = "PTZ_1"
PTZ_COOLDOWN_S = 0.04
PREVIEW_WIDTH = 1280
# /health reports the camera as down when no frame was processed for this long.
CAMERA_STALE_S = 10.0
# Zones are drawn for one fixed view: rules pause while the camera moves and this long after it stops.
ZONE_SETTLE_S = 2.0


def handle_command(topic: str, raw: bytes, topics: mqtt_transport.Topics, state: NodeState,
                   ptz: HikvisionPTZ, manual: ManualPtz, *, retained: bool = False,
                   auto_tracking_allowed: bool = False, ptz_enabled: bool = True) -> bool:
    """Validate and apply one MQTT command. Returns True when something was applied.

    Auto-tracking moves the camera, so it is only enabled by a live (non-retained) command and only
    when the node allows it (PTZ_AUTO_TRACKING_ALLOWED). Disabling is always accepted.
    """
    if not ptz_enabled and topic == topics.ptz:
        logger.warning("PTZ command on %s ignored: this camera has no PTZ (CAMERA_PTZ=false)", topic)
        return False
    try:
        payload = commands.decode(
            raw, max_bytes=commands.CONFIG_MAX_PAYLOAD_BYTES if topic == topics.config else commands.MAX_PAYLOAD_BYTES)
        if topic == topics.ptz:
            cmd = commands.parse_ptz(payload)
            logger.info("Manual PTZ command: %s", cmd)
            manual.execute(cmd)
            return True
        if topic == topics.tracking:
            changes = {"tracking": commands.parse_tracking(payload)}
        elif topic == topics.config:
            changes = commands.parse_config(payload)
        else:
            return False
    except commands.CommandError as exc:
        logger.warning("Command rejected on %s: %s", topic, exc)
        return False
    except Exception:
        logger.exception("Command on %s failed", topic)
        return False

    if topic == topics.config and "active" in payload:
        logger.warning("Config key 'active' on %s ignored: only ptz_tracking controls auto-tracking", topic)
    if changes.get("tracking") is True:
        if not ptz_enabled:
            logger.warning("Auto-tracking enable on %s ignored: this camera has no PTZ (CAMERA_PTZ=false)", topic)
        elif not auto_tracking_allowed:
            logger.warning("Auto-tracking enable on %s ignored: PTZ_AUTO_TRACKING_ALLOWED is false", topic)
        elif retained:
            logger.warning("Auto-tracking enable on %s ignored: retained messages never move the camera", topic)
        if not ptz_enabled or not auto_tracking_allowed or retained:
            changes.pop("tracking")
            if not changes:
                return False  # the only request was refused

    if "zones" in changes:
        state.set_zones(changes["zones"], changes.get("config_version"))
        logger.info("Zone config applied: %d zone(s), version %s", len(changes["zones"]), changes.get("config_version"))
    if "yolo_confidence" in changes:
        state.set_confidence(changes["yolo_confidence"])
        logger.info("Confidence threshold set to %.2f", changes["yolo_confidence"])
    if "tracking" in changes:
        state.set_tracking(changes["tracking"])
        logger.info("Auto-tracking %s", "enabled" if changes["tracking"] else "paused")
        if not changes["tracking"]:
            ptz.stop()
    return True


def start_stream_safely(settings: Settings, buffer: FrameBuffer, health=None):
    """The node keeps detecting and alerting even when the stream port cannot be bound."""
    try:
        return start_stream_server(buffer, token=settings.stream_token, bind=settings.stream_bind,
                                   port=settings.stream_port, placeholder=lambda: waiting_frame("STARTING STREAM..."),
                                   health=health)
    except OSError as exc:
        logger.error("Stream server could not start on %s:%s (%s); continuing without video",
                     settings.stream_bind, settings.stream_port, exc)
        return None


class FanOutDispatcher:
    """Submits every alert to several independent dispatchers (each with its own queue and retries)."""

    def __init__(self, dispatchers) -> None:
        self.dispatchers = list(dispatchers)

    def submit(self, payload: dict) -> None:
        for dispatcher in self.dispatchers:
            dispatcher.submit(dict(payload))

    def start(self) -> "FanOutDispatcher":
        for dispatcher in self.dispatchers:
            dispatcher.start()
        return self

    def stop(self) -> None:
        for dispatcher in self.dispatchers:
            dispatcher.stop()


def _telegram_dispatcher(settings: Settings, directory: str, chat_id: str) -> AlertDispatcher:
    transport = TelegramAlertTransport(
        settings.node_id,
        photo=lambda jpeg, text: send_photo(jpeg, text, token=settings.telegram_token, chat_id=chat_id),
        text=lambda text: send_message(text, token=settings.telegram_token, chat_id=chat_id),
        min_interval_s=settings.telegram_min_interval_s,
    )
    return AlertDispatcher(DiskAlertQueue(directory), deliver=[transport], telegram=None, node_id=settings.node_id)


def _telegram_dispatchers(settings: Settings, base: str) -> list:
    """One queue per chat, so a chat that fails is retried alone (the first chat keeps the original folder)."""
    chats = settings.telegram_chat_ids or (settings.telegram_chat_id,)
    return [_telegram_dispatcher(settings, os.path.join(base, "telegram" if i == 0 else f"telegram_{chat}"), chat)
            for i, chat in enumerate(chats)]


def _send_text_to_all(settings: Settings, text: str) -> bool:
    chats = settings.telegram_chat_ids or (settings.telegram_chat_id,)
    results = [send_message(text, token=settings.telegram_token, chat_id=chat) for chat in chats]
    return any(results)


def build_dispatcher(settings: Settings):
    """ALERT_ROUTE: brain (default), telegram (no brain at all) or both (each with its own queue)."""
    base = os.environ.get("ALERT_QUEUE_DIR", "alert_queue")
    if settings.alert_route == "telegram":
        telegram = _telegram_dispatchers(settings, base)
        return telegram[0] if len(telegram) == 1 else FanOutDispatcher(telegram)
    brain = _brain_dispatcher(settings, base if settings.alert_route == "brain" else os.path.join(base, "brain"),
                              text_fallback=settings.alert_route == "brain")
    if settings.alert_route == "both":
        return FanOutDispatcher([brain, *_telegram_dispatchers(settings, base)])
    return brain


def _brain_dispatcher(settings: Settings, directory: str, text_fallback: bool) -> AlertDispatcher:
    return AlertDispatcher(
        DiskAlertQueue(directory),
        deliver=[
            lambda p: rest_transport.post_alert(settings, p),
            lambda p: mqtt_transport.publish_alert(settings, p),
        ],
        # With "both" the photo already went to Telegram, so no extra text when the brain is down.
        telegram=(lambda text: _send_text_to_all(settings, text))
        if text_fallback else None,
        node_id=settings.node_id,
    )


class NoPtz:
    """A fixed camera (CAMERA_PTZ=false): nothing ever moves."""

    def move(self, *args, **kwargs) -> bool:
        return False

    def stop(self) -> bool:
        return False


class EyesNode:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.state = NodeState(tracking=False, confidence=settings.confidence_threshold)
        self.frames = FrameBuffer()
        self.dispatcher = build_dispatcher(settings)
        self.tamper = TamperDetector()
        self.intrusion = IntrusionTimer()
        self.rules = RuleEngine()
        self._rule_zones: tuple = ()
        self._warned_no_tracker = False
        self._last_motion = float("-inf")
        self._settle_epoch = self.state.motion_epoch
        self.ptz = (HikvisionPTZ(settings.camera_ip, settings.camera_user, settings.camera_password,
                                 channel=settings.camera_channel, state=self.state)
                    if settings.camera_ptz else NoPtz())
        self.manual = ManualPtz(self.ptz)
        self.topics = mqtt_transport.Topics(settings.node_id)
        self._moving = False
        self._last_ptz = 0.0
        self._locked_id = None
        self._seen_motion = self.state.motion_epoch
        self._seen_reopens = None
        self._started_at = time.time()
        self._last_frame_at: Optional[float] = None
        self._fps: Optional[float] = None
        self._detections: Optional[int] = None
        self._detector_ok: Optional[bool] = None

    # --- health (served on /health for the Telegram command bot) ---
    def observe_frame(self, at: float) -> None:
        self._last_frame_at = at

    def set_detector_ready(self, ready: bool) -> None:
        self._detector_ok = bool(ready)

    def observe_rate(self, fps: float, detections: int) -> None:
        self._fps, self._detections = round(float(fps), 1), int(detections)

    def health(self, now: Optional[float] = None) -> dict:
        """Only measured values; anything not observed yet is None."""
        now = time.time() if now is None else now
        age = None if self._last_frame_at is None else round(max(0.0, now - self._last_frame_at), 1)
        return {
            "node_id": self.settings.node_id,
            "name": self.settings.node_name or self.settings.node_id,
            "alert_route": self.settings.alert_route,
            "camera_ok": age is not None and age <= CAMERA_STALE_S,  # a frame was analyzed and published
            "detector_ok": self._detector_ok,
            "frame_age_s": age,
            "fps": self._fps,
            "detections": self._detections,
            "uptime_s": int(max(0.0, now - self._started_at)),
        }

    # --- alerts ---
    def _alert_intrusion(self, duration: float, confidence: float, frame) -> None:
        logger.warning("Intrusion: person present for %.1fs; queueing alert", duration)
        self.dispatcher.submit(build_alert_payload(
            node_id=self.settings.node_id, camera_id=CAMERA_ID, reason="persona_mas_de_5s",
            duration=duration, confidence=confidence, snapshot_b64=encode_snapshot(frame)))

    def _alert_rule(self, event, frame) -> None:
        logger.warning("Zone rule %s in %s (track %s); queueing alert", event.rule, event.zone_id, event.track_id)
        self.dispatcher.submit(build_rule_payload(
            node_id=self.settings.node_id, camera_id=CAMERA_ID, event=event, snapshot_b64=encode_snapshot(frame)))

    def _active_zones(self) -> tuple:
        """Enabled zones, or () when rules cannot run. Any change of the zone set restarts every rule."""
        zones = tuple(z for z in self.state.zone_config()[0] if z.enabled)
        if zones and self.settings.tracker is None:
            if not self._warned_no_tracker:
                logger.warning("Zones are configured but TRACKER=off: zone rules need tracker ids; "
                               "keeping the whole-frame 5 s rule")
                self._warned_no_tracker = True
            zones = ()
        if zones != self._rule_zones:
            self.rules.reset()       # a redrawn zone must not turn a standing person into a crossing
            self.intrusion.reset()   # the whole-frame count restarts when it takes over again
            self._rule_zones = zones
        return zones

    def _camera_settled(self, now: float) -> bool:
        """False while the camera moves and for ZONE_SETTLE_S after it stopped."""
        epoch = self.state.motion_epoch
        if self.state.is_moving or epoch != self._settle_epoch:
            self._last_motion, self._settle_epoch = now, epoch
        return now - self._last_motion >= ZONE_SETTLE_S

    def _apply_zones(self, zones, detections, annotated, frame, w: int, h: int, now: float) -> None:
        settled = self._camera_settled(now)
        color = (0, 200, 255) if settled else (128, 128, 128)
        for zone in zones:
            pts = np.array([(int(x * w), int(y * h)) for x, y in zone.points], dtype=np.int32)
            cv2.polylines(annotated, [pts], zone.kind == "polygon", color, 2)
        if not settled:
            self.rules.reset()
            cv2.putText(annotated, "ZONES PAUSED (camera moving)", (20, h - 20), cv2.FONT_HERSHEY_SIMPLEX,
                        0.7, color, 2)
            return
        for event in self.rules.evaluate(detections, zones, w, h, now):
            self._alert_rule(event, frame)

    def _alert_tamper(self, reason: str, frame=None) -> None:
        logger.warning("Camera tamper detected: %s", reason)
        self.dispatcher.submit(build_tamper_payload(
            node_id=self.settings.node_id, camera_id=CAMERA_ID, reason=reason,
            snapshot_b64=encode_snapshot(frame) if frame is not None else None))

    # --- tracking ---
    def _stop_if_moving(self) -> None:
        if self._moving:
            self.ptz.stop()
            self._moving = False

    def _track(self, target, cx: int, cy: int, now: float) -> None:
        if target is None or not self.settings.ptz_auto_tracking_allowed or not self.state.tracking_enabled:
            self._stop_if_moving()
            return
        pan, tilt = tracking_speed(*target.center, cx, cy)
        if pan == 0 and tilt == 0:
            self._stop_if_moving()
            return
        if not self._moving or now - self._last_ptz >= PTZ_COOLDOWN_S:
            self.ptz.move(pan, tilt)
            self._last_ptz, self._moving = now, True

    def sync_tracker(self, detector, reopens: Optional[int] = None) -> None:
        """Reset the tracker when the picture stopped continuing: the camera moved or the stream reopened."""
        motion = self.state.motion_epoch
        stale = motion != self._seen_motion
        if reopens is not None:
            stale = stale or (self._seen_reopens is not None and reopens != self._seen_reopens)
            self._seen_reopens = reopens
        self._seen_motion = motion
        if stale:
            self.rules.reset()  # track ids restart after a tracker reset: old per-track state is wrong
            self._locked_id = None
            if detector is not None and hasattr(detector, "reset"):
                try:
                    detector.reset()
                except Exception:
                    logger.exception("Tracker reset failed")

    # --- per frame ---
    def process(self, frame, detector: Optional[PersonDetector], now: Optional[float] = None) -> int:
        now = time.time() if now is None else now
        reason = self.tamper.analyze(frame, now)
        if reason:
            self._alert_tamper(reason, frame)

        h, w = frame.shape[:2]
        cx, cy = w // 2, h // 2
        annotated = frame.copy()
        cv2.drawMarker(annotated, (cx, cy), (0, 255, 255), cv2.MARKER_CROSS, 20, 2)

        detections = []
        self.sync_tracker(detector)
        if detector is not None:
            try:
                detections = detector.detect(frame, self.state.confidence_threshold)
            except Exception:
                logger.exception("Inference failed")
        zones = self._active_zones()
        alerting = not zones and self.intrusion.is_alerting(now)
        for d in detections:
            color = (0, 0, 255) if alerting else (0, 255, 0)
            x1, y1, x2, y2 = d.bbox
            cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)
            cv2.putText(annotated, f"Person {int(d.confidence * 100)}%", (x1, max(20, y1 - 10)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
        if alerting and detections:
            cv2.putText(annotated, "!!! INTRUSION !!!", (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 255), 3)

        target = pick_target(detections, cx, cy, locked_id=self._locked_id)
        self._locked_id = target.track_id if target is not None else None
        self._track(target, cx, cy, now)
        if zones:  # zone rules replace the whole-frame presence rule
            self._apply_zones(zones, detections, annotated, annotated, w, h, now)
        else:
            duration = self.intrusion.update(target is not None, now)
            if duration is not None:
                self._alert_intrusion(duration, target.confidence, annotated)

        preview = cv2.resize(annotated, (PREVIEW_WIDTH, int(h * PREVIEW_WIDTH / w))) if w > PREVIEW_WIDTH else annotated
        ok, jpeg = cv2.imencode(".jpg", preview, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
        if ok:
            self.frames.set(jpeg.tobytes())
            self.observe_frame(now)
        return len(detections)

    def safe_process(self, frame, detector: Optional[PersonDetector]) -> int:
        """One bad frame (encode, annotation, alert build) must never stop the node."""
        try:
            return self.process(frame, detector)
        except Exception:
            logger.exception("Frame processing failed; continuing with the next frame")
            return 0

    def prepare_frame(self, frame):
        """Every captured frame is shown, analyzed and zoned with the camera's real proportions."""
        return restore_aspect(frame, self.settings.camera_aspect)

    def start_commands(self) -> None:
        """MQTT commands (zones, confidence, PTZ) come from the brain; a Telegram-only node has none."""
        if self.settings.alert_route == "telegram":
            logger.info("ALERT_ROUTE=telegram: running without the brain (no MQTT commands)")
            return
        mqtt_transport.CommandListener(
            self.settings,
            lambda topic, raw, retained=False: handle_command(
                topic, raw, self.topics, self.state, self.ptz, self.manual, retained=retained,
                auto_tracking_allowed=self.settings.ptz_auto_tracking_allowed,
                ptz_enabled=self.settings.camera_ptz),
        ).start()

    def run(self) -> None:
        self.frames.set(waiting_frame("CONNECTING TO CAMERA..."))
        self.start_commands()
        start_stream_safely(self.settings, self.frames, health=self.health)
        self.dispatcher.start()

        model = load_model(os.environ.get("MODEL_CACHE_DIR", "model_cache"))
        detector = PersonDetector(model, tracker=self.settings.tracker) if model is not None else None
        self.set_detector_ready(detector is not None)
        capture = ThreadedVideoCapture(self.settings.rtsp_url).start()

        frames, started, last_count = 0, time.time(), 0
        try:
            while True:
                ok, frame = capture.read()
                if not ok:
                    reason = self.tamper.check_stream(time.time(), capture.last_frame_at())
                    if reason:
                        self._alert_tamper(reason)
                    time.sleep(0.005)
                    continue
                self.sync_tracker(detector, reopens=capture.reopens)
                last_count = self.safe_process(self.prepare_frame(frame), detector)
                frames += 1
                elapsed = time.time() - started
                if elapsed >= 5.0:
                    self.observe_rate(frames / elapsed, last_count)
                    logger.info("Processing %.1f FPS | detections %d", frames / elapsed, last_count)
                    frames, started = 0, time.time()
        except KeyboardInterrupt:
            logger.info("Interrupted")
        finally:
            self.ptz.stop()
            capture.stop()
            self.dispatcher.stop()


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    try:
        settings = load_settings()
    except ConfigError as exc:
        raise SystemExit(f"Configuration error: {exc}") from None
    logger.info("SARI Eyes node %s starting", settings.node_id)
    EyesNode(settings).run()
