# Feature: telegram-commands
Objective: answer the Telegram bot's /status and /capture from the Jetson while the brain is off; drop /start and /stop.
Branch: `feat/camera-sources` (Eyes). Test runner: `.venv/bin/pytest -q`.

## Specs
- S1 Each node serves `/health` (stream token required) with measured values only: camera ok (a frame in the last 10 s), last frame age, FPS, detections, alert route, uptime. Unknown values are null.
- S2 One bot per Jetson reads every node file in `deploy/nodes/*.env` (read-only). The node files must share one bot token and chat id; otherwise it refuses to start without printing secrets.
- S3 "tambien teng oestos comandos para telegram has que funcionen exepto los de /start y /stop (esos eliminalos)". The menu offers only /status and /capture; /start and /stop get no reply; only TELEGRAM_CHAT_ID is answered; commands older than 120 s are not answered late.
- S4 /status lists each camera (online with FPS, no image for N s, not answering) and the Jetson RAM, temperature and uptime (`—` when unknown). /capture sends one album of every camera with an image, `/capture <n>` one camera, and names the cameras without an image.
- S5 `deploy/eyes-bot.sh up|down|restart|ps|logs` runs it as `sari_eyes_bot`: unprivileged, read-only root, host network, no published port.

## Tasks
| ID | Specs | Route | Status | Commit |
|---|---|---|---|---|
| T1 | S1 | inline | done (RED 5 failed → GREEN) | see log |
| T2 | S2-S4 | inline | done (RED collection error → GREEN 29) | see log |
| T3 | S5 | inline | done (7 tests, written right after the script: not RED-first) | see log |
| T4 | S3-S5 | inline (Jetson deploy) | pending | |

## Log
- L1 2026-12-16 user: "tambien teng oestos comandos para telegram has que funcionen exepto los de /start y /stop (esos eliminalos)" (screenshot of the bot menu: /start, /stop, /status, /capture). The brain is off, so the Jetson answers. Telegram allows one poller per token: the brain's polling must be off while this bot runs.
