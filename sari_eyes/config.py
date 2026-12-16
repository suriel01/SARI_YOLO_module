"""Environment configuration for the SARI Eyes node.

Every secret and every deployment address is required: a missing value stops the node with a
clear ConfigError instead of silently falling back to a baked-in default.
"""
from __future__ import annotations

import os
import re
import string
from urllib.parse import quote
from dataclasses import dataclass, field
from typing import Mapping, Optional, Tuple


class ConfigError(RuntimeError):
    """Raised when the environment is incomplete or inconsistent. Never contains secret values."""


# Old names that earlier versions read. They are rejected so a stale .env fails loudly.
LEGACY_NAMES = {
    "MQTT_PASS": "MQTT_PASSWORD",
    "MQTT_PORT": "MQTT_BROKER_PORT",
    "CEREBRO_PORT_HTTP": "CEREBRO_HTTP_EVENT_URL",
}


MIN_STREAM_TOKEN_LENGTH = 16


def _value(env: Mapping[str, str], name: str) -> Optional[str]:
    raw = env.get(name)
    if raw is None:
        return None
    raw = raw.strip()
    return raw or None


def require(env: Mapping[str, str], name: str) -> str:
    value = _value(env, name)
    if value is None:
        raise ConfigError(f"Missing required environment variable {name} (see .env.example)")
    return value


def optional(env: Mapping[str, str], name: str, default: Optional[str] = None) -> Optional[str]:
    value = _value(env, name)
    return default if value is None else value


