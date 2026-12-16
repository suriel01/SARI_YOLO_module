"""Telegram command bot for the Eyes nodes of one Jetson (telegram-commands S2-S4)."""
import json
import logging
from unittest import mock

import pytest

from sari_eyes import telegram_bot as tb
from sari_eyes.config import ConfigError

BOT = "123456:test-bot-token-for-unit-tests-only"
CHAT = "12345"
JPEG = b"\xff\xd8jpeg\xff\xd9"


def write_node(d, node_id, port, name=None, token=BOT, chat=CHAT, stream_token="stream-tok-0123456789"):
    lines = [f"JETSON_NODE_ID={node_id}", f"STREAM_HOST_PORT={port}", f"EYES_STREAM_TOKEN={stream_token}"]
    if name:
        lines.append(f"JETSON_NODE_NAME={name}")
    if token is not None:
        lines.append(f"TELEGRAM_BOT_TOKEN={token}")
    if chat is not None:
        lines.append(f"TELEGRAM_CHAT_ID={chat}")
    (d / f"{node_id}.env").write_text("# comment\n" + "\n".join(lines) + "\n")


@pytest.fixture
def nodes_dir(tmp_path):
    write_node(tmp_path, "DVR-Cam2", 8082, "DVR Patio (canal 2)")
    write_node(tmp_path, "DVR-Cam1", 8081, "DVR Entrada (canal 1)")
    (tmp_path / "node.env.example").write_text("JETSON_NODE_ID=<node_id>\n")
    (tmp_path / "data").mkdir()
    return tmp_path


# -- S2 config -------------------------------------------------------------------------------------
def test_config_reads_every_node_file_in_order(nodes_dir):
    cfg = tb.load_bot_config(nodes_dir)
    assert [n.node_id for n in cfg.nodes] == ["DVR-Cam1", "DVR-Cam2"]
    assert [n.port for n in cfg.nodes] == [8081, 8082]
    assert cfg.nodes[0].name == "DVR Entrada (canal 1)" and cfg.chat_id == CHAT
    assert BOT not in repr(cfg) and "stream-tok" not in repr(cfg)


def test_node_without_a_name_uses_its_id(tmp_path):
    write_node(tmp_path, "Cam9", 8089)
    assert tb.load_bot_config(tmp_path).nodes[0].name == "Cam9"


@pytest.mark.parametrize("change", [
    lambda d: write_node(d, "DVR-Cam3", 8083, token="999:other-token-xxxxxxxxxxxxxxxxxxxxxxx"),
    lambda d: write_node(d, "DVR-Cam3", 8083, chat="999"),
])
def test_nodes_must_share_one_bot_and_chat(nodes_dir, change):
    change(nodes_dir)
    with pytest.raises(ConfigError) as exc:
        tb.load_bot_config(nodes_dir)
    assert BOT not in str(exc.value)


def test_missing_telegram_or_nodes_fails_closed(tmp_path):
    with pytest.raises(ConfigError):
        tb.load_bot_config(tmp_path)
    write_node(tmp_path, "Cam1", 8081, token=None, chat=None)
    with pytest.raises(ConfigError):
        tb.load_bot_config(tmp_path)


@pytest.mark.parametrize("bad", ["STREAM_HOST_PORT=abc", "STREAM_HOST_PORT=0", "EYES_STREAM_TOKEN="])
def test_invalid_node_file_names_the_file(tmp_path, bad):
    write_node(tmp_path, "Cam1", 8081)
    path = tmp_path / "Cam1.env"
    key = bad.split("=")[0]
    path.write_text("\n".join(line for line in path.read_text().splitlines() if not line.startswith(key)) + "\n" + bad + "\n")
    with pytest.raises(ConfigError) as exc:
        tb.load_bot_config(tmp_path)
    assert "Cam1.env" in str(exc.value)


# -- fakes -----------------------------------------------------------------------------------------
class FakeApi:
    def __init__(self, updates=(), status=200):
        self.calls = []
        self.updates = list(updates)
        self.status = status

    def call(self, method, data=None, files=None, timeout=None):
        self.calls.append((method, data, files))
        if method == "getUpdates":
            ups, self.updates = self.updates, []
            return tb.ApiResult(self.status == 200, self.status, ups if self.status == 200 else None)
        return tb.ApiResult(True, 200, True)

    def sent(self, method=None):
        return [c for c in self.calls if c[0] != "getUpdates" and (method is None or c[0] == method)]


HEALTHY = {"camera_ok": True, "frame_age_s": 0.2, "fps": 9.9, "detections": 0, "alert_route": "telegram",
           "uptime_s": 3600}


def fetcher(health=None, snaps=None):
    health = health if health is not None else {8081: HEALTHY, 8082: HEALTHY}
    snaps = snaps if snaps is not None else {8081: JPEG, 8082: JPEG}

    def fetch(node, path):
        if path == "/health":
            h = health.get(node.port)
            return (200, json.dumps(h).encode()) if h is not None else (None, b"")
        if path == "/snapshot":
            s = snaps.get(node.port)
            return (200, s) if s is not None else (None, b"")
        raise AssertionError(path)
    return fetch


