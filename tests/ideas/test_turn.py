import json
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from whyline.agents import telegram
from whyline.ideas import assistant, bot, feedback, store, telegram_in, turn, worker

NOW = datetime(2026, 10, 20, 12, 0, 0)
CHAT = 11


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(tmp_path / "ideas"))
    return store.connect()


@pytest.fixture(autouse=True)
def _no_agent_set(monkeypatch):
    """No assistant agent: the router errors, and the turn falls back to propose.

    Without an error an unclear message asks the user instead (test_turn_ask.py).
    """
    from whyline.ideas import router

    real = router.decide

    def decide(*args, **kwargs):
        if kwargs.get("run_fn") is not None:
            return real(*args, **kwargs)
        return router.Routed(route="unclear", error="no assistant agent is set")

    monkeypatch.setattr(router, "decide", decide)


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
        moment["at"] += timedelta(seconds=10)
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


# ---- FB-5: typing, Working on it…, and an ending ----------------------------


class _Net:
    """Fake Telegram: records every call, hands out message id 900."""

    def __init__(self):
        self.calls = []

    def __call__(self, method, token, fields, files):
        self.calls.append((method, fields))
        if method == "sendMessage":
            return {"ok": True, "result": {"message_id": 900}}
        return {"ok": True, "result": True}

    def of(self, method):
        return [f for m, f in self.calls if m == method]


@pytest.fixture
def net(monkeypatch):
    monkeypatch.setattr(telegram, "token_get", lambda **k: "123:secret")
    return _Net()


def _slow(monkeypatch, answer, *, waits=5):
    """A fake clock the feedback thread drives; the turn waits for it to end."""
    state = {"t": 0.0, "n": 0, "waits": []}
    done = threading.Event()

    def wait(_event, seconds):
        state["waits"].append(seconds)
        state["t"] += seconds
        state["n"] += 1
        if state["n"] >= waits:
            done.set()
            return True
        return False

    def free_turn(conn, row, routed, run_fn):
        assert done.wait(5)
        answer(conn, row)

    monkeypatch.setattr(bot, "free_turn", free_turn)
    return state, (lambda: state["t"]), wait


def _plain(text):
    return lambda conn, row: bot._say(conn, row, text)


def _no_feedback_thread():
    return not [t for t in threading.enumerate() if t.name == "turn-feedback"]


def test_fast_turn_sends_no_working_message(conn, net, monkeypatch):
    monkeypatch.setattr(bot, "free_turn", lambda c, r, i, f: bot._say(c, r, "Quick."))
    made = _queue(conn, 1)
    assert turn.run(made["id"], conn=conn, http=net, flush=lambda _c: 0) == 0
    assert net.of("sendMessage") == []
    assert net.of("editMessageText") == []
    assert conn.execute("SELECT text FROM outbox").fetchone()["text"] == "Quick."
    last = net.of("setMessageReaction")[-1]
    assert telegram.DONE in str(last["reaction"])
    assert last["message_id"] == 101
    assert _no_feedback_thread()


def test_slow_turn_edits_the_working_message_into_the_answer(conn, net, monkeypatch):
    state, clock, wait = _slow(monkeypatch, _plain("Ship it."))
    made = _queue(conn, 1)
    assert turn.run(
        made["id"], conn=conn, http=net, clock=clock, wait=wait, flush=lambda _c: 0
    ) == 0
    sent = net.of("sendMessage")
    assert len(sent) == 1
    assert sent[0]["text"].startswith("Working on it… (")
    edits = net.of("editMessageText")
    assert [(e["message_id"], e["text"]) for e in edits] == [(900, "Ship it.")]
    row = conn.execute("SELECT * FROM outbox").fetchone()
    assert row["sent_at"] is not None and row["tg_message_id"] == 900
    assert conn.execute("SELECT working_message_id FROM turns").fetchone()[0] == 900


