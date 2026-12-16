"""/chat with the Jetson's Claude (family-group S4-S5): the bot side and the host responder."""
import json
import os
import re
import stat
import subprocess
import threading

import pytest

from conftest import ROOT
from sari_eyes import claude_responder as cr
from sari_eyes import telegram_bot as tb
from test_family_group import GROUP, group_nodes  # noqa: F401  (fixture)
from test_telegram_bot import CHAT, FakeApi, fetcher, msg

TOKEN = "responder-token-0123456789abcdef"


def chat_msg(text, chat=GROUP, user=1, name="Ana", update_id=1):
    m = msg(text, chat=chat, update_id=update_id)
    m["message"]["from"] = {"id": user, "first_name": name}
    return m


class Asker:
    def __init__(self, answer="Todo en orden."):
        self.answer = answer
        self.calls = []

    def __call__(self, question, context, asker):
        self.calls.append((question, context, asker))
        return self.answer


def chat_bot(nodes_dir, api, ask, run_async=None):
    return tb.CommandBot(tb.load_bot_config(nodes_dir), api, fetch=fetcher(), host_status=lambda: {},
                         clock=lambda: 10_000.0, ask=ask, run_async=run_async or (lambda job: job() or True))


# -- S4 bot side -----------------------------------------------------------------------------------
def test_chat_relays_the_question_and_the_status_to_claude(group_nodes):  # noqa: F811
    api, ask = FakeApi(), Asker()
    chat_bot(group_nodes, api, ask).handle_update(chat_msg("/chat ¿está todo bien en casa?"))
    (question, context, asker), = ask.calls
    assert question == "¿está todo bien en casa?" and asker == "Ana"
    assert "DVR Entrada (canal 1)" in context and "FPS" in context
    reply = api.sent("sendMessage")[-1][1]
    assert reply["chat_id"] == GROUP and "Todo en orden." in reply["text"]
    assert reply["reply_to_message_id"] == 7


def test_chat_without_a_question_explains_how(group_nodes):  # noqa: F811
    api, ask = FakeApi(), Asker()
    chat_bot(group_nodes, api, ask).handle_update(chat_msg("/chat"))
    assert ask.calls == [] and "/chat" in api.sent("sendMessage")[0][1]["text"]


def test_long_questions_are_refused(group_nodes):  # noqa: F811
    api, ask = FakeApi(), Asker()
    chat_bot(group_nodes, api, ask).handle_update(chat_msg("/chat " + "a" * (tb.MAX_QUESTION + 1)))
    assert ask.calls == [] and str(tb.MAX_QUESTION) in api.sent("sendMessage")[0][1]["text"]


def test_no_answer_is_reported(group_nodes):  # noqa: F811
    api = FakeApi()
    chat_bot(group_nodes, api, Asker(answer=None)).handle_update(chat_msg("/chat hola"))
    assert "No pude" in api.sent("sendMessage")[-1][1]["text"]


def test_chat_unavailable_without_a_responder(group_nodes):  # noqa: F811
    api = FakeApi()
    bot = tb.CommandBot(tb.load_bot_config(group_nodes), api, fetch=fetcher(), host_status=lambda: {},
                        clock=lambda: 10_000.0)
    bot.handle_update(chat_msg("/chat hola"))
    assert "no está disponible" in api.sent("sendMessage")[0][1]["text"]


def test_each_person_has_an_hourly_limit(group_nodes):  # noqa: F811
    api, ask = FakeApi(), Asker()
    bot = chat_bot(group_nodes, api, ask)
    for i in range(tb.CHAT_PER_HOUR + 1):
        bot.handle_update(chat_msg(f"/chat pregunta {i}", user=1, update_id=i))
    assert len(ask.calls) == tb.CHAT_PER_HOUR
    assert "límite" in api.sent("sendMessage")[-1][1]["text"]
    bot.handle_update(chat_msg("/chat otra persona", user=2, update_id=99))
    assert len(ask.calls) == tb.CHAT_PER_HOUR + 1


