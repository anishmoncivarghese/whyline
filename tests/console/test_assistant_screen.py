"""Assistant action policy and history modal."""

from __future__ import annotations

from datetime import datetime

import pytest
from textual.widgets import DataTable, SelectionList

from whyline.console import tui
from whyline.console.assistant_screen import AssistantScreen
from whyline.ideas import actions, memory, reminders, store

pytestmark = [
    pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed"),
    pytest.mark.asyncio,
]


class _Host(tui.App):
    def compose(self):
        yield tui.Static("host")


@pytest.fixture
def assistant_home(monkeypatch, tmp_path):
    home = tmp_path / "ideas"
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(home))
    from whyline.ideas import brief

    monkeypatch.setattr(
        brief, "access_status", lambda **k: {"Calendar": "granted", "Reminders": "denied"}
    )
    calls = []

    def background(**k):
        calls.append(k)
        return brief.BackgroundAccess(
            "/opt/py/python3.11", "python3.11",
            {"Calendar": "denied", "Reminders": "granted", "Mail": "allowed"},
        )

    monkeypatch.setattr(brief, "background_access", background)
    monkeypatch.setattr(brief, "_test_background_calls", calls, raising=False)
    return home


def _plain(value) -> str:
    return value.plain if hasattr(value, "plain") else str(value)


async def _open(app):
    screen = AssistantScreen()
    app.push_screen(screen)
    return screen


async def test_every_registry_action_is_listed(assistant_home):
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        assert [
            box.id.removeprefix("as-enabled-")
            for box in screen.query(tui.Checkbox)
            if box.id.startswith("as-enabled-")
        ] == list(actions.REGISTRY)
        for name in actions.REGISTRY:
            assert screen.query_one(f"#as-action-{name}")
            assert screen.query_one(f"#as-approval-{name}", tui.Select)


async def test_writing_action_cannot_be_set_to_none(assistant_home):
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        for name, action in actions.REGISTRY.items():
            if not action.writes:
                continue
            select = screen.query_one(f"#as-approval-{name}", tui.Select)
            values = [value for _label, value in select._options if value is not tui.Select.BLANK]
            assert values == ["tap"]
            assert select.value == "tap"


async def test_save_writes_only_changed_rows(monkeypatch, assistant_home):
    calls = []

    def set_policy(conn, name, **changes):
        calls.append((name, changes))

    monkeypatch.setattr(actions, "set_policy", set_policy)
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        screen.query_one("#as-enabled-capture", tui.Checkbox).value = False
        screen.query_one("#as-approval-status", tui.Select).value = "tap"
        await pilot.click("#as-save")
        await pilot.pause()
        assert app.screen is not screen

    assert calls == [
        ("capture", {"enabled": False, "approval": "none"}),
        ("status", {"enabled": True, "approval": "tap"}),
    ]


async def test_cancel_writes_nothing(monkeypatch, assistant_home):
    calls = []
    monkeypatch.setattr(actions, "set_policy", lambda *args, **kwargs: calls.append((args, kwargs)))
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        screen.query_one("#as-enabled-capture", tui.Checkbox).value = False
        await pilot.click("#as-cancel")
        await pilot.pause()
        assert app.screen is not screen
    assert calls == []


async def test_refused_save_stays_open_and_shows_error(monkeypatch, assistant_home):
    def refuse(*args, **kwargs):
        raise actions.PolicyError("policy refused")

    monkeypatch.setattr(actions, "set_policy", refuse)
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        screen.query_one("#as-enabled-capture", tui.Checkbox).value = False
        await pilot.click("#as-save")
        await pilot.pause()
        assert app.screen is screen
        assert "policy refused" in _plain(screen.query_one("#as-error").renderable)


async def test_history_renders_states_and_outcomes(assistant_home):
    conn = store.connect()
    try:
        ids = {}
        rows = (("queued", None), ("failed", "provider down"), ("done", "/tmp/result"))
        for state, outcome in rows:
            cursor = conn.execute(
                """
                INSERT INTO requests (
                    created_at, channel, action, args_json, proposed_by,
                    state, approval, result_path, error
                ) VALUES (?, ?, ?, '{}', 'user', ?, 'none', ?, ?)
                """,
                (
                    "2026-10-26T12:00:00Z",
                    "console",
                    "status",
                    state,
                    outcome if state == "done" else None,
                    outcome if state == "failed" else None,
                ),
            )
            ids[state] = str(cursor.lastrowid)
    finally:
        conn.close()

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        table = screen.query_one("#as-history", DataTable)
        assert table.row_count == 3
        for state, row_id in ids.items():
            assert _plain(table.get_cell(row_id, "state")) == state
        assert _plain(table.get_cell(ids["failed"], "outcome")) == "provider down"
        assert _plain(table.get_cell(ids["done"], "outcome")) == "/tmp/result"


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
async def test_buttons_stay_on_screen(assistant_home, size):
    app = _Host()
    async with app.run_test(size=size) as pilot:
        screen = await _open(app)
        await pilot.pause()
        for button_id in ("#as-save", "#as-cancel"):
            region = screen.query_one(button_id).region
            assert region.height > 0
            assert 0 <= region.x and region.right <= size[0]
            assert region.bottom <= size[1]


async def test_reminders_list_renders_pending_reminders(assistant_home):
    conn = store.connect()
    try:
        r1 = reminders.create(
            conn,
            11,
            datetime(2026, 10, 27, 9, 0),
            "buy milk",
            now=datetime(2026, 10, 26, 12, 0),
        )
        r2 = reminders.create(
            conn,
            11,
            datetime(2026, 10, 28, 14, 0),
            "call dentist",
            now=datetime(2026, 10, 26, 12, 0),
        )
    finally:
        conn.close()

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        row1 = screen.query_one(f"#as-reminder-{r1.id}")
        assert "buy milk" in _plain(row1.query_one(".as-reminder-text").renderable)
        assert "2026-10-27 09:00" in _plain(row1.query_one(".as-reminder-due").renderable)
        assert screen.query_one(f"#as-reminder-cancel-{r1.id}", tui.Button) is not None

        row2 = screen.query_one(f"#as-reminder-{r2.id}")
        assert "call dentist" in _plain(row2.query_one(".as-reminder-text").renderable)
        assert "2026-10-28 14:00" in _plain(row2.query_one(".as-reminder-due").renderable)
        assert screen.reminder_cancel_button(r2.id) is not None