def as_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = optional(env, name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer") from None


def as_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = optional(env, name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a number") from None


_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def as_bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = optional(env, name)
    if raw is None:
        return default
    lowered = raw.lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise ConfigError(f"{name} must be true or false")


TRACKERS = {"bytetrack": "bytetrack.yaml", "botsort": "botsort.yaml", "off": None}


def tracker_config(env: Mapping[str, str]) -> Optional[str]:
    name = (optional(env, "TRACKER", "bytetrack") or "").lower()
    if name not in TRACKERS:
        raise ConfigError(f"TRACKER must be one of {', '.join(TRACKERS)}")
    return TRACKERS[name]


def _reject_legacy_names(env: Mapping[str, str]) -> None:
    for legacy, canonical in LEGACY_NAMES.items():
        if _value(env, legacy) is not None:
            raise ConfigError(f"{legacy} is no longer read; rename it to {canonical}")


# Greedy up to the last "@" before the first "/": a password may itself contain "@".
_CREDENTIALS_IN_URL = re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*://)[^/\s]*@", re.IGNORECASE)


def redact_url(url: str) -> str:
    """Strip user:password from a URL so it can be logged."""
    return _CREDENTIALS_IN_URL.sub(r"\g<scheme>***@", url)


# brain: alerts go to the brain (Telegram text only as a fallback); both: brain and a direct Telegram photo;
# telegram: the node works without the brain and sends every alert to Telegram itself.
ALERT_ROUTES = ("brain", "both", "telegram")
CAMERA_PROFILES = ("hikvision", "dahua")
CAMERA_STREAMS = ("main", "sub")
MAX_CAMERA_CHANNEL = 999


def camera_path(profile: str, channel: int, stream: str, template: Optional[str] = None) -> str:
    """RTSP path of one camera or DVR channel. Hikvision: channel 3 main is /Streaming/Channels/301."""
    if template is not None:
        return template.format(channel=channel, stream=stream)
    if profile == "dahua":
        return f"/cam/realmonitor?channel={channel}&subtype={0 if stream == 'main' else 1}"
    return f"/Streaming/Channels/{channel}{'01' if stream == 'main' else '02'}"


def _camera_path_template(env: Mapping[str, str]) -> Optional[str]:
    template = optional(env, "CAMERA_RTSP_PATH")
    if template is None:
        return None
    try:
        names = {field for _, field, _, _ in string.Formatter().parse(template) if field is not None}
    except ValueError:
        names = {"?"}
    if not template.startswith("/") or not names <= {"channel", "stream"}:
        raise ConfigError("CAMERA_RTSP_PATH must start with / and may only use {channel} and {stream}")
    return template


def _choice(env: Mapping[str, str], name: str, choices: tuple) -> str:
    value = optional(env, name, choices[0]).lower()
    if value not in choices:
        raise ConfigError(f"{name} must be one of {', '.join(choices)}")
    return value


def _ranged_int(env: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    value = as_int(env, name, default)
    if not low <= value <= high:
        raise ConfigError(f"{name} must be between {low} and {high}")
    return value


_ASPECT = re.compile(r"^(\d{1,3}):(\d{1,3})$")


def _camera_aspect(env: Mapping[str, str]) -> Optional[float]:
    """CAMERA_ASPECT=W:H (e.g. 16:9) for streams whose pixels are not square; empty or "native" leaves frames as sent."""
    raw = (optional(env, "CAMERA_ASPECT") or "").strip().replace(" ", "")
    if raw.lower() in ("", "native"):
        return None
    match = _ASPECT.match(raw)
    width, height = (int(match.group(1)), int(match.group(2))) if match else (0, 0)
    if not width or not height or not 0.25 <= width / height <= 4:
        raise ConfigError("CAMERA_ASPECT must be W:H with whole numbers between 1:4 and 4:1 (e.g. 16:9), or native")
    return width / height


_CHAT_ID = re.compile(r"^-?[0-9]{1,20}$")


def parse_chat_ids(raw: str) -> Tuple[str, ...]:
    """TELEGRAM_CHAT_ID: one chat id or a comma-separated list (groups are negative); order kept, duplicates dropped."""
    ids = [part.strip() for part in raw.split(",")]
    if not ids or any(not _CHAT_ID.match(i) for i in ids):
        raise ConfigError("TELEGRAM_CHAT_ID must be one chat id or a comma-separated list of chat ids (integers)")
    return tuple(dict.fromkeys(ids))


def _non_negative(env: Mapping[str, str], name: str, default: float) -> float:
    value = as_float(env, name, default)
    if value < 0:
        raise ConfigError(f"{name} must be zero or more")
    return value


@dataclass(frozen=True)
class Settings:
    node_id: str
    mqtt_host: Optional[str]  # brain settings are None with ALERT_ROUTE=telegram
    mqtt_port: int
    mqtt_user: Optional[str]
    mqtt_password: Optional[str] = field(repr=False)
    telegram_token: str = field(repr=False)
    telegram_chat_id: str = field(repr=False)  # the first of telegram_chat_ids
    node_key: Optional[str] = field(repr=False)
    cerebro_http_event_url: Optional[str]
    stream_token: str = field(repr=False)
    mqtt_tls_ca: Optional[str] = None
    stream_bind: str = "0.0.0.0"
    node_ip: Optional[str] = None
    confidence_threshold: float = 0.70
    stream_port: int = 8080
    # The camera never moves on its own unless the owner opts in (it blurred the image before).
    ptz_auto_tracking_allowed: bool = False
    tracker: Optional[str] = "bytetrack.yaml"  # Ultralytics tracker config; None disables tracking ids
    # Camera source (camera-sources S1/S3): any RTSP camera or DVR channel.
    camera_ip: Optional[str] = None
    camera_user: Optional[str] = None
    camera_password: Optional[str] = field(default=None, repr=False)
    camera_port: int = 554
    camera_channel: int = 1
    camera_path: str = "/Streaming/Channels/101"
    camera_rtsp_url: Optional[str] = field(default=None, repr=False)  # may carry credentials
    camera_ptz: bool = True
    camera_aspect: Optional[float] = None  # W/H the frames are stretched to; None keeps them as sent
    node_name: str = ""  # display name (JETSON_NODE_NAME); empty means the node id
    telegram_chat_ids: Tuple[str, ...] = field(default=(), repr=False)  # every chat that gets alerts
    alert_route: str = "brain"
    telegram_min_interval_s: float = 60.0  # per event type, direct Telegram alerts only

    @property
    def rtsp_url(self) -> str:
        if self.camera_rtsp_url is not None:
            return self.camera_rtsp_url
        # Percent-encode the credentials: a DVR password with "@" or ":" would otherwise break the URL.
        userinfo = f"{quote(self.camera_user or '', safe='')}:{quote(self.camera_password or '', safe='')}"
        return f"rtsp://{userinfo}@{self.camera_ip}:{self.camera_port}{self.camera_path}"


def load_settings(env: Optional[Mapping[str, str]] = None) -> Settings:
    env = os.environ if env is None else env
    _reject_legacy_names(env)

    node_id = require(env, "JETSON_NODE_ID")
    chat_ids = parse_chat_ids(require(env, "TELEGRAM_CHAT_ID"))
    alert_route = _choice(env, "ALERT_ROUTE", ALERT_ROUTES)
    brain = require if alert_route != "telegram" else optional  # a Telegram-only node needs no brain
    mqtt_user = brain(env, "MQTT_USER")
    if mqtt_user is not None and mqtt_user != node_id:
        # The broker ACL only lets user <id> publish on sari/nodes/<id>/..., so any other user is denied.
        raise ConfigError("MQTT_USER must equal JETSON_NODE_ID (broker ACL pattern sari/nodes/%u/...)")

    tls_ca = optional(env, "MQTT_TLS_CA")
    if tls_ca is not None and not os.path.isfile(tls_ca):
        raise ConfigError("MQTT_TLS_CA must point to an existing CA certificate file")

    stream_token = require(env, "EYES_STREAM_TOKEN")
    if len(stream_token) < MIN_STREAM_TOKEN_LENGTH:
        raise ConfigError(f"EYES_STREAM_TOKEN must be at least {MIN_STREAM_TOKEN_LENGTH} characters")

    full_url = optional(env, "CAMERA_RTSP_URL")
    if full_url is not None and not full_url.lower().startswith(("rtsp://", "rtsps://")):
        raise ConfigError("CAMERA_RTSP_URL must be an rtsp:// or rtsps:// URL")
    camera_ptz = as_bool(env, "CAMERA_PTZ", True)
    # A built URL needs the address and credentials; so does PTZ (Hikvision ISAPI on the same device).
    read = require if full_url is None or camera_ptz else optional
    stream = _choice(env, "CAMERA_STREAM", CAMERA_STREAMS)
    channel = _ranged_int(env, "CAMERA_CHANNEL", 1, 1, MAX_CAMERA_CHANNEL)

    return Settings(
        node_id=node_id,
        camera_ip=read(env, "CAMERA_IP"),
        camera_user=read(env, "CAMERA_USER"),
        camera_password=read(env, "CAMERA_PASS"),
        camera_port=_ranged_int(env, "CAMERA_PORT", 554, 1, 65535),
        camera_channel=channel,
        camera_path=camera_path(_choice(env, "CAMERA_PROFILE", CAMERA_PROFILES), channel, stream,
                                _camera_path_template(env)),
        camera_rtsp_url=full_url,
        camera_ptz=camera_ptz,
        camera_aspect=_camera_aspect(env),
        node_name=optional(env, "JETSON_NODE_NAME", node_id),
        telegram_chat_ids=chat_ids,
        alert_route=alert_route,
        telegram_min_interval_s=_non_negative(env, "TELEGRAM_MIN_INTERVAL_S", 60.0),
        mqtt_host=brain(env, "MQTT_BROKER_HOST"),
        mqtt_port=as_int(env, "MQTT_BROKER_PORT", 8883 if tls_ca else 1883),
        mqtt_user=mqtt_user,
        mqtt_password=brain(env, "MQTT_PASSWORD"),
        telegram_token=require(env, "TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=chat_ids[0],
        node_key=brain(env, "SARI_NODE_KEY"),
        cerebro_http_event_url=brain(env, "CEREBRO_HTTP_EVENT_URL"),
        stream_token=stream_token,
        mqtt_tls_ca=tls_ca,
        stream_bind=optional(env, "STREAM_BIND", "0.0.0.0"),
        node_ip=optional(env, "JETSON_NODE_IP"),
        confidence_threshold=as_float(env, "CONFIDENCE_THRESHOLD", 0.70),
        stream_port=as_int(env, "STREAM_PORT", 8080),
        ptz_auto_tracking_allowed=as_bool(env, "PTZ_AUTO_TRACKING_ALLOWED", False),
        tracker=tracker_config(env),
    )