def test_busy_worker_says_so(group_nodes):  # noqa: F811
    api, ask = FakeApi(), Asker()
    chat_bot(group_nodes, api, ask, run_async=lambda job: False).handle_update(chat_msg("/chat hola"))
    assert ask.calls == [] and "ocupado" in api.sent("sendMessage")[-1][1]["text"]


def test_menu_and_help_offer_chat(group_nodes):  # noqa: F811
    api = FakeApi()
    bot = chat_bot(group_nodes, api, Asker())
    assert bot.menu()[-1]["command"] == "chat"
    bot.handle_update(chat_msg("/nada"))
    assert "/chat" in api.sent("sendMessage")[0][1]["text"]


def test_chat_worker_runs_jobs_in_the_background_and_bounds_the_queue():
    release = threading.Event()
    done = []
    worker = tb.ChatWorker(max_pending=1)
    assert worker.submit(lambda: (release.wait(5), done.append(1))) is True
    assert worker.submit(lambda: done.append(2)) is True  # queued
    assert worker.submit(lambda: done.append(3)) is False  # full
    release.set()
    worker.join(5)
    assert done == [1, 2]


def test_claude_client_reaches_the_responder_over_its_socket(tmp_path):
    srv, sock = serve(tmp_path)
    try:
        client = tb.ClaudeClient(sock, token_file(tmp_path))
        assert client("hola", "ctx", "Ana") == "Hola, todo bien."
        assert tb.ClaudeClient(sock, token_file(tmp_path, "wrong-token-0123456789abcdef00"))("hola", "", "Ana") is None
    finally:
        stop(srv)


def test_claude_client_without_a_responder_returns_none(tmp_path):
    assert tb.ClaudeClient(str(tmp_path / "none.sock"), token_file(tmp_path))("hola", "", "Ana") is None


def test_chat_is_off_unless_the_deploy_enabled_it(tmp_path):
    env = {"SARI_CLAUDE_SOCKET": str(tmp_path / "c.sock"), "SARI_CLAUDE_TOKEN_FILE": str(token_file(tmp_path))}
    assert tb.ClaudeClient.from_env(env) is None
    assert tb.ClaudeClient.from_env({**env, "SARI_CLAUDE_CHAT": "0"}) is None
    assert isinstance(tb.ClaudeClient.from_env({**env, "SARI_CLAUDE_CHAT": "1"}), tb.ClaudeClient)
    missing = {**env, "SARI_CLAUDE_CHAT": "1", "SARI_CLAUDE_TOKEN_FILE": str(tmp_path / "missing")}
    assert tb.ClaudeClient.from_env(missing) is None


def test_chat_question_may_start_on_a_new_line(group_nodes):  # noqa: F811
    api, ask = FakeApi(), Asker()
    chat_bot(group_nodes, api, ask).handle_update(chat_msg("/chat\n¿están funcionando?"))
    assert [c[0] for c in ask.calls] == ["¿están funcionando?"]


# -- S4 responder: Claude runs with no tools -------------------------------------------------------
def test_claude_runs_without_tools_mcp_or_settings():
    argv = cr.claude_argv("/bin/claude", "haiku")
    assert argv[:2] == ["/bin/claude", "-p"]
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert "--mcp-config" not in argv and "default" not in argv
    assert argv[argv.index("--model") + 1] == "haiku"


class FakeRun:
    def __init__(self, result=(0, "Hola, todo bien.\n"), exc=None, gate=None):
        self.result, self.exc, self.gate = result, exc, gate
        self.calls = []

    def __call__(self, argv, prompt, timeout, env, cwd):
        self.calls.append((argv, prompt, timeout, env, cwd))
        if self.gate:
            self.gate.wait(5)
        if self.exc:
            raise self.exc
        return self.result


def responder(tmp_path, run, oauth="oauth-secret-token"):
    oauth_file = None
    if oauth is not None:
        oauth_file = tmp_path / "oauth"
        oauth_file.write_text(oauth + "\n")
        oauth_file.chmod(0o600)
    return cr.Responder(run=run, binary="/bin/claude", model="haiku", oauth_token_file=oauth_file,
                        base_env={"HOME": "/home/jetson", "PATH": "/usr/bin", "TELEGRAM_BOT_TOKEN": "leak"})


