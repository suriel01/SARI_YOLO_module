"""Telegram command bot deployment (telegram-commands S5): deploy/eyes-bot.sh + docker-compose.bot.yml."""
import os
import subprocess

import pytest

from conftest import ROOT

SCRIPT = ROOT / "deploy" / "eyes-bot.sh"
COMPOSE = ROOT / "deploy" / "docker-compose.bot.yml"


@pytest.fixture
def sandbox(tmp_path):
    nodes = tmp_path / "nodes"
    nodes.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.log"
    fake = bin_dir / "docker"
    fake.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\necho "UID=$EYES_UID DIR=$EYES_NODES_DIR" >> "{log}"\n')
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "EYES_NODES_DIR": str(nodes),
           "HOME": str(tmp_path)}  # the script creates the Claude responder token under $HOME/.config
    return nodes, log, env


def run(env, *args):
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=20)


def node(nodes, name, mode=0o600):
    path = nodes / f"{name}.env"
    path.write_text("JETSON_NODE_ID=x\nTELEGRAM_BOT_TOKEN=secret-value\n")
    path.chmod(mode)


def test_up_runs_one_compose_project_for_the_bot(sandbox):
    nodes, log, env = sandbox
    node(nodes, "Cam1")
    result = run(env, "up")
    assert result.returncode == 0, result.stderr
    calls = log.read_text()
    assert "compose -p sari-eyes-bot -f" in calls and "docker-compose.bot.yml up -d" in calls
    assert f"UID={os.getuid()}" in calls and f"DIR={nodes}" in calls
    assert "secret-value" not in result.stdout + result.stderr


@pytest.mark.parametrize("args", [[], ["start"], ["up", "extra"]])
def test_bad_usage(sandbox, args):
    _, log, env = sandbox
    assert run(env, *args).returncode == 2 and not log.exists()


def test_needs_node_files_and_private_permissions(sandbox):
    nodes, log, env = sandbox
    result = run(env, "up")
    assert result.returncode == 1 and "no node files" in result.stderr
    node(nodes, "Cam1", mode=0o644)
    result = run(env, "up")
    assert result.returncode == 1 and "chmod 600" in result.stderr and not log.exists()


def test_compose_runs_the_bot_unprivileged_with_read_only_node_files():
    text = COMPOSE.read_text()
    assert '"sari_eyes.telegram_bot"' in text and "network_mode: host" in text
    assert ":/nodes:ro" in text and "read_only: true" in text and "cap_drop" in text
    assert "ports:" not in text and "runtime: nvidia" not in text


def test_script_is_executable():
    assert os.access(SCRIPT, os.X_OK)


def test_up_recreates_the_bot_so_it_rereads_the_node_files(sandbox):
    # The bot reads deploy/nodes/*.env only at start: a new chat or camera needs a fresh container.
    nodes, log, env = sandbox
    node(nodes, "Cam1")
    assert run(env, "up").returncode == 0
    assert "up -d --force-recreate" in log.read_text()
