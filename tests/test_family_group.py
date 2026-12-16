"""Family group (family-group S1-S3): several chats, alerts to each, replies to the asking chat, /camN."""
import json
import logging

import pytest

from conftest import base_env
from sari_eyes import app
from sari_eyes import telegram_bot as tb
from sari_eyes.config import ConfigError, load_settings
from test_alert_route import BRAIN_ONLY, payload
from test_telegram_bot import CHAT, HEALTHY, JPEG, FakeApi, fetcher, msg, write_node

GROUP = "-100777"


# -- S1 config and alerts --------------------------------------------------------------------------
def test_chat_id_accepts_a_list():
    s = load_settings(base_env(TELEGRAM_CHAT_ID=f" {CHAT}, {GROUP} ,{CHAT}"))
    assert s.telegram_chat_ids == (CHAT, GROUP) and s.telegram_chat_id == CHAT
    assert GROUP not in repr(s)


def test_single_chat_id_is_unchanged():
    assert load_settings(base_env()).telegram_chat_ids == ("12345",)


@pytest.mark.parametrize("value", ["abc", "123,", "12 34", "123;456"])
def test_invalid_chat_ids_fail_closed(value):
    with pytest.raises(ConfigError) as exc:
        load_settings(base_env(TELEGRAM_CHAT_ID=value))
    assert "TELEGRAM_CHAT_ID" in str(exc.value)


@pytest.fixture
def photos(monkeypatch, tmp_path):
    monkeypatch.setenv("ALERT_QUEUE_DIR", str(tmp_path / "q"))
    sent = []

    def fake_photo(jpeg, text, token, chat_id, **k):
        sent.append(chat_id)
        return chat_id != "fail"
    monkeypatch.setattr(app, "send_photo", fake_photo)
    monkeypatch.setattr(app, "send_message", lambda *a, **k: True)
    return sent


def deliver(env, rounds=1):
    d = app.build_dispatcher(load_settings(base_env(**env)))
    d.submit(payload())
    for _ in range(rounds):
        for sub in getattr(d, "dispatchers", [d]):
            sub.process_once()


def test_every_chat_gets_the_alert_photo(photos):
    deliver({"ALERT_ROUTE": "telegram", "TELEGRAM_CHAT_ID": f"{CHAT},{GROUP}", **{n: None for n in BRAIN_ONLY}})
    assert sorted(photos) == sorted([CHAT, GROUP])


def test_a_chat_that_fails_does_not_resend_to_the_others(photos, monkeypatch):
    monkeypatch.setattr("sari_eyes.alert_queue.time.time", lambda: 10**10)
    env = {"ALERT_ROUTE": "telegram", "TELEGRAM_CHAT_ID": f"{CHAT},-1", **{n: None for n in BRAIN_ONLY}}

    def flaky(jpeg, text, token, chat_id, **k):
        photos.append(chat_id)
        return chat_id == CHAT
    monkeypatch.setattr(app, "send_photo", flaky)
    d = app.build_dispatcher(load_settings(base_env(**env)))
    d.submit(payload())
    for sub in d.dispatchers:
        sub.process_once()
    for sub in d.dispatchers:  # retry round: only the failed chat is retried (backoff aside, force due)
        for item in sub.queue.pending():
            item.next_attempt = 0
            sub.queue.update(item)
        sub.process_once()
    assert photos.count(CHAT) == 1 and photos.count("-1") == 2


def test_brain_down_text_goes_to_the_owner_only(monkeypatch, tmp_path):
    monkeypatch.setenv("ALERT_QUEUE_DIR", str(tmp_path / "q"))
    texts = []
    monkeypatch.setattr(app, "send_message", lambda text, token, chat_id, **k: texts.append(chat_id) or True)
    d = app.build_dispatcher(load_settings(base_env(TELEGRAM_CHAT_ID=f"{CHAT},{GROUP}")))
    assert d.telegram("cerebro caído") is True
    assert texts == [CHAT]


# -- S2 bot answers every listed chat, in that chat ------------------------------------------------
@pytest.fixture
def group_nodes(tmp_path):
    write_node(tmp_path, "DVR-Cam1", 8081, "DVR Entrada (canal 1)", chat=f"{CHAT},{GROUP}")
    write_node(tmp_path, "DVR-Cam2", 8082, "DVR Patio (canal 2)", chat=f"{CHAT},{GROUP}")
    return tmp_path


def bot_for(nodes_dir, api, fetch=None):
    return tb.CommandBot(tb.load_bot_config(nodes_dir), api, fetch=fetch or fetcher(),
                         host_status=lambda: {}, clock=lambda: 10_000.0)


def test_config_reads_the_chat_list(group_nodes):
    assert tb.load_bot_config(group_nodes).chat_ids == (CHAT, GROUP)


def test_nodes_must_share_the_same_chat_list(group_nodes):
    write_node(group_nodes, "DVR-Cam3", 8083, chat=CHAT)
    with pytest.raises(ConfigError):
        tb.load_bot_config(group_nodes)


def test_replies_go_to_the_chat_that_asked(group_nodes):
    api = FakeApi()
    bot = bot_for(group_nodes, api)
    bot.handle_update(msg("/status", chat=GROUP))
    bot.handle_update(msg("/status", chat=CHAT))
    assert [c[1]["chat_id"] for c in api.sent("sendMessage")] == [GROUP, CHAT]


def test_capture_goes_to_the_group(group_nodes):
    api = FakeApi()
    bot_for(group_nodes, api).handle_update(msg("/capture", chat=GROUP))
    assert api.sent("sendMediaGroup")[0][1]["chat_id"] == GROUP


def test_unknown_chat_is_ignored_and_its_id_logged(group_nodes, caplog):
    api = FakeApi()
    with caplog.at_level(logging.INFO):
        bot_for(group_nodes, api).handle_update(msg("/status", chat="-100999"))
    assert api.sent() == [] and "-100999" in caplog.text


# -- S3 /camN --------------------------------------------------------------------------------------
def test_cam_command_sends_that_camera_to_the_asking_chat(group_nodes):
    api = FakeApi()
    bot_for(group_nodes, api).handle_update(msg("/cam2", chat=GROUP))
    (method, data, files), = api.sent()
    assert method == "sendPhoto" and data["chat_id"] == GROUP and data["caption"] == "DVR Patio (canal 2)"
    assert files["photo"][1] == JPEG


def test_unknown_cam_number_gets_the_help(group_nodes):
    api = FakeApi()
    bot_for(group_nodes, api).handle_update(msg("/cam9"))
    (method, data, _), = api.sent()
    assert method == "sendMessage" and "/cam1" in data["text"] and "/cam2" in data["text"]


def test_menu_lists_one_command_per_camera_with_its_name(group_nodes):
    api = FakeApi()
    bot_for(group_nodes, api).setup_menu()
    commands = json.loads(api.sent("setMyCommands")[0][1]["commands"])
    names = [c["command"] for c in commands]
    assert names[:2] == ["status", "capture"] and "cam1" in names and "cam2" in names
    assert "start" not in names and "stop" not in names
    cam2 = next(c for c in commands if c["command"] == "cam2")
    assert "DVR Patio (canal 2)" in cam2["description"]


def test_cam_health_down_says_so(group_nodes):
    api = FakeApi()
    bot_for(group_nodes, api, fetch=fetcher(health={8081: HEALTHY, 8082: None})).handle_update(msg("/cam2"))
    (method, data, _), = api.sent()
    assert method == "sendMessage" and "DVR Patio (canal 2)" in data["text"]
