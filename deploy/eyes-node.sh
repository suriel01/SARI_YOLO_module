#!/usr/bin/env bash
# Run one Eyes node (one camera or DVR channel) as its own compose project.
#   deploy/eyes-node.sh up|down|restart|ps|logs <node_id>
# The node's settings and secrets live in deploy/nodes/<node_id>.env (chmod 600, never committed);
# copy deploy/nodes/node.env.example to start. This script never prints a secret.
set -euo pipefail

usage() { echo "usage: $0 up|down|restart|ps|logs <node_id>" >&2; exit 2; }
[[ $# -eq 2 ]] || usage
action=$1
node_id=$2
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
nodes_dir=${EYES_NODES_DIR:-$here/nodes}

if [[ ! $node_id =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$ ]]; then
  echo "invalid node id (letters, digits, '_', '.', '-'; at most 64)" >&2
  exit 2
fi
case $action in
  up) cmd=(up -d) ;;
  down) cmd=(down) ;;
  restart) cmd=(restart) ;;
  ps) cmd=(ps) ;;
  logs) cmd=(logs --tail 200 -f) ;;
  *) usage ;;
esac

env_file=$nodes_dir/$node_id.env
if [[ ! -f $env_file ]]; then
  echo "missing $env_file (copy deploy/nodes/node.env.example)" >&2
  exit 1
fi
perms=$(stat -c %a "$env_file")
if (( (8#$perms & 8#077) != 0 )); then
  echo "$env_file is readable by other users: chmod 600 $env_file" >&2
  exit 1
fi
value() { sed -n "s/^$1=//p" "$env_file" | tail -n 1; }  # only for the non-secret keys below
if [[ $(value JETSON_NODE_ID) != "$node_id" ]]; then
  echo "JETSON_NODE_ID in $env_file must be $node_id" >&2
  exit 1
fi
if [[ ! $(value STREAM_HOST_PORT) =~ ^[0-9]+$ ]]; then
  echo "STREAM_HOST_PORT missing in $env_file (one free host port per node)" >&2
  exit 1
fi

project=eye-$(printf '%s' "$node_id" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9_-' '-')
mkdir -p "$nodes_dir/data/$node_id/alert_queue"
export EYES_NODES_DIR=$nodes_dir
export EYES_UID=${EYES_UID:-$(id -u)}
export EYES_GID=${EYES_GID:-$(id -g)}
exec docker compose -p "$project" -f "$here/docker-compose.node.yml" --env-file "$env_file" "${cmd[@]}"
