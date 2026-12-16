"""Camera source and PTZ settings (camera-sources S1-S3): any RTSP camera or DVR channel."""
import json
import logging
from unittest import mock

import pytest

from conftest import base_env
from sari_eyes import app
from sari_eyes.config import ConfigError, load_settings, redact_url
from sari_eyes.state import NodeState
from sari_eyes.transport.mqtt import Topics

HOST = "rtsp://viewer:test-camera-pass@10.0.0.10"


def url(**env):
    return load_settings(base_env(**env)).rtsp_url


# -- S1: building the URL --------------------------------------------------------------------------
def test_default_url_is_unchanged():
    assert url() == f"{HOST}:554/Streaming/Channels/101"


@pytest.mark.parametrize("env,path", [
    ({"CAMERA_CHANNEL": "3"}, "/Streaming/Channels/301"),
    ({"CAMERA_CHANNEL": "4", "CAMERA_STREAM": "sub"}, "/Streaming/Channels/402"),
    ({"CAMERA_CHANNEL": "12", "CAMERA_STREAM": "main"}, "/Streaming/Channels/1201"),
    ({"CAMERA_PROFILE": "dahua", "CAMERA_CHANNEL": "2"}, "/cam/realmonitor?channel=2&subtype=0"),
    ({"CAMERA_PROFILE": "dahua", "CAMERA_CHANNEL": "2", "CAMERA_STREAM": "sub"}, "/cam/realmonitor?channel=2&subtype=1"),
    ({"CAMERA_RTSP_PATH": "/live/ch{channel}/{stream}", "CAMERA_CHANNEL": "5"}, "/live/ch5/main"),
])
def test_channel_stream_and_profile_build_the_path(env, path):
    assert url(**env) == f"{HOST}:554{path}"


def test_custom_port():
    assert url(CAMERA_PORT="8554") == f"{HOST}:8554/Streaming/Channels/101"


def test_credentials_are_percent_encoded():
    assert url(CAMERA_USER="admin", CAMERA_PASS="p@ss:13/x") == \
        "rtsp://admin:p%40ss%3A13%2Fx@10.0.0.10:554/Streaming/Channels/101"


def test_full_url_is_used_as_is_and_needs_no_ip_or_credentials():
    full = "rtsp://u:p@cam.local:554/stream1"
    s = load_settings(base_env(CAMERA_RTSP_URL=full, CAMERA_IP=None, CAMERA_USER=None, CAMERA_PASS=None,
                               CAMERA_PTZ="false"))
    assert s.rtsp_url == full


@pytest.mark.parametrize("name,value", [
    ("CAMERA_CHANNEL", "0"), ("CAMERA_CHANNEL", "-1"), ("CAMERA_CHANNEL", "abc"), ("CAMERA_CHANNEL", "1000"),
    ("CAMERA_STREAM", "hd"), ("CAMERA_PROFILE", "axis"), ("CAMERA_PORT", "0"), ("CAMERA_PORT", "70000"),
    ("CAMERA_RTSP_PATH", "live/{channel}"), ("CAMERA_RTSP_PATH", "/live/{chan}"),
    ("CAMERA_RTSP_URL", "http://10.0.0.10/stream"), ("CAMERA_PTZ", "maybe"),
])
def test_invalid_camera_settings_fail_closed_without_secrets(name, value):
    with pytest.raises(ConfigError) as exc:
        load_settings(base_env(**{name: value}))
    assert name in str(exc.value) and "test-camera-pass" not in str(exc.value)


def test_full_url_with_ptz_still_needs_the_camera_address():
    with pytest.raises(ConfigError) as exc:
        load_settings(base_env(CAMERA_RTSP_URL="rtsp://cam.local/s", CAMERA_IP=None))
    assert "CAMERA_IP" in str(exc.value)


# -- S2: redaction -----------------------------------------------------------------------------------
@pytest.mark.parametrize("raw", [
    "rtsp://admin:p@ss@13@192.168.1.10:554/Streaming/Channels/101",
    "rtsp://admin:p%40ss%3A13@192.168.1.10:554/Streaming/Channels/101",
])
def test_redaction_hides_every_part_of_the_credentials(raw):
    red = redact_url(raw)
    assert red == "rtsp://***@192.168.1.10:554/Streaming/Channels/101"


def test_built_url_with_at_sign_redacts_fully():
    red = redact_url(url(CAMERA_USER="admin", CAMERA_PASS="p@ss@13"))
    assert "ss" not in red and "13" not in red and red.startswith("rtsp://***@10.0.0.10")


# -- S3: PTZ ------------------------------------------------------------------------------------------
def test_ptz_is_on_by_default_and_follows_the_channel(monkeypatch, tmp_path):
    monkeypatch.setenv("ALERT_QUEUE_DIR", str(tmp_path / "q"))
    node = app.EyesNode(load_settings(base_env(CAMERA_CHANNEL="3")))
    assert node.settings.camera_ptz is True
    assert node.ptz.url == "http://10.0.0.10/ISAPI/PTZCtrl/channels/3/continuous"


T = Topics("Jetson-PTZ_1")


def _handle(topic, payload, ptz_enabled):
    ptz, manual = mock.Mock(), mock.Mock()
    state = NodeState(tracking=False, confidence=0.7)
    applied = app.handle_command(topic, json.dumps(payload).encode(), T, state, ptz, manual,
                                 auto_tracking_allowed=True, ptz_enabled=ptz_enabled)
    return applied, state, ptz, manual


def test_without_ptz_manual_moves_are_refused_and_logged(caplog):
    with caplog.at_level(logging.WARNING):
        applied, _, ptz, manual = _handle(T.ptz, {"action": "left"}, ptz_enabled=False)
    assert applied is False and manual.execute.call_count == 0 and ptz.move.call_count == 0
    assert "CAMERA_PTZ" in caplog.text


def test_without_ptz_auto_tracking_is_refused():
    applied, state, ptz, _ = _handle(T.tracking, {"enabled": True}, ptz_enabled=False)
    assert applied is False and state.tracking_enabled is False and ptz.move.call_count == 0


def test_without_ptz_zones_and_confidence_still_apply():
    applied, state, _, _ = _handle(T.config, {"yolo_confidence": 0.5}, ptz_enabled=False)
    assert applied is True and state.confidence_threshold == 0.5


def test_with_ptz_manual_moves_still_run():
    applied, _, _, manual = _handle(T.ptz, {"action": "left"}, ptz_enabled=True)
    assert applied is True and manual.execute.call_count == 1


def test_node_without_ptz_never_moves_the_camera(monkeypatch, tmp_path):
    monkeypatch.setenv("ALERT_QUEUE_DIR", str(tmp_path / "q"))
    node = app.EyesNode(load_settings(base_env(CAMERA_PTZ="false", PTZ_AUTO_TRACKING_ALLOWED="true")))
    assert node.ptz.move(0.5, 0.5) is False and node.ptz.stop() is False
