import subprocess
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from whyline.agents import telegram
from whyline.ideas import assistant, bot, store, telegram_in, turn, worker

NOW = datetime(2026, 10, 20, 12, 0, 0)
CHAT = 11


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(tmp_path / "ideas"))
    return store.connect()


def _inbound(conn, update_id, text="use grok to implement", chat_id=CHAT):
    conn.execute(
        "INSERT INTO inbound (update_id, chat_id, at, kind, text, message_id) "
        "VALUES (?, ?, ?, 'message', ?, ?)",
        (update_id, chat_id, "2026-10-20T10:00:00Z", text, update_id + 100),
    )
    return conn.execute(
        "SELECT * FROM inbound WHERE update_id = ?", (update_id,)
    ).fetchone()


def _queue(conn, update_id, chat_id=CHAT):
    row = _inbound(conn, update_id, chat_id=chat_id)
    bot.handle(conn, row)
    return conn.execute(
        "SELECT * FROM turns WHERE update_id = ?", (update_id,)
    ).fetchone()


def _states(conn):
    return {r["update_id"]: r["state"] for r in conn.execute("SELECT * FROM turns")}


def _no_propose(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("propose must not run in the poll")

    monkeypatch.setattr(assistant, "propose", boom)


def test_a_free_message_queues_a_turn_and_does_not_propose(conn, monkeypatch):
    _no_propose(monkeypatch)
    made = _queue(conn, 1)
    assert made["state"] == "queued"
    assert made["chat_id"] == CHAT
    assert made["message_id"] == 101
    assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0


def test_a_turn_row_is_created_once_per_update(conn, monkeypatch):
    _no_propose(monkeypatch)
    row = _inbound(conn, 1)
    bot.handle(conn, row)
    conn.execute("UPDATE inbound SET handled = 0")
    bot.handle(conn, conn.execute("SELECT * FROM inbound").fetchone())
    assert conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 1


def test_a_command_stays_inline(conn):
    bot.handle(conn, _inbound(conn, 1, text="/help"))
    assert conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 1


def test_one_turn_per_chat_in_order(conn, monkeypatch):
    _no_propose(monkeypatch)
    _queue(conn, 1)
    _queue(conn, 2)
    spawned = []

    def spawn(turn_id):
        spawned.append(turn_id)
        return 900 + turn_id

    assert worker._start_turns(conn, NOW, spawn, lambda _pid: True) == 1
    assert spawned == [1]
    assert worker._start_turns(conn, NOW, spawn, lambda _pid: True) == 0
    assert _states(conn) == {1: "running", 2: "queued"}
    conn.execute("UPDATE turns SET state = 'done' WHERE id = 1")
    assert worker._start_turns(conn, NOW, spawn, lambda _pid: True) == 1
    assert spawned == [1, 2]


def test_at_most_two_turns_run_at_once(conn, monkeypatch):
    _no_propose(monkeypatch)
    for update_id, chat in ((1, 1), (2, 2), (3, 3)):
        _queue(conn, update_id, chat_id=chat)
    spawned = []

    def spawn(turn_id):
        spawned.append(turn_id)
        return 900 + turn_id

    assert worker._start_turns(conn, NOW, spawn, lambda _pid: True) == 2
    assert worker._start_turns(conn, NOW, spawn, lambda _pid: True) == 0
    assert spawned == [1, 2]
    conn.execute("UPDATE turns SET state = 'done' WHERE id = 1")
    assert worker._start_turns(conn, NOW, spawn, lambda _pid: True) == 1
    assert spawned == [1, 2, 3]


def test_a_running_turn_whose_process_died_is_failed(conn, monkeypatch):
    _no_propose(monkeypatch)
    _queue(conn, 1)
    worker._start_turns(conn, NOW, lambda _id: 4242, lambda _pid: True)
    worker._start_turns(conn, NOW, lambda _id: 1, lambda _pid: False)
    found = conn.execute("SELECT * FROM turns").fetchone()
    assert found["state"] == "failed"
    assert found["error"]


def test_poll_continues_while_a_turn_runs(conn, monkeypatch):
    _no_propose(monkeypatch)
    conn.execute(
        "INSERT INTO kv (key, value) VALUES ('enabled', 'on') "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
    )
    monkeypatch.setattr(telegram, "token_get", lambda **k: "123:secret")
    _queue(conn, 1)
    polls = []
    spawned = []
    calls = []

    def http(method, token, fields, files):
        calls.append((method, fields))
        if method == "getUpdates":
            if len(polls) == 2:
                return {"ok": True, "result": [{
                    "update_id": 2,
                    "message": {
                        "message_id": 2,
                        "date": 1_700_000_000,
                        "chat": {"id": CHAT + 1, "type": "private"},
                        "text": "use grok to implement",
                    },
                }]}
            return {"ok": True, "result": []}
        return {"ok": True, "result": True}

    telegram_in._save_allowed(conn, [CHAT, CHAT + 1])

    def poll(db, timeout=0):
        # the real poll: message 2 arrives while turn 1's child is alive
        polls.append(timeout)
        if len(polls) == 4:
            db.execute("UPDATE kv SET value = 'off' WHERE key = 'enabled'")
        return telegram_in.poll_once(
            db, http=http, sleep=lambda _s: None, timeout=timeout
        )

    moment = {"at": NOW}

    def clock():
        moment["at"] += timedelta(minutes=11)
        return moment["at"]

    worker.run_once(
        now=NOW,
        clock=clock,
        poll=poll,
        handle=bot.handle,
        flush=lambda _db: 0,
        spawn=lambda turn_id: spawned.append(turn_id) or 5000 + turn_id,
        pid_alive=lambda _pid: True,
        stop=lambda _pid: None,
        forever=True,
    )

    assert len(polls) == 4
    assert spawned == [1, 2]
    assert _states(conn) == {1: "running", 2: "running"}
    reactions = [f for m, f in calls if m == "setMessageReaction"]
    assert len(reactions) == 1
    assert reactions[0]["chat_id"] == CHAT + 1
    assert reactions[0]["message_id"] == 2
    assert telegram.SEEN in str(reactions[0]["reaction"])


def test_turn_subcommand_is_hidden_from_idea_help(capsys):
    from whyline import cli

    with pytest.raises(SystemExit):
        cli.main(["idea", "--help"])
    out = capsys.readouterr().out
    assert "SUPPRESS" not in out
    assert not [l for l in out.splitlines() if l.strip().startswith("turn ")]


def test_turn_child_argv_is_detached(monkeypatch):
    seen = {}

    def fake_popen(command, **options):
        seen["command"] = command
        seen["options"] = options
        return SimpleNamespace(pid=77)

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    assert worker._spawn_turn(7) == 77
    assert seen["command"] == [sys.executable, "-m", "whyline", "idea", "turn", "7"]
    assert seen["options"]["stdin"] == subprocess.DEVNULL
    assert (
        seen["options"].get("start_new_session") is True
        or "creationflags" in seen["options"]
    )


def test_run_marks_running_then_done_and_queues_the_reply(conn, monkeypatch):
    seen = {}

    def propose(conn_, text, **kwargs):
        seen["state"] = conn_.execute("SELECT state, pid FROM turns").fetchone()
        return assistant.Proposal(
            kind="reply", fields={}, summary="s", reply="Ship it."
        )

    monkeypatch.setattr(assistant, "propose", propose)
    made = _queue(conn, 1)
    assert turn.run(made["id"], conn=conn) == 0
    assert seen["state"]["state"] == "running"
    assert seen["state"]["pid"] is not None
    done = conn.execute("SELECT * FROM turns").fetchone()
    assert done["state"] == "done"
    assert done["finished"]
    reply = conn.execute("SELECT text FROM outbox").fetchone()
    assert reply["text"] == "Ship it."


def test_run_records_the_error_when_the_turn_raises(conn, monkeypatch):
    def propose(*args, **kwargs):
        raise RuntimeError("agent exploded")

    monkeypatch.setattr(assistant, "propose", propose)
    made = _queue(conn, 1)
    assert turn.run(made["id"], conn=conn) == 1
    failed = conn.execute("SELECT * FROM turns").fetchone()
    assert failed["state"] == "failed"
    assert failed["error"] == "agent exploded"
