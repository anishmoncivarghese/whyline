import json
import os
from pathlib import Path

import pytest

from whyline.queue import state


def test_load_missing_is_none(tmp_path):
    assert state.load(tmp_path) is None


def test_round_trip(tmp_path):
    queue = state.Queue(
        publish="auto",
        items=[state.Item("plans/a.plan.md", bump="minor", ask=True)],
        pid=7,
        go_ahead={"version": "1.0.0"},
    )
    state.save(tmp_path, queue)
    assert state.path(tmp_path) == tmp_path / ".git" / "whyline-queue" / "queue.json"
    assert state.load(tmp_path) == queue


def test_unknown_keys_kept(tmp_path):
    file = state.path(tmp_path)
    file.parent.mkdir(parents=True)
    payload = {"schema": 1, "future": [1], "items": [{"plan": "p", "novel": "x"}]}
    file.write_text(json.dumps(payload))
    queue = state.load(tmp_path)
    state.save(tmp_path, queue)
    data = json.loads(file.read_text())
    assert data["future"] == [1]
    assert data["items"][0]["novel"] == "x"
    assert data["items"][0]["state"] == "waiting"


def test_newer_schema_refused(tmp_path):
    file = state.path(tmp_path)
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps({"schema": 99}))
    with pytest.raises(state.QueueError, match="newer whyline"):
        state.load(tmp_path)


def test_unreadable_refused(tmp_path):
    file = state.path(tmp_path)
    file.parent.mkdir(parents=True)
    file.write_text("{not json")
    with pytest.raises(state.QueueError, match="not readable"):
        state.load(tmp_path)


def test_current_and_active():
    queue = state.Queue(
        items=[
            state.Item("a", state="done"),
            state.Item("b", state="skipped"),
            state.Item("c", state="held"),
            state.Item("d"),
        ]
    )
    assert state.current(queue).plan == "c"
    assert not state.active(queue)
    queue.started = "t"
    assert state.active(queue)
    queue.finished = "t2"
    assert not state.active(queue)
    assert state.current(state.Queue(items=[state.Item("a", state="done")])) is None


def test_lock_taken_over_from_dead_pid(tmp_path):
    lock = tmp_path / ".git" / "whyline-queue" / "runner.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("4242\n")
    assert not state.running(tmp_path, pid_alive=lambda pid: False)
    state.acquire(tmp_path, pid_alive=lambda pid: False)
    assert lock.read_text().strip() == str(os.getpid())
    assert state.running(tmp_path, pid_alive=lambda pid: True)
    state.release(tmp_path)
    assert not lock.exists()


def test_lock_refused_for_live_pid(tmp_path):
    lock = tmp_path / ".git" / "whyline-queue" / "runner.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("4242\n")
    with pytest.raises(state.QueueBusy):
        state.acquire(tmp_path, pid_alive=lambda pid: True)
    assert lock.read_text().strip() == "4242"


def test_log_redacts(tmp_path):
    secret = "sk-" + "a" * 24
    state.log(tmp_path, f"key {secret} in {Path.home()}/work")
    text = (tmp_path / ".git" / "whyline-queue" / "queue.log").read_text()
    assert secret not in text
    assert str(Path.home()) not in text
    assert "~/work" in text


def test_log_trimmed(tmp_path):
    for i in range(state.LOG_LINES + 25):
        state.log(tmp_path, f"line {i}")
    lines = (tmp_path / ".git" / "whyline-queue" / "queue.log").read_text().splitlines()
    assert len(lines) == state.LOG_LINES
    assert lines[-1].endswith(f"line {state.LOG_LINES + 24}")
