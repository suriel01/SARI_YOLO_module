# SARI Eyes module (Jetson vision node)

Vision node of SARI (Sistema Autónomo de Respuesta a Intrusiones). It runs on an NVIDIA Jetson
Orin, detects people with YOLO26n (TensorRT FP16), keeps them centred with a Hikvision PTZ camera,
serves an authenticated MJPEG stream and reports intrusions and camera tampering to the
**SARI Brain** ([SARI_brain_agent_module](https://github.com/suriel01/SARI_brain_agent_module)).
The brain, not this node, decides whether the siren sounds.

```mermaid
flowchart LR
    CAM[Hikvision PTZ] -- RTSP/TCP --> CAP[capture]
    CAP --> DET[detector YOLO26n] --> APP[app loop]
    APP -- ISAPI 25 Hz --> CAM
    APP --> TAMP[tamper]
    APP --> Q[(alert_queue on disk)]
    Q -- "POST /api/alerts/event + X-SARI-Node-Key" --> BRAIN[SARI Brain :7000]
    Q -- "sari/nodes/&lt;id&gt;/alerts (QoS 1, fallback)" --> MQTT[(Brain broker)]
    Q -- "brain unreachable 30 s" --> TG[Telegram]
    MQTT -- "sari/nodes/&lt;id&gt;/ptz|tracking|config" --> APP
    APP --> STREAM["MJPEG :8080 (token)"]
```

## Layout

| Path | Purpose |
|------|---------|
| `camara_ptz.py` | Container entry point (`sari_eyes.app.main`) |
| `jetson_telemetry.py` | Host telemetry agent entry point (`sari_eyes.telemetry.main`) |
| `telegram_alert.py` | CLI to send a test Telegram message |
| `sari_eyes/config.py` | Environment loading; fails closed on missing variables |
| `sari_eyes/capture.py` | Threaded RTSP capture with reconnect watchdog |
| `sari_eyes/detector.py` | YOLO loading (TensorRT engine cache) and person detection |
| `sari_eyes/ptz.py` | Hikvision ISAPI control, tracking speeds, manual pulses |
| `sari_eyes/intrusion.py` | "person present ≥ 5 s" alert timing |
| `sari_eyes/tamper.py` | RTSP loss, black, occluded and frozen frame detection |
| `sari_eyes/alerts.py`, `alert_queue.py` | Alert payloads; persistent queue, retry/backoff, Telegram fallback |
| `sari_eyes/telegram_alerts.py` | Direct Telegram photo alerts for `ALERT_ROUTE=telegram` or `both` (rate-limited per event type) |
| `sari_eyes/commands.py` | Validation of MQTT commands |
| `sari_eyes/stream.py` | Token-protected MJPEG/snapshot server |
| `sari_eyes/transport/` | REST (node key) and MQTT (per-node topics, TLS) transports |
| `deploy/` | systemd unit and env template for the telemetry agent |
| `spec/` | Functional specs (Spanish) |

## Configuration

Copy `.env.example` to `.env` (never committed) and fill every `<placeholder>`; the node refuses to
start when one is missing. Key rules:

- `MQTT_USER` must equal `JETSON_NODE_ID` (broker ACL `sari/nodes/%u/...`), e.g. `Jetson-PTZ_1`.
- `SARI_NODE_KEY` is this node's entry in the brain's `SARI_NODE_KEYS` (`node_id:key`).
- `CEREBRO_HTTP_EVENT_URL` points at the brain API, port 7000: `http://<brain>:7000/api/alerts/event`.
- `EYES_STREAM_TOKEN` (≥ 16 chars) protects `/mjpeg` and `/snapshot` (header `X-SARI-Stream-Token`
  or `?token=`). Register the brain's `stream_url` as `http://<jetson>:8080/mjpeg?token=<token>`.
- Optional `MQTT_TLS_CA=/path/ca.crt` enables TLS (default port 8883).
- `PTZ_AUTO_TRACKING_ALLOWED` (default `false`): the camera never moves on its own. The node boots with
  auto-tracking off; with `true`, only a live (non-retained) command can turn it on: `sari/nodes/<id>/tracking`
  `{"enabled": true}` or `sari/nodes/<id>/config` `{"ptz_tracking": true}`. Disabling is always accepted. Manual PTZ commands are not affected.
- Camera source (any RTSP camera or DVR channel):
  - `CAMERA_RTSP_URL` is used as is.
  - Otherwise the URL is built from `CAMERA_IP`, `CAMERA_USER`, `CAMERA_PASS` (percent-encoded, so `@` or `:` in a password is fine), `CAMERA_PORT` (554), `CAMERA_CHANNEL` (1) and `CAMERA_STREAM` (`main`|`sub`).
  - `CAMERA_PROFILE` picks the path: `hikvision` (default, `/Streaming/Channels/<ch>01`) or `dahua` (`/cam/realmonitor?channel=<ch>&subtype=0`). A custom path is a template in `CAMERA_RTSP_PATH`, such as `/live/ch{channel}/{stream}`.
  - `CAMERA_PTZ` (default `true`): set `false` for DVR channels and fixed cameras. PTZ and auto-tracking commands are then refused and the camera is never moved. With PTZ on, ISAPI uses `CAMERA_CHANNEL`.
  - `CAMERA_ASPECT` (default unset): `W:H` such as `16:9` for anamorphic streams. Many DVRs send 960x1080 for a 16:9 scene; people then look half as wide and the detector's confidence drops. Each frame is resized to the real proportions, with about the same pixel count, before detection, zones and the live stream.
- `TRACKER` (default `bytetrack`; `botsort` or `off`): multi-object tracker that gives each person a
  stable `track_id`. The tracker resets whenever the camera starts moving (pan, tilt or zoom) or the
  RTSP stream reopens. It needs `lap` (pinned in `requirements.txt`); rebuild the image after pulling.
- Zones, lines and loitering times come from the brain on `sari/nodes/<id>/config` (spec 003 §5.3.1). With
  zones enabled they replace the whole-frame 5 s rule; they pause while the camera moves and 2 s after.
- Old names `MQTT_PASS`, `MQTT_PORT` and `CEREBRO_PORT_HTTP` are rejected with a rename hint.

## Run (Jetson)

```bash
sudo mkdir -p model_cache alert_queue && sudo chown -R 10001:10001 model_cache alert_queue
docker compose up --build -d
docker compose logs -f
docker compose down
```

The container runs as the unprivileged `sari` user (uid 10001) with all capabilities dropped. The
base image is pinned by tag and digest; bump it deliberately (a new TensorRT invalidates the cached
`model_cache/yolo26n.engine`).

Telemetry agent (host): install `deploy/sari-jetson.service`, create `/etc/sari/jetson.env` from
`deploy/jetson.env.example` (root:root, 0600) and `sudo systemctl enable --now sari-jetson`.

## Tests

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q
```

Tests mock the camera, YOLO, the broker and HTTP; they do not need a Jetson.

## Alert routes

`ALERT_ROUTE` decides where a node sends its alerts:

- `brain` (default): REST, then MQTT; a Telegram text only when the brain has been unreachable for 30 s.
- `both`: the brain, plus a Telegram photo of every alert straight from the node (each route has its own queue and retries).
- `telegram`: the node works without the brain. It needs only the camera, `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`; it takes no zone or PTZ commands, so it alerts on presence (the intrusion timer) and on camera tamper.

Direct Telegram alerts send at most one alert per event type every `TELEGRAM_MIN_INTERVAL_S` (default 60).

## Telegram commands

`deploy/eyes-bot.sh up` starts one small container (`sari_eyes_bot`, no GPU, no published port) that answers the Telegram bot for every node on the Jetson:

- `/status`: each camera (🟢 with its FPS, 🔴 no image for N s, ⚫ not answering) plus the Jetson's RAM, temperature and uptime. Values that cannot be measured show `—`.
- `/capture`: the current picture of every camera, in albums of up to 10 (failed uploads are reported in the chat);
- `/cam1` … `/camN`: the picture of one camera (one command per node file, listed in the menu with the camera name); `/capture 2` sends only the second one (node files in name order).

It reads `deploy/nodes/*.env` read-only; every node must share one `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. `TELEGRAM_CHAT_ID` may list several chats (for example the owner and a family group, `12345,-100777`): with `ALERT_ROUTE=telegram` or `both` every listed chat gets the alerts (each with its own queue), and every listed chat can use the commands (with `ALERT_ROUTE=brain` the node's own "brain unreachable" text goes to the first chat only); the bot replies in the chat that asked and logs the id of any other chat it ignores, so it can be added. Keep the group's privacy mode on in BotFather, so the bot only sees commands. If Telegram turns the group into a supergroup, its id changes: the bot logs the new id, which must be added. After editing node files, run `deploy/eyes-bot.sh up` again: it recreates the bot, which reads them only at start. On start it replaces the bot's command menu with `/status`, `/capture`, one `/camN` per camera and, when the responder runs, `/chat` (older menus with `/start` and `/stop` are cleared). Telegram allows one reader per bot token: while this bot runs, keep the brain's Telegram polling (`TELEGRAM_POLLING_ENABLED`) off, or both get HTTP 409 (logged).

### `/chat` with the Jetson's Claude

`/chat <question>` (up to 500 characters) sends the question and the current `/status` text to Claude Code on the Jetson host and replies to the message in the same chat. Start the host responder first; `deploy/eyes-bot.sh up` offers `/chat` only when it finds the responder running:

```bash
claude setup-token   # once, on the Jetson: a long-lived token for unattended use
mkdir -p ~/.config/sari-eyes && (umask 077; cat > ~/.config/sari-eyes/claude-oauth.token)   # paste it, Enter, Ctrl+D
deploy/claude-responder.sh start   # safe to repeat (cron); stop and status work too
deploy/eyes-bot.sh up
```

The responder (`sari_eyes.claude_responder`, standard library only) runs `claude -p --tools "" --strict-mcp-config --setting-sources "" --no-session-persistence` in an empty temporary directory with a minimal environment: no tools, no MCP servers, no settings files. A question can only produce text; it cannot run commands, read files or act on hardware. It answers one question at a time (60 s limit, others are told Claude is busy), and each person may ask 10 questions per hour.

The bot reaches it over a Unix socket in `~/.local/state/sari-eyes/run/` (mode 700, mounted read-only into the bot container, which runs as the same user), so other users and containers on the host network can neither reach it nor take its place. They also share a random token in `~/.config/sari-eyes/claude-responder.token` (0600). Each answer counts against the Claude subscription signed in on the Jetson. Without `claude-oauth.token` the responder uses the interactive sign-in, which expires.

Each node serves `/health` (JSON, same stream token) with what it measured: camera ok (a frame analyzed and published in the last 10 s), detector loaded, last frame age, FPS, detections, alert route and uptime.

The bot always polls with `allowed_updates=[]`. Telegram stores that filter on the bot token for every poller, so a narrower one would hide the brain's inline-button presses (siren, gates) once the brain polls again.

## Several cameras on one Jetson

Each camera or DVR channel runs as its own node: its own id, MQTT user, node key, stream port and alert queue. All nodes share the image and a read-only model cache.

1. Get the node's MQTT password and node key from the brain owner. In the brain repo, run `scripts/add-eye-node.sh <node_id>`.
2. Copy `deploy/nodes/node.env.example` to `deploy/nodes/<node_id>.env` and fill it in. Use a free `STREAM_HOST_PORT` per node, and set `CAMERA_PTZ=false` for DVR channels. Then `chmod 600` the file.
3. Start the node:

   ```bash
   deploy/eyes-node.sh up <node_id>
   ```

   `down`, `restart`, `ps` and `logs` work the same way.

Each node is a compose project `eye-<node_id>` with the container `sari_eye_<node_id>`. The env files and the `data/` folder under `deploy/nodes/` are gitignored.
