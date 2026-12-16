"""Telegram command bot for every Eyes node on one Jetson: /status, /capture, /camN and /chat.

Run it once per Jetson (``python3 -m sari_eyes.telegram_bot``, see deploy/eyes-bot.sh). It reads the
node files in EYES_NODES_DIR (read-only): each node's stream port and token, plus the bot token and
chat ids (TELEGRAM_CHAT_ID, one or a comma-separated list), which every node must share. It only answers
those chats, replies in the chat that asked, and never runs a physical action.

/chat relays a question and the current /status text to the host Claude responder
(sari_eyes.claude_responder) over its Unix socket. It is offered only when deploy/eyes-bot.sh found the
responder running (SARI_CLAUDE_CHAT=1, SARI_CLAUDE_SOCKET, SARI_CLAUDE_TOKEN_FILE).

Telegram allows one getUpdates poller per bot token: while this bot runs, the brain's Telegram polling
(TELEGRAM_POLLING_ENABLED) for the same token must be off, or both get HTTP 409.
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Tuple

import requests

from .claude_responder import MAX_QUESTION, TIMEOUT_S as CLAUDE_TIMEOUT_S
from .claude_responder import TOKEN_HEADER as CLAUDE_TOKEN_HEADER
from .claude_responder import UnixHTTPConnection
from .config import ConfigError, parse_chat_ids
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
MENU_RETRY_S = 600
LOG_THROTTLE_S = 600
MAX_ALBUM = 10  # Telegram's sendMediaGroup limit
MAX_RETRY_AFTER_S = 30
HELP = "Comandos: /status (estado), /capture (todas las cámaras) y {cams} (una cámara)."
HELP_CHAT = ("Comandos: /status (estado), /capture (todas las cámaras), {cams} (una cámara) "
             "y /chat <pregunta> (pregúntale a Claude).")
CHAT_COMMAND = ("chat", "Pregúntale a Claude 🤖 (/chat <pregunta>)")
CHAT_PER_HOUR = 10  # questions per person per hour
CHAT_MAX_PENDING = 2  # questions waiting behind the one being answered
MAX_REPLY = 4000  # Telegram's message limit is 4096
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
    chat_ids: Tuple[str, ...]
    nodes: Tuple[NodeEndpoint, ...]
    host: str = "127.0.0.1"

    @property
    def chat_id(self) -> str:
        """The first (owner's) chat."""
        return self.chat_ids[0]


def _read_env_file(path: Path) -> dict:
    """KEY=VALUE lines as compose reads env files: comments, `export `, quotes and trailing ` # notes`."""
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()  # " # comment" after an unquoted value
        values[key] = value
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
            try:
                chats.add(parse_chat_ids(env["TELEGRAM_CHAT_ID"]))
            except ConfigError as exc:
                raise ConfigError(f"{path.name}: {exc}") from None
    if not nodes:
        raise ConfigError(f"no node files (*.env) in {nodes_dir}")
    if len(tokens) != 1 or len(chats) != 1:
        raise ConfigError("every node file must carry the same TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID "
                          f"(found {len(tokens)} token(s) and {len(chats)} chat list(s))")
    nodes.sort(key=lambda n: n.node_id)
    return BotConfig(token=tokens.pop(), chat_ids=chats.pop(), nodes=tuple(nodes), host=host)


# -- Telegram transport ----------------------------------------------------------------------------
class ApiResult(NamedTuple):
    ok: bool
    status: Optional[int]
    result: object
    retry_after: Optional[int] = None


class TelegramApi:
    def __init__(self, token: str, timeout: float = 15.0) -> None:
        self._token = token
        self.timeout = timeout

    def call(self, method: str, data: Optional[dict] = None, files: Optional[dict] = None,
             timeout: Optional[float] = None, quiet: bool = False) -> ApiResult:
        """``quiet`` leaves failure logging to the caller (polling throttles its own warnings)."""
        log = logger.debug if quiet else logger.warning
        try:
            response = requests.post(API_URL.format(token=self._token, method=method), data=data, files=files,
                                     timeout=timeout or self.timeout)
        except Exception as exc:  # network errors embed the URL, which contains the token
            log("Telegram %s failed: %s", method, type(exc).__name__)
            return ApiResult(False, None, None)
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if response.status_code != 200 or not body.get("ok"):
            log("Telegram %s rejected with HTTP %s", method, response.status_code)
            retry = (body.get("parameters") or {}).get("retry_after") if isinstance(body.get("parameters"), dict) else None
            return ApiResult(False, response.status_code, None, retry if isinstance(retry, int) else None)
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


class ChatWorker:
    """One background thread for /chat, so a slow answer never blocks polling. Bounded backlog."""

    def __init__(self, max_pending: int = CHAT_MAX_PENDING) -> None:
        self.capacity = max_pending + 1  # the job being answered plus the ones waiting
        self._jobs: deque = deque()
        self._outstanding = 0
        self._cond = threading.Condition()
        self._thread: Optional[threading.Thread] = None

    def submit(self, job: Callable[[], None]) -> bool:
        with self._cond:
            if self._outstanding >= self.capacity:
                return False
            self._outstanding += 1
            self._jobs.append(job)
            if self._thread is None:
                self._thread = threading.Thread(target=self._loop, name="sari-chat", daemon=True)
                self._thread.start()
            self._cond.notify()
        return True

    def join(self, timeout: Optional[float] = None) -> bool:
        """Wait until every submitted job finished (for tests and shutdown)."""
        with self._cond:
            return self._cond.wait_for(lambda: self._outstanding == 0, timeout)

    def _loop(self) -> None:
        while True:
            with self._cond:
                self._cond.wait_for(lambda: bool(self._jobs))
                job = self._jobs.popleft()
            try:
                job()
            except Exception:  # noqa: BLE001 - one failed answer must not stop the worker
                logger.exception("A /chat answer failed")
            finally:
                with self._cond:
                    self._outstanding -= 1
                    self._cond.notify_all()


class ClaudeClient:
    """Posts a /chat question to the host Claude responder over its Unix socket; None when there is no answer."""

    def __init__(self, socket_path, token_file) -> None:
        self.socket_path = str(socket_path)
        self.token_file = Path(token_file)

    @classmethod
    def from_env(cls, env) -> Optional["ClaudeClient"]:
        if env.get("SARI_CLAUDE_CHAT") != "1":
            return None  # deploy/eyes-bot.sh turns /chat on only when the responder runs
        socket_path, token_file = env.get("SARI_CLAUDE_SOCKET"), env.get("SARI_CLAUDE_TOKEN_FILE")
        if not socket_path or not token_file:
            logger.error("/chat disabled: SARI_CLAUDE_SOCKET and SARI_CLAUDE_TOKEN_FILE are required")
            return None
        if not Path(token_file).is_file():
            logger.warning("/chat disabled: the Claude responder token file is missing")
            return None
        return cls(socket_path, token_file)

    def __call__(self, question: str, context: str, asker: str) -> Optional[str]:
        body = json.dumps({"question": question, "context": context, "asker": asker}).encode()
        conn = None
        try:
            token = self.token_file.read_text(encoding="utf-8").strip()
            conn = UnixHTTPConnection(self.socket_path, timeout=CLAUDE_TIMEOUT_S + 15)
            conn.request("POST", "/ask", body=body,
                         headers={"Content-Type": "application/json", CLAUDE_TOKEN_HEADER: token})
            resp = conn.getresponse()
            status, payload = resp.status, resp.read(64 * 1024)
        except (OSError, http.client.HTTPException) as exc:
            logger.warning("Claude responder unreachable: %s", type(exc).__name__)
            return None
        finally:
            if conn is not None:
                conn.close()
        if status != 200:
            logger.warning("Claude responder answered HTTP %s", status)
            return None
        try:
            answer = json.loads(payload).get("answer")
        except (ValueError, AttributeError):
            return None
        return answer if isinstance(answer, str) and answer.strip() else None


class CommandBot:
    def __init__(self, config: BotConfig, api, *, fetch: Optional[Callable] = None,
                 host_status: Callable[[], dict] = host_status, clock: Callable[[], float] = time.time,
                 ask: Optional[Callable[[str, str, str], Optional[str]]] = None,
                 run_async: Optional[Callable[[Callable[[], None]], bool]] = None) -> None:
        self.config = config
        self.api = api
        self.fetch = fetch or http_fetch(config.host)
        self.host_status = host_status
        self.clock = clock
        self.sleep = time.sleep
        self.username: Optional[str] = None
        self._offset: Optional[int] = None
        self._poll_warned_at = float("-inf")
        self._menu_ok = False
        self._menu_tried_at = float("-inf")
        self.ask = ask
        self.run_async = run_async or (ChatWorker().submit if ask else None)
        self._chat_times: dict = {}

    # identity and menu
    def identify(self) -> None:
        """Learn this bot's @username, so commands addressed to another bot (/status@Other) are ignored."""
        me = self.api.call("getMe", timeout=5)
        if me.ok and isinstance(me.result, dict):
            self.username = me.result.get("username")

    def setup_menu(self) -> bool:
        """Clear old menus (they offered /start and /stop) and publish /status and /capture only."""
        for scope in ("default", "all_private_chats", "all_group_chats", "all_chat_administrators"):
            self.api.call("deleteMyCommands", {"scope": json.dumps({"type": scope})}, timeout=5)
        return self.api.call("setMyCommands", {"commands": json.dumps(self.menu(), ensure_ascii=False)}, timeout=5).ok

    def menu(self) -> list:
        commands = [{"command": c, "description": d} for c, d in COMMANDS]
        commands += [{"command": f"cam{i}", "description": f"Foto: {n.name}"[:256]}
                     for i, n in enumerate(self.config.nodes, start=1)][:99 if self.ask else 100]
        if self.ask:
            commands.append({"command": CHAT_COMMAND[0], "description": CHAT_COMMAND[1]})
        return commands[:100]  # Telegram's limit

    def maybe_setup_menu(self) -> bool:
        """Set the menu once; if Telegram was unreachable, try again every MENU_RETRY_S (never blocks polling long)."""
        if not self._menu_ok and self.clock() - self._menu_tried_at >= MENU_RETRY_S:
            self._menu_tried_at = self.clock()
            self._menu_ok = self.setup_menu()
            if not self._menu_ok:
                logger.warning("Could not update the Telegram command menu; retrying in %d s", MENU_RETRY_S)
        return self._menu_ok

    # polling
    def poll_once(self) -> bool:
        # allowed_updates is stored on the bot token and inherited by every other poller (the brain), so it is
        # always sent as [] (Telegram's default set): a narrower filter would hide the brain's button presses.
        data = {"timeout": POLL_TIMEOUT_S, "allowed_updates": json.dumps([])}
        if self._offset is not None:
            data["offset"] = self._offset
        result = self.api.call("getUpdates", data, timeout=POLL_TIMEOUT_S + 10, quiet=True)
        if not result.ok:
            if self.clock() - self._poll_warned_at >= LOG_THROTTLE_S:
                self._poll_warned_at = self.clock()
                if result.status == 409:
                    logger.warning("Telegram returned 409: another poller (the brain?) or a webhook uses this bot "
                                   "token. Turn the other one off; only one can read the commands.")
                else:
                    logger.warning("Telegram unreachable or rejecting getUpdates (HTTP %s); retrying", result.status)
            return False
        received_at = self.clock()
        for update in result.result or []:
            self._offset = int(update.get("update_id", 0)) + 1
            try:
                self.handle_update(update, received_at=received_at)
            except Exception:
                logger.exception("Telegram command failed")
        return True

    def run(self) -> None:
        self.identify()
        logger.info("Telegram command bot ready for %d node(s): %s", len(self.config.nodes),
                    ", ".join(n.node_id for n in self.config.nodes))
        while True:
            self.maybe_setup_menu()
            if not self.poll_once():
                self.sleep(5)

    # commands
    def handle_update(self, update: dict, received_at: Optional[float] = None) -> None:
        message = update.get("message") or {}
        text = (message.get("text") or "").strip()
        if not text.startswith("/"):
            return
        chat = str((message.get("chat") or {}).get("id"))
        if chat not in self.config.chat_ids:
            logger.warning("Ignored a command from unauthorized chat %s (add it to TELEGRAM_CHAT_ID to allow it)",
                           chat if re.fullmatch(r"-?[0-9]{1,20}", chat) else "?")
            return
        arrived = self.clock() if received_at is None else received_at
        if arrived - float(message.get("date") or 0) > MAX_MESSAGE_AGE_S:
            logger.info("Ignored a command sent while the bot was offline")
            return
        parts = re.match(r"/(\S*)\s*(.*)", text, re.S)
        head, arg = parts.group(1), parts.group(2)
        command, _, addressee = head.partition("@")
        command = command.lower()
        if addressee and self.username and addressee.lower() != self.username.lower():
            return  # /status@OtherBot is for another bot in the same group
        if command in REMOVED_COMMANDS:
            return
        cam = re.fullmatch(r"cam([0-9]{1,3})", command)
        if command == "status":
            self._send_text(chat, self.status_text())
        elif command == "capture":
            self.capture(arg.strip(), chat)
        elif cam and 1 <= int(cam.group(1)) <= len(self.config.nodes):
            self.capture(cam.group(1), chat)
        elif command == "chat":
            self.chat(arg.strip(), chat, message)
        else:
            self._send_text(chat, self.help_text())

    def help_text(self) -> str:
        cams = ", ".join(f"/cam{i}" for i in range(1, len(self.config.nodes) + 1))
        return (HELP_CHAT if self.ask else HELP).format(cams=cams)

    # /chat
    def chat(self, question: str, chat: str, message: dict) -> None:
        reply_to = message.get("message_id")
        if self.ask is None or self.run_async is None:
            return self._send_text(chat, "El chat con Claude no está disponible en esta Jetson.", reply_to)
        if not question:
            return self._send_text(chat, "Escribe tu pregunta después del comando, por ejemplo: "
                                         "/chat ¿están funcionando las cámaras?", reply_to)
        if len(question) > MAX_QUESTION:
            return self._send_text(chat, f"La pregunta es muy larga (máximo {MAX_QUESTION} caracteres).", reply_to)
        sender = message.get("from") or {}
        who = str(sender.get("id") or chat)
        asker = " ".join(str(sender.get("first_name") or "alguien").split())[:64] or "alguien"
        now = self.clock()
        recent = [t for t in self._chat_times.get(who, []) if now - t < 3600]
        if len(recent) >= CHAT_PER_HOUR:
            self._chat_times[who] = recent
            return self._send_text(chat, f"Llegaste al límite de {CHAT_PER_HOUR} preguntas por hora. "
                                         "Intenta más tarde.", reply_to)

        def job() -> None:
            self._send("sendChatAction", {"chat_id": chat, "action": "typing"}, timeout=5)
            answer = self.ask(question, self.status_text(), asker)
            if answer:
                self._send_text(chat, f"🤖 {answer}"[:MAX_REPLY], reply_to)
            else:
                self._send_text(chat, "No pude obtener respuesta de Claude. Intenta de nuevo en un momento.", reply_to)

        if not self.run_async(job):
            return self._send_text(chat, "Claude está ocupado con otras preguntas. Intenta en un minuto.", reply_to)
        self._chat_times[who] = recent + [now]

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
            elif h.get("camera_ok") and h.get("detector_ok") is False:
                lines.append(f"🟠 {node.name} · con imagen pero sin detección (modelo no cargado)")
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

    def capture(self, arg: str, chat: Optional[str] = None) -> None:
        chat = chat or self.config.chat_id
        nodes: List[NodeEndpoint] = list(self.config.nodes)
        if arg:
            if not re.fullmatch(r"[0-9]{1,3}", arg) or not 1 <= int(arg) <= len(nodes):
                listing = "\n".join(f"{i}. {n.name}" for i, n in enumerate(nodes, start=1))
                self._send_text(chat, f"Cámara no válida. Usa /capture o /capture <número>:\n{listing}")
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
        failed = []
        for start in range(0, len(photos), MAX_ALBUM):
            batch = photos[start:start + MAX_ALBUM]
            if len(batch) == 1:
                name, jpeg = batch[0]
                result = self._send("sendPhoto", {"chat_id": chat, "caption": name},
                                    files={"photo": ("camera.jpg", jpeg, "image/jpeg")}, timeout=30)
            else:
                media, files = [], {}
                for i, (name, jpeg) in enumerate(batch):
                    media.append({"type": "photo", "media": f"attach://p{i}", "caption": name})
                    files[f"p{i}"] = (f"p{i}.jpg", jpeg, "image/jpeg")
                result = self._send("sendMediaGroup", {"chat_id": chat,
                                                       "media": json.dumps(media, ensure_ascii=False)},
                                    files=files, timeout=60)
            if not result.ok:
                failed.extend(name for name, _ in batch)
        if failed:
            self._send_text(chat, "No pude enviar las fotos de: " + ", ".join(failed))
        if missing:
            self._send_text(chat, "Sin imagen: " + ", ".join(missing))

    def _send(self, method: str, data: dict, files: Optional[dict] = None, timeout: Optional[float] = None) -> ApiResult:
        """One retry after Telegram's 429 retry_after (capped), so a reply is not silently lost."""
        result = self.api.call(method, data, files=files, timeout=timeout)
        if not result.ok and result.status == 429:
            self.sleep(min(result.retry_after or 1, MAX_RETRY_AFTER_S))
            result = self.api.call(method, data, files=files, timeout=timeout)
        return result

    def _send_text(self, chat: str, text: str, reply_to: Optional[int] = None) -> None:
        data = {"chat_id": chat, "text": text}
        if reply_to is not None:
            data["reply_to_message_id"] = reply_to
            data["allow_sending_without_reply"] = True
        self._send("sendMessage", data)


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    try:
        config = load_bot_config(os.environ.get("EYES_NODES_DIR", "deploy/nodes"),
                                 host=os.environ.get("EYES_NODES_HOST", "127.0.0.1"))
    except ConfigError as exc:
        logger.error("Telegram command bot not started: %s", exc)
        raise SystemExit(2)
    ask = ClaudeClient.from_env(os.environ)
    logger.info("/chat %s", "enabled (host Claude responder)" if ask else "disabled")
    CommandBot(config, TelegramApi(config.token), ask=ask).run()


if __name__ == "__main__":
    main()
