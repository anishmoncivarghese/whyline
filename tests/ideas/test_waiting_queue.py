"""Telegram cards for the queue (QUE-10)."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from whyline.ideas import bot, setup, store, telegram_in, waiting
from whyline.queue import goahead, runner, state
from whyline.queue.state import Item, Queue, QueueError

CHAT = 5
PLAN = "plans/a.plan.md"
T0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
ON = lambda kind: True  # noqa: E731


class Head:
    value = "aaa1111"


def _handle_free(conn, message, *, run_fn=None):
    """``bot.handle`` then the detached turn, run in-process.

    Free text only queues a turn; the worker starts ``idea turn`` for it.
    """
    from whyline.ideas import turn

    conn.execute(
        "INSERT OR IGNORE INTO inbound (update_id, chat_id, at, kind, text, "
        "message_id) VALUES (?, ?, ?, ?, ?, ?)",
        (
            message["update_id"],
            message["chat_id"],
            "2026-10-20T10:00:00Z",
            message.get("kind", "message"),
            message.get("text", ""),
            message.get("message_id"),
        ),
    )
    bot.handle(conn, message, run_fn=run_fn)
    for row in conn.execute(
        "SELECT id FROM turns WHERE state = 'queued' ORDER BY id"
    ).fetchall():
        turn.run(row["id"], run_fn=run_fn, conn=conn)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(tmp_path / "ideas"))
    connection = store.connect()
    connection.execute(
        "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (setup.REPOS_KEY, json.dumps({"app": str(tmp_path / "app")})),
    )
    telegram_in._save_allowed(connection, [CHAT])
    return connection


@pytest.fixture
def root(tmp_path, monkeypatch):
    path = tmp_path / "app"
    path.mkdir()
    Head.value = "aaa1111"
    monkeypatch.setattr(goahead, "_head", lambda r: Head.value)
    monkeypatch.setattr(waiting, "_targets", lambda r: "github, pypi")
    return path


def ask_for(version="1.2.3", commit="aaa1111", **over):
    base = dict(version=version, commit=commit, tasks=2, commits=3, ready_ok=True,
                text=f"app: a is ready to release as v{version}. 2 tasks, 3 commits. Checks passed.",
                plan=PLAN, at=T0.isoformat(timespec="seconds"))
    return goahead.Ask(**{**base, **over})


def waiting_queue(root, **ask_over):
    queue = Queue(items=[Item(PLAN, state="waiting-for-you", stage="go-ahead"),
                         Item("plans/b.plan.md"), Item("plans/c.plan.md")])
    goahead.save_ask(root, queue, ask_for(**ask_over), clock=lambda: T0)
    return state.load(root)


def held_queue(root, reason="tests failed"):
    queue = Queue(items=[Item(PLAN, state="held", stage="relay", hold_reason=reason),
                         Item("plans/b.plan.md"), Item("plans/c.plan.md")])
    state.save(root, queue)


def scan(root, **kw):
    # Asks are saved at T0, so scan at T0 too; the real clock adds a reminder after six hours.
    kw.setdefault("clock", lambda: T0)
    return waiting.scan([("app", root)], relay_state=lambda r: None, relay_live=lambda r: None,
                        release_state=lambda r: None, **kw)


def cards(conn):
    return conn.execute("SELECT * FROM outbox ORDER BY id").fetchall()


def taps(row):
    cells = json.loads(row["buttons_json"])[0]
    return {c["text"]: c["callback_data"] for c in cells}


def press(conn, data):
    row = {"update_id": 1, "chat_id": CHAT, "message_id": 5, "text": "",
           "callback_data": data, "callback_id": "cb", "kind": "callback_query", "handled": 0}
    bot.handle(conn, row)
    return cards(conn)[-1]


def send(conn, root):
    waiting.sync(conn, scan(root), enabled=ON)


# --- scan -----------------------------------------------------------------------


def test_queue_held_text_and_button(root):
    held_queue(root)
    (found,) = scan(root)
    assert found.kind == "queue_held"
    assert found.text == ("app queue is holding at a: tests failed. "
                          "2 plans are waiting behind this.")
    assert found.buttons == ("queue_resume",)


def test_queue_goahead_text_buttons_and_key(root):
    waiting_queue(root)
    (found,) = scan(root)
    assert found.kind == "queue_goahead"
    assert found.text.startswith("app: a is ready to release as v1.2.3")
    assert found.buttons == ("queue_publish", "queue_hold")
    assert found.key == "1.2.3|aaa1111"


def test_queue_finished_summary_and_no_buttons(root):
    queue = Queue(items=[Item(PLAN, state="done", version="1.2.3")],
                  started=T0.isoformat(), finished=(T0 + timedelta(minutes=5)).isoformat())
    state.save(root, queue)
    (found,) = scan(root)
    assert found.kind == "queue_finished"
    assert found.text == "Queue finished: 1 plans, 1 releases (v1.2.3), 5m 00s."
    assert found.buttons == ()


def test_stopped_queue_is_not_finished(root):
    queue = Queue(items=[Item(PLAN, state="done"), Item("plans/b.plan.md")],
                  started=T0.isoformat(), finished=T0.isoformat())
    state.save(root, queue)
    assert scan(root) == []


def test_keys_change_with_the_stop(root):
    held_queue(root, "tests failed")
    first = scan(root)[0].key
    held_queue(root, "merge conflict")
    assert scan(root)[0].key != first


def test_held_card_follows_the_relay_stop_card(root):
    held_queue(root)
    saved = type("S", (), {"plan": PLAN, "task_id": "T-1", "paused_reason": "quota",
                           "paused_at": "now"})()
    found = waiting.scan([("app", root)], relay_state=lambda r: saved, relay_live=lambda r: None,
                         release_state=lambda r: None, plan_tasks=lambda r, p: None)
    assert [w.kind for w in found] == ["relay_stopped", "queue_held"]


def test_reminder_sent_once_with_still_waiting(conn, root):
    waiting_queue(root)
    late = lambda: T0 + timedelta(hours=7)  # noqa: E731
    waiting.sync(conn, scan(root, clock=late), enabled=ON)
    waiting.sync(conn, scan(root, clock=late), enabled=ON)
    texts = [row["text"] for row in cards(conn)]
    assert len(texts) == 2
    assert texts[1] == "Still waiting: " + texts[0]


def test_no_reminder_before_six_hours(conn, root):
    waiting_queue(root)
    waiting.sync(conn, scan(root, clock=lambda: T0 + timedelta(hours=5)), enabled=ON)
    assert len(cards(conn)) == 1


# --- cards and settings ---------------------------------------------------------


def test_cards_follow_waiting_settings(conn, root):
    held_queue(root)
    waiting.set_enabled(conn, waiting.RELAY_STOPPED, False)
    waiting.sync(conn, scan(root), enabled=waiting.kind_enabled(conn))
    assert cards(conn) == []
    waiting.set_enabled(conn, waiting.RELAY_STOPPED, True)
    waiting.sync(conn, scan(root), enabled=waiting.kind_enabled(conn))
    assert len(cards(conn)) == 1


def test_goahead_card_follows_release_setting(conn, root):
    waiting_queue(root)
    waiting.set_enabled(conn, waiting.RELEASE_STOPPED, False)
    waiting.sync(conn, scan(root), enabled=waiting.kind_enabled(conn))
    assert cards(conn) == []


# --- taps -----------------------------------------------------------------------


def test_publish_needs_both_taps(conn, root):
    waiting_queue(root)
    send(conn, root)
    first = taps(cards(conn)[0])
    assert list(first) == ["Publish", "Hold"]
    second = press(conn, first["Publish"])
    assert second["text"] == "Release v1.2.3 to github, pypi? This can't be undone."
    assert state.load(root).go_ahead == {}
    buttons = taps(second)
    assert list(buttons) == ["Yes, publish", "Hold"]
    press(conn, buttons["Yes, publish"])
    saved = state.load(root).go_ahead
    assert (saved["version"], saved["commit"], saved["by"]) == ("1.2.3", "aaa1111", "telegram")


def test_hold_declines_the_release(conn, root):
    waiting_queue(root)
    send(conn, root)
    press(conn, taps(cards(conn)[0])["Hold"])
    item = state.current(state.load(root))
    assert item.state == "held"
    assert item.hold_reason == "You held the release of v1.2.3"


def test_resume_starts_the_runner(conn, root, monkeypatch):
    held_queue(root)
    started = []
    monkeypatch.setattr(runner, "resume", lambda r: "Resumed a at relay.")
    monkeypatch.setattr(waiting, "_spawn_queue_runner", lambda r: started.append(r))
    send(conn, root)
    reply = press(conn, taps(cards(conn)[0])["Resume"])
    assert reply["text"].startswith("Resumed a at relay.")
    assert started == [root]


def test_resume_refused_with_its_reason(conn, root, monkeypatch):
    held_queue(root)
    started = []

    def refuse(r):
        raise QueueError("The queue is still running; hold it first.")

    monkeypatch.setattr(runner, "resume", refuse)
    monkeypatch.setattr(waiting, "_spawn_queue_runner", lambda r: started.append(r))
    send(conn, root)
    reply = press(conn, taps(cards(conn)[0])["Resume"])
    assert reply["text"] == "The queue is still running; hold it first."
    assert started == []


def test_taps_only_act_on_known_ids(conn, root, monkeypatch):
    waiting_queue(root)
    send(conn, root)
    row = conn.execute("SELECT * FROM waiting_cards").fetchone()
    first = taps(cards(conn)[0])
    before = state.path(root).read_text(encoding="utf-8")
    # an unknown id
    assert press(conn, "wt:queue_publish:999:abcd1234")["text"] == waiting.QUEUE_OUT_OF_DATE
    assert press(conn, "wt:queue_yes:999:abcd1234")["text"] == waiting.QUEUE_OUT_OF_DATE
    # a made-up code for a real id
    assert press(conn, f"wt:queue_hold:{row['id']}:abcd1234")["text"] == waiting.QUEUE_OUT_OF_DATE
    # free text naming a plan
    typed = {"update_id": 3, "chat_id": CHAT, "message_id": 7, "text": "hold a.plan.md",
             "callback_data": None, "callback_id": None, "kind": "message", "handled": 0}
    _handle_free(conn, typed)
    assert state.path(root).read_text(encoding="utf-8") == before
    # a stale version: the queue moved to a new commit before the tap
    Head.value = "bbb2222"
    waiting_queue(root, version="1.2.4", commit="bbb2222")
    changed = state.path(root).read_text(encoding="utf-8")
    assert press(conn, first["Publish"])["text"] == waiting.QUEUE_OUT_OF_DATE
    assert state.path(root).read_text(encoding="utf-8") == changed
    # an answered card
    conn.execute("UPDATE waiting_cards SET state = 'done'")
    assert press(conn, first["Hold"])["text"] == waiting.QUEUE_OUT_OF_DATE
    assert state.path(root).read_text(encoding="utf-8") == changed


def test_yes_uses_stored_version_not_message_text(conn, root):
    waiting_queue(root)
    send(conn, root)
    second = press(conn, taps(cards(conn)[0])["Publish"])
    row = conn.execute("SELECT key FROM waiting_cards").fetchone()
    assert row["key"] == "1.2.3|aaa1111"
    # the commit moves on after the second card: the Yes is refused with a reason
    Head.value = "ccc3333"
    reply = press(conn, taps(second)["Yes, publish"])
    assert reply["text"].startswith("That go-ahead was for commit aaa1111")
    assert state.load(root).go_ahead == {}


def test_actions_are_registered_as_tap_writes(conn):
    from whyline.ideas import actions

    for name in ("queue_resume", "queue_publish", "queue_hold"):
        assert actions.REGISTRY[name].writes is True
        assert actions.policy(conn)[name]["approval"] == "tap"


def test_fix_ready_card_carries_verbs_and_sha(tmp_path, monkeypatch):
    from whyline.raaid import changes, fixrun

    monkeypatch.setattr(changes, "summary", lambda *a: "ISS-7 · Title")
    run = fixrun.RunState(run_id="r1", stage="fix_ready", items=["ISS-7", "ISS-9"],
                          plan="fix.plan.md", head_sha="abc123")
    found = waiting.scan([("repo", tmp_path)], relay_state=lambda r: None,
                         release_state=lambda r: None, queue_state=lambda r: None,
                         fix_state=lambda r: run)
    assert [w.kind for w in found] == [waiting.FIX_READY]
    card = found[0]
    assert card.text.startswith("Fix ready: fix.plan.md · 2 items\nISS-7 · Title")
    assert card.buttons == ("fix_approve", "fix_changes", "fix_discard")
    assert "abc123" in card.key
    assert [waiting._LABELS[b] for b in card.buttons] == ["Approve", "Ask for changes", "Discard"]


def test_no_fix_card_for_other_stages(tmp_path):
    from whyline.raaid import fixrun

    for stage in ("fixing", "pr_open", "done"):
        run = fixrun.RunState(run_id="r", stage=stage, items=["ISS-1"])
        assert waiting.scan([("repo", tmp_path)], relay_state=lambda r: None,
                            release_state=lambda r: None, queue_state=lambda r: None,
                            fix_state=lambda r, run=run: run) == []


def test_fix_ready_on_by_default():
    assert waiting.FIX_READY in waiting.KINDS