async def test_reminder_cancel_removes_from_screen_and_calls_cancel(monkeypatch, assistant_home):
    conn = store.connect()
    try:
        r1 = reminders.create(
            conn,
            11,
            datetime(2026, 10, 27, 9, 0),
            "buy milk",
            now=datetime(2026, 10, 26, 12, 0),
        )
    finally:
        conn.close()

    cancelled = []
    real_cancel = reminders.cancel

    def spy_cancel(conn, reminder_id):
        cancelled.append(reminder_id)
        return real_cancel(conn, reminder_id)

    monkeypatch.setattr(reminders, "cancel", spy_cancel)

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        assert screen.query_one(f"#as-reminder-{r1.id}") is not None
        screen.reminder_cancel_button(r1.id).press()
        await pilot.pause()
        assert cancelled == [r1.id]
        with pytest.raises(tui.NoMatches):
            screen.query_one(f"#as-reminder-{r1.id}")
        assert screen.query_one("#as-reminders-empty") is not None

    conn = store.connect()
    try:
        assert reminders.pending(conn) == []
    finally:
        conn.close()


async def test_reminder_add_uses_parse_when_and_renders_row(monkeypatch, assistant_home):
    conn = store.connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO kv (key, value) VALUES ('telegram_allow', '[11]')"
        )
    finally:
        conn.close()

    parsed = []
    real_parse_when = reminders.parse_when

    def spy_parse_when(text, now):
        parsed.append(text)
        return real_parse_when(text, now)

    monkeypatch.setattr(reminders, "parse_when", spy_parse_when)

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        assert screen.query_one("#as-reminders-empty") is not None

        screen.query_one("#as-reminder-when", tui.Input).value = "tomorrow 9am"
        screen.query_one("#as-reminder-text", tui.Input).value = "buy groceries"
        screen.reminder_add_button().press()
        await pilot.pause()

        assert parsed == ["tomorrow 9am"]
        with pytest.raises(tui.NoMatches):
            screen.query_one("#as-reminders-empty")

        assert screen.query_one("#as-reminder-when", tui.Input).value == ""
        assert screen.query_one("#as-reminder-text", tui.Input).value == ""

        conn = store.connect()
        try:
            pending = reminders.pending(conn)
            assert len(pending) == 1
            rem = pending[0]
            assert rem.text == "buy groceries"
            assert rem.chat_id == 11
        finally:
            conn.close()

        row = screen.query_one(f"#as-reminder-{rem.id}")
        assert "buy groceries" in _plain(row.query_one(".as-reminder-text").renderable)
        assert screen.reminder_cancel_button(rem.id) is not None


async def test_reminder_add_bad_time_shows_inline_error(assistant_home):
    conn = store.connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO kv (key, value) VALUES ('telegram_allow', '[11]')"
        )
    finally:
        conn.close()

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()

        error_widget = screen.query_one("#as-reminder-error", tui.Static)
        assert "-empty" in error_widget.classes

        screen.query_one("#as-reminder-when", tui.Input).value = "not a valid time"
        screen.query_one("#as-reminder-text", tui.Input).value = "something"
        screen.reminder_add_button().press()
        await pilot.pause()

        assert "-empty" not in error_widget.classes
        assert "couldn't read the time" in _plain(error_widget.renderable)

        # The global screen error remains empty
        assert "-empty" in screen.query_one("#as-error", tui.Static).classes

        # No reminder was created
        conn = store.connect()
        try:
            assert reminders.pending(conn) == []
        finally:
            conn.close()

        # Correcting the when input clears the error on success
        screen.query_one("#as-reminder-when", tui.Input).value = "in 2h"
        screen.reminder_add_button().press()
        await pilot.pause()

        assert "-empty" in error_widget.classes
        conn = store.connect()
        try:
            assert len(reminders.pending(conn)) == 1
        finally:
            conn.close()


async def test_reminder_add_on_input_submitted(assistant_home):
    conn = store.connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO kv (key, value) VALUES ('telegram_allow', '[11]')"
        )
    finally:
        conn.close()

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()

        screen.query_one("#as-reminder-when", tui.Input).value = "in 30m"
        text_input = screen.query_one("#as-reminder-text", tui.Input)
        text_input.value = "submit on enter"
        await text_input.action_submit()
        await pilot.pause()

        conn = store.connect()
        try:
            pending = reminders.pending(conn)
            assert len(pending) == 1
            assert pending[0].text == "submit on enter"
            assert pending[0].chat_id == 11
        finally:
            conn.close()


