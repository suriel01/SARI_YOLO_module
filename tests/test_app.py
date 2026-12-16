"""Command handling and startup wiring of the node (no camera, no broker)."""
import json
import logging
from unittest import mock

import pytest

from sari_eyes import app
from sari_eyes.detector import Detection
from sari_eyes.state import NodeState
from sari_eyes.zones import parse_zones
from sari_eyes.transport.mqtt import Topics

T = Topics("Jetson-PTZ_1")


@pytest.fixture
def ctx():
    return SimpleCtx()


class SimpleCtx:
    def __init__(self):
        self.state = NodeState(tracking=True, confidence=0.7)
        self.ptz = mock.Mock()
        self.manual = mock.Mock()


def handle(ctx, topic, payload):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return app.handle_command(topic, raw, T, ctx.state, ctx.ptz, ctx.manual)


def test_config_updates_confidence_inside_band(ctx):
    assert handle(ctx, T.config, {"yolo_confidence": 0.5}) is True
    assert ctx.state.confidence_threshold == 0.5


def test_out_of_band_confidence_is_rejected_and_state_unchanged(ctx, caplog):
    with caplog.at_level(logging.WARNING):
        assert handle(ctx, T.config, {"yolo_confidence": 0.1}) is False
    assert ctx.state.confidence_threshold == 0.7
    assert "rejected" in caplog.text


def test_tracking_off_stops_camera(ctx):
    assert handle(ctx, T.tracking, {"enabled": False}) is True
    assert ctx.state.tracking_enabled is False
    ctx.ptz.stop.assert_called_once()


def test_ptz_command_goes_to_manual_controller(ctx):
    handle(ctx, T.ptz, {"action": "left"})
    assert ctx.manual.execute.call_args.args[0].action == "left"


def test_invalid_json_is_rejected(ctx):
    assert handle(ctx, T.ptz, b"{bad") is False
    ctx.manual.execute.assert_not_called()


def test_unknown_topic_ignored(ctx):
    assert handle(ctx, "sari/nodes/other/ptz", {"action": "left"}) is False


def test_stream_bind_failure_does_not_crash_the_node(caplog):
    with mock.patch("sari_eyes.app.start_stream_server", side_effect=OSError("in use")):
        with caplog.at_level(logging.ERROR):
            assert app.start_stream_safely(mock.Mock(stream_token="t" * 16, stream_bind="0.0.0.0", stream_port=8080),
                                           mock.Mock()) is None
    assert "stream server" in caplog.text.lower()


def test_entrypoint_is_thin():
    from conftest import ROOT
    src = (ROOT / "camara_ptz.py").read_text(encoding="utf-8")
    assert len(src.splitlines()) < 30 and "from sari_eyes.app import main" in src


def test_no_print_calls_in_package():
    import ast
    from conftest import ROOT
    for path in (ROOT / "sari_eyes").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "print":
                pytest.fail(f"print() in {path.name}:{node.lineno}")


class FakeDetector:
    def __init__(self, dets):
        self.dets = dets

    def detect(self, frame, threshold):
        return self.dets


def make_node(monkeypatch, tmp_path, **env):
    import numpy as np
    from conftest import base_env
    from sari_eyes.config import load_settings
    from sari_eyes.detector import Detection
    monkeypatch.setenv("ALERT_QUEUE_DIR", str(tmp_path / "q"))
    node = app.EyesNode(load_settings(base_env(**env)))
    node.ptz = mock.Mock()
    node.dispatcher = mock.Mock()
    xs = np.linspace(0, 255, 640, dtype=np.float32)
    ys = np.linspace(0, 255, 360, dtype=np.float32)[:, None]
    frame = np.dstack([(xs + ys) / 2] * 3).astype(np.uint8)  # structured scene, not uniform
    return node, frame, Detection(0.88, (560, 0, 640, 100))  # top-right person, off centre


def test_process_tracks_target_and_alerts_once_after_five_seconds(monkeypatch, tmp_path):
    node, frame, person = make_node(monkeypatch, tmp_path, PTZ_AUTO_TRACKING_ALLOWED="true")
    node.state.set_tracking(True)
    for second in range(6):
        frame[0, 0, 0] = second  # live sensor: frames are never bit-identical
        node.process(frame.copy(), FakeDetector([person]), now=float(second))
    pan, tilt = node.ptz.move.call_args.args[:2]
    assert pan > 0 and tilt > 0
    intrusions = [c.args[0] for c in node.dispatcher.submit.call_args_list if c.args[0]["event_type"] == "intrusion"]
    assert len(intrusions) == 1
    assert intrusions[0]["confidence"] == 0.88 and intrusions[0]["snapshot"]
    assert node.frames.get()[:2] == b"\xff\xd8"


