# Feature: camera sources (connect any camera or DVR channel as an Eyes node)
Objective: let one Jetson run several Eyes nodes, each pointed at any RTSP camera or DVR channel, and connect the 4 home DVR cameras now.
Branch: `feat/camera-sources` (from `feat/vision-tracking-zones`). Delivery: ask-on-risk. Tests: `.venv/bin/pytest -q`.

## Specs
- S1 Camera source is configurable ("la idea es que el sistema sea muy versatil, lo pueda conectar a diferentes canales y camaras").
  - `CAMERA_RTSP_URL`, when set, is used as is.
  - Otherwise the URL is built from:
    - `CAMERA_IP`;
    - `CAMERA_PORT` (default 554);
    - `CAMERA_CHANNEL` (default 1);
    - `CAMERA_STREAM` `main|sub` (default `main`);
    - `CAMERA_PROFILE` `hikvision|dahua` (default `hikvision`), or a custom `CAMERA_RTSP_PATH` template with `{channel}` and `{stream}`.
  - `CAMERA_USER` / `CAMERA_PASS` are percent-encoded in the URL (the DVR password contains `@`).
  - Without the new variables the URL is exactly today's (`/Streaming/Channels/101`).
  - Invalid values fail with `ConfigError`, which never contains secrets.
- S2 `redact_url` never prints any part of the credentials, also when the password contains `@`.
- S3 `CAMERA_PTZ` (default `true`):
  - `false` means the node has no PTZ: PTZ and tracking commands are refused and logged, and the camera is never moved.
  - PTZ uses `CAMERA_CHANNEL` as its ISAPI channel.
- S4 Several nodes on one Jetson:
  - Each camera is a node with its own env file `deploy/nodes/<node_id>.env` (gitignored).
  - `deploy/eyes-node.sh up|down|logs|ps <node_id>` runs it as its own compose project, with a unique container name, stream port and alert queue, and the shared model cache.
- S5 Connect the 4 home DVR cameras ("tengo una capturadora con 4 camaras en mi casa ... coenctalas lenvanta los contenedores en la jetson").
  - DVR `<DVR LAN IP>`, channels 1–4, credentials from the owner's private camera config (never printed or committed).
  - Each camera is a node with a running container on the Jetson that reads frames from its channel.
- S6 (brain) Each new node needs a brain identity: an MQTT user in `mosquitto/config/passwd` and a key in `SARI_NODE_KEYS`. The owner provisions it with a script that never prints secrets. The brain must be running for alerts to arrive.
- S7 (added 2026-12-16, L5) "quiero que lo ojos no dependan del cerebro y manden las alertas a telegram, quiero esa flesibilidad en mi sistema". `ALERT_ROUTE=brain|both|telegram` (default `brain`, unchanged behavior). With `telegram` no brain setting is required and no MQTT command listener starts. Telegram alerts carry the snapshot as a photo and are rate-limited per event type (`TELEGRAM_MIN_INTERVAL_S`, default 60).
- S8 (added 2026-12-16, L7) `CAMERA_ASPECT=W:H` restores the real proportions of anamorphic streams before detection, zones and the stream, keeping about the same pixel count (960x1080 → 1358x764; stretching to 1920x1080 dropped the nodes from ~14 to ~8 FPS). Unset or `native` keeps frames as sent; invalid values fail closed.

## Tasks
| ID | Specs | Route | Status | Evidence |
|---|---|---|---|---|
| T1 | S1, S2 | inline | done (RED 29 → GREEN) | `b4c96b3` |
| T2 | S3 | inline | done (with T1) | `b4c96b3` |
| T3 | S4 | inline | done (RED 11 → GREEN; compose renders) | `7f8c236` |
| T4 | S6 | inline (brain repo) | script done (RED 6 → GREEN); owner run pending | brain `7de46ef` on `feat/eye-node-provisioning` |
| T6 | S7 | inline | done (RED: collection error → GREEN 27) | see commit |
| T7 | S8 | inline | done (RED: collection error → GREEN 25) | see commit |
| T5 | S5 | inline (Jetson deploy) | containers up and streaming; brain identity pending | see L4 |

