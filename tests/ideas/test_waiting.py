from pathlib import Path
from types import SimpleNamespace

from whyline.ideas import waiting
from whyline.release.state import State

ROOT = Path("/repo")


def task(task_id, checked):
    return SimpleNamespace(task_id=task_id, checked=checked)


def relay(**over):
    base = dict(plan="plans/daily.plan.md", task_id="WAIT-1", paused_reason="",
                paused_at="")
    return SimpleNamespace(**{**base, **over})


def release(**over):
    base = dict(version="1.2.3", step_ids=["a"], failed_id="", reason="")
    return State(**{**base, **over})


def scan(*, rel=None, relay_saved=None, live=None, alive=False, tasks=None,
         repos=None):
    return waiting.scan(
        repos or [("app", ROOT)],
        relay_state=lambda root: relay_saved,
        relay_live=lambda root: live,
        release_state=lambda root: rel,
        pid_alive=lambda pid: alive,
        plan_tasks=lambda root, plan: tasks,
    )


def test_release_stopped():
    found = scan(rel=release(failed_id="tag", reason="tag failed: no remote"))
    assert len(found) == 1
    item = found[0]
    assert item.kind == "release_stopped"
    assert item.key == "1.2.3|tag|tag failed: no remote"
    assert item.text == "app v1.2.3 stopped at tag: tag failed: no remote"
    assert item.buttons == ("why", "resume", "ask")


def test_release_stopped_by_user_without_failed_id():
    found = scan(rel=release(reason="You stopped before Publish."))
    assert [w.kind for w in found] == ["release_stopped"]


def test_release_not_stopped_without_failure_or_stop():
    assert scan(rel=release()) == []


def test_running_release_with_live_pid_gives_nothing():
    rel = release(failed_id="tag", reason="x", running=True, pid=42)
    assert scan(rel=rel, alive=True) == []


def test_dead_pid_with_running_true_counts_as_stopped():
    rel = release(failed_id="tag", reason="x", running=True, pid=42)
    assert [w.kind for w in scan(rel=rel, alive=False)] == ["release_stopped"]


def test_ci_failure_offers_rerun_and_plain_sentence():
    failure = {"cause": "tests", "run_id": "99", "job": "test", "workflow": "ci"}
    rel = release(failed_id="ci", reason="raw reason", failure=failure)
    item = scan(rel=rel)[0]
    assert item.buttons == ("why", "rerun", "ask")
    assert "raw reason" not in item.text
    assert item.text.startswith("app v1.2.3 stopped at ci: ")


def test_relay_stopped_with_reason():
    saved = relay(paused_reason="tests failed", paused_at="2026-12-01T10:00")
    item = scan(relay_saved=saved, tasks=[task("WAIT-1", False)])[0]
    assert item.kind == "relay_stopped"
    assert item.text == "app relay paused at WAIT-1: tests failed"
    assert item.key == "plans/daily.plan.md|WAIT-1|2026-12-01T10:00"
    assert item.buttons == ("why", "resume", "ask")


def test_relay_stopped_without_reason_has_unticked_tasks():
    item = scan(relay_saved=relay(), tasks=[task("WAIT-1", True), task("WAIT-2", False)])[0]
    assert item.kind == "relay_stopped"
    assert item.text == "app relay stopped at WAIT-1"


def test_relay_key_falls_back_to_reason():
    item = scan(relay_saved=relay(paused_reason="quota"), tasks=[task("WAIT-1", False)])[0]
    assert item.key == "plans/daily.plan.md|WAIT-1|quota"


def test_live_relay_gives_nothing():
    saved = relay(paused_reason="x")
    assert scan(relay_saved=saved, live=object(), tasks=[task("A", False)]) == []


def test_relay_finished():
    item = scan(relay_saved=relay(), tasks=[task("A", True), task("B", True)])[0]
    assert item.kind == "relay_finished"
    assert item.text == "app relay finished daily: 2 tasks"
    assert item.key == "plans/daily.plan.md|done"
    assert item.buttons == ()


def test_unreadable_repo_is_skipped_and_others_scanned():
    def state(root):
        if root == Path("/bad"):
            raise OSError("unreadable")
        return relay()

    found = waiting.scan(
        [("bad", Path("/bad")), ("good", Path("/good"))],
        relay_state=state, relay_live=lambda r: None,
        release_state=lambda r: None, pid_alive=lambda p: False,
        plan_tasks=lambda r, p: [task("A", True)],
    )
    assert [w.repo for w in found] == ["good"]


