#!/usr/bin/env bash
# Host-side Claude responder for the Telegram /chat command (sari_eyes.claude_responder).
#   deploy/claude-responder.sh start|stop|status|prepare
# start   : run it in the background once (the lock is held by the responder itself); safe from cron
# stop    : stop it (only a process that really is the responder)
# status  : exit 0 while it runs, 3 otherwise
# prepare : only create the shared bot<->responder token (0600) and the socket folder (0700)
# Claude runs with no tools, so the group can only get text back. For unattended use, run
# `claude setup-token` once and save the token in $EYES_CLAUDE_OAUTH_FILE (chmod 600).
# This script never prints a secret.
set -euo pipefail

usage() { echo "usage: $0 start|stop|status|prepare" >&2; exit 2; }
[[ $# -eq 1 ]] || usage
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd "$here/.." && pwd)
config_dir=${XDG_CONFIG_HOME:-$HOME/.config}/sari-eyes
token_file=${EYES_CLAUDE_TOKEN_FILE:-$config_dir/claude-responder.token}
oauth_file=${EYES_CLAUDE_OAUTH_FILE:-$config_dir/claude-oauth.token}
state_dir=${EYES_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/sari-eyes}
run_dir=${EYES_CLAUDE_RUN_DIR:-$state_dir/run}
lock_file=$state_dir/claude-responder.lock
pid_file=$state_dir/claude-responder.pid

private() {  # private <file>: fails unless only the owner can read it
  local perms
  perms=$(stat -c %a "$1")
  if (( (8#$perms & 8#077) != 0 )); then
    echo "$1 is readable by other users: chmod 600 $1" >&2
    exit 1
  fi
}

prepare() {
  mkdir -p "$state_dir" "$run_dir"
  chmod 700 "$state_dir" "$run_dir"
  if [[ ! -f $token_file ]]; then
    mkdir -p "$(dirname "$token_file")"
    (umask 077 && python3 -c 'import secrets; print(secrets.token_hex(24))' > "$token_file")
    echo "created the /chat responder token in $token_file"
  fi
  private "$token_file"
}

# The responder holds the lock for its whole life, so a free lock means it is not running.
running() { [[ -e $lock_file ]] && ! flock -n "$lock_file" true 2>/dev/null; }

case $1 in
  prepare) prepare ;;
  start)
    prepare
    if [[ -f $oauth_file ]]; then
      private "$oauth_file"
    else
      echo "warning: no $oauth_file; Claude uses the interactive sign-in, which expires (run: claude setup-token)" >&2
    fi
    if running; then echo "Claude responder already running"; exit 0; fi
    cd "$repo"
    export PYTHONPATH=$repo SARI_CLAUDE_TOKEN_FILE=$token_file SARI_CLAUDE_OAUTH_FILE=$oauth_file \
      SARI_CLAUDE_SOCKET=$run_dir/claude.sock
    # -F (no fork): flock execs python, so $! is the responder and it keeps the lock itself.
    nohup flock -n -F "$lock_file" python3 -m sari_eyes.claude_responder \
      >> "$state_dir/claude-responder.log" 2>&1 < /dev/null &
    pid=$!
    sleep 1
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "Claude responder did not start; see $state_dir/claude-responder.log" >&2
      exit 1
    fi
    echo "$pid" > "$pid_file"
    echo "Claude responder started (log: $state_dir/claude-responder.log)"
    ;;
  stop)
    pid=$(cat "$pid_file" 2>/dev/null || true)
    if [[ $pid =~ ^[0-9]+$ ]] && tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q 'sari_eyes\.claude_responder'; then
      kill "$pid"
      for _ in 1 2 3 4 5; do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
      echo "Claude responder stopped"
    else
      echo "Claude responder not running"
    fi
    rm -f "$pid_file"
    ;;
  status)
    if running; then echo "Claude responder running"; else echo "Claude responder not running"; exit 3; fi
    ;;
  *) usage ;;
esac
