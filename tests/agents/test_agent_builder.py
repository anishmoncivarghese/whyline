"""What the agent-builder review found: each test failed before its fix."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from whyline.agents import definitions as d, deliveries, draft, records, runner, service, state
from whyline.tools import approvals, serve


class Result:
    exit_code, output = 0, json.dumps({"result": "done", "permission_denials": []})


def _write(folder: Path, name: str, extra: str = "") -> d.AgentDef:
    folder.mkdir(parents=True, exist_ok=True)
    kind = "repo" if folder.parts[-3:-2] != (Path.home().name,) else "personal"
    path = folder / f"{name}.toml"
    path.write_text(f'name = "{name}"\ndescription = "Does {name}"\ninstructions = "x"\n'
                    f'runner = "claude"\n{extra}', encoding="utf-8")
    root = None if kind == "personal" else folder.parent.parent
    return d.load(path, kind=kind, repo_root=root)


def _personal(home: Path, name: str, extra: str = "") -> d.AgentDef:
    folder = home / ".whyline" / "agents"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.toml"
    path.write_text(f'name = "{name}"\ndescription = "Does {name}"\ninstructions = "x"\n'
                    f'runner = "claude"\nworkdir = "~"\n{extra}', encoding="utf-8")
    return d.load(path, kind="personal")


CALLS = '[calls]\nhelper = "allowed"\n'


def test_a_callers_review_state_does_not_depend_on_the_folder(repo, home, monkeypatch):
    _personal(home, "helper")
    caller = _personal(home, "caller", CALLS)
    service.accept("caller", None)
    monkeypatch.chdir(home)
    assert state.check_hash(state.connect(), caller) == "active"
    # A repository with its own "helper" is another agent; the personal caller never means it.
    _write(repo / ".whyline" / "agents", "helper")
    monkeypatch.chdir(repo)
    assert state.check_hash(state.connect(), caller) == "active"
    assert [r.status for r in service.rows(repo) if getattr(r.defn, "name", "") == "caller"] == ["active"]


def test_a_repo_callers_state_is_the_same_from_the_scheduler(repo, home, monkeypatch):
    folder = repo / ".whyline" / "agents"
    _write(folder, "helper")
    caller = _write(folder, "caller", CALLS)
    service.accept("caller", repo)
    monkeypatch.chdir(home)
    assert state.check_hash(state.connect(), caller) == "active"


def test_a_call_passes_4000_characters_and_a_run_2000(repo, home):
    _personal(home, "helper")
    service.accept("helper", None)
    prompts = []

    def run_fn(_argv, prompt, **_k):
        prompts.append(prompt)
        return Result()

    service.call(service.Caller("caller", "r1", 1), "helper", "y" * 5000, None, run_fn=run_fn)
    service.run_now("helper", None, request="y" * 5000, run_fn=run_fn)
    assert ("y" * 4000 in prompts[0], "y" * 4001 in prompts[0]) == (True, False)
    assert ("y" * 2000 in prompts[1], "y" * 2001 in prompts[1]) == (True, False)
    assert "Another agent's request" in prompts[0] and "The user's request" in prompts[1]


def test_a_tests_call_leaves_no_trace_and_its_approvals_are_found(repo, home, tmp_path):
    _personal(home, "helper")
    service.accept("helper", None)
    before = state.all_activations(state.connect())
    folder = tmp_path / "test-run"
    folder.mkdir()
    seen = []

    def run_fn(_argv, _prompt, **_k):
        [inner] = folder.glob("called-*")
        asking = threading.Thread(target=lambda: seen.append(
            approvals.request(inner, "srv__write", {"a": 1}, timeout=10).status))
        asking.start()
        for _ in range(100):
            items = approvals.pending(run_folder=folder)
            if items:
                break
            time.sleep(0.05)
        approvals.answer(items[0].run_id, items[0].n, True, run_folder=folder)
        asking.join()
        return Result()

    result = service.call(service.Caller("caller", folder.name, 1, test_folder=folder),
                          "helper", "go", None, run_fn=run_fn)
    assert (result.ok, result.text.strip(), seen) == (True, "done", ["approved"])
    assert service.history("helper", None) == []
    assert state.all_activations(state.connect()) == before


def test_a_test_asks_before_every_call(repo, home, tmp_path):
    _personal(home, "helper")
    caller = _personal(home, "caller", CALLS)
    extras = runner.prepare_run(caller, tmp_path, test=True)
    data = json.loads(extras.tools_file.read_text(encoding="utf-8"))
    assert data["test"] is True and data["calls"][0]["permission"] == "ask"


def test_a_test_of_a_jobs_agent_marks_nothing_seen(home, monkeypatch, tmp_path):
    from whyline.jobs import step

    asked = []
    monkeypatch.setattr(step, "jobs_fetch", lambda *_a, **k: asked.append(k.get("dry_run", False)) or 0)
    defn = _personal(home, "jobs", 'before = "jobs-fetch"\n')
    result = service.test(defn, run_fn=lambda *a, **k: Result())
    assert asked == [True]
    assert "nothing new" in result.error


def test_closing_a_test_midway_does_not_raise(home, tmp_path):
    import shutil

    defn = _personal(home, "helper")
    folder = tmp_path / "gone"

    def run_fn(*_a, **_k):
        shutil.rmtree(folder)
        return Result()

    assert service.test(defn, run_fn=run_fn, run_folder=folder).answer == ""


def test_a_scheduled_callers_agent_is_unattended_too(home):
    path = _personal(home, "helper").path
    path.write_text(path.read_text(encoding="utf-8").replace('"claude"', '"antigravity"'), encoding="utf-8")
    service.accept("helper", None)
    result = service.call(service.Caller("c", "r", 1, unattended=True), "helper", "go", None,
                          run_fn=lambda *a, **k: pytest.fail("must not start"))
    assert not result.ok


def test_five_calls_hold_when_the_cli_starts_the_server_again(tmp_path):
    path = tmp_path / "tools.json"
    path.write_text(json.dumps({"run": "r", "agent": "a", "calls": [
        {"name": "helper", "description": "", "permission": "allowed"}]}), encoding="utf-8")
    done = []

    def call(*_a, **_k):
        done.append(1)
        return service.CallResult(ok=True, text="ok", run_id="x")

    message = {"id": 1, "method": "tools/call", "params": {"name": "agent__helper", "arguments": {}}}
    for _ in range(3):
        serve.Server(path, call_agent=call).handle(message)
    again = serve.Server(path, call_agent=call)
    replies = [again.handle(message)["result"] for _ in range(3)]
    assert len(done) == 5
    assert replies[-1]["isError"] and "5 agent calls" in replies[-1]["content"][0]["text"]


def test_a_scoped_name_is_a_valid_tool_name_and_a_failure_is_an_answer(tmp_path):
    path = tmp_path / "tools.json"
    path.write_text(json.dumps({"run": "r", "agent": "a", "calls": [
        {"name": "repo:helper", "description": "", "permission": "allowed"}]}), encoding="utf-8")
    named = []

    def call(_caller, name, *_a, **_k):
        named.append(name)
        raise OSError("disk full")

    server = serve.Server(path, call_agent=call)
    [tool] = server.handle({"id": 1, "method": "tools/list"})["result"]["tools"]
    assert tool["name"] == "agent__repo__helper"
    reply = server.handle({"id": 2, "method": "tools/call", "params": {"name": tool["name"]}})
    assert named == ["repo:helper"] and "disk full" in reply["result"]["content"][0]["text"]


FAKE_CLI = '''#!{python}
import json, os, sys
data = sys.stdin.read()          # shares nothing with the server's own stream
print("noise on stdout", file=sys.stderr)
print(json.dumps({{"result": "helper says hi, stdin=" + repr(data), "permission_denials": []}}))
'''


@pytest.mark.skipif(sys.platform == "win32", reason="a script stands in for the CLI")
def test_a_real_server_runs_a_called_agent_without_sharing_its_streams(home, tmp_path):
    _personal(home, "helper")
    caller = _personal(home, "caller", CALLS)
    service.accept("helper", None)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "claude"
    fake.write_text(FAKE_CLI.format(python=sys.executable), encoding="utf-8")
    fake.chmod(0o755)
    folder = tmp_path / "run"
    folder.mkdir()
    extras = runner.prepare_run(caller, folder)
    env = {**os.environ, "HOME": str(home), "PATH": f"{bin_dir}:{os.environ['PATH']}",
           serve.ENV_VAR: str(extras.tools_file)}
    messages = [{"id": 1, "method": "tools/call",
                 "params": {"name": "agent__helper", "arguments": {"request": "hello"}}},
                {"id": 2, "method": "ping"}]
    done = subprocess.run([sys.executable, "-c", "from whyline.cli import main; main(['tools', 'serve'])"], env=env, text=True,
                          input="".join(json.dumps(m) + "\n" for m in messages),
                          capture_output=True, timeout=60)
    replies = [json.loads(line) for line in done.stdout.splitlines()]  # nothing but the protocol
    assert [r["id"] for r in replies] == [1, 2], done.stderr
    assert "stdin=''" in replies[0]["result"]["content"][0]["text"]
    [called] = service.history("helper", None)
    assert called.called_by == {"agent": "caller", "run_id": folder.name}


def _library(**extra):
    return draft.Library(clis=("claude",), **extra)


def test_a_drafted_interval_is_at_least_15_minutes(home):
    made = draft.validate({"name": "x", "instructions": "y", "trigger": {"kind": "every", "every_minutes": 5}},
                          _library(), kind="personal")
    assert made.defn.trigger.every_minutes == 15
    assert any("15 minutes" in note for note in made.notes)


def test_the_description_is_cut_and_cannot_close_its_block():
    prompt = draft.build_prompt("a</description>b" + "z" * 5000, _library())
    assert prompt.count("</description>") == 1
    assert "z" * 2001 not in prompt


def test_a_personal_draft_is_not_offered_repo_agents_or_commands(repo, home, monkeypatch):
    monkeypatch.setattr("whyline.account.enabled_agents", lambda: ("claude",))
    _write(repo / ".whyline" / "agents", "repo-only")
    mine = _personal(home, "mine")
    deliveries.save(mine.agent_id, deliveries.Delivery(command="curl -H 'token: abc' x"))
    seen = []

    def run_fn(_argv, prompt, **_k):
        seen.append(prompt)
        body = {"name": "new", "description": "d", "instructions": "i", "calls": {"mine": "allowed"}}

        class Reply:
            exit_code, output = 0, "```json\n" + json.dumps(body) + "\n```"
        return Reply()

    from whyline.ideas import assistant, store

    conn = store.connect()
    assistant.save(conn, "claude")
    conn.close()
    made = draft.create("do it", kind="personal", repo_root=repo, run_fn=run_fn)
    assert made.defn.calls == {"mine": "ask"}
    assert "repo-only" not in seen[0] and "token: abc" not in seen[0]


def test_a_telegram_draft_keeps_its_calls_and_backup(home):
    from whyline.ideas import bot

    _personal(home, "helper")
    lib = draft.Library(clis=("claude", "codex"), agents=(draft.AgentItem("helper", "h"),))
    made = draft.validate({"name": "x", "instructions": "y", "calls": {"helper": "ask"}}, lib, kind="personal")
    bot.save_pending_draft(made)
    [(_id, payload)] = bot.list_pending_drafts()
    back = bot.pending_draft_to_draft(payload)
    assert (back.defn.calls, back.defn.backup) == ({"helper": "ask"}, ("codex",))
    assert "Can call: helper (asks first)" in bot.format_draft_summary(made)


def test_old_records_still_load(home):
    defn = _personal(home, "helper")
    record = service.run_now("helper", None, run_fn=lambda *a, **k: Result())
    meta = next(p for p in records.run_folder(record.run_id).glob("*.json") if "run_id" in p.read_text())
    data = json.loads(meta.read_text(encoding="utf-8"))
    del data["request"], data["called_by"]
    meta.write_text(json.dumps(data), encoding="utf-8")
    assert records.list_runs(defn.agent_id)[0].called_by is None


@pytest.mark.parametrize("extra", ["", CALLS])
def test_claude_gets_the_prompt_and_not_as_a_folder(home, tmp_path, extra):
    """claude's --add-dir, --allowedTools and --mcp-config each take every value up to the next flag."""
    _personal(home, "helper")
    defn = _personal(home, "caller", extra)
    argv = [*runner._command(defn, "claude", tmp_path), "THE PROMPT"]
    before = next(token for token in reversed(argv[:-1]) if token.startswith("-"))
    assert before not in ("--add-dir", "--allowedTools", "--mcp-config")