def test_a_card_answer_edits_the_working_message_to_done(conn, net, monkeypatch):
    button = [[{"text": "Go", "callback_data": "x:1:0"}]]
    state, clock, wait = _slow(
        monkeypatch, lambda c, r: bot._say(c, r, "Card", button)
    )
    made = _queue(conn, 1)
    turn.run(made["id"], conn=conn, http=net, clock=clock, wait=wait, flush=lambda _c: 0)
    assert [e["text"] for e in net.of("editMessageText")] == ["Done ↓"]
    assert conn.execute("SELECT sent_at FROM outbox").fetchone()[0] is None


def test_typing_is_sent_every_four_seconds_until_the_end(conn, net, monkeypatch):
    state, clock, wait = _slow(monkeypatch, _plain("ok"))
    made = _queue(conn, 1)
    turn.run(made["id"], conn=conn, http=net, clock=clock, wait=wait, flush=lambda _c: 0)
    assert state["waits"] == [4.0] * 5
    assert len(net.of("sendChatAction")) == 5
    assert net.of("sendChatAction")[0]["action"] == "typing"
    assert _no_feedback_thread()


def test_working_delay_zero_turns_the_message_off(conn, net, monkeypatch):
    conn.execute("INSERT INTO kv (key, value) VALUES ('feedback_working_delay', '0')")
    state, clock, wait = _slow(monkeypatch, _plain("ok"))
    made = _queue(conn, 1)
    turn.run(made["id"], conn=conn, http=net, clock=clock, wait=wait, flush=lambda _c: 0)
    assert net.of("sendMessage") == []


def test_dead_turn_is_marked_failed(conn, monkeypatch):
    monkeypatch.setattr(telegram, "token_get", lambda **k: None)
    _no_propose(monkeypatch)
    _queue(conn, 1)
    worker._start_turns(conn, NOW, lambda _id: 4242, lambda _pid: True)
    worker._start_turns(conn, NOW, lambda _id: 1, lambda _pid: False)
    found = conn.execute("SELECT * FROM turns").fetchone()
    assert found["state"] == "failed"
    assert found["error"] == turn.STOPPED
    reply = conn.execute("SELECT * FROM outbox").fetchone()
    assert reply["text"] == (
        "Couldn't do that: Stopped without an answer "
        "(the Mac slept or the agent was cut off)."
    )
    assert json.loads(reply["buttons_json"])[0][0]["text"] == "Try again"


def test_a_turn_older_than_five_minutes_is_failed(conn, monkeypatch):
    monkeypatch.setattr(telegram, "token_get", lambda **k: None)
    _queue(conn, 1)
    worker._start_turns(conn, NOW, lambda _id: 4242, lambda _pid: True)
    worker._start_turns(
        conn, NOW + timedelta(minutes=6), lambda _id: 1, lambda _pid: True
    )
    assert conn.execute("SELECT state FROM turns").fetchone()[0] == "failed"


def test_try_again_queues_a_new_turn_once(conn, net, monkeypatch):
    def propose(*args, **kwargs):
        raise RuntimeError("agent\nexploded.")

    monkeypatch.setattr(assistant, "propose", propose)
    made = _queue(conn, 1)
    assert turn.run(made["id"], conn=conn, flush=lambda _c: 0) == 1
    reply = conn.execute("SELECT * FROM outbox").fetchone()
    assert reply["text"] == "Couldn't do that: agent exploded."
    data = json.loads(reply["buttons_json"])[0][0]["callback_data"]
    for update_id in (50, 51):
        conn.execute(
            "INSERT INTO inbound (update_id, chat_id, at, kind, callback_data) "
            "VALUES (?, ?, '2026-10-20T10:00:00Z', 'callback_query', ?)",
            (update_id, CHAT, data),
        )
        bot.handle(
            conn,
            conn.execute(
                "SELECT * FROM inbound WHERE update_id = ?", (update_id,)
            ).fetchone(),
        )
    assert conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 2
    retry = conn.execute("SELECT * FROM turns WHERE state = 'queued'").fetchone()
    assert retry["chat_id"] == CHAT and retry["message_id"] == 101
    texts = [r["text"] for r in conn.execute("SELECT text FROM outbox ORDER BY id")]
    assert texts[-2:] == ["Trying again.", "Already trying again."]
    text = conn.execute(
        "SELECT text FROM inbound WHERE update_id = ?", (retry["update_id"],)
    ).fetchone()[0]
    assert text == "use grok to implement"


