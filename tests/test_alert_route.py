"""Alert routes (camera-sources S7): brain, both, or Telegram only, so a node can work without the brain."""
import base64
from unittest import mock

import pytest

from conftest import base_env
from sari_eyes import app, telegram
from sari_eyes.alerts import build_alert_payload, build_tamper_payload
from sari_eyes.config import ConfigError, load_settings
from sari_eyes.telegram_alerts import TelegramAlertTransport

BRAIN_ONLY = ["MQTT_USER", "MQTT_PASSWORD", "MQTT_BROKER_HOST", "SARI_NODE_KEY", "CEREBRO_HTTP_EVENT_URL"]
JPEG = b"\xff\xd8fake-jpeg\xff\xd9"


def payload(event="intrusion", snapshot=True):
    snap = base64.b64encode(JPEG).decode() if snapshot else None
    if event == "tamper":
        return build_tamper_payload(node_id="DVR-Cam1", camera_id="PTZ_1", reason="black", snapshot_b64=snap)
    return build_alert_payload(node_id="DVR-Cam1", camera_id="PTZ_1", reason="presence", duration=5.2,
                               confidence=0.87, snapshot_b64=snap)


# -- config ----------------------------------------------------------------------------------------
def test_default_route_is_the_brain():
    assert load_settings(base_env()).alert_route == "brain"


def test_telegram_route_needs_no_brain_settings():
    s = load_settings(base_env(ALERT_ROUTE="telegram", **{name: None for name in BRAIN_ONLY}))
    assert s.alert_route == "telegram" and s.mqtt_password is None and s.cerebro_http_event_url is None


@pytest.mark.parametrize("route", ["brain", "both"])
@pytest.mark.parametrize("name", BRAIN_ONLY)
def test_routes_with_the_brain_still_require_its_settings(route, name):
    with pytest.raises(ConfigError) as exc:
        load_settings(base_env(ALERT_ROUTE=route, **{name: None}))
    assert name in str(exc.value)


@pytest.mark.parametrize("name", ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"])
def test_telegram_route_requires_telegram(name):
    with pytest.raises(ConfigError):
        load_settings(base_env(ALERT_ROUTE="telegram", **{name: None}))


@pytest.mark.parametrize("name,value", [("ALERT_ROUTE", "email"), ("TELEGRAM_MIN_INTERVAL_S", "-1"),
                                        ("TELEGRAM_MIN_INTERVAL_S", "abc")])
def test_invalid_route_settings_fail_closed(name, value):
    with pytest.raises(ConfigError) as exc:
        load_settings(base_env(**{name: value}))
    assert name in str(exc.value)


def test_min_interval_default_and_override():
    assert load_settings(base_env()).telegram_min_interval_s == 60.0
    assert load_settings(base_env(TELEGRAM_MIN_INTERVAL_S="0")).telegram_min_interval_s == 0.0


# -- Telegram photo ----------------------------------------------------------------------------------
def test_send_photo_posts_multipart_and_never_raises(caplog):
    ok = mock.Mock(status_code=200)
    with mock.patch("sari_eyes.telegram.requests.post", return_value=ok) as post:
        assert telegram.send_photo(JPEG, "hola", token="tkn", chat_id="42") is True
    assert post.call_args.args[0].endswith("/bottkn/sendPhoto")
    assert post.call_args.kwargs["data"] == {"chat_id": "42", "caption": "hola"}
    assert post.call_args.kwargs["files"]["photo"][1] == JPEG
    with mock.patch("sari_eyes.telegram.requests.post", side_effect=Exception("https://api.telegram.org/botSECRET/x")):
        assert telegram.send_photo(JPEG, "hola", token="SECRET", chat_id="42") is False
    assert "SECRET" not in caplog.text
    with mock.patch("sari_eyes.telegram.requests.post", return_value=mock.Mock(status_code=400)):
        assert telegram.send_photo(JPEG, "hola", token="tkn", chat_id="42") is False


# -- transport --------------------------------------------------------------------------------------
class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def transport(interval=60.0, photo_ok=True, text_ok=True):
    photo, text, clock = mock.Mock(return_value=photo_ok), mock.Mock(return_value=text_ok), Clock()
    return TelegramAlertTransport("DVR-Cam1", photo=photo, text=text, min_interval_s=interval, clock=clock), photo, text, clock


def test_alert_with_snapshot_goes_as_a_photo_with_a_caption():
    t, photo, text, _ = transport()
    assert t(payload()) is True
    jpeg, caption = photo.call_args.args
    assert jpeg == JPEG and "DVR-Cam1" in caption and "87" in caption
    text.assert_not_called()


def test_alert_without_snapshot_goes_as_text():
    t, photo, text, _ = transport()
    assert t(payload(snapshot=False)) is True
    photo.assert_not_called()
    text.assert_called_once()


def test_alerts_inside_the_interval_are_skipped_per_event_type():
    t, photo, _, clock = transport(interval=60)
    assert t(payload()) is True
    clock.now += 30
    assert t(payload()) is True and photo.call_count == 1  # skipped, but handled (not retried)
    assert t(payload("tamper")) is True and photo.call_count == 2  # tamper is never hidden by an intrusion
    clock.now += 31
    assert t(payload()) is True and photo.call_count == 3


def test_failed_send_is_retried_later_and_does_not_start_the_interval():
    t, photo, _, _ = transport(photo_ok=False)
    assert t(payload()) is False
    photo.return_value = True
    assert t(payload()) is True and photo.call_count == 2


# -- wiring -----------------------------------------------------------------------------------------
@pytest.fixture
def wired(monkeypatch, tmp_path):
    monkeypatch.setenv("ALERT_QUEUE_DIR", str(tmp_path / "q"))
    calls = {"rest": 0, "mqtt": 0, "photo": 0, "text": 0}

    def count(name, result=True):
        def f(*a, **k):
            calls[name] += 1
            return result
        return f
    monkeypatch.setattr(app.rest_transport, "post_alert", count("rest"))
    monkeypatch.setattr(app.mqtt_transport, "publish_alert", count("mqtt"))
    monkeypatch.setattr(app, "send_photo", count("photo"))
    monkeypatch.setattr(app, "send_message", count("text"))
    return calls


def deliver(env):
    d = app.build_dispatcher(load_settings(base_env(**env)))
    d.submit(payload())
    for sub in getattr(d, "dispatchers", [d]):
        sub.process_once()


def test_brain_route_delivers_to_the_brain_only(wired):
    deliver({})
    assert wired == {"rest": 1, "mqtt": 0, "photo": 0, "text": 0}


def test_telegram_route_never_touches_the_brain(wired):
    deliver({"ALERT_ROUTE": "telegram", **{name: None for name in BRAIN_ONLY}})
    assert wired == {"rest": 0, "mqtt": 0, "photo": 1, "text": 0}


def test_both_route_delivers_to_the_brain_and_telegram(wired):
    deliver({"ALERT_ROUTE": "both"})
    assert wired == {"rest": 1, "mqtt": 0, "photo": 1, "text": 0}


def test_telegram_route_starts_no_mqtt_command_listener(monkeypatch, tmp_path):
    monkeypatch.setenv("ALERT_QUEUE_DIR", str(tmp_path / "q"))
    listener = mock.Mock()
    monkeypatch.setattr(app.mqtt_transport, "CommandListener", listener)
    node = app.EyesNode(load_settings(base_env(ALERT_ROUTE="telegram", **{name: None for name in BRAIN_ONLY})))
    node.start_commands()
    listener.assert_not_called()
    node = app.EyesNode(load_settings(base_env()))
    node.start_commands()
    listener.assert_called_once()