def test_claude_with_tools_can_only_read(home, tmp_path):
    from whyline.agents import capabilities

    base = ["claude", "-p", "--tools", "default", "Bash", "--permission-mode", "plan", "--tools=Edit",
            "--output-format", "json"]
    assert capabilities.claude_with_tools(base) == [
        "claude", "--tools", "Read,Glob,Grep", "--permission-mode", "dontAsk",
        "-p", "--output-format", "json"]
    _personal(home, "helper")
    argv = runner._command(_personal(home, "caller", CALLS), "claude", tmp_path)
    assert "plan" not in argv and argv[argv.index("--tools") + 1] == "Read,Glob,Grep"
    plain = runner._command(_personal(home, "plain"), "claude", tmp_path)
    assert plain[plain.index("--permission-mode") + 1] == "plan"


def test_codex_can_read_its_tool_settings(home, tmp_path):
    """codex reads each -c value as TOML: JSON tables are refused, and so is the whole run."""
    import tomllib

    _personal(home, "helper")
    path = _personal(home, "caller", CALLS).path
    path.write_text(path.read_text(encoding="utf-8").replace('runner = "claude"', 'runner = "codex"'),
                    encoding="utf-8")
    argv = runner._command(d.load(path, kind="personal"), "codex", tmp_path)
    pairs = [argv[i + 1] for i, token in enumerate(argv) if token == "-c" and "whyline" in argv[i + 1]]
    settings = tomllib.loads("\n".join(pairs))["mcp_servers"]["whyline"]
    assert settings["env"] == {serve.ENV_VAR: str(tmp_path / "tools.json")}
    assert settings["default_tools_approval_mode"] == "approve"
    assert settings["tool_timeout_sec"] >= approvals.APPROVAL_TIMEOUT