def test_process_respects_tracking_pause(monkeypatch, tmp_path):
    node, frame, person = make_node(monkeypatch, tmp_path)
    node.state.set_tracking(False)
    node.process(frame, FakeDetector([person]))
    node.ptz.move.assert_not_called()


def test_process_uses_live_confidence_threshold(monkeypatch, tmp_path):
    node, frame, person = make_node(monkeypatch, tmp_path)
    seen = []
    class Spy(FakeDetector):
        def detect(self, frame, threshold):
            seen.append(threshold)
            return []
    node.state.set_confidence(0.42)
    node.process(frame, Spy([]))
    assert seen == [0.42]


def test_intrusion_reason_keeps_the_original_identifier(monkeypatch, tmp_path):
    node, frame, person = make_node(monkeypatch, tmp_path)
    for second in range(6):
        frame[0, 0, 0] = second
        node.process(frame.copy(), FakeDetector([person]), now=float(second))
    [payload] = [c.args[0] for c in node.dispatcher.submit.call_args_list if c.args[0]["event_type"] == "intrusion"]
    assert payload["reason"] == "persona_mas_de_5s"


def test_safe_process_survives_a_failing_frame(monkeypatch, tmp_path, caplog):
    node, frame, person = make_node(monkeypatch, tmp_path)
    monkeypatch.setattr(node, "process", mock.Mock(side_effect=RuntimeError("encode")))
    with caplog.at_level(logging.ERROR):
        assert node.safe_process(frame, None) == 0
    assert "frame processing failed" in caplog.text.lower()


# --- S1 safe PTZ defaults ------------------------------------------------------------------------
def handle_with(ctx, topic, payload, **kw):
    return app.handle_command(topic, json.dumps(payload).encode(), T, ctx.state, ctx.ptz, ctx.manual, **kw)


def test_node_boots_with_auto_tracking_off(monkeypatch, tmp_path):
    node, frame, person = make_node(monkeypatch, tmp_path)
    assert node.state.tracking_enabled is False
    node.process(frame, FakeDetector([person]), now=0.0)
    node.ptz.move.assert_not_called()


def test_tracking_cannot_be_enabled_when_not_allowed(ctx, caplog):
    ctx.state.set_tracking(False)
    with caplog.at_level(logging.WARNING):
        assert handle_with(ctx, T.tracking, {"enabled": True}) is False
    assert ctx.state.tracking_enabled is False
    assert "PTZ_AUTO_TRACKING_ALLOWED" in caplog.text


def test_retained_message_never_enables_tracking(ctx):
    ctx.state.set_tracking(False)
    assert handle_with(ctx, T.tracking, {"enabled": True}, retained=True, auto_tracking_allowed=True) is False
    assert handle_with(ctx, T.config, {"ptz_tracking": True}, retained=True, auto_tracking_allowed=True) is False
    assert ctx.state.tracking_enabled is False


def test_live_command_enables_tracking_when_allowed(ctx):
    ctx.state.set_tracking(False)
    assert handle_with(ctx, T.tracking, {"enabled": True}, auto_tracking_allowed=True) is True
    assert ctx.state.tracking_enabled is True


def test_retained_disable_and_other_settings_still_apply(ctx):
    assert handle_with(ctx, T.tracking, {"enabled": False}, retained=True) is True
    assert ctx.state.tracking_enabled is False
    assert handle_with(ctx, T.config, {"yolo_confidence": 0.5, "ptz_tracking": True}, retained=True) is True
    assert ctx.state.confidence_threshold == 0.5 and ctx.state.tracking_enabled is False


def test_track_never_moves_when_settings_disallow(monkeypatch, tmp_path):
    node, frame, person = make_node(monkeypatch, tmp_path)
    node.state.set_tracking(True)  # even if state says on, the setting is the hard gate
    node.process(frame, FakeDetector([person]), now=0.0)
    node.ptz.move.assert_not_called()


def test_config_without_changes_is_still_accepted(ctx):
    # unchanged return value for messages that carry nothing to apply (verifier B1)
    assert handle(ctx, T.config, {}) is True
    assert handle(ctx, T.config, {"name": "cam"}) is True