def make_bot(nodes_dir, api=None, fetch=None, host=None, now=10_000.0):
    host = host if host is not None else {"mem_used_gb": 5.6, "mem_total_gb": 7.6, "temp_c": 46.0, "uptime_s": 61200}
    return tb.CommandBot(tb.load_bot_config(nodes_dir), api or FakeApi(), fetch=fetch or fetcher(),
                         host_status=lambda: host, clock=lambda: now)


def msg(text, chat=CHAT, date=10_000, update_id=1):
    return {"update_id": update_id, "message": {"message_id": 7, "date": date, "chat": {"id": int(chat)}, "text": text}}


# -- S3 menu --------------------------------------------------------------------------------------
def test_menu_offers_only_status_and_capture(nodes_dir):
    api = FakeApi()
    assert make_bot(nodes_dir, api).setup_menu() is True
    sets = api.sent("setMyCommands")
    assert len(sets) == 1
    commands = json.loads(sets[0][1]["commands"])
    assert [c["command"] for c in commands] == ["status", "capture"]
    assert all(c["description"] for c in commands)
    assert len(api.sent("deleteMyCommands")) >= 1  # old menus (with /start, /stop) are cleared first


# -- S3 access ------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["/status", "/capture"])
def test_other_chats_are_ignored(nodes_dir, text, caplog):
    api = FakeApi()
    make_bot(nodes_dir, api).handle_update(msg(text, chat="999"))
    assert api.sent() == []
    assert "unauthorized" in caplog.text.lower()


@pytest.mark.parametrize("text", ["/start", "/stop", "/start@SariBot"])
def test_removed_commands_get_no_reply(nodes_dir, text):
    api = FakeApi()
    make_bot(nodes_dir, api).handle_update(msg(text))
    assert api.sent() == []


def test_unknown_command_gets_the_help(nodes_dir):
    api = FakeApi()
    make_bot(nodes_dir, api).handle_update(msg("/foo"))
    (method, data, _), = api.sent()
    assert method == "sendMessage" and "/status" in data["text"] and "/capture" in data["text"]
    assert "/start" not in data["text"]


def test_plain_text_and_old_messages_are_ignored(nodes_dir):
    api = FakeApi()
    bot = make_bot(nodes_dir, api, now=10_000.0)
    bot.handle_update(msg("hola"))
    bot.handle_update(msg("/status", date=10_000 - tb.MAX_MESSAGE_AGE_S - 1))
    assert api.sent() == []


# -- S4 /status -----------------------------------------------------------------------------------
def test_status_reports_each_camera_and_the_jetson(nodes_dir):
    api = FakeApi()
    down = {8081: HEALTHY, 8082: None}
    make_bot(nodes_dir, api, fetch=fetcher(health=down)).handle_update(msg("/status@SariBot"))
    (method, data, _), = api.sent()
    text = data["text"]
    assert method == "sendMessage" and data["chat_id"] == CHAT
    assert "DVR Entrada (canal 1)" in text and "9.9 FPS" in text
    assert "DVR Patio (canal 2)" in text and "no responde" in text
    assert "5.6/7.6 GB" in text and "46" in text


def test_status_shows_stale_camera_and_unknown_host_values(nodes_dir):
    api = FakeApi()
    stale = dict(HEALTHY, camera_ok=False, frame_age_s=42.0)
    host = {"mem_used_gb": None, "mem_total_gb": None, "temp_c": None, "uptime_s": None}
    make_bot(nodes_dir, api, fetch=fetcher(health={8081: stale, 8082: HEALTHY}), host=host).handle_update(msg("/status"))
    text = api.sent()[0][1]["text"]
    assert "sin imagen" in text and "42" in text
    assert "—" in text  # unknown values are never invented


# -- S4 /capture ----------------------------------------------------------------------------------
def test_capture_sends_one_album_with_every_camera(nodes_dir):
    api = FakeApi()
    make_bot(nodes_dir, api).handle_update(msg("/capture"))
    (method, data, files), = api.sent()
    assert method == "sendMediaGroup" and data["chat_id"] == CHAT
    media = json.loads(data["media"])
    assert [m["type"] for m in media] == ["photo", "photo"]
    assert media[0]["caption"] == "DVR Entrada (canal 1)"
    assert [f[1] for f in files.values()] == [JPEG, JPEG]


def test_capture_skips_cameras_without_image_and_says_so(nodes_dir):
    api = FakeApi()
    health = {8081: HEALTHY, 8082: dict(HEALTHY, camera_ok=False, frame_age_s=None)}
    make_bot(nodes_dir, api, fetch=fetcher(health=health)).handle_update(msg("/capture"))
    methods = [c[0] for c in api.sent()]
    assert methods == ["sendPhoto", "sendMessage"]
    assert api.sent("sendPhoto")[0][2]["photo"][1] == JPEG
    assert "DVR Patio (canal 2)" in api.sent("sendMessage")[0][1]["text"]