async def test_reminder_add_requires_allowed_chat_and_does_not_fallback(assistant_home):
    # Seed an old reminder in the database with a formerly used chat_id
    conn = store.connect()
    try:
        old_rem = reminders.create(
            conn, 99, datetime(2026, 10, 26, 8, 0), "old reminder"
        )
        conn.execute("DELETE FROM kv WHERE key = 'telegram_allow'")
    finally:
        conn.close()

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()

        error_widget = screen.query_one("#as-reminder-error", tui.Static)
        assert "-empty" in error_widget.classes

        # Attempt to add reminder without an allowed chat
        screen.query_one("#as-reminder-when", tui.Input).value = "in 1h"
        screen.query_one("#as-reminder-text", tui.Input).value = "call home"
        screen.reminder_add_button().press()
        await pilot.pause()

        # Inline error shown and not empty
        assert "-empty" not in error_widget.classes
        assert "No allowed Telegram chat" in _plain(error_widget.renderable)

        # Global modal error must remain empty
        assert "-empty" in screen.query_one("#as-error", tui.Static).classes

        # Inputs are preserved so user doesn't lose text
        assert screen.query_one("#as-reminder-when", tui.Input).value == "in 1h"
        assert screen.query_one("#as-reminder-text", tui.Input).value == "call home"

        # Verify no reminder with NULL chat_id was created and old chat_id 99 was not reused
        conn = store.connect()
        try:
            pending = reminders.pending(conn)
            assert len(pending) == 1
            assert pending[0].id == old_rem.id
            null_chats = conn.execute(
                "SELECT * FROM reminders WHERE chat_id IS NULL"
            ).fetchall()
            assert len(null_chats) == 0
        finally:
            conn.close()

        # Now configure an allowed chat (e.g., chat_id 42)
        conn = store.connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO kv (key, value) VALUES ('telegram_allow', '[42]')"
            )
        finally:
            conn.close()

        # Press Add again
        screen.reminder_add_button().press()
        await pilot.pause()

        # Error is cleared and fields are reset
        assert "-empty" in error_widget.classes
        assert screen.query_one("#as-reminder-when", tui.Input).value == ""
        assert screen.query_one("#as-reminder-text", tui.Input).value == ""

        # Verify new reminder was created with allowed chat 42 (NOT 99, NOT NULL)
        conn = store.connect()
        try:
            pending = reminders.pending(conn)
            assert len(pending) == 2
            new_rem = [r for r in pending if r.id != old_rem.id][0]
            assert new_rem.text == "call home"
            assert new_rem.chat_id == 42
        finally:
            conn.close()


async def test_memory_section_show_and_forget(assistant_home):
    memory.add("First item")
    memory.add("Second item")

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()

        assert "First item" in _plain(screen.query_one("#as-memory-text-1", tui.Static).renderable)
        assert "Second item" in _plain(screen.query_one("#as-memory-text-2", tui.Static).renderable)

        screen.memory_forget_button(1).press()
        await pilot.pause()

        assert memory.show() == ["Second item"]
        assert "Second item" in _plain(screen.query_one("#as-memory-text-1", tui.Static).renderable)
        assert len(screen.query("#as-memory-text-2")) == 0


async def test_memory_section_edit_one_line(assistant_home):
    memory.add("Original line")

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()

        screen.memory_edit_button(1).press()
        await pilot.pause()

        input_widget = screen.query_one("#as-memory-edit-input-1", tui.Input)
        assert input_widget.value == "Original line"

        input_widget.value = "Modified line"
        screen.memory_save_button(1).press()
        await pilot.pause()

        assert memory.show() == ["Modified line"]
        assert "Modified line" in _plain(screen.query_one("#as-memory-text-1", tui.Static).renderable)


async def test_memory_section_clear_all_with_confirm(assistant_home):
    memory.add("Line A")
    memory.add("Line B")

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()

        screen.memory_clear_button().press()
        await pilot.pause()

        assert isinstance(app.screen, tui.ConfirmScreen)
        app.screen.query_one("#cancel", tui.Button).press()
        await pilot.pause()

        assert not isinstance(app.screen, tui.ConfirmScreen)
        assert memory.show() == ["Line A", "Line B"]

        screen.memory_clear_button().press()
        await pilot.pause()

        assert isinstance(app.screen, tui.ConfirmScreen)
        app.screen.query_one("#confirm", tui.Button).press()
        await pilot.pause()

        assert not isinstance(app.screen, tui.ConfirmScreen)
        assert memory.show() == []
        assert screen.query_one("#as-memory-empty", tui.Static)


async def test_cli_and_console_use_same_functions(assistant_home, monkeypatch):
    import argparse
    from whyline.ideas import cli

    calls = []
    real_show = memory.show
    real_add = memory.add
    real_forget = memory.forget
    real_edit = memory.edit
    real_clear = memory.clear

    def tracked_show():
        calls.append("show")
        return real_show()

    def tracked_add(fact):
        calls.append(("add", fact))
        return real_add(fact)

    def tracked_forget(n):
        calls.append(("forget", n))
        return real_forget(n)

    def tracked_edit(n, fact):
        calls.append(("edit", n, fact))
        return real_edit(n, fact)

    def tracked_clear():
        calls.append("clear")
        return real_clear()

    monkeypatch.setattr(memory, "show", tracked_show)
    monkeypatch.setattr(memory, "add", tracked_add)
    monkeypatch.setattr(memory, "forget", tracked_forget)
    monkeypatch.setattr(memory, "edit", tracked_edit)
    monkeypatch.setattr(memory, "clear", tracked_clear)

    # CLI uses memory.add, show, forget, clear
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    cli.add_parser(subparsers)

    cli.run(parser.parse_args(["idea", "memory", "add", "Fact from CLI"]))
    assert ("add", "Fact from CLI") in calls
    cli.run(parser.parse_args(["idea", "memory", "show"]))
    assert "show" in calls
    cli.run(parser.parse_args(["idea", "memory", "forget", "1"]))
    assert ("forget", 1) in calls
    cli.run(parser.parse_args(["idea", "memory", "clear"]))
    assert "clear" in calls

    # Now Console uses the exact same functions: show, edit, forget, clear
    real_add("Fact for console")
    calls.clear()

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        assert "show" in calls

        # Edit line 1
        screen.memory_edit_button(1).press()
        await pilot.pause()
        screen.query_one("#as-memory-edit-input-1", tui.Input).value = "Console edited"
        screen.memory_save_button(1).press()
        await pilot.pause()
        assert ("edit", 1, "Console edited") in calls

        # Forget line 1
        screen.memory_forget_button(1).press()
        await pilot.pause()
        assert ("forget", 1) in calls

        # Clear all
        real_add("Another item")
        screen.memory_clear_button().press()
        await pilot.pause()
        app.screen.query_one("#confirm", tui.Button).press()
        await pilot.pause()
        assert "clear" in calls


async def test_check_button_shows_the_shared_doctor(monkeypatch, assistant_home):
    from whyline.ideas import cli as ideas_cli

    calls = []

    def fake(conn, **_kwargs):
        calls.append(conn)
        return [ideas_cli.Check("memory", False, "mode 0644")]

    monkeypatch.setattr(ideas_cli, "assistant_doctor", fake)
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        screen.query_one("#as-check", tui.Button).press()
        await pilot.pause()
        text = _plain(screen.query_one("#as-check-result", tui.Static).render())
        assert "fail   memory: mode 0644" in text
    assert len(calls) == 1


