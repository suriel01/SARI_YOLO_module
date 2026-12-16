"""Telegram command bot for every Eyes node on one Jetson: /status and /capture.

Run it once per Jetson (``python3 -m sari_eyes.telegram_bot``, see deploy/eyes-bot.sh). It reads the
node files in EYES_NODES_DIR (read-only): each node's stream port and token, plus the bot token and
chat id, which every node must share. It only answers TELEGRAM_CHAT_ID and never runs a physical action.

Telegram allows one getUpdates poller per bot token: while this bot runs, the brain's Telegram polling
(TELEGRAM_POLLING_ENABLED) for the same token must be off, or both get HTTP 409.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Tuple

import requests

from .config import ConfigError
from .stream import TOKEN_HEADER

logger = logging.getLogger("sari_eyes.telegram_bot")

API_URL = "https://api.telegram.org/bot{token}/{method}"
COMMANDS = (
    ("status", "Estado de las cámaras y la Jetson 📊"),
    ("capture", "Foto actual de las cámaras 📷 (/capture 2 para una)"),
)
REMOVED_COMMANDS = {"start", "stop"}
MAX_MESSAGE_AGE_S = 120  # commands sent while the bot was down are not answered late
POLL_TIMEOUT_S = 30
HELP = "Comandos: /status (estado) y /capture (fotos; /capture 2 para una cámara)."
_NODE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


# -- configuration -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class NodeEndpoint:
    node_id: str
    name: str
    port: int
    stream_token: str = field(repr=False)


@dataclass(frozen=True)
class BotConfig:
    token: str = field(repr=False)
    chat_id: str
    nodes: Tuple[NodeEndpoint, ...]
    host: str = "127.0.0.1"


def _read_env_file(path: Path) -> dict:
    """KEY=VALUE lines as docker's env_file reads them (comments and blank lines skipped)."""
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def load_bot_config(nodes_dir, host: str = "127.0.0.1") -> BotConfig:
    nodes, tokens, chats = [], set(), set()
    for path in sorted(Path(nodes_dir).glob("*.env")):
        env = _read_env_file(path)
        node_id = env.get("JETSON_NODE_ID", "")
        stream_token = env.get("EYES_STREAM_TOKEN", "")
        try:
            port = int(env.get("STREAM_HOST_PORT", ""))
        except ValueError:
            port = 0
        if not _NODE_ID.match(node_id) or not 1 <= port <= 65535 or not stream_token:
            raise ConfigError(f"{path.name}: JETSON_NODE_ID, STREAM_HOST_PORT (1-65535) and EYES_STREAM_TOKEN are required")
        nodes.append(NodeEndpoint(node_id, env.get("JETSON_NODE_NAME") or node_id, port, stream_token))
        if env.get("TELEGRAM_BOT_TOKEN"):
            tokens.add(env["TELEGRAM_BOT_TOKEN"])
        if env.get("TELEGRAM_CHAT_ID"):
            chats.add(env["TELEGRAM_CHAT_ID"])
    if not nodes:
        raise ConfigError(f"no node files (*.env) in {nodes_dir}")
    if len(tokens) != 1 or len(chats) != 1:
        raise ConfigError("every node file must carry the same TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID "
                          f"(found {len(tokens)} token(s) and {len(chats)} chat id(s))")
    nodes.sort(key=lambda n: n.node_id)
    return BotConfig(token=tokens.pop(), chat_id=chats.pop(), nodes=tuple(nodes), host=host)


# -- Telegram transport ----------------------------------------------------------------------------
class ApiResult(NamedTuple):
    ok: bool
    status: Optional[int]
    result: object


class TelegramApi:
    def __init__(self, token: str, timeout: float = 15.0) -> None:
        self._token = token
        self.timeout = timeout

    def call(self, method: str, data: Optional[dict] = None, files: Optional[dict] = None,
             timeout: Optional[float] = None) -> ApiResult:
        try:
            response = requests.post(API_URL.format(token=self._token, method=method), data=data, files=files,
                                     timeout=timeout or self.timeout)
        except Exception as exc:  # network errors embed the URL, which contains the token
            logger.warning("Telegram %s failed: %s", method, type(exc).__name__)
            return ApiResult(False, None, None)
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code != 200 or not body.get("ok"):
            logger.warning("Telegram %s rejected with HTTP %s", method, response.status_code)
            return ApiResult(False, response.status_code, None)
        return ApiResult(True, 200, body.get("result"))