def test_capture_of_one_camera_by_number(nodes_dir):
    api = FakeApi()
    make_bot(nodes_dir, api).handle_update(msg("/capture 2"))
    (method, data, files), = api.sent()
    assert method == "sendPhoto" and data["caption"] == "DVR Patio (canal 2)"


def test_capture_with_an_unknown_number_lists_the_cameras(nodes_dir):
    api = FakeApi()
    make_bot(nodes_dir, api).handle_update(msg("/capture 7"))
    (method, data, _), = api.sent()
    assert method == "sendMessage" and "1" in data["text"] and "DVR Entrada (canal 1)" in data["text"]


# -- polling ---------------------------------------------------------------------------------------
def test_poll_handles_updates_and_advances_the_offset(nodes_dir):
    api = FakeApi(updates=[msg("/status", update_id=41), msg("/status", update_id=42)])
    bot = make_bot(nodes_dir, api)
    bot.poll_once()
    bot.poll_once()
    gets = [c for c in api.calls if c[0] == "getUpdates"]
    assert gets[1][1]["offset"] == 43
    assert len(api.sent("sendMessage")) == 2


def test_another_poller_is_reported_without_crashing(nodes_dir, caplog):
    api = FakeApi(status=409)
    with caplog.at_level(logging.WARNING):
        assert make_bot(nodes_dir, api).poll_once() is False
    assert "another" in caplog.text.lower()


def test_a_failing_command_does_not_stop_the_bot(nodes_dir, caplog):
    api = FakeApi(updates=[msg("/status", update_id=5)])

    def broken(node, path):
        raise RuntimeError("boom")
    bot = make_bot(nodes_dir, api, fetch=broken)
    assert bot.poll_once() is True
    assert "no responde" in api.sent("sendMessage")[0][1]["text"]


# -- transport -------------------------------------------------------------------------------------
def test_api_errors_never_log_the_token(caplog):
    api = tb.TelegramApi(BOT)
    with mock.patch("sari_eyes.telegram_bot.requests.post",
                    side_effect=Exception(f"https://api.telegram.org/bot{BOT}/getUpdates")):
        result = api.call("getUpdates", {"timeout": 1})
    assert result.ok is False and BOT not in caplog.text


def test_api_returns_the_result_and_status():
    api = tb.TelegramApi(BOT)
    response = mock.Mock(status_code=200)
    response.json.return_value = {"ok": True, "result": [1]}
    with mock.patch("sari_eyes.telegram_bot.requests.post", return_value=response) as post:
        result = api.call("getUpdates", {"timeout": 1})
    assert result == tb.ApiResult(True, 200, [1])
    assert post.call_args.args[0].endswith(f"/bot{BOT}/getUpdates")


def test_host_status_reads_proc_files(tmp_path):
    (tmp_path / "meminfo").write_text("MemTotal:  7802880 kB\nMemFree: 1 kB\nMemAvailable:  2097152 kB\n")
    (tmp_path / "uptime").write_text("61200.5 100.0\n")
    zones = tmp_path / "thermal"
    (zones / "thermal_zone0").mkdir(parents=True)
    (zones / "thermal_zone0" / "temp").write_text("45500\n")
    (zones / "thermal_zone1").mkdir()
    (zones / "thermal_zone1" / "temp").write_text("47000\n")
    h = tb.host_status(proc=tmp_path, thermal=zones)
    assert h["mem_total_gb"] == pytest.approx(7.4, abs=0.1) and h["mem_used_gb"] == pytest.approx(5.4, abs=0.1)
    assert h["temp_c"] == 47.0 and h["uptime_s"] == 61200


def test_host_status_unknown_when_unreadable(tmp_path):
    assert tb.host_status(proc=tmp_path / "nope", thermal=tmp_path / "nope") == {
        "mem_used_gb": None, "mem_total_gb": None, "temp_c": None, "uptime_s": None}


def test_a_thermal_zone_that_breaks_on_read_is_skipped(tmp_path, monkeypatch):
    """On the Jetson one thermal zone raises TypeError inside read_text; /status crashed on it."""
    zones = tmp_path / "thermal"
    for i, value in enumerate(["45500", "BROKEN", "47000"]):
        (zones / f"thermal_zone{i}").mkdir(parents=True)
        (zones / f"thermal_zone{i}" / "temp").write_text(value + "\n")
    real = tb.Path.read_text

    def flaky(self, *a, **k):
        if self.parent.name == "thermal_zone1":
            raise TypeError("can't concat NoneType to bytes")
        return real(self, *a, **k)
    monkeypatch.setattr(tb.Path, "read_text", flaky)
    assert tb.host_status(proc=tmp_path / "nope", thermal=zones)["temp_c"] == 47.0


def test_status_still_answers_when_the_host_cannot_be_read(nodes_dir):
    api = FakeApi()

    def broken_host():
        raise TypeError("boom")
    bot = tb.CommandBot(tb.load_bot_config(nodes_dir), api, fetch=fetcher(), host_status=broken_host,
                        clock=lambda: 10_000.0)
    bot.handle_update(msg("/status"))
    text = api.sent("sendMessage")[0][1]["text"]
    assert "DVR Entrada (canal 1)" in text and "Jetson: RAM —" in text
