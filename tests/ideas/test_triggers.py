"""Tests for trigger definitions in whyline.ideas.triggers."""

from __future__ import annotations

import json

import pytest

from whyline.ideas import store, telegram_in, triggers


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    ideas_home = tmp_path / "ideas"
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(ideas_home))

    conn = store.connect()
    telegram_in._save_allowed(conn, [101])

    repo_dir = home / "demo-repo"
    repo_dir.mkdir()
    (repo_dir / "plan.md").write_text(
        "- [ ] TASK-1: Check files\n", encoding="utf-8"
    )
    config = repo_dir / ".whyline" / "relay" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('plan = "plan.md"\n', encoding="utf-8")
    conn.execute(
        "INSERT INTO kv (key, value) VALUES ('repos', ?)",
        (json.dumps({"demo": str(repo_dir)}),),
    )

    agents_dir = home / ".whyline" / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "daily-check.toml").write_text(
        'runner = "claude"\ninstructions = "Check inbox."\n',
        encoding="utf-8",
    )

    try:
        yield conn, home, repo_dir
    finally:
        conn.close()


def test_round_trip_and_set_enabled(env):
    conn, _home, _repo_dir = env
    saved = triggers.save(
        conn,
        name="ci-watch",
        source="gate",
        gate="mail-from",
        gate_args={"sender": "alerts@example.com"},
        every_minutes=30,
        action="ask_repo",
        args={"repo": "demo", "question": "What failed?"},
        chat_id=101,
    )
    assert saved.name == "ci-watch"
    assert saved.source == "gate"
    assert saved.gate == "mail-from"
    assert saved.gate_args == {"sender": "alerts@example.com"}
    assert saved.every_minutes == 30
    assert saved.action == "ask_repo"
    assert saved.args == {"repo": "demo", "question": "What failed?"}
    assert saved.chat_id == 101
    assert saved.enabled is True
    assert saved.gate_state == {}
    assert saved.last_fired is None
    assert saved.fired_today == 0
    assert saved.dropped == 0
    assert saved.created

    got = triggers.get(conn, "ci-watch")
    assert got == saved
    assert triggers.list_all(conn) == [saved]

    disabled = triggers.set_enabled(conn, "ci-watch", False)
    assert disabled.enabled is False
    assert triggers.get(conn, "ci-watch").enabled is False

    enabled = triggers.set_enabled(conn, "ci-watch", True)
    assert enabled.enabled is True


def test_script_trigger_run_agent(env):
    conn, _home, _repo_dir = env
    saved = triggers.save(
        conn,
        name="nightly-agent",
        source="script",
        action="run_agent",
        args={"agent": "daily-check", "request": "Check inbox"},
        chat_id=101,
    )
    assert saved.source == "script"
    assert saved.gate == ""
    assert saved.gate_args == {}
    assert saved.action == "run_agent"
    assert saved.args == {"agent": "daily-check", "request": "Check inbox"}


@pytest.mark.parametrize("bad_name", ["", "1abc", "BadName", "has_underscore", "a" * 41, "a b"])
def test_bad_name_refused(env, bad_name):
    conn, _home, _repo_dir = env
    with pytest.raises(triggers.TriggerError):
        triggers.save(
            conn,
            name=bad_name,
            source="script",
            action="run_agent",
            args={"agent": "daily-check"},
            chat_id=101,
        )


def test_unknown_and_disallowed_actions_refused(env):
    conn, _home, _repo_dir = env
    with pytest.raises(triggers.TriggerError, match="Unknown action"):
        triggers.save(
            conn,
            name="bad-act",
            source="script",
            action="nonexistent_action",
            args={},
            chat_id=101,
        )

    for disallowed in ("status", "remind", "remember", "release_resume"):
        with pytest.raises(
            triggers.TriggerError, match=f"A trigger can't use {disallowed}."
        ):
            triggers.save(
                conn,
                name="disallowed-act",
                source="script",
                action=disallowed,
                args={},
                chat_id=101,
            )


def test_allowlist_and_action_arg_validation(env):
    conn, _home, _repo_dir = env
    # Unknown personal agent
    with pytest.raises(triggers.TriggerError):
        triggers.save(
            conn,
            name="bad-agent",
            source="script",
            action="run_agent",
            args={"agent": "no-such-agent"},
            chat_id=101,
        )
    # Unknown repo
    with pytest.raises(triggers.TriggerError):
        triggers.save(
            conn,
            name="bad-repo",
            source="script",
            action="ask_repo",
            args={"repo": "unknown-repo", "question": "Hi?"},
            chat_id=101,
        )
    # ask_repo without a question
    with pytest.raises(triggers.TriggerError, match="question"):
        triggers.save(
            conn,
            name="no-question",
            source="script",
            action="ask_repo",
            args={"repo": "demo", "question": "   "},
            chat_id=101,
        )


