import json
import re
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from whyline.agents.capabilities import whyline_executable
from whyline.connector.agents import UnknownAgent
from whyline.connector.jobs import (
    TooManyRunning,
    UnknownJob,
    get,
    run_job,
    running_count,
    start,
    wait,
)
from whyline.connector.settings import ConnectorSettings, UnknownProject, save


PROMPT_TAIL = (
    "\n\nYou are answering a question from Claude in the Claude app. "
    "Read only; change nothing."
)
_ID = re.compile(r"^[0-9a-f]{12}$")


class Clock:
    def __init__(self, t=0.0):
        self.t = t
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    bases = {
        "claude": ["claude", "-p", "--output-format", "json"],
        "codex": ["codex", "exec", "-s", "workspace-write", "--color", "never"],
        "grok": ["grok", "--output-format", "json", "-p"],
        "antigravity": ["agy", "-p"],
    }
    monkeypatch.setattr(
        "whyline.relaychat.ask.base_command",
        lambda folder, agent: list(bases[agent]),
    )
    return h


def _repos(monkeypatch, mapping: dict[str, str]) -> None:
    monkeypatch.setattr("whyline.connector.settings.store.connect", lambda: object())
    monkeypatch.setattr(
        "whyline.connector.settings.setup.list_repos", lambda _conn: mapping
    )


def _jobs_dir(home: Path) -> Path:
    return home / ".whyline" / "connector" / "jobs"


def _write_job(home: Path, job_id: str, **fields) -> Path:
    data = {
        "id": job_id,
        "agent": "codex",
        "project": "",
        "folder": "",
        "question": "q",
        "started_at": "2026-12-20T00:00:00+00:00",
        "pid": 1,
        "state": "running",
        "answer": "",
        "seconds": 0,
    }
    data.update(fields)
    path = _jobs_dir(home) / f"{job_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _ok_run(output="the answer", stderr="", code=0):
    def run(command, prompt, **kw):
        run.calls.append((list(command), prompt, kw))
        return SimpleNamespace(exit_code=code, output=output, stderr=stderr)

    run.calls = []
    return run


def test_start_writes_the_job_and_spawns_once(tmp_path, home, monkeypatch):
    folder = tmp_path / "alpha"
    folder.mkdir()
    _repos(monkeypatch, {"alpha": str(folder)})
    spawned = []

    def spawn(argv):
        jobs = list(_jobs_dir(home).glob("*.json"))
        assert len(jobs) == 1
        spawned.append(list(argv))

    job = start(
        "Codex",
        "What does this project do?",
        "alpha",
        spawn=spawn,
        settings=ConnectorSettings(),
    )
    assert _ID.match(job.id)
    assert job.agent == "codex"
    assert job.project == "alpha"
    assert job.folder == str(folder)
    assert job.question == "What does this project do?"
    assert job.state == "running"
    assert job.answer == ""
    assert job.started_at
    saved = json.loads((_jobs_dir(home) / f"{job.id}.json").read_text(encoding="utf-8"))
    assert saved["agent"] == "codex"
    assert saved["project"] == "alpha"
    assert saved["folder"] == str(folder)
    assert saved["state"] == "running"
    assert spawned == [[whyline_executable(), "connector", "_ask", job.id]]


def test_start_without_a_project_leaves_folder_empty(monkeypatch):
    _repos(monkeypatch, {})
    spawned = []
    job = start(
        "grok",
        "hello",
        "",
        spawn=spawned.append,
        settings=ConnectorSettings(),
    )
    assert job.project == ""
    assert job.folder == ""
    assert job.agent == "grok"
    assert len(spawned) == 1


def test_start_persists_a_pid_when_spawn_returns_one(monkeypatch):
    _repos(monkeypatch, {})
    job = start(
        "codex",
        "q",
        "",
        spawn=lambda argv: 4242,
        settings=ConnectorSettings(),
    )
    assert job.pid == 4242
    saved = json.loads((_jobs_dir(Path.home()) / f"{job.id}.json").read_text(encoding="utf-8"))
    assert saved["pid"] == 4242
    assert saved["state"] == "running"


