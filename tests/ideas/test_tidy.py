"""Tests for nightly tidy-up (MEM-3)."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from whyline.ideas import bot, intent, memory, notes, store, telegram_in, tidy, worker


def _setup_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(tmp_path / "ideas"))
    conn = store.connect()
    return conn


def _set_agent(conn, main="claude", backup="codex"):
    with store._txn(conn):
        conn.execute(
            "INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)",
            ("assistant_agent", main),
        )
        conn.execute(
            "INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)",
            ("assistant_backup", backup),
        )


def _set_allowed_chats(conn, chats):
    with store._txn(conn):
        conn.execute(
            "INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)",
            (telegram_in.ALLOW_KEY, json.dumps(list(chats))),
        )


def _fake_run(payload: dict | str, *, exit_code: int = 0):
    calls = []

    def run_fn(command, prompt, **kwargs):
        calls.append({"command": command, "prompt": prompt, "kwargs": kwargs})
        if isinstance(payload, str):
            text = payload
        else:
            text = "```json\n" + json.dumps(payload) + "\n```"
        return SimpleNamespace(exit_code=exit_code, output=text)

    return run_fn, calls


def test_tidy_changes_nothing_before_a_tap(monkeypatch, tmp_path):
    conn = _setup_home(monkeypatch, tmp_path)
    try:
        _set_agent(conn)
        _set_allowed_chats(conn, [101])
        memory.add("Existing fact one")
        memory.add("Existing fact two")
        day = date(2026, 12, 31)
        notes.add(day, datetime(2026, 12, 31, 10, 0), "prefer tea", "chat", "noted")

        run_fn, calls = _fake_run({"keep": ["User prefers tea"], "drop": [1]})
        proposal = tidy.run_day(conn, day, run_fn=run_fn, flush=False)
        assert proposal is not None
        assert calls[0]["kwargs"]["timeout_seconds"] == 120
        # Memory is untouched before any tap.
        assert memory.show() == ["Existing fact one", "Existing fact two"]
        # Proposal is stored in kv and queued as one card.
        stored = tidy.load(conn, day)
        assert stored is not None
        assert stored.keep == ("User prefers tea",)
        assert stored.drop == ((1, "Existing fact one"),)
        rows = conn.execute("SELECT * FROM outbox WHERE chat_id = 101").fetchall()
        assert len(rows) == 1
        buttons = json.loads(rows[0]["buttons_json"])
        assert len(buttons) == 2
        assert [b["text"] for b in buttons[0]] == ["Keep", "Skip"]
        assert [b["text"] for b in buttons[1]] == ["Drop", "Leave"]
        for row_btns in buttons:
            for btn in row_btns:
                assert len(btn["callback_data"].encode("utf-8")) <= bot.CALLBACK_DATA_LIMIT
    finally:
        conn.close()


def test_tidy_limits_redaction_and_duplicates(monkeypatch, tmp_path):
    conn = _setup_home(monkeypatch, tmp_path)
    try:
        _set_agent(conn)
        memory.add("Already known")
        memory.add("Drop target 1")
        memory.add("Drop target 2")
        memory.add("Drop target 3")
        memory.add("Drop target 4")
        day = date(2026, 12, 31)
        notes.add(day, datetime(2026, 12, 31, 11, 0), "notes", "chat", "ok")

        long_fact = "word " * 80
        raw_keep = [
            "Already known",  # duplicate of existing memory
            "Fact one\nwith newline",  # multiline -> one line
            "Fact one with newline",  # duplicate within keep
            "Email user@example.com secret",  # redacted
            long_fact,  # cut to 300
            "Fact four",
            "Fact five",
            "Fact six over limit",
        ]
        raw_drop = [0, 99, -1, 2, 2, 3, 4, 5]  # invalid, dup, and over 3 limit
        run_fn, _ = _fake_run({"keep": raw_keep, "drop": raw_drop})

        proposal = tidy.propose(conn, day, run_fn=run_fn)
        assert proposal is not None
        assert len(proposal.keep) == 5
        assert "Already known" not in proposal.keep
        assert proposal.keep[0] == "Fact one with newline"
        assert "user@example.com" not in proposal.keep[1]
        assert len(proposal.keep[2]) <= 300
        assert len(proposal.keep[2]) >= 295
        assert "Fact six over limit" not in proposal.keep
        assert proposal.drop == (
            (2, "Drop target 1"),
            (3, "Drop target 2"),
            (4, "Drop target 3"),
        )
    finally:
        conn.close()


def test_tidy_empty_day_and_no_proposal_and_no_agent(monkeypatch, tmp_path):
    conn = _setup_home(monkeypatch, tmp_path)
    try:
        _set_agent(conn)
        _set_allowed_chats(conn, [101])
        day = date(2026, 12, 31)

        # Empty day -> None, agent never called, no card.
        run_fn, calls = _fake_run({"keep": ["Should not run"], "drop": []})
        assert tidy.run_day(conn, day, run_fn=run_fn, flush=False) is None
        assert calls == []
        assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0

        # Notes exist, but nothing proposed -> None.
        notes.add(day, datetime(2026, 12, 31, 9, 0), "hi", "chat", "ok")
        empty_fn, _ = _fake_run({"keep": [], "drop": []})
        assert tidy.propose(conn, day, run_fn=empty_fn) is None

        # Agent fails / returns non-zero -> None.
        fail_fn, _ = _fake_run("error", exit_code=1)
        assert tidy.propose(conn, day, run_fn=fail_fn) is None
    finally:
        conn.close()


def test_tidy_keep_and_drop_by_text_and_stale_tap(monkeypatch, tmp_path):
    conn = _setup_home(monkeypatch, tmp_path)
    try:
        _set_agent(conn)
        _set_allowed_chats(conn, [101])
        memory.add("Line one")
        memory.add("Line two")
        memory.add("Line three")
        day = date(2026, 12, 31)
        notes.add(day, datetime(2026, 12, 31, 14, 0), "update", "chat", "ok")

        run_fn, _ = _fake_run({"keep": ["New fact"], "drop": [1, 3]})
        proposal = tidy.run_day(conn, day, run_fn=run_fn, flush=False)
        assert proposal is not None
        outbox_row = conn.execute("SELECT * FROM outbox WHERE chat_id = 101").fetchone()
        conn.execute("UPDATE outbox SET tg_message_id = 555 WHERE id = ?", (outbox_row["id"],))
        buttons = json.loads(outbox_row["buttons_json"])
        keep_cb = buttons[0][0]["callback_data"]
        skip_cb = buttons[0][1]["callback_data"]
        drop1_cb = buttons[1][0]["callback_data"]
        drop3_cb = buttons[2][0]["callback_data"]

        # Tap Keep on item 0.
        bot.handle(
            conn,
            {"id": 1, "chat_id": 101, "message_id": 555, "callback_data": keep_cb, "handled": 0},
        )
        assert "New fact" in memory.show()

        # Stale tap on Skip for item 0 answers "This card is out of date."
        bot.handle(
            conn,
            {"id": 2, "chat_id": 101, "message_id": 555, "callback_data": skip_cb, "handled": 0},
        )
        stale_reply = conn.execute(
            "SELECT text FROM outbox WHERE chat_id = 101 ORDER BY id DESC LIMIT 1"
        ).fetchone()["text"]
        assert stale_reply == bot.REQUEST_OUT_OF_DATE

        # Tap Drop on line 1 ("Line one"), then Drop on original line 3 ("Line three").
        # Even though line numbers shifted, "Line three" is forgotten by text, leaving "Line two".
        bot.handle(
            conn,
            {"id": 3, "chat_id": 101, "message_id": 555, "callback_data": drop1_cb, "handled": 0},
        )
        bot.handle(
            conn,
            {"id": 4, "chat_id": 101, "message_id": 555, "callback_data": drop3_cb, "handled": 0},
        )
        assert memory.show() == ["Line two", "New fact"]

        # Card outbox row was edited to show handled statuses and no remaining buttons.
        card = conn.execute("SELECT text, buttons_json FROM outbox WHERE id = ?", (outbox_row["id"],)).fetchone()
        assert "Kept: New fact" in card["text"]
        assert "Dropped: Line one" in card["text"]
        assert "Dropped: Line three" in card["text"]
        assert card["buttons_json"] is None
    finally:
        conn.close()


def test_tidy_memory_full_shows_message_on_line(monkeypatch, tmp_path):
    conn = _setup_home(monkeypatch, tmp_path)
    try:
        _set_agent(conn)
        _set_allowed_chats(conn, [101])
        for i in range(memory.MAX_LINES):
            memory.add(f"Fact {i}")
        day = date(2026, 12, 31)
        notes.add(day, datetime(2026, 12, 31, 15, 0), "more", "chat", "ok")

        run_fn, _ = _fake_run({"keep": ["Overflow fact"], "drop": []})
        tidy.run_day(conn, day, run_fn=run_fn, flush=False)
        outbox_row = conn.execute("SELECT * FROM outbox WHERE chat_id = 101").fetchone()
        conn.execute("UPDATE outbox SET tg_message_id = 777 WHERE id = ?", (outbox_row["id"],))
        keep_cb = json.loads(outbox_row["buttons_json"])[0][0]["callback_data"]

        bot.handle(
            conn,
            {"id": 1, "chat_id": 101, "message_id": 777, "callback_data": keep_cb, "handled": 0},
        )
        card = conn.execute("SELECT text FROM outbox WHERE id = ?", (outbox_row["id"],)).fetchone()
        assert memory.MEMORY_FULL in card["text"]
        assert len(memory.show()) == memory.MAX_LINES
    finally:
        conn.close()


def test_tidy_no_allowed_chats_stores_only(monkeypatch, tmp_path):
    conn = _setup_home(monkeypatch, tmp_path)
    try:
        _set_agent(conn)
        day = date(2026, 12, 31)
        notes.add(day, datetime(2026, 12, 31, 16, 0), "note", "chat", "ok")
        run_fn, _ = _fake_run({"keep": ["Console only fact"], "drop": []})
        proposal = tidy.run_day(conn, day, run_fn=run_fn, flush=False)
        assert proposal is not None
        assert tidy.load(conn, day) is not None
        assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
    finally:
        conn.close()


def test_tidy_confirm_ttl_24_hours(monkeypatch, tmp_path):
    conn = _setup_home(monkeypatch, tmp_path)
    try:
        _set_agent(conn)
        _set_allowed_chats(conn, [101])
        day = date(2026, 12, 31)
        notes.add(day, datetime(2026, 12, 31, 21, 30), "night", "chat", "ok")
        run_fn, _ = _fake_run({"keep": ["Morning fact"], "drop": []})
        tidy.run_day(conn, day, run_fn=run_fn, flush=False)
        outbox_row = conn.execute("SELECT * FROM outbox WHERE chat_id = 101").fetchone()
        keep_cb = json.loads(outbox_row["buttons_json"])[0][0]["callback_data"]
        routed = intent.route("", keep_cb, open_question=None)
        assert routed.kind == "tidy"

        # Valid 12 hours later (morning).
        morning = datetime.now(timezone.utc) + timedelta(hours=12)
        ok, updated, _ = tidy.apply_tap(
            conn,
            action=routed.name,
            day=routed.day,
            index=routed.index,
            code=routed.code,
            chat_id=101,
            now=morning,
        )
        assert ok is True
        assert updated is not None
        assert memory.show() == ["Morning fact"]
    finally:
        conn.close()


def test_worker_runs_tidy_once_per_day_and_respects_tidy_at(monkeypatch, tmp_path):
    conn = _setup_home(monkeypatch, tmp_path)
    try:
        with store._txn(conn):
            conn.execute(
                "INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)",
                (worker.ENABLED_KEY, "on"),
            )
        day = date(2026, 12, 31)
        notes.add(day, datetime(2026, 12, 31, 18, 0), "work", "chat", "ok")

        spawned = []

        def fake_tidy_spawn(day_str: str) -> int:
            # Marked as started before spawning.
            row = conn.execute(
                "SELECT value FROM kv WHERE key = ?", (tidy.TIDY_LAST_DAY_KEY,)
            ).fetchone()
            assert row is not None and row["value"] == day_str
            spawned.append(day_str)
            return 999

        # Before 21:30 -> does not spawn.
        worker.run_once(
            clock=lambda: datetime(2026, 12, 31, 21, 29),
            poll=lambda c, timeout=0: 0,
            flush=lambda c: 0,
            tidy_spawn=fake_tidy_spawn,
        )
        assert spawned == []

        # At/after 21:30 -> spawns once.
        worker.run_once(
            clock=lambda: datetime(2026, 12, 31, 21, 45),
            poll=lambda c, timeout=0: 0,
            flush=lambda c: 0,
            tidy_spawn=fake_tidy_spawn,
        )
        assert spawned == ["2026-12-31"]

        # Second pass on same day -> does not spawn again.
        worker.run_once(
            clock=lambda: datetime(2026, 12, 31, 22, 0),
            poll=lambda c, timeout=0: 0,
            flush=lambda c: 0,
            tidy_spawn=fake_tidy_spawn,
        )
        assert spawned == ["2026-12-31"]

        # Empty tidy_at turns it off.
        with store._txn(conn):
            conn.execute(
                "INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)",
                (tidy.TIDY_AT_KEY, ""),
            )
        next_day = date(2027, 1, 1)
        notes.add(next_day, datetime(2027, 1, 1, 10, 0), "new year", "chat", "ok")
        worker.run_once(
            clock=lambda: datetime(2027, 1, 1, 22, 0),
            poll=lambda c, timeout=0: 0,
            flush=lambda c: 0,
            tidy_spawn=fake_tidy_spawn,
        )
        assert spawned == ["2026-12-31"]
    finally:
        conn.close()
