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

## Tasks
| ID | Specs | Route | Status | Evidence |
|---|---|---|---|---|
| T1 | S1, S2 | inline | pending | |
| T2 | S3 | inline | pending | |
| T3 | S4 | inline | pending | |
| T4 | S6 | inline (brain repo) | pending | |
| T5 | S5 | inline (Jetson deploy) | pending | |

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