def test_start_persists_a_popen_pid(monkeypatch):
    _repos(monkeypatch, {})
    job = start(
        "codex",
        "q",
        "",
        spawn=lambda argv: SimpleNamespace(pid=77),
        settings=ConnectorSettings(),
    )
    assert job.pid == 77
    saved = json.loads((_jobs_dir(Path.home()) / f"{job.id}.json").read_text(encoding="utf-8"))
    assert saved["pid"] == 77


def test_spawn_returning_none_stays_running_on_immediate_get(monkeypatch):
    """tick.detached returns None; pid stays 0 until _ask records os.getpid()."""
    _repos(monkeypatch, {})
    job = start(
        "codex",
        "q",
        "",
        spawn=lambda argv: None,
        settings=ConnectorSettings(),
    )
    assert job.pid == 0
    assert job.state == "running"
    got = get(job.id)
    assert got.state == "running"
    assert got.answer == ""
    assert got.pid == 0
    saved = json.loads((_jobs_dir(Path.home()) / f"{job.id}.json").read_text(encoding="utf-8"))
    assert saved["state"] == "running"
    assert saved["pid"] == 0
    assert saved["answer"] == ""


def test_limit_refusal_text(monkeypatch):
    monkeypatch.setattr("whyline.connector.jobs.running_count", lambda **k: 3)
    spawned = []
    with pytest.raises(TooManyRunning) as err:
        start(
            "codex",
            "q",
            "",
            spawn=spawned.append,
            settings=ConnectorSettings(),
        )
    assert str(err.value) == (
        "3 questions are already running; collect them with get_answer first"
    )
    assert spawned == []


def test_limit_refusal_uses_the_running_count(monkeypatch):
    monkeypatch.setattr("whyline.connector.jobs.running_count", lambda **k: 1)
    spawned = []
    with pytest.raises(TooManyRunning) as err:
        start(
            "codex",
            "q",
            "",
            spawn=spawned.append,
            settings=ConnectorSettings(max_running=1),
        )
    assert str(err.value) == (
        "1 questions are already running; collect them with get_answer first"
    )
    assert spawned == []


def test_unknown_agent_is_refused_before_spawning(monkeypatch):
    spawned = []
    monkeypatch.setattr("whyline.connector.jobs.running_count", lambda **k: 3)
    with pytest.raises(UnknownAgent) as err:
        start(
            "cursor",
            "q",
            "",
            spawn=spawned.append,
            settings=ConnectorSettings(),
        )
    assert "Unknown agent cursor" in str(err.value)
    assert spawned == []


def test_unknown_project_is_refused_before_spawning(tmp_path, monkeypatch):
    present = tmp_path / "present"
    present.mkdir()
    _repos(monkeypatch, {"present": str(present)})
    spawned = []
    with pytest.raises(UnknownProject) as err:
        start(
            "codex",
            "q",
            "gamma",
            spawn=spawned.append,
            settings=ConnectorSettings(),
        )
    assert str(err.value).startswith("Unknown project gamma.")
    assert spawned == []


def test_path_project_is_refused_before_spawning(monkeypatch):
    _repos(monkeypatch, {})
    spawned = []
    with pytest.raises(UnknownProject):
        start(
            "codex",
            "q",
            "/tmp",
            spawn=spawned.append,
            settings=ConnectorSettings(),
        )
    assert spawned == []


def _prepare_job(home, monkeypatch, *, agent="codex", project="", folder="", question="What is 2+2?"):
    _repos(monkeypatch, {})
    spawned = []
    job = start(
        agent,
        question,
        project,
        spawn=spawned.append,
        settings=ConnectorSettings(),
    )
    if folder:
        data = json.loads((_jobs_dir(home) / f"{job.id}.json").read_text(encoding="utf-8"))
        data["folder"] = str(folder)
        data["project"] = project
        (_jobs_dir(home) / f"{job.id}.json").write_text(json.dumps(data), encoding="utf-8")
    return job