def test_legacy_active_key_is_ignored_with_a_warning(ctx, caplog):
    with caplog.at_level(logging.WARNING):
        handle_with(ctx, T.config, {"active": True}, auto_tracking_allowed=True)
    assert ctx.state.tracking_enabled is True  # unchanged: the fixture starts with tracking on
    assert "active" in caplog.text
# --- S2 tracker resets ----------------------------------------------------------------------------
class ResettableDetector(FakeDetector):
    def __init__(self, dets):
        super().__init__(dets)
        self.resets = 0

    def reset(self):
        self.resets += 1


def test_camera_motion_resets_the_tracker(monkeypatch, tmp_path):
    node, frame, person = make_node(monkeypatch, tmp_path)
    det = ResettableDetector([person])
    node.process(frame, det, now=0.0)
    assert det.resets == 0
    node.state.set_ptz(30, 0)  # e.g. a manual PTZ pulse
    node.process(frame, det, now=1.0)
    node.process(frame, det, now=2.0)
    assert det.resets == 1


def test_stream_reopen_resets_the_tracker(monkeypatch, tmp_path):
    node, frame, person = make_node(monkeypatch, tmp_path)
    det = ResettableDetector([person])
    node.sync_tracker(det, reopens=1)
    node.sync_tracker(det, reopens=1)
    assert det.resets == 0
    node.sync_tracker(det, reopens=2)
    assert det.resets == 1


# --- S3 zone intake -------------------------------------------------------------------------------
ZONE = {"id": "door", "kind": "polygon", "points": [[0, 0], [1, 0], [1, 1]]}


def test_config_zones_are_applied_with_their_version(ctx):
    assert handle(ctx, T.config, {"zones": [ZONE], "config_version": 3}) is True
    zones, version = ctx.state.zone_config()
    assert [z.zone_id for z in zones] == ["door"] and version == 3


def test_retained_config_still_delivers_zones(ctx):
    # zones never move the camera, so the brain's retained config applies after a restart
    assert handle_with(ctx, T.config, {"zones": [ZONE], "config_version": 4}, retained=True) is True
    assert ctx.state.zone_config()[1] == 4


def test_bad_zone_leaves_previous_config_untouched(ctx):
    handle(ctx, T.config, {"zones": [ZONE], "config_version": 1})
    assert handle(ctx, T.config, {"yolo_confidence": 0.5, "config_version": 2,
                                  "zones": [ZONE, {"id": "x", "kind": "line", "points": [[0, 0]]}]}) is False
    zones, version = ctx.state.zone_config()
    assert [z.zone_id for z in zones] == ["door"] and version == 1 and ctx.state.confidence_threshold == 0.7


def test_large_zone_config_is_accepted_on_the_config_topic(ctx):
    zones = [{"id": f"z{i}", "kind": "polygon", "points": [[0.1, 0.1], [0.9, 0.1], [0.5, 0.9]] * 10}
             for i in range(16)]
    raw = json.dumps({"zones": zones}).encode()
    assert len(raw) > 4096
    assert app.handle_command(T.config, raw, T, ctx.state, ctx.ptz, ctx.manual) is True
    assert len(ctx.state.zone_config()[0]) == 16


# --- S4 rule engine wiring ------------------------------------------------------------------------
DOOR = {"id": "door", "kind": "polygon", "points": [[0, 0], [1, 0], [1, 1], [0, 1]]}  # whole frame


def tracked(person, track_id=1):
    return Detection(person.confidence, person.bbox, track_id=track_id)


def alerts_of(node):
    return [c.args[0] for c in node.dispatcher.submit.call_args_list if c.args[0]["event_type"] == "intrusion"]


def test_zone_entry_alerts_with_zone_context(monkeypatch, tmp_path):
    node, frame, person = make_node(monkeypatch, tmp_path)
    node.state.set_zones(parse_zones([DOOR]), 1)
    node.process(frame, FakeDetector([tracked(person)]), now=0.0)
    sent = alerts_of(node)
    assert [(a["rule"], a["zone_id"], a["track_id"]) for a in sent] == [("zone_entry", "door", 1)]
    assert sent[0]["snapshot"]


def test_zones_replace_the_whole_frame_five_second_rule(monkeypatch, tmp_path):
    node, frame, person = make_node(monkeypatch, tmp_path)
    node.state.set_zones(parse_zones([{"id": "corner", "kind": "polygon",
                                           "points": [[0, 0.9], [0.1, 0.9], [0.1, 1]]}]), 1)
    for second in range(7):  # the person stands outside the only zone
        frame[0, 0, 0] = second
        node.process(frame.copy(), FakeDetector([tracked(person)]), now=float(second))
    assert alerts_of(node) == []


