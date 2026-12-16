"""Node health (telegram-commands S1): what /status reports comes from the node itself, never invented."""
import http.client
import json

import pytest

from conftest import base_env
from sari_eyes import app, stream
from sari_eyes.config import load_settings

TOKEN = "test-stream-token-0123456789"


@pytest.fixture
def node(monkeypatch, tmp_path):
    monkeypatch.setenv("ALERT_QUEUE_DIR", str(tmp_path / "q"))
    return app.EyesNode(load_settings(base_env(ALERT_ROUTE="telegram", JETSON_NODE_NAME="DVR Garage")))


def test_health_before_any_frame_reports_unknowns(node):
    h = node.health(now=1000.0)
    assert h["node_id"] == "Jetson-PTZ_1" and h["name"] == "DVR Garage" and h["alert_route"] == "telegram"
    assert h["camera_ok"] is False and h["frame_age_s"] is None and h["fps"] is None and h["detections"] is None


def test_health_after_frames(node):
    node.observe_frame(at=1000.0)
    node.observe_rate(fps=9.87, detections=2)
    h = node.health(now=1003.0)
    assert h["camera_ok"] is True and h["frame_age_s"] == 3.0 and h["fps"] == 9.9 and h["detections"] == 2


def test_stale_frames_mean_the_camera_is_not_ok(node):
    node.observe_frame(at=1000.0)
    assert node.health(now=1000.0 + app.CAMERA_STALE_S + 1)["camera_ok"] is False


def _server(health):
    buffer = stream.FrameBuffer()
    return stream.start_stream_server(buffer, token=TOKEN, bind="127.0.0.1", port=0,
                                      placeholder=lambda: b"\xff\xd8WAIT\xff\xd9", health=health)


def _get(srv, path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
    conn.request("GET", path, headers=headers or {})
    resp = conn.getresponse()
    body = resp.read()
    conn.close()
    return resp, body


def test_health_route_needs_the_stream_token_and_returns_json():
    srv = _server(lambda: {"node_id": "n1", "camera_ok": True})
    try:
        resp, _ = _get(srv, "/health")
        assert resp.status == 401
        resp, body = _get(srv, "/health", {stream.TOKEN_HEADER: TOKEN})
        assert resp.status == 200 and resp.getheader("Content-Type").startswith("application/json")
        assert json.loads(body) == {"node_id": "n1", "camera_ok": True}
    finally:
        srv.shutdown()
        srv.server_close()


def test_health_route_is_absent_without_a_provider():
    srv = _server(None)
    try:
        resp, _ = _get(srv, "/health", {stream.TOKEN_HEADER: TOKEN})
        assert resp.status == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_camera_ok_means_a_frame_was_published(node):
    import numpy as np
    frame = np.zeros((360, 640, 3), dtype=np.uint8)
    node.process(frame, None, now=500.0)
    assert node.health(now=501.0)["camera_ok"] is True


def test_frames_that_fail_processing_do_not_count_as_ok(node, monkeypatch):
    import numpy as np

    def boom(*a, **k):
        raise RuntimeError("tamper failed")
    monkeypatch.setattr(node.tamper, "analyze", boom)
    node.safe_process(np.zeros((360, 640, 3), dtype=np.uint8), None)
    assert node.health()["camera_ok"] is False


def test_detector_state_is_reported(node):
    assert node.health()["detector_ok"] is None
    node.set_detector_ready(False)
    assert node.health()["detector_ok"] is False