def http_fetch(host: str, timeout: float = 5.0) -> Callable[[NodeEndpoint, str], Tuple[Optional[int], bytes]]:
    def fetch(node: NodeEndpoint, path: str) -> Tuple[Optional[int], bytes]:
        try:
            response = requests.get(f"http://{host}:{node.port}{path}", headers={TOKEN_HEADER: node.stream_token},
                                    timeout=timeout)
        except Exception as exc:
            logger.info("Node %s %s unreachable: %s", node.node_id, path, type(exc).__name__)
            return None, b""
        return response.status_code, response.content
    return fetch


# -- host ------------------------------------------------------------------------------------------
def host_status(proc="/proc", thermal="/sys/class/thermal") -> dict:
    """Jetson RAM, hottest thermal zone and uptime; None for anything that cannot be read."""
    out = {"mem_used_gb": None, "mem_total_gb": None, "temp_c": None, "uptime_s": None}
    try:
        info = {}
        for line in (Path(proc) / "meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            info[key] = int(rest.split()[0])
        total, available = info["MemTotal"], info["MemAvailable"]
        out["mem_total_gb"] = round(total / 1048576, 1)
        out["mem_used_gb"] = round((total - available) / 1048576, 1)
    except (OSError, KeyError, ValueError, IndexError):
        pass
    temps = []
    try:
        zones = sorted(Path(thermal).glob("thermal_zone*/temp"))
    except OSError:
        zones = []
    for zone in zones:
        try:  # some Jetson zones fail inside read() with odd errors (seen: TypeError); skip them one by one
            value = int(zone.read_text().strip()) / 1000
        except Exception:
            continue
        if -40 < value < 150:
            temps.append(value)
    out["temp_c"] = round(max(temps), 1) if temps else None
    try:
        out["uptime_s"] = int(float((Path(proc) / "uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        pass
    return out


# -- bot -------------------------------------------------------------------------------------------
def _duration(seconds) -> str:
    if seconds is None:
        return "—"
    seconds = int(seconds)
    if seconds < 3600:
        return f"{seconds // 60} min"
    if seconds < 86400:
        return f"{seconds // 3600} h"
    return f"{seconds // 86400} d {seconds % 86400 // 3600} h"


def _value(v, unit: str = "") -> str:
    return "—" if v is None else f"{v}{unit}"


class CommandBot:
    def __init__(self, config: BotConfig, api, *, fetch: Optional[Callable] = None,
                 host_status: Callable[[], dict] = host_status, clock: Callable[[], float] = time.time) -> None:
        self.config = config
        self.api = api
        self.fetch = fetch or http_fetch(config.host)
        self.host_status = host_status
        self.clock = clock
        self._offset: Optional[int] = None
        self._conflict_logged_at = float("-inf")

    # menu
    def setup_menu(self) -> bool:
        """Clear old menus (they offered /start and /stop) and publish /status and /capture only."""
        for scope in ("default", "all_private_chats", "all_group_chats", "all_chat_administrators"):
            self.api.call("deleteMyCommands", {"scope": json.dumps({"type": scope})})
        commands = [{"command": c, "description": d} for c, d in COMMANDS]
        return self.api.call("setMyCommands", {"commands": json.dumps(commands, ensure_ascii=False)}).ok

    # polling
    def poll_once(self) -> bool:
        data = {"timeout": POLL_TIMEOUT_S, "allowed_updates": json.dumps(["message"])}
        if self._offset is not None:
            data["offset"] = self._offset
        result = self.api.call("getUpdates", data, timeout=POLL_TIMEOUT_S + 10)
        if not result.ok:
            if result.status == 409 and self.clock() - self._conflict_logged_at > 600:
                self._conflict_logged_at = self.clock()
                logger.warning("Telegram returned 409: another poller (the brain?) or a webhook uses this bot "
                               "token. Turn the other one off; only one can read the commands.")
            return False
        for update in result.result or []:
            self._offset = int(update.get("update_id", 0)) + 1
            try:
                self.handle_update(update)
            except Exception:
                logger.exception("Telegram command failed")
        return True

    def run(self) -> None:
        if not self.setup_menu():
            logger.warning("Could not update the Telegram command menu; commands still work")
        logger.info("Telegram command bot ready for %d node(s): %s", len(self.config.nodes),
                    ", ".join(n.node_id for n in self.config.nodes))
        while True:
            if not self.poll_once():
                time.sleep(5)

    # commands
    def handle_update(self, update: dict) -> None:
        message = update.get("message") or {}
        text = (message.get("text") or "").strip()
        if not text.startswith("/"):
            return
        if str((message.get("chat") or {}).get("id")) != self.config.chat_id:
            logger.warning("Ignored a command from an unauthorized chat")
            return
        if self.clock() - float(message.get("date") or 0) > MAX_MESSAGE_AGE_S:
            logger.info("Ignored a command sent while the bot was offline")
            return
        head, _, arg = text.partition(" ")
        command = head[1:].split("@", 1)[0].lower()
        if command in REMOVED_COMMANDS:
            return
        if command == "status":
            self._send_text(self.status_text())
        elif command == "capture":
            self.capture(arg.strip())
        else:
            self._send_text(HELP)

    def _health(self, node: NodeEndpoint) -> Optional[dict]:
        try:
            status, body = self.fetch(node, "/health")
            if status != 200:
                return None
            data = json.loads(body)
            return data if isinstance(data, dict) else None
        except Exception as exc:
            logger.info("Node %s health failed: %s", node.node_id, type(exc).__name__)
            return None

    def status_text(self) -> str:
        lines = ["📊 SARI · estado"]
        for node in self.config.nodes:
            h = self._health(node)
            if h is None:
                lines.append(f"⚫ {node.name} · no responde")
            elif h.get("camera_ok"):
                lines.append(f"🟢 {node.name} · {_value(h.get('fps'), ' FPS')} · alertas: {_value(h.get('alert_route'))}")
            else:
                age = h.get("frame_age_s")
                when = f"hace {int(age)} s" if age is not None else "desde el arranque"
                lines.append(f"🔴 {node.name} · sin imagen {when}")
        try:
            host = self.host_status() or {}
        except Exception as exc:
            logger.warning("Jetson status unreadable: %s", type(exc).__name__)
            host = {}
        mem = ("—" if host.get("mem_used_gb") is None or host.get("mem_total_gb") is None
               else f"{host['mem_used_gb']}/{host['mem_total_gb']} GB")
        lines.append(f"Jetson: RAM {mem} · {_value(host.get('temp_c'), ' °C')} · encendida {_duration(host.get('uptime_s'))}")
        return "\n".join(lines)

    def capture(self, arg: str) -> None:
        nodes: List[NodeEndpoint] = list(self.config.nodes)
        if arg:
            if not arg.isdigit() or not 1 <= int(arg) <= len(nodes):
                listing = "\n".join(f"{i}. {n.name}" for i, n in enumerate(nodes, start=1))
                self._send_text(f"Cámara no válida. Usa /capture o /capture <número>:\n{listing}")
                return
            nodes = [nodes[int(arg) - 1]]
        photos, missing = [], []
        for node in nodes:
            h = self._health(node)
            jpeg = None
            if h is not None and h.get("camera_ok"):
                try:
                    status, body = self.fetch(node, "/snapshot")
                    jpeg = body if status == 200 and body else None
                except Exception as exc:
                    logger.info("Node %s snapshot failed: %s", node.node_id, type(exc).__name__)
            if jpeg:
                photos.append((node.name, jpeg))
            else:
                missing.append(node.name)
        if len(photos) == 1:
            name, jpeg = photos[0]
            self.api.call("sendPhoto", {"chat_id": self.config.chat_id, "caption": name},
                          files={"photo": ("camera.jpg", jpeg, "image/jpeg")}, timeout=30)
        elif photos:
            media, files = [], {}
            for i, (name, jpeg) in enumerate(photos):
                media.append({"type": "photo", "media": f"attach://p{i}", "caption": name})
                files[f"p{i}"] = (f"p{i}.jpg", jpeg, "image/jpeg")
            self.api.call("sendMediaGroup", {"chat_id": self.config.chat_id, "media": json.dumps(media, ensure_ascii=False)},
                          files=files, timeout=60)
        if missing:
            self._send_text("Sin imagen: " + ", ".join(missing))

    def _send_text(self, text: str) -> None:
        self.api.call("sendMessage", {"chat_id": self.config.chat_id, "text": text})


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    try:
        config = load_bot_config(os.environ.get("EYES_NODES_DIR", "deploy/nodes"),
                                 host=os.environ.get("EYES_NODES_HOST", "127.0.0.1"))
    except ConfigError as exc:
        logger.error("Telegram command bot not started: %s", exc)
        raise SystemExit(2)
    CommandBot(config, TelegramApi(config.token)).run()


if __name__ == "__main__":
    main()