def test_a_failure_reacts_sad(conn, net, monkeypatch):
    def propose(*args, **kwargs):
        raise RuntimeError("agent exploded")

    monkeypatch.setattr(assistant, "propose", propose)
    made = _queue(conn, 1)
    turn.run(made["id"], conn=conn, http=net, flush=lambda _c: 0)
    assert telegram.FAILED in str(net.of("setMessageReaction")[-1]["reaction"])


def test_reactions_off_sends_no_reaction_but_still_the_failure_reply(
    conn, net, monkeypatch
):
    feedback.set_enabled(conn, False)

    def propose(*args, **kwargs):
        raise RuntimeError("agent exploded")

    monkeypatch.setattr(assistant, "propose", propose)
    made = _queue(conn, 1)
    assert turn.run(made["id"], conn=conn, http=net, flush=lambda _c: 0) == 1
    assert net.of("setMessageReaction") == []
    reply = conn.execute("SELECT text FROM outbox").fetchone()
    assert reply["text"] == "Couldn't do that: agent exploded."


def _both_fail(monkeypatch, reason="claude didn't answer"):
    from whyline.ideas import router

    monkeypatch.setattr(
        router,
        "decide",
        lambda *a, **k: router.Routed(
            route="unclear", error=reason, skipped={"claude": None, "grok": None}
        ),
    )


def _route_to(monkeypatch, route, **extra):
    from whyline.ideas import router

    monkeypatch.setattr(
        router,
        "decide",
        lambda *a, **k: router.Routed(route=route, confidence=0.9, agent="claude", **extra),
    )


def _tap_retry(conn, update_id=60):
    reply = conn.execute(
        "SELECT * FROM outbox WHERE buttons_json LIKE '%turn:retry:%' ORDER BY id DESC"
    ).fetchone()
    data = next(
        b["callback_data"]
        for row in json.loads(reply["buttons_json"])
        for b in row
        if b["callback_data"].startswith("turn:retry:")
    )
    conn.execute(
        "INSERT INTO inbound (update_id, chat_id, at, kind, callback_data) "
        "VALUES (?, ?, '2026-10-20T10:00:00Z', 'callback_query', ?)",
        (update_id, CHAT, data),
    )
    bot.handle(
        conn,
        conn.execute("SELECT * FROM inbound WHERE update_id = ?", (update_id,)).fetchone(),
    )
    return conn.execute("SELECT * FROM turns WHERE state = 'queued'").fetchone()


def test_both_fail_saves_as_idea(conn, monkeypatch):
    _both_fail(monkeypatch)
    made = _queue(conn, 1)
    assert turn.run(made["id"], conn=conn, flush=lambda _c: 0) == 0
    found = conn.execute("SELECT * FROM turns").fetchone()
    assert found["state"] == "done"
    (idea,) = store.list_ideas(conn)
    assert idea.original_text == "use grok to implement"
    reply = conn.execute("SELECT * FROM outbox").fetchone()
    assert reply["text"] == (
        "Couldn't read this now (claude didn't answer). "
        "Saved as an idea so it isn't lost."
    )
    texts = [b["text"] for row in json.loads(reply["buttons_json"]) for b in row]
    assert "Try again" in texts and len(texts) > 1