def test_run_job_answer(tmp_path, home, monkeypatch):
    folder = tmp_path / "proj"
    folder.mkdir()
    _repos(monkeypatch, {"alpha": str(folder)})
    job = start(
        "codex",
        "What is 2+2?",
        "alpha",
        spawn=lambda argv: None,
        settings=ConnectorSettings(),
    )
    monkeypatch.setattr(
        "whyline.relaychat.ask.extract",
        lambda repo, cli, raw, answer_file: f"extracted:{raw}",
    )
    run = _ok_run("four")
    run_job(job.id, run=run, clock=Clock(), tmpdir=lambda: str(tmp_path / "unused"))
    done = get(job.id, pid_alive=lambda pid: False)
    assert done.state == "done"
    assert done.answer == "extracted:four"
    assert done.agent == "codex"
    assert len(run.calls) == 1
    command, prompt, kw = run.calls[0]
    assert prompt == "What is 2+2?" + PROMPT_TAIL
    assert kw["cwd"] == folder
    assert kw["timeout_seconds"] == 10 * 60
    assert command[0] == "codex"


def test_nonzero_exit_failure_text(home, monkeypatch):
    job = _prepare_job(home, monkeypatch)
    run = _ok_run(output="", stderr="quota exceeded\nmore detail\n", code=1)
    run_job(job.id, run=run, clock=Clock(), tmpdir=lambda: str(Path(home) / "tmp-ask"))
    done = get(job.id, pid_alive=lambda pid: False)
    assert done.state == "failed"
    assert done.answer == "codex could not answer: quota exceeded"


def test_missing_program_failure_text(home, monkeypatch):
    job = _prepare_job(home, monkeypatch)

    def run(command, prompt, **kw):
        raise FileNotFoundError("codex")

    run_job(job.id, run=run, clock=Clock(), tmpdir=lambda: str(Path(home) / "tmp-ask"))
    done = get(job.id, pid_alive=lambda pid: False)
    assert done.state == "failed"
    assert done.answer == "codex could not answer: codex"


def test_empty_output_failure_text(home, monkeypatch):
    job = _prepare_job(home, monkeypatch)
    run = _ok_run(output="  \n", stderr="", code=0)
    run_job(job.id, run=run, clock=Clock(), tmpdir=lambda: str(Path(home) / "tmp-ask"))
    done = get(job.id, pid_alive=lambda pid: False)
    assert done.state == "failed"
    assert done.answer.startswith("codex could not answer:")


def test_timeout_stops_with_minutes(home, monkeypatch):
    save(ConnectorSettings(ask_minutes=7))
    job = _prepare_job(home, monkeypatch)

    def run(command, prompt, **kw):
        raise TimeoutError("timed out")

    run_job(job.id, run=run, clock=Clock(), tmpdir=lambda: str(Path(home) / "tmp-ask"))
    done = get(job.id, pid_alive=lambda pid: False)
    assert done.state == "stopped"
    assert done.answer == "stopped: no answer in 7 minutes"


def test_timeout_from_timeout_expired(home, monkeypatch):
    import subprocess

    job = _prepare_job(home, monkeypatch)

    def run(command, prompt, **kw):
        raise subprocess.TimeoutExpired(command, kw["timeout_seconds"])

    run_job(job.id, run=run, clock=Clock(), tmpdir=lambda: str(Path(home) / "tmp-ask"))
    done = get(job.id, pid_alive=lambda pid: False)
    assert done.state == "stopped"
    assert done.answer == "stopped: no answer in 10 minutes"