## Log
- L1 (2026-12-16) owner: "tengo una capturadora con 4 camaras en mi casa, las credenciales estan en el proyecto yolo, buscalas y coenctalas lenvanta los contenedores en la jetson"
- L2 owner, asked whether to connect to SARI or to the YOLO_Security stack: "la idea es que el sistema sea muy versatil, lo pueda conectar a diferentes canales y camaras, y ahorita quiero coenctar esas 4 camaras"
- L3 Findings.
  - The DVR is `<DVR LAN IP>` (RTSP 554 and HTTP 80 open from the Jetson), Hikvision-style paths `/Streaming/Channels/{1..4}01`.
  - Its credentials sit in git in the private repo `suriel01/YOLO_Security`, so rotating them is advised.
  - The Jetson has no SARI containers running and no Eyes `.env`. Image `sari-modulo_ojo:latest` exists; `model_cache` holds `yolo26n.engine/.pt`, owned by root. `sudo` needs a password.
  - The brain is not running on the laptop (broker `192.168.1.71:1883` unreachable).
  - The Vision Qro containers are stopped and stay untouched.
  - The untracked `~/SARI_YOLO_module/intrucciones.md` on the Jetson still holds the old `sari_operator` MQTT password in plain text.
- L4 T5 on the Jetson (2026-12-16).
  - The branch was shipped as a git bundle; the Jetson checkout is now on `feat/camera-sources`.
  - Image `sari-eyes:local` is a local overlay on `sari-modulo_ojo:latest` (ultralytics 8.4.150, TensorRT 10.7; no `lap`, so `TRACKER=off`), so nothing was downloaded. The pinned Dockerfile build needs approval to pull the base image.
  - Node files `deploy/nodes/DVR-Cam{1..4}.env` (0600):
    - channels 1–4, main stream, `CAMERA_PTZ=false`, ports 8081–8084;
    - the camera credentials were copied from `settings.yaml` without being printed;
    - `MQTT_PASSWORD`, `SARI_NODE_KEY` and `TELEGRAM_*` are `<pending>`.
  - All 4 containers run at 11–15 FPS each. The TensorRT engine loaded, and each node uses about 0.8 GB.
  - Jetson totals: RAM 5.6/7.6 GB, GPU 97 %, CPU about 55 %. Vision Qro cannot run at the same time.
  - Authenticated `/snapshot` returns 200 with 960x1080 frames showing the DVR overlays "Camera 01".."04"; without the token it returns 401.
  - MQTT shows "connection refused", because the brain is down.
- L5 2026-12-16, user: "si entiendo eso por ahora el cerebro se queda sin conexion pero quiero que lo ojos no dependan del cerebro y manden las alertas a telegram, quiero esa flesibilidad en mi sistema." This adds S7 / T6. The user also asked for remote access from outside the house; rootless Tailscale was installed on the laptop and the Jetson (not part of this repo).
- L6 2026-12-16. The owner rotated the Telegram bot token and ran the provisioning script on the laptop; no secret was printed.
  - All four nodes (DVR-Cam1..4) were recreated on image `sari-eyes:local` built from `b12a7a7`, with `ALERT_ROUTE=telegram`.
  - Each node logged "running without the brain" and showed no MQTT attempts and no errors, at 11–15 FPS.
  - The Telegram test message from DVR-Cam1 was delivered. The photo alert on a real detection is not yet observed.
  - RAM is 5.6/7.6 GB.
  - Remote access: rootless Tailscale; SSH to `sari-jetson` (<tailnet IP>) works through the tailnet, but only the LAN path has been tested.
- L7 2026-12-16. The owner stood in front of a camera for more than 5 s and was not detected.
  - Diagnosis over the Tailscale tunnel:
    - On Ultralytics `bus.jpg`, the TensorRT engine finds people at 0.86, 0.90 and 0.92 (and 0.53).
    - The same image squashed to half width drops to 0.79 and 0.27, and two people are lost.
    - The DVR main stream is 960x1080 at 23 fps, which is anamorphic 16:9.
    - With `CONFIDENCE_THRESHOLD` at 0.70, people were filtered out.
  - Fix: S8 / T7. Keep the threshold at 0.70 until the corrected confidence is observed.