def test_both_fail_reacts_with_a_thumb(conn, net, monkeypatch):
    _both_fail(monkeypatch)
    made = _queue(conn, 1)
    turn.run(made["id"], conn=conn, http=net, flush=lambda _c: 0)
    assert conn.execute("SELECT state FROM turns").fetchone()[0] == "done"
    assert telegram.DONE in str(net.of("setMessageReaction")[-1]["reaction"])
    assert not [r for r in conn.execute("SELECT text FROM outbox") if "Couldn't do that" in r[0]]


def test_try_again_that_re_routes_drops_the_saved_idea_once(conn, monkeypatch):
    _both_fail(monkeypatch)
    made = _queue(conn, 1)
    turn.run(made["id"], conn=conn, flush=lambda _c: 0)
    retry = _tap_retry(conn)
    _route_to(monkeypatch, "question", reply="Noon.")
    assert turn.run(retry["id"], conn=conn, flush=lambda _c: 0) == 0
    (idea,) = store.list_ideas(conn)
    assert idea.status == "dropped"
    notes = [
        r["note"]
        for r in conn.execute("SELECT note FROM events WHERE to_status = 'dropped'")
    ]
    assert notes == ["re-routed as question"]


def test_try_again_that_routes_to_idea_keeps_one_idea(conn, monkeypatch):
    _both_fail(monkeypatch)
    made = _queue(conn, 1)
    turn.run(made["id"], conn=conn, flush=lambda _c: 0)
    cards = conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
    retry = _tap_retry(conn)
    _route_to(monkeypatch, "idea")
    assert turn.run(retry["id"], conn=conn, flush=lambda _c: 0) == 0
    (idea,) = store.list_ideas(conn)
    assert idea.status == "captured"
    assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == cards + 1  # "Trying again."


def test_try_again_that_routes_to_brainstorm_keeps_the_saved_idea(conn, monkeypatch):
    _both_fail(monkeypatch)
    made = _queue(conn, 1)
    turn.run(made["id"], conn=conn, flush=lambda _c: 0)
    retry = _tap_retry(conn)
    _route_to(monkeypatch, "brainstorm")
    turn.run(retry["id"], conn=conn, flush=lambda _c: 0)
    (idea,) = store.list_ideas(conn)
    assert idea.status != "dropped"
    assert not [r for r in conn.execute("SELECT text FROM outbox") if "can't be brainstormed" in r[0]]


def test_the_reason_for_a_usage_limit_names_the_reset_time(conn, tmp_path, monkeypatch):
    from whyline import account
    from whyline.ideas import router

    home = tmp_path / "account"
    home.mkdir()
    monkeypatch.setattr(account.paths, "global_whyline_dir", lambda: home)
    assistant._kv_set(conn, assistant.ASSISTANT_KEY, "claude")
    assistant._kv_set(conn, assistant.BACKUP_KEY, "grok")

    def run_fn(command, prompt, **kwargs):
        return SimpleNamespace(
            exit_code=0, output="You've hit your usage limit. Resets in 2h30m"
        )

    made = _queue(conn, 1)
    assert turn.run(made["id"], conn=conn, run_fn=run_fn, flush=lambda _c: 0) == 0
    text = conn.execute("SELECT text FROM outbox").fetchone()["text"]
    assert text.startswith("Couldn't read this now (")
    assert "out of usage until" in text
    assert router  # decide ran for real


def test_turn_writes_one_daily_note_line(conn, monkeypatch):
    from whyline.ideas import notes

    _route_to(monkeypatch, "idea")
    made = _queue(conn, 1)
    assert turn.run(made["id"], conn=conn, flush=lambda _c: 0) == 0
    days = notes.days()
    assert len(days) == 1
    lines = notes.read(days[0])
    assert len(lines) == 1
    assert "idea · use grok to implement → saved as idea" in lines[0]


def test_turn_note_failure_never_fails_the_turn(conn, monkeypatch):
    from whyline.ideas import notes

    _route_to(monkeypatch, "idea")

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(notes, "add", broken)
    made = _queue(conn, 1)
    assert turn.run(made["id"], conn=conn, flush=lambda _c: 0) == 0
    assert _states(conn) == {1: "done"}