def test_answer_builds_the_prompt_and_a_minimal_environment(tmp_path):
    run = FakeRun()
    status, body = responder(tmp_path, run).answer("¿todo bien?", "🟢 Cam1 · 10 FPS", "Ana")
    assert status == 200 and body == {"answer": "Hola, todo bien."}
    argv, prompt, timeout, env, cwd = run.calls[0]
    assert "¿todo bien?" in prompt and "🟢 Cam1" in prompt and "Ana" in prompt
    assert timeout == cr.TIMEOUT_S
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "oauth-secret-token" and "TELEGRAM_BOT_TOKEN" not in env
    assert env["HOME"] == "/home/jetson"
    assert str(ROOT) not in str(cwd)


def test_answer_without_an_oauth_file_uses_the_login(tmp_path):
    run = FakeRun()
    responder(tmp_path, run, oauth=None).answer("q", "", "Ana")
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in run.calls[0][3]


@pytest.mark.parametrize("question,context", [("", "x"), ("a" * (cr.MAX_QUESTION + 1), "x"), ("q", "c" * (cr.MAX_CONTEXT + 1))])
def test_invalid_input_is_refused(tmp_path, question, context):
    run = FakeRun()
    status, _ = responder(tmp_path, run).answer(question, context, "Ana")
    assert status == 400 and run.calls == []


@pytest.mark.parametrize("run,status", [
    (FakeRun(exc=subprocess.TimeoutExpired("claude", 60)), 504),
    (FakeRun(result=(1, "")), 502),
    (FakeRun(result=(0, "   ")), 502),
])
def test_failures_never_leak_details(tmp_path, run, status):
    code, body = responder(tmp_path, run).answer("q", "", "Ana")
    assert code == status and set(body) == {"error"} and "oauth" not in json.dumps(body)


def test_long_answers_are_cut(tmp_path):
    code, body = responder(tmp_path, FakeRun(result=(0, "x" * 9000))).answer("q", "", "Ana")
    assert code == 200 and len(body["answer"]) <= cr.MAX_ANSWER


def test_one_answer_at_a_time(tmp_path):
    gate = threading.Event()
    r = responder(tmp_path, FakeRun(gate=gate))
    first = threading.Thread(target=r.answer, args=("q", "", "Ana"))
    first.start()
    for _ in range(100):
        if r.busy:
            break
        threading.Event().wait(0.01)
    assert r.answer("q2", "", "Luis")[0] == 429
    gate.set()
    first.join(5)


# -- S5 responder HTTP server on a private Unix socket ----------------------------------------------
def run_dir(tmp_path):
    d = tmp_path / "run"
    d.mkdir(mode=0o700, exist_ok=True)
    d.chmod(0o700)
    return d


def token_file(tmp_path, value=TOKEN):
    path = tmp_path / f"tok-{len(value)}-{value[:4]}"
    path.write_text(value + "\n")
    path.chmod(0o600)
    return path


def serve(tmp_path, run=None):
    sock = str(run_dir(tmp_path) / "claude.sock")
    srv = cr.make_server(responder(tmp_path, run or FakeRun()), TOKEN, sock)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, sock


def stop(srv):
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def server(tmp_path):
    srv, sock = serve(tmp_path)
    yield sock
    stop(srv)


def call(sock, method="POST", body=None, token=TOKEN, raw=None):
    conn = cr.UnixHTTPConnection(sock, timeout=5)
    headers = {"Content-Type": "application/json"}
    if token:
        headers[cr.TOKEN_HEADER] = token
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    conn.request(method, "/ask", body=data, headers=headers)
    resp = conn.getresponse()
    payload = resp.read()
    conn.close()
    return resp.status, payload


def test_server_answers_with_the_token(server):
    status, payload = call(server, body={"question": "hola", "context": "", "asker": "Ana"})
    assert status == 200 and json.loads(payload)["answer"] == "Hola, todo bien."


@pytest.mark.parametrize("token", [None, "wrong-token-0123456789abcdef00"])
def test_server_rejects_missing_or_wrong_token(server, token):
    assert call(server, body={"question": "hola"}, token=token)[0] == 401


