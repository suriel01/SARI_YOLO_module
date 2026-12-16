# Feature: family-group
Objective: the Telegram bot works in a family group (status, captures, one camera, Claude chat) and alerts reach the group too.
Branch: `feat/camera-sources` (Eyes). Test runner: `.venv/bin/pytest -q`. Delivery: local work-unit commits; push/PR are the owner's call.

## Specs
- S1 `TELEGRAM_CHAT_ID` accepts a comma-separated list of chat ids (each an integer, groups are negative). Every listed chat receives the node's alerts, with its own queue and retries (decision 2026-12-16: "Sí, al grupo"). A single id keeps working as before.
- S2 The command bot answers every listed chat and replies in the chat the command came from; any other chat is ignored and its id is logged so the owner can authorize it.
- S3 "añade un comando para solicitar captura de una camara en especifico": `/cam1` … `/camN`, one per node file in name order, listed in the menu with the camera name.
- S4 "un comando /chat para que claude conteste, usa el claude de la jetson para que tambien conteste en el grupo": `/chat <pregunta>` relays the question and the current /status text to Claude Code running on the Jetson host with no tools, no MCP servers and no user settings (`claude -p --tools "" --strict-mcp-config --setting-sources "" --no-session-persistence`). Limits: 500 characters, one answer at a time, 60 s, 10 questions per person per hour. Claude never runs a physical action.
- S5 The Claude responder runs on the Jetson host (not in the bot container), listens on a Unix socket in a 0700 folder of the host user (review 2026-12-16: a loopback TCP port could be taken by another tenant on the shared host network), requires a shared token file (0600), and authenticates with a long-lived `claude setup-token` OAuth token kept in a 0600 file (the interactive login on the Jetson expired 2026-12-09..12).

## Tasks
| ID | Specs | Route | Status | Commit |
|---|---|---|---|---|
| T1 | S1-S3 | inline | done (RED 16 failed → GREEN 496) | see commit |
| T2 | S4-S5 | inline | done (RED 17+17 failed → GREEN 530) | see commit |
| T2b | S1, S4-S5 | inline | done: review fixes (RED 13 failed + 5 errors → GREEN 539) | see commit |
| T3 | S1-S5 | inline (Jetson deploy + owner creates the group) | done: S1-S3 confirmed by the owner; S4-S5 deployed and confirmed by the owner in the group | see L5-L7 |

## Log
- L1 2026-12-16 user: "despues, ya que no hay nadie en casa. vamos a crear un grupo familiar donde conteste el bot en el grupo y se puedan solicitar capturas y estatus, añade un comando para solicitar captura de una camara en especifico y un comando /chat para que claude conteste, usa el claude de la jetson para que tambien conteste en el grupo. Como lo cofigurarias?" A design was proposed: privacy mode on, chat allow-list, /cam1-N, a tool-less host responder. User: "Sí, al grupo" (alerts go to the group too).
- L2 Probe on the Jetson: `claude -p --tools ""` refused with "this login reached its time limit and cannot be renewed ... use `claude setup-token` and set CLAUDE_CODE_OAUTH_TOKEN for unattended jobs". The owner must run `claude setup-token` on the Jetson.
- L3 2026-12-16 /chat is offered only when the responder is configured (no dead menu entry). The responder token is shared through a 0600 file mounted read-only; the OAuth token never enters the bot container. A test guard forbids env defaults for *TOKEN* names, so paths use `or` defaults.
- L4 2026-12-16 Independent review (3 lenses + adversarial verifiers): blocker confirmed twice — `claude-responder.sh` saved flock's pid, so `stop` left the responder running; fixed with `flock -n -F` and a lock-based `status`, proven with real flock. Advisories fixed: TCP loopback replaced by a private Unix socket (port squatting by another tenant could steal the token and post fake answers), 10 s request timeout, /chat offered only when the responder runs at `eyes-bot.sh up`, `/chat` followed by a newline, README steps. Decision: with ALERT_ROUTE=brain the node's "brain unreachable" text goes to the first chat only (the brain owns alerts on that route), so S1's per-chat queues apply to telegram/both.
- L5 2026-12-16 Blocker recheck RESOLVED (real flock: pid is python's, stop kills it, stale pids spared). Deployed 2d20c31 on the Jetson: util-linux 2.37.2 has `-F`, Python 3.10.12; 4 nodes healthy, bot up with /cam1-4, /chat disabled until the owner saves `claude setup-token` output and the responder starts. Pending: owner creates the group, adds its id to TELEGRAM_CHAT_ID.
- L6 2026-12-16 owner: "Listo, ya escribí". The bot logged the group as unauthorized chat <family group id>; added it to TELEGRAM_CHAT_ID in DVR-Cam1..4 (mode 600 kept), recreated the nodes and restarted the bot. Gap found: `eyes-bot.sh up` does not recreate the bot when only node files change (it reads them at start), so a restart was needed.
- L7 2026-12-16 owner: "Sí, contesta" (/status and /cam1 work in the group). Fixed the L6 gap: `eyes-bot.sh up` now uses `--force-recreate` (RED → GREEN 540).
- L8 2026-12-16 Owner saved the `claude setup-token` output (0600, format checked without printing). Responder started on the Jetson; a test question was answered in 3 s and it refused to sound the siren. Cron: @reboot + */5 `claude-responder.sh start`, existing entries kept. `eyes-bot.sh up` enabled /chat; a call from inside the bot container through the read-only socket mount answered. The owner's screenshot showed the token in the chat: rotate it (new setup-token, revoke the old one) after /chat is confirmed.
- L9 2026-12-16 owner: "Sí, contesta" (/chat answers in the family group). S1-S5 done. Remaining: rotate the OAuth token that appeared in a screenshot (the responder reads the file on every question, so no restart is needed).