def test_rules_pause_while_the_camera_moves_and_shortly_after(monkeypatch, tmp_path):
    node, frame, person = make_node(monkeypatch, tmp_path)
    node.state.set_zones(parse_zones([DOOR]), 1)
    node.state.set_ptz(30, 0)  # a manual PTZ pulse is moving the camera
    node.process(frame, FakeDetector([tracked(person)]), now=0.0)
    node.state.set_ptz(0, 0)   # stopped
    node.process(frame, FakeDetector([tracked(person)]), now=0.5)
    assert alerts_of(node) == []
    node.process(frame, FakeDetector([tracked(person)]), now=0.5 + app.ZONE_SETTLE_S)
    assert [a["rule"] for a in alerts_of(node)] == ["zone_entry"]


def test_disabled_zones_do_nothing(monkeypatch, tmp_path):
    node, frame, person = make_node(monkeypatch, tmp_path)
    node.state.set_zones(parse_zones([dict(DOOR, enabled=False)]), 1)
    node.process(frame, FakeDetector([tracked(person)]), now=0.0)
    assert alerts_of(node) == []


# --- verifier blockers (U2-U4) --------------------------------------------------------------------
LINE_CFG = {"id": "fence", "kind": "line", "points": [[0, 0.5], [1, 0.5]]}


def test_zone_change_never_fires_without_movement(monkeypatch, tmp_path):
    node, frame, _ = make_node(monkeypatch, tmp_path)
    still = Detection(0.9, (300, 200, 340, 288), track_id=1)  # anchor (0.5, 0.8) on a 640x360 frame
    node.state.set_zones(parse_zones([LINE_CFG]), 1)
    for t in (0.0, 0.5, 1.0):
        node.process(frame, FakeDetector([still]), now=t)
    node.state.set_zones(parse_zones([dict(LINE_CFG, points=[[1, 0.5], [0, 0.5]])]), 2)  # same id, reversed
    node.process(frame, FakeDetector([still]), now=1.5)
    node.state.set_zones(parse_zones([dict(LINE_CFG, points=[[0, 0.9], [1, 0.9]])]), 3)  # moved past the person
    node.process(frame, FakeDetector([still]), now=2.0)
    assert alerts_of(node) == []


def test_zones_need_the_tracker_otherwise_the_five_second_rule_stays(monkeypatch, tmp_path, caplog):
    node, frame, person = make_node(monkeypatch, tmp_path, TRACKER="off")
    node.state.set_zones(parse_zones([DOOR]), 1)
    with caplog.at_level(logging.WARNING):
        for second in range(7):
            frame[0, 0, 0] = second
            node.process(frame.copy(), FakeDetector([person]), now=float(second))
    assert [a["reason"] for a in alerts_of(node)] == ["persona_mas_de_5s"]
    assert "TRACKER" in caplog.text


def test_whole_frame_timer_restarts_when_zones_go_away(monkeypatch, tmp_path):
    node, frame, person = make_node(monkeypatch, tmp_path)
    for t in range(4):
        frame[0, 0, 0] = t
        node.process(frame.copy(), FakeDetector([person]), now=float(t))
    node.state.set_zones(parse_zones([dict(DOOR, points=[[0, 0.9], [0.1, 0.9], [0.1, 1]])]), 1)
    frame[0, 0, 0] = 60
    node.process(frame.copy(), FakeDetector([tracked(person)]), now=60.0)
    assert node.intrusion.is_alerting(60.0) is False
    node.state.set_zones((), 2)
    frame[0, 0, 0] = 99
    node.process(frame.copy(), FakeDetector([person]), now=1000.0)
    assert alerts_of(node) == []  # one sighting is not five seconds of presence


def test_stream_reopen_also_forgets_rule_state(monkeypatch, tmp_path):
    node, frame, _ = make_node(monkeypatch, tmp_path)
    node.state.set_zones(parse_zones([LINE_CFG]), 1)
    det = ResettableDetector([Detection(0.9, (300, 10, 340, 90), track_id=1)])   # above the line
    node.sync_tracker(det, reopens=1)
    node.process(frame, det, now=0.0)
    node.sync_tracker(det, reopens=2)                                            # ids restart at 1
    det.dets = [Detection(0.9, (300, 200, 340, 300), track_id=1)]                # someone else, below
    node.process(frame, det, now=1.0)
    assert alerts_of(node) == []