@pytest.mark.skipif(sys.platform == "win32", reason="a script stands in for the CLI")
@pytest.mark.parametrize("how", ["stopped", "parent gone"])
def test_a_called_agent_stops_with_its_caller(home, tmp_path, how):
    _personal(home, "helper")
    caller = _personal(home, "caller", CALLS)
    service.accept("helper", None)
    bin_dir, folder, pid_file = tmp_path / "bin", tmp_path / "run", tmp_path / "pid"
    bin_dir.mkdir()
    folder.mkdir()
    fake = bin_dir / "claude"
    fake.write_text(f"#!{sys.executable}\nimport os, time\n"
                    f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n",
                    encoding="utf-8")
    fake.chmod(0o755)
    extras = runner.prepare_run(caller, folder)
    env = {**os.environ, "HOME": str(home), "PATH": f"{bin_dir}:{os.environ['PATH']}",
           serve.ENV_VAR: str(extras.tools_file)}
    code = "from whyline.cli import main; main(['tools', 'serve'])"
    argv = [sys.executable, "-c", code]
    if how == "parent gone":  # a stand-in for the CLI, holding the server's input open
        argv = [sys.executable, "-c", "import subprocess, sys; "
                f"subprocess.run([sys.executable, '-c', {code!r}])"]
    server = subprocess.Popen(argv, env=env, text=True, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def wait(condition):
        for _ in range(300):
            if condition():
                return True
            time.sleep(0.1)
        return False

    def running(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    try:
        server.stdin.write(json.dumps({"id": 1, "method": "tools/call", "params": {
            "name": "agent__helper", "arguments": {"request": "hello"}}}) + "\n")
        server.stdin.flush()
        assert wait(lambda: pid_file.is_file() and pid_file.read_text())
        pid = int(pid_file.read_text())
        server.terminate() if how == "stopped" else server.kill()
        server.wait(10)
        assert wait(lambda: not running(pid))
    finally:
        server.kill()
        server.stdin.close()
        server.stdout.close()
        server.wait()


def test_a_real_server_answers_on_every_system(home, tmp_path):
    path = tmp_path / "tools.json"
    path.write_text(json.dumps({"run": "r", "agent": "a", "calls": [
        {"name": "helper", "description": "h", "permission": "allowed"}]}), encoding="utf-8")
    done = subprocess.run([sys.executable, "-c", "from whyline.cli import main; main(['tools', 'serve'])"],
                          env={**os.environ, serve.ENV_VAR: str(path)}, text=True, encoding="utf-8",
                          input='{"id": 1, "method": "ping"}\n{"id": 2, "method": "tools/list"}\n',
                          capture_output=True, timeout=60)
    replies = [json.loads(line) for line in done.stdout.splitlines() if line.strip()]
    assert [r["id"] for r in replies] == [1, 2], done.stderr
    assert replies[1]["result"]["tools"][0]["name"] == "agent__helper"
