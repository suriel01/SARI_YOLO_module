# Feature: family-group
Objective: the Telegram bot works in a family group (status, captures, one camera, Claude chat) and alerts reach the group too.
Branch: `feat/camera-sources` (Eyes). Test runner: `.venv/bin/pytest -q`. Delivery: local work-unit commits; push/PR are the owner's call.

## Specs
- S1 `TELEGRAM_CHAT_ID` accepts a comma-separated list of chat ids (each an integer, groups are negative). Every listed chat receives the node's alerts, with its own queue and retries (decision 2026-12-16: "Sí, al grupo"). A single id keeps working as before.
- S2 The command bot answers every listed chat and replies in the chat the command came from; any other chat is ignored and its id is logged so the owner can authorize it.
- S3 "añade un comando para solicitar captura de una camara en especifico": `/cam1` … `/camN`, one per node file in name order, listed in the menu with the camera name.
- S4 "un comando /chat para que claude conteste, usa el claude de la jetson para que tambien conteste en el grupo": `/chat <pregunta>` relays the question and the current /status text to Claude Code running on the Jetson host with no tools, no MCP servers and no user settings (`claude -p --tools "" --strict-mcp-config --setting-sources "" --no-session-persistence`). Limits: 500 characters, one answer at a time, 60 s, 10 questions per person per hour. Claude never runs a physical action.
- S5 The Claude responder runs on the Jetson host (not in the bot container), listens on 127.0.0.1 only, requires a shared token file (0600), and authenticates with a long-lived `claude setup-token` OAuth token kept in a 0600 file (the interactive login on the Jetson expired 2026-12-09..12).

## Tasks
| ID | Specs | Route | Status | Commit |
|---|---|---|---|---|
| T1 | S1-S3 | inline | done (RED 16 failed → GREEN 496) | see commit |
| T2 | S4-S5 | inline | done (RED 17+17 failed → GREEN 530) | see commit |
| T3 | S1-S5 | inline (Jetson deploy + owner creates the group) | pending | |

## Log
- L1 2026-12-16 user: "despues, ya que no hay nadie en casa. vamos a crear un grupo familiar donde conteste el bot en el grupo y se puedan solicitar capturas y estatus, añade un comando para solicitar captura de una camara en especifico y un comando /chat para que claude conteste, usa el claude de la jetson para que tambien conteste en el grupo. Como lo cofigurarias?" A design was proposed: privacy mode on, chat allow-list, /cam1-N, a tool-less host responder. User: "Sí, al grupo" (alerts go to the group too).
- L2 Probe on the Jetson: `claude -p --tools ""` refused with "this login reached its time limit and cannot be renewed ... use `claude setup-token` and set CLAUDE_CODE_OAUTH_TOKEN for unattended jobs". The owner must run `claude setup-token` on the Jetson.
- L3 2026-12-16 /chat is offered only when the responder is configured (no dead menu entry). The responder token is shared through a 0600 file mounted read-only; the OAuth token never enters the bot container. A test guard forbids env defaults for *TOKEN* names, so paths use `or` defaults.