def test_keys_differ_when_reason_or_task_changes():
    a = scan(rel=release(failed_id="tag", reason="one"))[0].key
    b = scan(rel=release(failed_id="tag", reason="two"))[0].key
    assert a != b
    c = scan(relay_saved=relay(task_id="WAIT-1", paused_reason="x"), tasks=[task("A", False)])[0].key
    d = scan(relay_saved=relay(task_id="WAIT-2", paused_reason="x"), tasks=[task("A", False)])[0].key
    e = scan(relay_saved=relay(paused_reason="y"), tasks=[task("A", False)])[0].key
    assert len({c, d, e}) == 3


# --- cards --------------------------------------------------------------------

import json  # noqa: E402

import pytest  # noqa: E402

from whyline.ideas import bot, store, telegram_in, worker  # noqa: E402


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(tmp_path / "ideas"))
    return store.connect()


def item(kind=waiting.RELEASE_STOPPED, key="k1", text="app v1 stopped", buttons=None):
    if buttons is None:
        buttons = ("why", "rerun", "ask") if kind == waiting.RELEASE_STOPPED else ("why", "resume", "ask")
    return waiting.Waiting("app", ROOT, kind, key, text, buttons)


def allow(conn, *chats):
    for chat in chats:
        telegram_in._save_allowed(conn, [*telegram_in.allowed_chats(conn), chat])


def outbox(conn):
    return conn.execute("SELECT * FROM outbox ORDER BY id").fetchall()


ON = lambda kind: True  # noqa: E731


def test_one_card_per_stop(conn):
    allow(conn, 5)
    waiting.sync(conn, [item()], enabled=ON)
    waiting.sync(conn, [item()], enabled=ON)
    rows = outbox(conn)
    assert len(rows) == 1
    cells = json.loads(rows[0]["buttons_json"])[0]
    assert [c["text"] for c in cells] == ["Why", "Rerun", "Ask agent"]
    assert all(len(c["callback_data"].encode()) <= bot.CALLBACK_DATA_LIMIT for c in cells)
    assert conn.execute("SELECT COUNT(*) FROM waiting_cards").fetchone()[0] == 1


def test_relay_button_is_ask(conn):
    allow(conn, 5)
    waiting.sync(conn, [item(waiting.RELAY_STOPPED)], enabled=ON)
    cells = json.loads(outbox(conn)[0]["buttons_json"])[0]
    assert [c["text"] for c in cells] == ["Why", "Resume", "Ask"]


def test_cleared_stop_edits_card(conn):
    allow(conn, 5)
    waiting.sync(conn, [item()], enabled=ON)
    waiting.sync(conn, [], enabled=ON)
    row = outbox(conn)[0]
    assert row["text"] == "app v1 stopped\nDone ✓"
    assert row["buttons_json"] is None
    state = conn.execute("SELECT state FROM waiting_cards").fetchone()[0]
    assert state == "done"


def test_card_text_is_redacted(conn):
    allow(conn, 5)
    token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    waiting.sync(conn, [item(text=f"app stopped: token {token} rejected")], enabled=ON)
    text = outbox(conn)[0]["text"]
    assert token not in text
    assert "•••" in text


def test_safe_text_hides_context_secret_beside_token():
    from whyline.security import secrets as secret_scan

    value = "9f8e7d6c5b4a3210" + "fedcba9876543210"  # split so secret scans skip it
    line = ("secret" + '_key = "' + value + '" '
            "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8")
    out = waiting.safe_text(line)
    assert value not in out
    assert not secret_scan.scan_text(out, "waiting.txt", secret_scan._default_rules())


def test_safe_text_hides_multiline_private_key():
    from whyline.security import secrets as secret_scan

    body = "MIIEowIBAAKCAQEA0Z3VS5JJcds3xfn8" * 3
    text = (f"app stopped\n-----BEGIN RSA PRIVATE KEY-----\n{body}\n"
            "-----END RSA PRIVATE KEY-----")
    out = waiting.safe_text(text)
    assert body not in out
    assert out.startswith("app stopped")
    assert "•••" in out
    assert not secret_scan.scan_text(out, "waiting.txt", secret_scan._default_rules())


def test_safe_text_cuts_lines():
    assert waiting.safe_text("a\nb\nc", lines=2) == "a\nb"


