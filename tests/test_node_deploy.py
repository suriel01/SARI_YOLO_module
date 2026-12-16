"""Several Eyes nodes on one Jetson (camera-sources S4): deploy/eyes-node.sh + deploy/docker-compose.node.yml."""
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

from conftest import ROOT

SCRIPT = ROOT / "deploy" / "eyes-node.sh"
COMPOSE = ROOT / "deploy" / "docker-compose.node.yml"
TEMPLATE = ROOT / "deploy" / "nodes" / "node.env.example"
SECRETISH = re.compile(r"PASS|TOKEN|KEY|SECRET|CHAT_ID", re.IGNORECASE)


@pytest.fixture
def sandbox(tmp_path):
    """A nodes dir and a fake `docker` that records its arguments."""
    nodes = tmp_path / "nodes"
    nodes.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.log"
    fake = bin_dir / "docker"
    fake.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n', encoding="utf-8")
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "EYES_NODES_DIR": str(nodes)}
    return nodes, log, env


def node_file(nodes: Path, node_id: str, mode: int = 0o600, port: str = "8081") -> Path:
    path = nodes / f"{node_id}.env"
    path.write_text(f"JETSON_NODE_ID={node_id}\nSTREAM_HOST_PORT={port}\nCAMERA_PASS=<x>\n", encoding="utf-8")
    path.chmod(mode)
    return path


def run(env, *args):
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=20)


def test_up_runs_one_compose_project_per_node(sandbox):
    nodes, log, env = sandbox
    node_file(nodes, "DVR-Casa_3")
    res = run(env, "up", "DVR-Casa_3")
    assert res.returncode == 0, res.stderr
    args = log.read_text(encoding="utf-8").split()
    assert args[:3] == ["compose", "-p", "eye-dvr-casa_3"]
    assert ["-f", str(COMPOSE)] == args[3:5]
    assert ["--env-file", str(nodes / "DVR-Casa_3.env")] == args[5:7]
    assert args[7:] == ["up", "-d"]


@pytest.mark.parametrize("action,tail", [("down", ["down"]), ("ps", ["ps"]), ("logs", ["logs", "--tail", "200", "-f"]),
                                         ("restart", ["restart"])])
def test_other_actions(sandbox, action, tail):
    nodes, log, env = sandbox
    node_file(nodes, "DVR-Casa_1")
    assert run(env, action, "DVR-Casa_1").returncode == 0
    assert log.read_text(encoding="utf-8").split()[7:] == tail


@pytest.mark.parametrize("node_id", ["", "../etc", "a b", "-x", "x" * 65, "Casa;rm"])
def test_invalid_node_ids_are_refused(sandbox, node_id):
    _, log, env = sandbox
    res = run(env, "up", node_id)
    assert res.returncode != 0 and not log.exists()


def test_unknown_action_and_missing_file_are_refused(sandbox):
    nodes, log, env = sandbox
    assert run(env, "explode", "DVR-Casa_1").returncode != 0
    res = run(env, "up", "DVR-Casa_9")
    assert res.returncode != 0 and "DVR-Casa_9.env" in res.stderr and not log.exists()


def test_node_file_readable_by_others_is_refused(sandbox):
    nodes, log, env = sandbox
    node_file(nodes, "DVR-Casa_2", mode=0o644)
    res = run(env, "up", "DVR-Casa_2")
    assert res.returncode != 0 and "chmod 600" in res.stderr and not log.exists()


def test_node_file_must_match_its_name_and_have_a_port(sandbox):
    nodes, log, env = sandbox
    path = node_file(nodes, "DVR-Casa_4")
    path.write_text("JETSON_NODE_ID=Other\nSTREAM_HOST_PORT=8084\n", encoding="utf-8")
    assert run(env, "up", "DVR-Casa_4").returncode != 0
    path.write_text("JETSON_NODE_ID=DVR-Casa_4\n", encoding="utf-8")
    res = run(env, "up", "DVR-Casa_4")
    assert res.returncode != 0 and "STREAM_HOST_PORT" in res.stderr and not log.exists()


def test_compose_is_parameterised_per_node_and_has_no_secrets():
    text = COMPOSE.read_text(encoding="utf-8")
    assert "container_name: sari_eye_${JETSON_NODE_ID" in text
    assert '"${STREAM_HOST_PORT' in text and "/${JETSON_NODE_ID}.env" in text
    assert "no-new-privileges:true" in text and "- ALL" in text
    for line in text.splitlines():
        m = re.match(r"\s*-\s*([A-Z_]+)=(.*)", line)
        assert not (m and SECRETISH.search(m.group(1))), line


def test_node_template_has_placeholders_only_and_env_files_are_ignored():
    for line in TEMPLATE.read_text(encoding="utf-8").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, value = line.split("=", 1)
        if SECRETISH.search(key):
            assert value.startswith("<") and value.endswith(">"), key
    ignored = subprocess.run(["git", "check-ignore", "-q", "deploy/nodes/DVR-Casa_1.env"], cwd=ROOT).returncode
    assert ignored == 0
    assert subprocess.run(["git", "check-ignore", "-q", "deploy/nodes/node.env.example"], cwd=ROOT).returncode == 1


def test_script_is_executable():
    assert SCRIPT.stat().st_mode & stat.S_IXUSR