async def test_check_button_includes_the_morning_brief_checks(monkeypatch, assistant_home):
    from whyline.ideas import brief
    from whyline.ideas import cli as ideas_cli

    for name in dir(ideas_cli):
        if name.endswith("_check") and name.startswith("_"):
            monkeypatch.setattr(ideas_cli, name, lambda *a, **k: ideas_cli.Check("x", True, "fine"))
    monkeypatch.setattr(
        brief, "check", lambda: [ideas_cli.Check("brief next run", True, "2026-10-29 07:00")]
    )
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        screen.query_one("#as-check", tui.Button).press()
        await pilot.pause()
        text = _plain(screen.query_one("#as-check-result", tui.Static).render())
        assert "brief next run: 2026-10-29 07:00" in text


async def test_morning_brief_button_runs_the_cli_function(assistant_home, monkeypatch):
    from whyline.ideas import brief, cli as ideas_cli

    result = brief.Brief(assistant_home / "today.md", "# Today\n\n- 09:00-10:00 Call", ("Work", "Home"))
    calls = []

    def fake(out_dir, *, calendars, run=None):
        calls.append((out_dir, list(calendars)))
        return result

    monkeypatch.setattr(brief, "calendar", fake)
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        button = screen.query_one("#as-brief-grant", tui.Button)
        assert str(button.label) == "Grant Calendar access and preview"
        button.press()
        await pilot.pause()
        text = _plain(screen.query_one("#as-brief-result", tui.Static).render())
        assert "09:00-10:00 Call" in text
        picker = screen.query_one("#as-brief-calendars", SelectionList)
        assert picker.option_count == 2
    assert ideas_cli.brief.calendar is fake  # the CLI calls this same attribute
    assert calls == [(brief.default_dir(), [])]


def _allow_chat(chat_id):
    from whyline.ideas import telegram_in

    conn = store.connect()
    try:
        telegram_in._save_allowed(conn, [chat_id])
        conn.commit()
    finally:
        conn.close()