def test_server_rejects_bad_requests(server):
    assert call(server, method="GET")[0] == 405
    assert call(server, raw=b"not json")[0] == 400
    assert call(server, raw=b"x" * (cr.MAX_BODY + 1))[0] == 413


def test_socket_is_private(server):
    assert stat.S_IMODE(os.stat(server).st_mode) == 0o600 and stat.S_ISSOCK(os.stat(server).st_mode)


def test_server_refuses_a_directory_others_can_enter(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    with pytest.raises(cr.ResponderError):
        cr.make_server(responder(tmp_path, FakeRun()), TOKEN, str(shared / "claude.sock"))


def test_server_replaces_a_stale_socket_but_never_a_file(tmp_path):
    srv, sock = serve(tmp_path)
    stop(srv)  # leaves the socket file behind, like a crash
    srv, sock = serve(tmp_path)
    stop(srv)
    other = run_dir(tmp_path) / "notes.txt"
    other.write_text("keep")
    with pytest.raises(cr.ResponderError):
        cr.make_server(responder(tmp_path, FakeRun()), TOKEN, str(other))
    assert other.read_text() == "keep"


def test_idle_connections_time_out(tmp_path):
    srv, _ = serve(tmp_path)
    try:
        assert 0 < srv.RequestHandlerClass.timeout <= 15
    finally:
        stop(srv)


def test_token_file_must_be_private_and_long(tmp_path):
    path = tmp_path / "token"
    path.write_text(TOKEN)
    path.chmod(0o644)
    with pytest.raises(cr.ResponderError):
        cr.read_secret_file(path, min_length=24)
    path.chmod(0o600)
    assert cr.read_secret_file(path, min_length=24) == TOKEN
    path.write_text("short")
    with pytest.raises(cr.ResponderError):
        cr.read_secret_file(path, min_length=24)


# -- S5 deployment ---------------------------------------------------------------------------------
@pytest.fixture
def deploy_sandbox(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    fakes = {
        "docker": f'echo "docker $@ chat=$EYES_CLAUDE_CHAT run=$EYES_CLAUDE_RUN_DIR" >> "{log}"',
        # flock -n <lock> true is how the script asks whether the responder holds the lock
        "flock": f'echo "flock $@" >> "{log}"; [ "$FAKE_LOCK_HELD" = 1 ] && [ "$3" = true ] && exit 1; exit 0',
        "nohup": f'echo "nohup $@" >> "{log}"; exec sleep 3',
    }
    for tool, body in fakes.items():
        fake = bin_dir / tool
        fake.write_text(f"#!/bin/sh\n{body}\n")
        fake.chmod(0o755)
    nodes = tmp_path / "nodes"
    nodes.mkdir()
    (nodes / "Cam1.env").write_text("JETSON_NODE_ID=Cam1\n")
    (nodes / "Cam1.env").chmod(0o600)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "EYES_NODES_DIR": str(nodes), "HOME": str(tmp_path),
           "EYES_CLAUDE_TOKEN_FILE": str(tmp_path / "claude-responder.token"),
           "EYES_CLAUDE_OAUTH_FILE": str(tmp_path / "claude-oauth.token"), "EYES_STATE_DIR": str(tmp_path / "state")}
    return tmp_path, log, env


def hold_lock(tmp):
    """The lock file a running responder leaves in its state folder (the fake flock reports it held)."""
    state = tmp / "state"
    state.mkdir(mode=0o700, exist_ok=True)
    (state / "claude-responder.lock").touch()


def script(name, env, *args):
    return subprocess.run(["bash", str(ROOT / "deploy" / name), *args], env=env, capture_output=True, text=True,
                          timeout=20)


def test_bot_script_creates_a_private_token_and_run_dir(deploy_sandbox):
    tmp, log, env = deploy_sandbox
    result = script("eyes-bot.sh", env, "up")
    assert result.returncode == 0, result.stderr
    token = tmp / "claude-responder.token"
    assert stat.S_IMODE(token.stat().st_mode) == 0o600 and len(token.read_text().strip()) >= 32
    assert token.read_text().strip() not in result.stdout + result.stderr
    assert stat.S_IMODE((tmp / "state" / "run").stat().st_mode) == 0o700
    before = token.read_text()
    script("eyes-bot.sh", env, "up")
    assert token.read_text() == before  # never rotated behind the responder's back


def test_bot_offers_chat_only_when_the_responder_runs(deploy_sandbox):
    tmp, log, env = deploy_sandbox
    result = script("eyes-bot.sh", env, "up")
    assert "chat=0" in log.read_text() and "/chat" in result.stderr
    log.unlink()
    hold_lock(tmp)
    script("eyes-bot.sh", {**env, "FAKE_LOCK_HELD": "1"}, "up")
    assert "chat=1" in log.read_text()


def test_bot_compose_mounts_the_socket_dir_and_token_read_only():
    text = (ROOT / "deploy" / "docker-compose.bot.yml").read_text()
    assert "SARI_CLAUDE_SOCKET=/run/sari-claude/claude.sock" in text and "/run/sari-claude:ro" in text
    assert "/run/sari/claude.token:ro" in text and "SARI_CLAUDE_CHAT=${EYES_CLAUDE_CHAT:-0}" in text
    assert "8790" not in text


def test_responder_script_runs_python_under_the_lock_without_forking(deploy_sandbox):
    tmp, log, env = deploy_sandbox
    script_path = ROOT / "deploy" / "claude-responder.sh"
    assert os.access(script_path, os.X_OK)
    result = script("claude-responder.sh", env, "start")
    assert result.returncode == 0, result.stderr
    calls = log.read_text()
    assert re.search(r"nohup flock -n -F \S+ python3 -m sari_eyes\.claude_responder", calls)
    assert stat.S_IMODE((tmp / "claude-responder.token").stat().st_mode) == 0o600


def test_responder_script_start_is_a_no_op_while_running(deploy_sandbox):
    tmp, log, env = deploy_sandbox
    hold_lock(tmp)
    result = script("claude-responder.sh", {**env, "FAKE_LOCK_HELD": "1"}, "start")
    assert result.returncode == 0 and "already running" in result.stdout
    assert "nohup" not in (log.read_text() if log.exists() else "")
    assert script("claude-responder.sh", {**env, "FAKE_LOCK_HELD": "1"}, "status").returncode == 0
    assert script("claude-responder.sh", env, "status").returncode == 3


def test_responder_script_stop_kills_only_the_responder(deploy_sandbox):
    tmp, _, env = deploy_sandbox
    state = tmp / "state"
    state.mkdir(mode=0o700)
    other = subprocess.Popen(["sleep", "30"])  # a pid that is not the responder
    try:
        (state / "claude-responder.pid").write_text(str(other.pid))
        result = script("claude-responder.sh", env, "stop")
        assert result.returncode == 0 and other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_responder_script_refuses_a_shared_oauth_file(deploy_sandbox):
    tmp, log, env = deploy_sandbox
    oauth = tmp / "claude-oauth.token"
    oauth.write_text("x" * 40)
    oauth.chmod(0o644)
    result = script("claude-responder.sh", env, "start")
    assert result.returncode == 1 and "chmod 600" in result.stderr
    assert "x" * 40 not in result.stdout + result.stderr


def test_responder_script_usage(deploy_sandbox):
    _, _, env = deploy_sandbox
    assert script("claude-responder.sh", env).returncode == 2


def test_chat_is_in_the_menu_only_with_a_responder(tmp_path):
    from test_telegram_bot import write_node
    write_node(tmp_path, "Cam1", 8081, chat=CHAT)
    names = {}
    for label, ask in (("with", Asker()), ("without", None)):
        api = FakeApi()
        tb.CommandBot(tb.load_bot_config(tmp_path), api, fetch=fetcher(), host_status=lambda: {}, ask=ask).setup_menu()
        names[label] = [c["command"] for c in json.loads(api.sent("setMyCommands")[0][1]["commands"])]
    assert names == {"with": ["status", "capture", "cam1", "chat"], "without": ["status", "capture", "cam1"]}