def test_temporary_folder_is_removed(home, monkeypatch, tmp_path):
    job = _prepare_job(home, monkeypatch)
    created = []

    def tmpdir():
        d = tmp_path / "ask-tmp"
        d.mkdir()
        created.append(d)
        return str(d)

    def run(command, prompt, **kw):
        cwd = Path(kw["cwd"])
        assert cwd == created[0]
        assert cwd.is_dir()
        run.cwd = cwd
        return SimpleNamespace(exit_code=0, output="ok", stderr="")

    run.cwd = None
    monkeypatch.setattr(
        "whyline.relaychat.ask.extract",
        lambda repo, cli, raw, answer_file: raw,
    )
    run_job(job.id, run=run, clock=Clock(), tmpdir=tmpdir)
    assert created and not created[0].exists()
    done = get(job.id, pid_alive=lambda pid: False)
    assert done.state == "done"
    assert done.answer == "ok"


def test_project_folder_is_kept(tmp_path, home, monkeypatch):
    folder = tmp_path / "alpha"
    folder.mkdir()
    (folder / "readme.txt").write_text("keep me", encoding="utf-8")
    _repos(monkeypatch, {"alpha": str(folder)})
    job = start(
        "codex",
        "q",
        "alpha",
        spawn=lambda argv: None,
        settings=ConnectorSettings(),
    )
    monkeypatch.setattr(
        "whyline.relaychat.ask.extract",
        lambda repo, cli, raw, answer_file: raw,
    )
    run_job(
        job.id,
        run=_ok_run("ok"),
        clock=Clock(),
        tmpdir=lambda: str(tmp_path / "should-not-make"),
    )
    assert folder.is_dir()
    assert (folder / "readme.txt").read_text(encoding="utf-8") == "keep me"
    assert not (tmp_path / "should-not-make").exists()


def test_log_line(home, monkeypatch):
    question = "Q" * 250
    job = _prepare_job(home, monkeypatch, question=question)
    monkeypatch.setattr(
        "whyline.relaychat.ask.extract",
        lambda repo, cli, raw, answer_file: raw,
    )
    run_job(
        job.id,
        run=_ok_run("ok"),
        clock=Clock(),
        tmpdir=lambda: str(Path(home) / "tmp-ask"),
    )
    log = home / ".whyline" / "connector" / "log.jsonl"
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["agent"] == "codex"
    assert row["project"] == ""
    assert row["question"] == "Q" * 200
    assert row["state"] == "done"
    assert "seconds" in row
    assert "time" in row


@pytest.mark.parametrize("job_id", ["../x", "abc", "gggggggggggg", "", "abcd1234abcde"])
def test_get_refuses_a_bad_id(job_id):
    with pytest.raises(UnknownJob) as err:
        get(job_id, pid_alive=lambda pid: True)
    assert str(err.value) == f"No question with id {job_id}"


def test_get_refuses_a_missing_file():
    job_id = "aaaaaaaaaaaa"
    with pytest.raises(UnknownJob) as err:
        get(job_id, pid_alive=lambda pid: True)
    assert str(err.value) == f"No question with id {job_id}"


def test_dead_pid_becomes_stopped(home):
    job_id = "bbbbbbbbbbbb"
    _write_job(home, job_id, state="running", pid=99999, answer="")
    job = get(job_id, pid_alive=lambda pid: False)
    assert job.state == "stopped"
    assert job.answer == "stopped: whyline was not running"
    saved = json.loads((_jobs_dir(home) / f"{job_id}.json").read_text(encoding="utf-8"))
    assert saved["state"] == "stopped"
    assert saved["answer"] == "stopped: whyline was not running"


def test_live_running_job_stays_running(home):
    job_id = "cccccccccccc"
    _write_job(home, job_id, state="running", pid=7)
    job = get(job_id, pid_alive=lambda pid: pid == 7)
    assert job.state == "running"


