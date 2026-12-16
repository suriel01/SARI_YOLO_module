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
| T4 | S3-S5 | inline (Jetson deploy) | done: /capture confirmed by the owner; /status crashed on an unreadable Jetson thermal zone | `81c8b3e` |
| T5 | S4 | inline | done (RED 2 failed → GREEN) | `a8e10db` |
| T6 | S1-S5 | inline | done (RED 16 failed → GREEN 479); blocker recheck RESOLVED; deployed, 4 nodes 10 FPS, detector_ok true | `02ffc28` |

## Log
- L1 2026-12-16 user: "tambien teng oestos comandos para telegram has que funcionen exepto los de /start y /stop (esos eliminalos)" (screenshot of the bot menu: /start, /stop, /status, /capture). The brain is off, so the Jetson answers. Telegram allows one poller per token: the brain's polling must be off while this bot runs.
- L2 2026-12-16. The owner reported "el /capture si pero el /status no". The bot log showed a TypeError raised from read() on one Jetson thermal zone. Fix `a8e10db`: zones are read one by one, and /status answers with "—" when the host cannot be read.
- L3 2026-12-16. The independent review (3 lenses, each verified) confirmed:
  - **Blocker:** `allowed_updates=["message"]` is stored on the bot token and would hide the brain's callback_query (siren and gates buttons). Polling now always sends `[]`, which resets the stored filter.
  - Advisories, all fixed:
    - Unicode digits in /capture are now rejected cleanly.
    - Albums are split at 10 photos, and failed uploads are reported in the chat.
    - 429 responses are retried once after retry_after.
    - Env files are parsed like compose (export, inline comments).
    - Commands addressed to another bot are ignored.
    - Polling warnings are throttled.
    - Command age is measured on arrival.
    - The menu is retried every 10 min.
    - camera_ok now means a frame was published.
    - /health reports detector_ok.
  - Refuted or not defects: F1/R4 (spec meaning of camera_ok), F4 (the bot needs the node files), F5 (no realistic frame breaks restore_aspect).
- L4 2026-12-16 owner: "Sí, ya contesta". /status and /capture are confirmed working in Telegram after `02ffc28`.
