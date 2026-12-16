#!/usr/bin/env bash
# Run the Telegram command bot (/status, /capture, /camN, /chat) for every Eyes node on this Jetson.
#   deploy/eyes-bot.sh up|down|restart|ps|logs
# It reads deploy/nodes/*.env (each must be chmod 600); every node must share one
# TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID. /chat also needs deploy/claude-responder.sh start on the host.
# This script never prints a secret.
set -euo pipefail

usage() { echo "usage: $0 up|down|restart|ps|logs" >&2; exit 2; }
[[ $# -eq 1 ]] || usage
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
nodes_dir=${EYES_NODES_DIR:-$here/nodes}
case $1 in
  up) cmd=(up -d --force-recreate) ;;  # the bot reads the node files only at start
  down) cmd=(down) ;;
  restart) cmd=(restart) ;;
  ps) cmd=(ps) ;;
  logs) cmd=(logs --tail 200 -f) ;;
  *) usage ;;
esac

shopt -s nullglob
files=("$nodes_dir"/*.env)
if [[ ${#files[@]} -eq 0 ]]; then
  echo "no node files in $nodes_dir (see deploy/nodes/node.env.example)" >&2
  exit 1
fi
for f in "${files[@]}"; do
  perms=$(stat -c %a "$f")
  if (( (8#$perms & 8#077) != 0 )); then
    echo "$f is readable by other users: chmod 600 $f" >&2
    exit 1
  fi
done

export EYES_CLAUDE_TOKEN_FILE=${EYES_CLAUDE_TOKEN_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/sari-eyes/claude-responder.token}
export EYES_CLAUDE_RUN_DIR=${EYES_CLAUDE_RUN_DIR:-${EYES_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/sari-eyes}/run}
export EYES_CLAUDE_CHAT=0
if [[ $1 == up || $1 == restart ]]; then
  "$here/claude-responder.sh" prepare  # token and socket folder; created once, never rotated here
  if "$here/claude-responder.sh" status >/dev/null 2>&1; then
    EYES_CLAUDE_CHAT=1
  else
    echo "note: the Claude responder is not running, so /chat stays off" \
         "(deploy/claude-responder.sh start, then deploy/eyes-bot.sh up)" >&2
  fi
fi

export EYES_NODES_DIR=$nodes_dir
export EYES_UID=${EYES_UID:-$(id -u)}
export EYES_GID=${EYES_GID:-$(id -g)}
exec docker compose -p sari-eyes-bot -f "$here/docker-compose.bot.yml" "${cmd[@]}"