def test_wait_returns_early_when_done(home):
    job_id = "dddddddddddd"
    _write_job(home, job_id, state="done", answer="ok", pid=0)
    clock = Clock()
    jobs = wait([job_id], 50, clock=clock, pid_alive=lambda pid: True)
    assert [j.state for j in jobs] == ["done"]
    assert jobs[0].answer == "ok"
    assert clock.sleeps == []
    assert clock.t == 0.0


def test_wait_polls_until_the_time_is_up(home):
    job_id = "eeeeeeeeeeee"
    _write_job(home, job_id, state="running", pid=3)
    clock = Clock()
    jobs = wait([job_id], 2, clock=clock, pid_alive=lambda pid: True)
    assert jobs[0].state == "running"
    assert clock.sleeps == [1, 1]
    assert clock.t == 2.0


def test_wait_does_not_stop_a_job_before_the_child_records_its_pid(home):
    job_id = "ffffffffffff"
    _write_job(home, job_id, state="running", pid=0)
    clock = Clock()
    jobs = wait([job_id], 2, clock=clock, pid_alive=lambda pid: False)
    assert jobs[0].state == "running"
    assert jobs[0].answer == ""
    assert clock.sleeps == [1, 1]


def test_running_count_counts_live_running_jobs(home):
    _write_job(home, "111111111111", state="running", pid=1)
    _write_job(home, "222222222222", state="running", pid=2)
    _write_job(home, "333333333333", state="done", pid=3)
    _write_job(home, "444444444444", state="running", pid=4)
    assert running_count(pid_alive=lambda pid: pid in {1, 2}) == 2
    assert running_count(pid_alive=lambda pid: False) == 0


def test_running_count_includes_a_job_waiting_for_its_pid(home):
    _write_job(home, "555555555555", state="running", pid=0)
    assert running_count(pid_alive=lambda pid: False) == 1
    assert running_count() == 1


def test_run_job_drains_stdout_so_a_large_write_cannot_deadlock(home, monkeypatch, tmp_path):
    """Unread PIPEd stdout used to fill the OS pipe buffer and hang until timeout."""
    script = tmp_path / "agent.py"
    script.write_text(
        "import sys\n"
        "sys.stderr.write('y' * 200000)\n"
        "sys.stderr.flush()\n"
        "sys.stdout.write('x' * 200000)\n"
        "sys.stdout.flush()\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "whyline.connector.jobs.connector_agents.command",
        lambda agent, folder: [sys.executable, str(script)],
    )
    monkeypatch.setattr(
        "whyline.relaychat.ask.extract",
        lambda repo, cli, raw, answer_file: f"got:{len(raw)}",
    )
    job = _prepare_job(home, monkeypatch)
    created = []

    def tmpdir():
        d = tmp_path / "ask-tmp"
        d.mkdir()
        created.append(d)
        return str(d)

    finished = threading.Event()

    def go():
        try:
            run_job(job.id, tmpdir=tmpdir)
        finally:
            finished.set()

    threading.Thread(target=go, daemon=True).start()
    assert finished.wait(15), (
        "run_job did not finish; unread PIPEd stdout filled and the child blocked"
    )
    done = get(job.id, pid_alive=lambda pid: False)
    assert done.state == "done"
    assert done.answer == "got:200000"


def test_run_job_default_timeout_kills_the_child(home, monkeypatch, tmp_path):
    script = tmp_path / "hang.py"
    script.write_text("import time\ntime.sleep(3600)\n", encoding="utf-8")
    monkeypatch.setattr(
        "whyline.connector.jobs.connector_agents.command",
        lambda agent, folder: [sys.executable, str(script)],
    )
    job = _prepare_job(home, monkeypatch)

    def tmpdir():
        d = tmp_path / "ask-tmp"
        d.mkdir()
        return str(d)

    run_job(job.id, clock=Clock(), tmpdir=tmpdir)
    done = get(job.id, pid_alive=lambda pid: False)
    assert done.state == "stopped"
    assert done.answer == "stopped: no answer in 10 minutes"