async def test_brief_setup_section_warns_and_calls_the_shared_setup(assistant_home, monkeypatch):
    from types import SimpleNamespace

    from textual.widgets import Input, Select

    from whyline import account
    from whyline.agents import telegram
    from whyline.ideas import brief, cli as ideas_cli

    monkeypatch.setattr(account, "enabled_agents", lambda: {"claude", "codex"})
    monkeypatch.setattr(telegram, "known_chats", lambda: {42: "Me"})
    monkeypatch.setattr(brief, "current", lambda: None)
    _allow_chat(42)
    calls = []

    def fake(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(trigger=SimpleNamespace(at=kwargs["at"]), runner=kwargs["runner"])

    monkeypatch.setattr(brief, "setup", fake)
    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        warning = _plain(screen.query_one("#as-brief-setup-warning", tui.Static).render())
        assert "calendar and email excerpts" in warning and "Telegram" in warning
        button = screen.query_one("#as-brief-setup", tui.Button)
        assert str(button.label) == "Create morning brief"
        screen.query_one("#as-brief-at", Input).value = "06:30"
        screen.query_one("#as-brief-runner", Select).value = "claude"
        screen.query_one("#as-brief-backup", Select).value = "codex"
        button.press()
        await pilot.pause()
        assert str(button.label) == "Update"
    assert calls == [{"at": "06:30", "runner": "claude", "backup": ("codex",), "chat_id": 42}]
    assert ideas_cli.brief.setup is fake  # the CLI calls this same attribute


async def test_brief_update_preselects_the_saved_chat(assistant_home, monkeypatch):
    from types import SimpleNamespace

    from textual.widgets import Select

    from whyline import account
    from whyline.agents import telegram
    from whyline.ideas import brief, telegram_in

    monkeypatch.setattr(account, "enabled_agents", lambda: {"claude", "codex"})
    monkeypatch.setattr(telegram, "known_chats", lambda: {42: "Me", 7: "Other"})
    conn = store.connect()
    try:
        telegram_in._save_allowed(conn, [42, 7])
        conn.commit()
    finally:
        conn.close()
    saved = SimpleNamespace(
        trigger=SimpleNamespace(at="07:00"), runner="claude", backup=(),
    )
    monkeypatch.setattr(brief, "current", lambda: saved)
    monkeypatch.setattr(brief, "current_chat", lambda: 7)
    calls = []

    def fake(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(trigger=SimpleNamespace(at=kwargs["at"]), runner=kwargs["runner"])

    monkeypatch.setattr(brief, "setup", fake)
    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        assert screen.query_one("#as-brief-chat", Select).value == 7
        screen.query_one("#as-brief-setup", tui.Button).press()
        await pilot.pause()
    assert calls[0]["chat_id"] == 7


async def test_brief_setup_shows_a_refusal(assistant_home, monkeypatch):
    from whyline.ideas import brief

    def refuse(**kwargs):
        raise brief.SetupError("claude is not enabled in Settings")

    monkeypatch.setattr(brief, "setup", refuse)
    monkeypatch.setattr(brief, "eligible_providers", lambda: ["claude"])
    monkeypatch.setattr(brief, "current", lambda: None)
    _allow_chat(42)
    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        screen.query_one("#as-brief-runner", tui.Select).value = "claude"
        screen.query_one("#as-brief-setup", tui.Button).press()
        await pilot.pause()
        text = _plain(screen.query_one("#as-brief-setup-result", tui.Static).render())
        assert "not enabled in Settings" in text


async def test_morning_brief_shows_the_denial(assistant_home, monkeypatch):
    from whyline.ideas import brief

    def denied(*a, **k):
        raise brief.AccessDenied()

    monkeypatch.setattr(brief, "calendar", denied)
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        screen.query_one("#as-brief-grant", tui.Button).press()
        await pilot.pause()
        text = _plain(screen.query_one("#as-brief-result", tui.Static).render())
        assert "System Settings > Privacy & Security > Calendars" in text


async def test_morning_brief_picker_saves_the_chosen_calendars(assistant_home, monkeypatch):
    from whyline.ideas import brief

    result = brief.Brief(assistant_home / "today.md", "# Today", ("Work", "Home"))
    monkeypatch.setattr(brief, "calendar", lambda *a, **k: result)
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        screen.query_one("#as-brief-grant", tui.Button).press()
        await pilot.pause()
        screen.query_one("#as-brief-calendars", SelectionList).select("Work")
        await pilot.pause()
    conn = store.connect()
    try:
        assert brief.selected(conn) == ["Work"]
    finally:
        conn.close()


async def test_mail_and_reminders_button_previews_and_saves_mailboxes(assistant_home, monkeypatch):
    from whyline.ideas import brief

    calls = []

    def fake_mail(out_dir, *, mailboxes, **kwargs):
        calls.append(("mail", list(mailboxes)))
        return brief.Brief(assistant_home / "mail.md", "# Mail\n\nNothing", ("INBOX", "Archive"))

    def fake_tasks(out_dir, **kwargs):
        calls.append(("tasks",))
        return brief.Brief(assistant_home / "tasks.md", "# Tasks\n\n- Pay rent", ())

    monkeypatch.setattr(brief, "mail", fake_mail)
    monkeypatch.setattr(brief, "reminders", fake_tasks)
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        button = screen.query_one("#as-brief-grant-mail", tui.Button)
        assert str(button.label) == "Grant Mail and Reminders access and preview"
        button.press()
        await pilot.pause()
        text = _plain(screen.query_one("#as-brief-mail-result", tui.Static).render())
        assert "Nothing" in text and "Pay rent" in text
        picker = screen.query_one("#as-brief-mailboxes", SelectionList)
        assert picker.option_count == 2
        picker.select("INBOX")
        await pilot.pause()
    assert calls == [("mail", []), ("tasks",)]
    conn = store.connect()
    try:
        assert brief.mailboxes_selected(conn) == ["INBOX"]
    finally:
        conn.close()


async def test_mail_and_reminders_button_shows_the_denial(assistant_home, monkeypatch):
    from whyline.ideas import brief

    def denied(*a, **k):
        raise brief.AccessDenied()

    monkeypatch.setattr(brief, "mail", denied)
    monkeypatch.setattr(
        brief, "reminders", lambda *a, **k: brief.Brief(assistant_home / "t.md", "# Tasks\n\n- Pay rent", ())
    )
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        screen.query_one("#as-brief-grant-mail", tui.Button).press()
        await pilot.pause()
        text = _plain(screen.query_one("#as-brief-mail-result", tui.Static).render())
        assert "System Settings" in text
        # Reminders is still read when Mail is refused.
        assert "Pay rent" in text
        access = _plain(screen.query_one("#as-brief-access", tui.Static).render())
        assert "Mail denied" in access


async def test_access_line_shows_each_permission(assistant_home, monkeypatch):
    from whyline.ideas import brief

    monkeypatch.setattr(brief, "mail", lambda *a, **k: brief.Brief(assistant_home / "m.md", "# Mail", ()))
    monkeypatch.setattr(brief, "reminders", lambda *a, **k: brief.Brief(assistant_home / "t.md", "# Tasks", ()))
    app = _Host()
    async with app.run_test(size=(120, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        access = _plain(screen.query_one("#as-brief-access", tui.Static).render())
        assert "Calendar granted" in access
        assert "Reminders denied" in access
        assert "Mail not checked yet" in access
        screen.query_one("#as-brief-grant-mail", tui.Button).press()
        await pilot.pause()
        access = _plain(screen.query_one("#as-brief-access", tui.Static).render())
        assert "Mail granted" in access


async def test_denial_offers_open_system_settings(assistant_home, monkeypatch):
    from whyline.ideas import brief

    def denied(*a, **k):
        raise brief.AccessDenied()

    opened = []
    monkeypatch.setattr(brief, "calendar", denied)
    monkeypatch.setattr(brief, "open_settings", lambda pane, **k: opened.append(pane))
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        button = screen.query_one("#as-brief-open-settings", tui.Button)
        assert button.has_class("-hidden")
        screen.query_one("#as-brief-grant", tui.Button).press()
        await pilot.pause()
        assert not button.has_class("-hidden")
        button.press()
        await pilot.pause()
        assert opened == ["calendars"]


async def test_reminders_denial_opens_the_reminders_page(assistant_home, monkeypatch):
    from whyline.ideas import brief

    monkeypatch.setattr(brief, "mail", lambda *a, **k: brief.Brief(assistant_home / "m.md", "# Mail", ()))

    def denied(*a, **k):
        raise brief.AccessDenied("Reminders", "Reminders", "reminders")

    opened = []
    monkeypatch.setattr(brief, "reminders", denied)
    monkeypatch.setattr(brief, "open_settings", lambda pane, **k: opened.append(pane))
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        screen.query_one("#as-brief-grant-mail", tui.Button).press()
        await pilot.pause()
        button = screen.query_one("#as-brief-open-settings-mail", tui.Button)
        assert not button.has_class("-hidden")
        button.press()
        await pilot.pause()
        assert opened == ["reminders"]


@pytest.fixture
def wt_repo(tmp_path, monkeypatch, assistant_home):
    import subprocess

    def git(cwd, *a):
        subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "t")
    (root / "a.txt").write_text("a")
    git(root, "add", "a.txt")
    git(root, "commit", "-m", "init")
    monkeypatch.chdir(root)
    return root


async def test_worktrees_list_matches_the_cli(wt_repo, capsys):
    import argparse

    from whyline import worktrees
    from whyline.ideas import cli as ideas_cli

    worktrees.make(wt_repo, "brainstorm", "one")
    worktrees.make(wt_repo, "plan", "two")
    assert ideas_cli.cmd_worktrees(argparse.Namespace(remove=None)) == 0
    cli_lines = capsys.readouterr().out.splitlines()

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        shown = [_plain(r.render()).rstrip() for r in screen.query(".as-worktree-text")]
    assert shown == cli_lines
    assert len(shown) == 2


async def test_remove_refuses_a_dirty_worktree_and_shows_why(wt_repo):
    from whyline import worktrees

    path = worktrees.make(wt_repo, "plan", "dirty")
    (path / "new.txt").write_text("x")
    clean = worktrees.make(wt_repo, "plan", "clean")

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        index = [w.path for w in screen._worktrees].index(path)
        screen.query_one(f"#as-worktree-remove-{index}", tui.Button).press()
        await pilot.pause()
        error = _plain(screen.query_one("#as-worktree-error", tui.Static).render())
        assert "uncommitted changes" in error
        assert path.exists()

        index = [w.path for w in screen._worktrees].index(clean)
        screen.query_one(f"#as-worktree-remove-{index}", tui.Button).press()
        await pilot.pause()
        assert not clean.exists()
        assert len(screen._worktrees) == 1


async def test_scheduled_rows_and_grant_button_share_background_access(assistant_home):
    from whyline.ideas import brief

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await _open(app)
        await pilot.pause(0.3)
        text = _plain(screen.query_one("#as-brief-scheduled", tui.Static).render())
        assert "Scheduled runs (python3.11)" in text
        assert "turn on python3.11" in text
        button = screen.query_one("#as-brief-grant-scheduled", tui.Button)
        assert str(button.label) == "Grant access for scheduled runs"
        button.press()
        await pilot.pause(0.3)
        assert brief._test_background_calls == [{"grant": False}, {"grant": True}]


async def test_waiting_section_saves_through_set_enabled(assistant_home, monkeypatch):
    from whyline.ideas import waiting

    conn = store.connect()
    telegram_in = __import__("whyline.ideas.telegram_in", fromlist=["x"])
    telegram_in._save_allowed(conn, [7])
    waiting.sync(
        conn,
        [waiting.Waiting("app", __import__("pathlib").Path("/r"),
                         waiting.RELEASE_STOPPED, "k", "app v1 stopped", ())],
        enabled=lambda kind: True,
    )
    expected = len(waiting.open_cards(conn))
    conn.close()
    calls = []
    real = waiting.set_enabled
    monkeypatch.setattr(
        waiting, "set_enabled", lambda c, k, on: (calls.append((k, on)), real(c, k, on))[1]
    )
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        assert screen.query_one("#as-waiting-cards", DataTable).row_count == expected == 1
        screen.query_one(f"#as-waiting-{waiting.RELAY_STOPPED}", tui.Checkbox).value = False
        screen._save()
    assert calls == [(waiting.RELAY_STOPPED, False)]
    conn = store.connect()
    assert waiting.settings(conn)[waiting.RELAY_STOPPED] is False
    conn.close()


async def test_feedback_section_saves_through_the_feedback_functions(
    assistant_home, monkeypatch
):
    from whyline.ideas import feedback

    calls = []
    real_enabled, real_delay = feedback.set_enabled, feedback.set_working_delay
    monkeypatch.setattr(
        feedback, "set_enabled", lambda c, on: (calls.append(("r", on)), real_enabled(c, on))[1]
    )
    monkeypatch.setattr(
        feedback, "set_working_delay",
        lambda c, s: (calls.append(("d", s)), real_delay(c, s))[1],
    )
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        screen.query_one("#as-feedback-reactions", tui.Checkbox).value = False
        screen.query_one("#as-feedback-delay", tui.Input).value = "20"
        screen._save()
    assert calls == [("r", False), ("d", 20)]
    conn = store.connect()
    assert feedback.enabled(conn) is False and feedback.working_delay(conn) == 20
    conn.close()


async def test_feedback_delay_outside_0_to_60_is_refused(assistant_home):
    from whyline.ideas import feedback

    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        screen.query_one("#as-feedback-delay", tui.Input).value = "61"
        screen._save()
        await pilot.pause()
        assert app.screen is screen
    conn = store.connect()
    assert feedback.working_delay(conn) == 8
    conn.close()


async def test_routing_table_and_wrong_button_call_refile(assistant_home):
    from whyline.ideas import router

    conn = store.connect()
    try:
        router.record(
            conn, "call mum", router.Routed(route="question", agent="claude", confidence=0.9),
            chat_id=1, turn_id=None, seconds=2.0,
        )
    finally:
        conn.close()
    app = _Host()
    async with app.run_test(size=(120, 60)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        table = screen.query_one("#as-routes", DataTable)
        assert table.row_count == 1
        assert "Also used to route messages." in str(screen.query_one("#as-brief-route-note").render())
        screen._refile_route("idea")
        await pilot.pause()
    conn = store.connect()
    try:
        assert router.examples(conn) == [("call mum", "idea")]
        assert len(store.list_ideas(conn)) == 1
        try:
            router.refile(conn, 1, "chat")
        except router.RefileError:
            pass
        else:
            raise AssertionError("chat must be refused")
    finally:
        conn.close()


async def test_router_settings_save_through_the_router_setters(monkeypatch, assistant_home):
    from whyline.ideas import router

    calls = []
    monkeypatch.setattr(router, "set_facts", lambda conn, v: calls.append(("facts", v)))
    monkeypatch.setattr(router, "set_auto_research", lambda conn, v: calls.append(("auto", v)))
    app = _Host()
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        assert screen.query_one("#as-router-facts", tui.Select).value == "ask"
        assert screen.query_one("#as-router-auto", tui.Checkbox).value is False
        screen.query_one("#as-router-facts", tui.Select).value = "both"
        screen.query_one("#as-router-auto", tui.Checkbox).value = True
        await pilot.click("#as-save")
        await pilot.pause()
    assert calls == [("facts", "both"), ("auto", True)]


async def test_notes_section_lists_days_lines_delete_and_search(assistant_home):
    from datetime import date as _date
    from whyline.ideas import notes

    conn = store.connect()
    conn.close()
    day = _date.today()
    notes.add(day, datetime(day.year, day.month, day.day, 9, 0), "first note alpha", "chat", "ok")
    notes.add(day, datetime(day.year, day.month, day.day, 10, 0), "second note beta", "chat", "ok")

    app = _Host()
    async with app.run_test(size=(120, 60)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        assert screen.query_one("#as-notes-day", tui.Select).value == day.isoformat()
        assert "first note alpha" in str(screen.query_one("#as-note-text-1").render())
        assert "second note beta" in str(screen.query_one("#as-note-text-2").render())

        # Search box uses recall.search
        screen.query_one("#as-notes-search", tui.Input).value = "beta"
        screen._search_notes()
        await pilot.pause()
        assert "second note beta" in str(screen.query_one("#as-notes-search-results").render())

        # Delete line runs in worker thread and removes line 1
        screen._delete_note_line(1)
        await screen.workers.wait_for_complete()
        await pilot.pause()
        remaining = notes.read(day)
        assert len(remaining) == 1
        assert "second note beta" in remaining[0]


async def test_notes_settings_save_through_shared_functions_and_refuse_bad_values(
    monkeypatch, assistant_home
):
    from whyline.ideas import notes, tidy

    calls = []
    real_set_tidy_at = tidy.set_tidy_at
    real_set_keep_days = notes.set_keep_days

    def spy_tidy_at(conn, val):
        calls.append(("tidy_at", val))
        return real_set_tidy_at(conn, val)

    def spy_keep_days(conn, val):
        calls.append(("keep_days", val))
        return real_set_keep_days(conn, val)

    monkeypatch.setattr(tidy, "set_tidy_at", spy_tidy_at)
    monkeypatch.setattr(notes, "set_keep_days", spy_keep_days)

    app = _Host()
    async with app.run_test(size=(120, 60)) as pilot:
        screen = await _open(app)
        await pilot.pause()

        # Bad time refused
        screen.query_one("#as-notes-tidy-at", tui.Input).value = "99:99"
        await pilot.click("#as-save")
        await pilot.pause()
        assert app.screen is screen
        assert str(screen.query_one("#as-notes-error").render()).strip()

        # Negative keep period refused
        screen.query_one("#as-notes-tidy-at", tui.Input).value = "21:30"
        screen.query_one("#as-notes-keep", tui.Input).value = "-3"
        await pilot.click("#as-save")
        await pilot.pause()
        assert app.screen is screen
        assert str(screen.query_one("#as-notes-error").render()).strip()

        # Valid values save through shared functions
        screen.query_one("#as-notes-tidy-at", tui.Input).value = "20:45"
        screen.query_one("#as-notes-keep", tui.Input).value = "60"
        await pilot.click("#as-save")
        await pilot.pause()
        assert app.screen is not screen

    assert ("tidy_at", "20:45") in calls
    assert ("keep_days", 60) in calls


async def test_tidy_now_empty_and_error_handling(monkeypatch, assistant_home):
    from datetime import date as _date
    from whyline.ideas import notes, tidy

    app = _Host()
    async with app.run_test(size=(120, 60)) as pilot:
        screen = await _open(app)
        await pilot.pause()

        # No notes today -> Nothing to tidy today.
        screen._tidy_now()
        await screen.workers.wait_for_complete()
        await pilot.pause()
        assert "Nothing to tidy today." in str(
            screen.query_one("#as-notes-tidy-status").render()
        )

        # Error in worker thread is shown in section without crashing
        day = _date.today()
        notes.add(day, datetime(day.year, day.month, day.day, 12, 0), "boom", "chat", "ok")
        monkeypatch.setattr(
            tidy, "run_day", lambda conn, d: (_ for _ in ()).throw(RuntimeError("agent failed"))
        )
        screen._tidy_now()
        await screen.workers.wait_for_complete()
        await pilot.pause()
        assert "agent failed" in str(screen.query_one("#as-notes-error").render())

        # SQLite-open failure in worker thread is shown in section and clears Tidying...
        db_path = assistant_home / "ideas.sqlite3"
        if db_path.exists():
            db_path.unlink()
        db_path.mkdir()
        screen._tidy_now()
        await screen.workers.wait_for_complete()
        await pilot.pause()
        assert str(screen.query_one("#as-notes-error").render()).strip()
        assert str(screen.query_one("#as-notes-tidy-status").render()).strip() == ""


async def test_stored_tidy_proposal_actions_use_apply_tap_without_telegram(
    monkeypatch, assistant_home
):
    from datetime import date as _date
    from whyline.ideas import tidy

    memory.add("Old fact to drop")
    today = _date.today().isoformat()
    proposal = tidy.Tidy(
        day=today,
        keep=("New durable fact",),
        drop=((1, "Old fact to drop"),),
        items=(
            tidy.TidyItem(kind="keep", text="New durable fact"),
            tidy.TidyItem(kind="drop", text="Old fact to drop", line=1),
        ),
        agent="claude",
    )
    conn = store.connect()
    try:
        tidy.store_and_send(conn, proposal, flush=False)
    finally:
        conn.close()

    tap_calls = []
    real_apply_tap = tidy.apply_tap

    def spy_apply_tap(conn, **kwargs):
        tap_calls.append(kwargs["action"])
        return real_apply_tap(conn, **kwargs)

    monkeypatch.setattr(tidy, "apply_tap", spy_apply_tap)

    app = _Host()
    async with app.run_test(size=(120, 60)) as pilot:
        screen = await _open(app)
        await pilot.pause()
        assert screen.query_one("#as-tidy-keep-0", tui.Button)
        assert screen.query_one("#as-tidy-skip-0", tui.Button)
        assert screen.query_one("#as-tidy-drop-1", tui.Button)
        assert screen.query_one("#as-tidy-leave-1", tui.Button)

        screen._apply_tidy_action("keep", 0)
        await pilot.pause()
        screen._apply_tidy_action("drop", 1)
        await pilot.pause()

    assert tap_calls == ["keep", "drop"]
    assert memory.show() == ["New durable fact"]


async def test_triggers_section_cli_parity_and_fire_now(
    monkeypatch, assistant_home, tmp_path
):
    from whyline import credentials
    from whyline.ideas import cli as ideas_cli, telegram_in, triggers

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    agents_dir = home / ".whyline" / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "daily-check.toml").write_text(
        'runner = "claude"\ninstructions = "Check inbox."\n',
        encoding="utf-8",
    )

    conn = store.connect()
    try:
        telegram_in._save_allowed(conn, [101])
    finally:
        conn.close()

    cred_store: dict[str, str] = {}
    monkeypatch.setattr(
        credentials, "save", lambda cred, val, **kw: cred_store.__setitem__(cred.name, val)
    )
    monkeypatch.setattr(
        credentials, "rotate", lambda name, val, **kw: cred_store.__setitem__(name, val)
    )
    monkeypatch.setattr(
        credentials,
        "get",
        lambda name: credentials.Credential(name=name, kind="env")
        if name in cred_store
        else None,
    )
    monkeypatch.setattr(credentials, "value", lambda name, **kw: cred_store[name])

    fire_calls = []

    def spy_fire(c, name, *, text="", by, now=None):
        fire_calls.append((name, text, by))
        return triggers.Fired(state="run", detail="Queued request 7.", request_id=7)

    monkeypatch.setattr(triggers, "fire", spy_fire)

    app = _Host()
    async with app.run_test(size=(120, 60)) as pilot:
        screen = await _open(app)
        await pilot.pause()

        # New trigger via console calls triggers.save
        screen.query_one("#as-trigger-name", tui.Input).value = "nightly-agent"
        screen.query_one("#as-trigger-source", tui.Select).value = "script"
        screen.query_one("#as-trigger-action", tui.Select).value = "run_agent"
        screen.query_one("#as-trigger-action-args", tui.Input).value = "agent=daily-check"
        screen._add_trigger()
        await pilot.pause()

        assert screen.query_one("#as-trigger-fire-nightly-agent", tui.Button)
        assert screen.query_one("#as-trigger-toggle-nightly-agent", tui.Button)
        assert screen.query_one("#as-trigger-remove-nightly-agent", tui.Button)

        # Fire now goes through triggers.fire with by="console"
        screen._fire_trigger("nightly-agent")
        await pilot.pause()
        assert fire_calls == [("nightly-agent", "", "console")]

        # Toggle off/on
        screen._toggle_trigger("nightly-agent")
        await pilot.pause()
        conn = store.connect()
        try:
            assert triggers.get(conn, "nightly-agent").enabled is False
        finally:
            conn.close()

        # Bad port refused
        screen.query_one("#as-trigger-port", tui.Input).value = "80"
        screen._toggle_trigger_endpoint()
        await pilot.pause()
        err_text = _plain(screen.query_one("#as-trigger-error", tui.Static).render())
        assert "1024" in err_text

        # Good port turns endpoint on through shared trigger_endpoint_set
        screen.query_one("#as-trigger-port", tui.Input).value = "8765"
        screen._toggle_trigger_endpoint()
        await pilot.pause()
        conn = store.connect()
        try:
            assert ideas_cli.trigger_endpoint_port(conn) == 8765
        finally:
            conn.close()

        # Show token once -> shows token + curl line
        screen._show_trigger_token()
        await pilot.pause()
        first_tok = cred_store[triggers.TOKEN_CREDENTIAL]
        status1 = _plain(screen.query_one("#as-trigger-status", tui.Static).render())
        assert first_tok in status1
        assert "127.0.0.1:8765" in status1
        assert f"Authorization: Bearer {first_tok}" in status1

        # Second Show token -> says it already exists, no token or curl
        screen._show_trigger_token()
        await pilot.pause()
        status2 = _plain(screen.query_one("#as-trigger-status", tui.Static).render())
        assert first_tok not in status2
        assert "curl" not in status2
        assert "already exists" in status2

        # New token -> rotates and shows new token + curl
        screen._rotate_trigger_token()
        await pilot.pause()
        second_tok = cred_store[triggers.TOKEN_CREDENTIAL]
        assert second_tok != first_tok
        status3 = _plain(screen.query_one("#as-trigger-status", tui.Static).render())
        assert second_tok in status3
        assert f"Authorization: Bearer {second_tok}" in status3

        # Turn endpoint off
        screen._toggle_trigger_endpoint()
        await pilot.pause()
        conn = store.connect()
        try:
            assert ideas_cli.trigger_endpoint_port(conn) is None
        finally:
            conn.close()

        # Remove trigger
        screen._remove_trigger("nightly-agent")
        await pilot.pause()
        conn = store.connect()
        try:
            assert triggers.get(conn, "nightly-agent") is None
        finally:
            conn.close()


async def test_trigger_endpoint_empty_port_and_locked_token(
    monkeypatch, assistant_home, tmp_path
):
    from whyline import credentials
    from whyline.ideas import cli as ideas_cli

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    set_calls = []
    real_set = ideas_cli.trigger_endpoint_set

    def spy_set(conn, port):
        set_calls.append(port)
        return real_set(conn, port)

    monkeypatch.setattr(ideas_cli, "trigger_endpoint_set", spy_set)

    def locked():
        raise credentials.Locked("keychain locked")

    monkeypatch.setattr(ideas_cli, "trigger_endpoint_show_token", locked)
    monkeypatch.setattr(ideas_cli, "trigger_endpoint_rotate_token", locked)

    app = _Host()
    async with app.run_test(size=(120, 60)) as pilot:
        screen = await _open(app)
        await pilot.pause()

        # Blank port is refused; the screen stays off and the button says Turn on
        screen.query_one("#as-trigger-port", tui.Input).value = ""
        screen._toggle_trigger_endpoint()
        await pilot.pause()
        assert set_calls == [""]
        assert screen._trigger_port is None
        assert str(screen.query_one("#as-trigger-endpoint-toggle", tui.Button).label) == "Turn on"
        err = _plain(screen.query_one("#as-trigger-error", tui.Static).render())
        assert "1024" in err

        # Locked credential store is reported, not raised
        for fn in (screen._show_trigger_token, screen._rotate_trigger_token):
            fn()
            await pilot.pause()
            err = _plain(screen.query_one("#as-trigger-error", tui.Static).render())
            assert "keychain locked" in err