@pytest.mark.parametrize("field", ["question", "text"])
@pytest.mark.parametrize("question", [123, True, ["What changed?"], {"text": "Hi?"}])
def test_non_string_questions_are_not_saved(env, field, question):
    conn, _home, _repo_dir = env
    with pytest.raises(triggers.TriggerError, match="question"):
        triggers.save(
            conn,
            name="bad-question",
            source="script",
            action="ask_repo",
            args={"repo": "demo", field: question},
            chat_id=101,
        )
    assert triggers.list_all(conn) == []


@pytest.mark.parametrize("action", ["ask_repo", "do_task"])
@pytest.mark.parametrize("repo", [["demo"], ("demo",), "demo,demo"])
def test_non_scalar_repo_names_are_not_saved(env, action, repo):
    conn, _home, _repo_dir = env
    args = {"repo": repo}
    args.update({"question": "What changed?"} if action == "ask_repo" else {"task": "TASK-1"})
    with pytest.raises(triggers.TriggerError):
        triggers.save(
            conn,
            name="bad-repo",
            source="script",
            action=action,
            args=args,
            chat_id=101,
        )
    assert triggers.list_all(conn) == []


@pytest.mark.parametrize("field", ["task", "task_id"])
@pytest.mark.parametrize("task", [["TASK-1"], ("TASK-1",), "TASK-1,TASK-1"])
def test_non_scalar_task_names_are_not_saved(env, field, task):
    conn, _home, _repo_dir = env
    with pytest.raises(triggers.TriggerError, match="task"):
        triggers.save(
            conn,
            name="bad-task",
            source="script",
            action="do_task",
            args={"repo": "demo", field: task},
            chat_id=101,
        )
    assert triggers.list_all(conn) == []


@pytest.mark.parametrize(
    ("action", "args", "expected"),
    [
        (
            "ask_repo",
            {"text": "What changed?"},
            {"repo": "demo", "question": "What changed?"},
        ),
        (
            "do_task",
            {"task_id": " TASK-1 "},
            {"repo": "demo", "task": "TASK-1"},
        ),
    ],
)
def test_canonical_worker_arguments_round_trip(env, action, args, expected):
    conn, _home, _repo_dir = env
    saved = triggers.save(
        conn,
        name="canonical",
        source="script",
        action=action,
        args=args,
        chat_id=101,
    )
    assert saved.args == expected
    assert triggers.get(conn, saved.name) == saved


def test_unknown_gate_and_bad_every_minutes(env):
    conn, _home, _repo_dir = env
    with pytest.raises(triggers.TriggerError):
        triggers.save(
            conn,
            name="bad-gate",
            source="gate",
            gate="no-such-gate",
            gate_args={},
            every_minutes=15,
            action="run_agent",
            args={"agent": "daily-check"},
            chat_id=101,
        )
    for bad_minutes in (4, 721, True):
        with pytest.raises(triggers.TriggerError):
            triggers.save(
                conn,
                name="bad-mins",
                source="gate",
                gate="reminder-overdue",
                gate_args={},
                every_minutes=bad_minutes,
                action="run_agent",
                args={"agent": "daily-check"},
                chat_id=101,
            )


def test_disallowed_chat_refused(env):
    conn, _home, _repo_dir = env
    with pytest.raises(triggers.TriggerError, match="not allowed"):
        triggers.save(
            conn,
            name="bad-chat",
            source="script",
            action="run_agent",
            args={"agent": "daily-check"},
            chat_id=999,
        )


def test_remove_and_missing(env):
    conn, _home, _repo_dir = env
    triggers.save(
        conn,
        name="to-remove",
        source="script",
        action="run_agent",
        args={"agent": "daily-check"},
        chat_id=101,
    )
    assert triggers.remove(conn, "to-remove") is True
    assert triggers.get(conn, "to-remove") is None
    assert triggers.list_all(conn) == []
    assert triggers.remove(conn, "to-remove") is False

    with pytest.raises(LookupError):
        triggers.set_enabled(conn, "to-remove", False)
