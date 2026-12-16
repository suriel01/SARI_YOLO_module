# Feature: vision-tracking-zones (Phase D, vision half)

Objective: safe PTZ defaults, an object tracker, per-camera zones/lines/loitering pushed by the brain, and a go2rtc video source, without the camera moving on its own.
Branch: `feat/vision-tracking-zones` (off `chore/eyes-hardening`, PR #1). Delivery: one commit per unit; push and PR are the owner's decisions. Runner: `.venv/bin/pytest -q`.

## Specs

- **S1 Safe PTZ (U1).**
  - The owner's rule: "Do not move, zoom or refocus the camera unless the owner asks: automatic moves blurred the image before."
  - The node boots with auto-tracking off.
  - Auto-tracking can only move the camera when `PTZ_AUTO_TRACKING_ALLOWED=true` (default `false`).
  - A retained MQTT message never enables tracking.
  - The legacy `active` config alias no longer toggles tracking.
- **S2 Tracker (U2).**
  - Phase D: "Add a tracker (ByteTrack/BoT-SORT)".
  - Detections carry a stable `track_id`.
  - The tracker resets on stream reconnect and on any PTZ move.
  - `lap` becomes a pinned runtime dependency, because Ultralytics otherwise pip-installs it at runtime.
- **S3 Zone intake (U3).**
  - Phase D: "polygon zones, line crossing and loitering (dwell time), configured per camera from the brain".
  - Config on `sari/nodes/<id>/config` accepts validated `zones` in normalized coordinates.
  - The whole message is rejected on any bad entry, and the swap is atomic.
- **S4 Rule engine (U4).**
  - Zone entry, line crossing and loitering per track produce alerts with `rule`, `zone_id`, `track_id`.
  - Owner decision (L8): "Suspenderlas al moverse". Rules pause while the camera moves and for 2 s after it stops.
  - Assumption A (reversible): rule alerts are `event_type: "intrusion"` plus the zone context, so the brain decides the siren.
  - Assumption B (reversible): the whole-frame 5 s rule applies only while no zone is enabled.
- **S5 go2rtc source (U8).** Phase D: "Add go2rtc to restream RTSP once". Blocked on the container networking decision.

## Tasks

| ID | Specs | Route | Status | Commit |
|----|-------|-------|--------|--------|
| U1 | S1 | inline | done; verifier PASS after one correction | `b41b643` + fix `71056fb` |
| U2 | S2 | inline | done (14 tests RED→GREEN, 250 pass; Jetson TensorRT check OK) | see git log |
| U3 | S3 | inline | done (RED→GREEN, 287 pass) | see git log |
| U4 | S4 | inline | done (RED→GREEN, 301 pass) | see git log |
| U8 | S5 | inline | blocked (owner decision) | |

## Log

- L1 (2026-12-15) owner: "puedes conectarte por ssh a la jetson para seguir con el proyecto del modulo ojos?" then "lo que quiero hacer es que tu controles ambos proyectos" and chose to work in "~/SARI_YOLO_module" on the Jetson.
- L2 Jetson state:
  - `~/SARI_YOLO_module` is a symlink to `~/SARI`.
  - Switched it from `main` (`edf1417`) to `chore/eyes-hardening` (`e338a7a`); the untracked `intrucciones.md` and `telemetry.log` are kept.
  - Eyes is not running.
  - `model_cache` already has `yolo26n.pt/.onnx/.engine`.
  - Image `sari-modulo_ojo:latest` has no `lap` and no pytest.
- L3 The read-only map (4 readers + synthesis) found one automatic camera mover, the per-frame tracker:
  - it is on at boot;
  - it is re-enabled by the retained `/tracking` and by the `active` alias;
  - it is unaudited on the brain side.
  - U1 closes the Eyes side. The brain side (`/ptz` and `/tracking` outside `execute_physical_tool`, retained publish, UI assuming tracking on) is a brain follow-up.
- L4 `.env.example` cannot be read or edited by the agent (local deny rule). The owner adds `PTZ_AUTO_TRACKING_ALLOWED=false` there; README documents it.
- L5 U1 committed `b41b643`. RDD assess: high (escalated item 3), review granted by the owner; the in-process reviewers failed because the laptop `claude` CLI is signed out (`loggedIn: false`). All three slots are still offered. An independent verifier is running.
- L6 U2 on the Jetson (throwaway container, scratch `/tmp/sari-u2-UAXvIx` removed): `yolo26n.engine` + `bytetrack.yaml` track and reset work; about 85 ms/frame on a blank 1280x720 frame including warm-up. `lap==0.5.14` installs as a wheel.
- L7 Independent verifier on U1: every S1 clause PASS (58 probes, 48-case differential against `e338a7a`).
  - Blockers B1 (config messages with nothing to apply returned False) and B2 (README omitted `config ptz_tracking`) were fixed in `71056fb` and pinned by tests.
  - Advisory A1 is also fixed: `active` now logs a warning.
  - Advisory A2 (brain follow-up): the node never publishes `auto_tracking`, so the brain and UI cannot show the real state; the brain still defaults tracking to on.
  - The verifier scratch `/tmp/tmp.C5liPTSrj1` was removed.
- L8 (2026-12-15) owner, on what zones do while the camera moves: "Suspenderlas al moverse".
  - Assumptions A and B (see S4) were taken without a question; the owner can reverse either.
  - Brain follow-up U6: read `zone_id` and `rule` and pass the zone into the alarm `Detection`. Until then the brain treats zone alerts as plain intrusions.