def test_disabled_kind_sends_nothing(conn):
    allow(conn, 5)
    waiting.sync(conn, [item()], enabled=lambda kind: False)
    assert outbox(conn) == []


def test_no_allowed_chat_records_nothing(conn):
    waiting.sync(conn, [item()], enabled=ON)
    assert outbox(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM waiting_cards").fetchone()[0] == 0


def test_sync_error_does_not_stop_worker_tick(conn, caplog):
    def boom(_conn):
        raise RuntimeError("nope")

    worker._watch(conn, watch_fn=lambda c: None, waiting_fn=boom)
    assert "watch tick failed" in caplog.text


def test_safe_text_hides_private_key_running_past_line_cut():
    body = "\n".join("MIIEowIBAAKCAQEA0Z3VS5JJcds3xfn8" for _ in range(25))
    text = ("error: \n-----BEGIN RSA PRIVATE KEY-----\n" + body
            + "\n-----END RSA PRIVATE KEY-----")
    out = waiting.safe_text(text)
    assert "MIIEowIBAAKCAQEA" not in out
    assert "BEGIN RSA" not in out


# --- Why and Ask taps -----------------------------------------------------------

CHAT = 5


def seed(conn, kind, tmp_path):
    """One card for repo ``app`` rooted at tmp_path; returns {button text: data}."""
    from whyline.ideas import setup

    conn.execute(
        "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (setup.REPOS_KEY, json.dumps({"app": str(tmp_path)})),
    )
    allow(conn, CHAT)
    waiting.sync(conn, [item(kind)], enabled=ON)
    cells = json.loads(outbox(conn)[0]["buttons_json"])[0]
    return {c["text"]: c["callback_data"] for c in cells}


def press(conn, data):
    row = {"update_id": 1, "chat_id": CHAT, "message_id": 5, "text": "",
           "callback_data": data, "callback_id": "cb", "kind": "callback_query", "handled": 0}
    bot.handle(conn, row)
    return outbox(conn)[-1]["text"]


def say(conn, text):
    row = {"update_id": 2, "chat_id": CHAT, "message_id": 6, "text": text,
           "callback_data": None, "callback_id": None, "kind": "message", "handled": 0}
    bot.handle(conn, row)
    return outbox(conn)[-1]["text"]


def requests_for(conn, action):
    return conn.execute("SELECT * FROM requests WHERE action = ?", (action,)).fetchall()


@pytest.mark.parametrize("name,kind,button,data", [
    ("release_why", waiting.RELEASE_STOPPED, "Why", "why text"),
    ("release_ask", waiting.RELEASE_STOPPED, "Ask agent", "agent answer"),
    ("relay_why", waiting.RELAY_STOPPED, "Why", "Paused at WAIT-3"),
])
def test_read_only_tap_calls_function_with_card_root_and_audits(
        conn, tmp_path, monkeypatch, name, kind, button, data):
    seen = []
    monkeypatch.setattr(waiting, name, lambda root: seen.append(root) or data)
    taps = seed(conn, kind, tmp_path)
    assert press(conn, taps[button]) == data
    assert seen == [tmp_path]
    rows = requests_for(conn, name)
    assert len(rows) == 1 and rows[0]["state"] == "done"


def test_tap_reply_goes_through_safe_text(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(waiting, "release_why", lambda root: "token ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8 leaked")
    taps = seed(conn, waiting.RELEASE_STOPPED, tmp_path)
    assert "ghp_" not in press(conn, taps["Why"])


def test_relay_why_keeps_pause_line_and_all_twenty_log_lines(conn, tmp_path, monkeypatch):
    from whyline_relay import state as relay_state
    from whyline_relay import status

    log = tmp_path / "relay.log"
    log.write_text("\n".join(f"log line {n}" for n in range(1, 31)), encoding="utf-8")
    monkeypatch.setattr(status, "pause_state", lambda root: None)
    monkeypatch.setattr(status, "pause_line", lambda state: "Paused at WAIT-3")
    monkeypatch.setattr(relay_state, "load", lambda root: type("S", (), {"log_path": str(log)})())
    taps = seed(conn, waiting.RELAY_STOPPED, tmp_path)
    lines = press(conn, taps["Why"]).splitlines()
    assert lines[0] == "Paused at WAIT-3"
    assert lines[-1] == "log line 30"
    assert lines[2:] == [f"log line {n}" for n in range(11, 31)]


def test_relay_ask_takes_next_message_as_question(conn, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(waiting, "relay_ask", lambda root, q: asked.append((root, q)) or "because")
    taps = seed(conn, waiting.RELAY_STOPPED, tmp_path)
    assert press(conn, taps["Ask"]) == "What do you want to ask about the app relay?"
    assert requests_for(conn, "relay_ask") == []
    assert say(conn, "why did it stop?") == "because"
    assert asked == [(tmp_path, "why did it stop?")]
    assert len(requests_for(conn, "relay_ask")) == 1
    assert conn.execute("SELECT COUNT(*) FROM ideas").fetchone()[0] == 0


def test_stale_tap_is_refused(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(waiting, "release_why", lambda root: pytest.fail("ran"))
    taps = seed(conn, waiting.RELEASE_STOPPED, tmp_path)
    bad = taps["Why"][:-1] + ("a" if taps["Why"][-1] != "a" else "b")
    assert press(conn, bad) == waiting.OUT_OF_DATE
    assert requests_for(conn, "release_why") == []


def test_tap_on_done_row_is_refused(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(waiting, "release_why", lambda root: pytest.fail("ran"))
    taps = seed(conn, waiting.RELEASE_STOPPED, tmp_path)
    waiting.sync(conn, [], enabled=ON)
    assert press(conn, taps["Why"]) == waiting.OUT_OF_DATE


def test_typed_why_without_card_gets_help(conn, monkeypatch):
    monkeypatch.setattr(waiting, "release_why", lambda root: pytest.fail("ran"))
    monkeypatch.setattr(waiting, "relay_why", lambda root: pytest.fail("ran"))
    assert say(conn, "why") == waiting.WHY_HELP
    assert conn.execute("SELECT COUNT(*) FROM ideas").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0


# --- Resume and Rerun taps -----------------------------------------------------

def seed_buttons(conn, kind, tmp_path, buttons):
    from whyline.ideas import setup

    conn.execute(
        "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (setup.REPOS_KEY, json.dumps({"app": str(tmp_path)})),
    )
    allow(conn, CHAT)
    waiting.sync(conn, [item(kind, buttons=buttons)], enabled=ON)
    cells = json.loads(outbox(conn)[0]["buttons_json"])[0]
    return {c["text"]: c["callback_data"] for c in cells}


def stopped_release(tests=False, running=False):
    failure = {"cause": "tests", "run_id": "9"} if tests else {}
    return release(failed_id="push", reason="x", failure=failure, running=running, pid=42)


@pytest.fixture
def spawned(monkeypatch):
    calls = []
    monkeypatch.setattr(waiting, "spawn_release", lambda root, argv: calls.append((root, argv)) or 1)
    return calls


def test_resume_and_rerun_are_tap_write_actions():
    from whyline.ideas import actions

    for name in ("release_resume", "release_rerun", "relay_resume"):
        spec = actions.REGISTRY[name]
        assert (spec.writes, spec.default_approval, spec.min_approval) == (True, "tap", "tap")
        assert name in actions.CARD_ONLY


def test_release_resume_spawns_detached_resume_and_audits(conn, tmp_path, monkeypatch, spawned):
    monkeypatch.setattr(waiting.release_state, "load", lambda root: stopped_release())
    taps = seed_buttons(conn, waiting.RELEASE_STOPPED, tmp_path, ("resume",))
    assert press(conn, taps["Resume"]) == "Resuming v1.2.3."
    assert spawned == [(tmp_path, ["resume", "--confirm-via", "telegram"])]
    rows = requests_for(conn, "release_resume")
    assert len(rows) == 1 and rows[0]["state"] == "done" and rows[0]["approval"] == "tap"
    assert rows[0]["confirmed_at"]


def test_release_rerun_spawns_rerun(conn, tmp_path, monkeypatch, spawned):
    monkeypatch.setattr(waiting.release_state, "load", lambda root: stopped_release())
    taps = seed_buttons(conn, waiting.RELEASE_STOPPED, tmp_path, ("rerun",))
    assert press(conn, taps["Rerun"]) == "Resuming v1.2.3."
    assert spawned == [(tmp_path, ["rerun", "--confirm-via", "telegram"])]
    assert requests_for(conn, "release_rerun")[0]["state"] == "done"


def test_rerun_after_tests_failed_asks_first(conn, tmp_path, monkeypatch, spawned):
    monkeypatch.setattr(waiting.release_state, "load", lambda root: stopped_release(tests=True))
    taps = seed_buttons(conn, waiting.RELEASE_STOPPED, tmp_path, ("rerun",))
    assert press(conn, taps["Rerun"]) == waiting.RERUN_QUESTION
    assert spawned == [] and requests_for(conn, "release_rerun") == []
    cells = json.loads(outbox(conn)[-1]["buttons_json"])[0]
    answers = {c["text"]: c["callback_data"] for c in cells}
    assert list(answers) == ["Rerun anyway", "Cancel"]
    assert press(conn, answers["Rerun anyway"]) == "Resuming v1.2.3."
    assert spawned == [(tmp_path, ["rerun", "--confirm-via", "telegram", "--yes"])]
    assert len(requests_for(conn, "release_rerun")) == 1


def test_rerun_cancel_does_nothing(conn, tmp_path, monkeypatch, spawned):
    monkeypatch.setattr(waiting.release_state, "load", lambda root: stopped_release(tests=True))
    taps = seed_buttons(conn, waiting.RELEASE_STOPPED, tmp_path, ("rerun",))
    press(conn, taps["Rerun"])
    cells = json.loads(outbox(conn)[-1]["buttons_json"])[0]
    cancel = {c["text"]: c["callback_data"] for c in cells}["Cancel"]
    assert press(conn, cancel) == "Cancelled."
    assert spawned == [] and requests_for(conn, "release_rerun") == []


def test_tap_refused_while_running_release(conn, tmp_path, monkeypatch, spawned):
    monkeypatch.setattr(waiting.release_state, "load", lambda root: stopped_release(running=True))
    monkeypatch.setattr(waiting, "_pid_alive", lambda pid: True)
    taps = seed_buttons(conn, waiting.RELEASE_STOPPED, tmp_path, ("resume", "rerun"))
    assert press(conn, taps["Resume"]) == "Already running (started in the console)."
    assert press(conn, taps["Rerun"]) == "Already running (started in the console)."
    assert spawned == []
    assert requests_for(conn, "release_resume") == [] and requests_for(conn, "release_rerun") == []


def test_tap_refused_while_running_relay(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(waiting, "_relay_live", lambda root: object())
    monkeypatch.setattr(waiting, "_resume_relay", lambda c, root: pytest.fail("ran"))
    taps = seed_buttons(conn, waiting.RELAY_STOPPED, tmp_path, ("resume",))
    assert press(conn, taps["Resume"]) == "Already running (started in the console)."
    assert requests_for(conn, "relay_resume") == []


def test_relay_resume_uses_resume_relay_and_audits(conn, tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(waiting, "_relay_live", lambda root: None)
    monkeypatch.setattr(waiting, "_resume_relay", lambda c, root: seen.append(root))
    taps = seed_buttons(conn, waiting.RELAY_STOPPED, tmp_path, ("resume",))
    assert press(conn, taps["Resume"]) == "Resuming the app relay."
    assert seen == [tmp_path]
    assert requests_for(conn, "relay_resume")[0]["state"] == "done"


def test_resume_relay_calls_watch_without_an_idea(conn, tmp_path, monkeypatch):
    from whyline.ideas import watch

    calls = []
    monkeypatch.setattr(watch, "resume_relay",
                        lambda root, idea_id, c, **kw: calls.append((root, idea_id, c)))
    waiting._resume_relay(conn, tmp_path)
    assert calls == [(tmp_path, None, conn)]


def test_settings_default_on_and_set_enabled_round_trips(conn):
    assert waiting.settings(conn) == {kind: True for kind in waiting.KINDS}
    waiting.set_enabled(conn, waiting.RELAY_FINISHED, False)
    assert waiting.settings(conn)[waiting.RELAY_FINISHED] is False
    assert waiting.kind_enabled(conn)(waiting.RELAY_FINISHED) is False
    waiting.set_enabled(conn, waiting.RELAY_FINISHED, True)
    assert all(waiting.settings(conn).values())


def test_set_enabled_refuses_an_unknown_kind(conn):
    with pytest.raises(ValueError):
        waiting.set_enabled(conn, "bogus", False)
    assert all(waiting.settings(conn).values())


def test_open_cards_lists_only_open(conn):
    allow(conn, 7)
    waiting.sync(conn, [item(key="a"), item(key="b")], enabled=lambda kind: True)
    waiting.sync(conn, [item(key="a")], enabled=lambda kind: True)
    assert [row["key"] for row in waiting.open_cards(conn)] == ["a"]
