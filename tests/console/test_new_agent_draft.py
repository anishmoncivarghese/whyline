import threading
from pathlib import Path

import pytest
from textual.widgets import Button, Input, Select, Static, TabbedContent, TextArea

from whyline.agents import definitions as d, draft as agent_draft, telegram
from whyline.console import mac_input, tui
from whyline.console.agents_screens import AgentTemplateScreen, NewAgentScreen
from whyline.console.tools_screens import ToolsScreen

pytestmark = [
    pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed"),
    pytest.mark.asyncio,
]

STATUS = {a: {"available": True, "label": "ok"} for a in ("claude", "codex", "grok", "antigravity")}


async def _until(pilot, condition, what: str) -> None:
    for _ in range(400):
        await pilot.pause()
        if condition():
            return
        await pilot.pause(0.02)
    raise AssertionError(f"never happened: {what}")


def _sample_draft(
    root: Path,
    *,
    name: str = "inbox-digest",
    description: str = "Daily inbox summary.",
    instructions: str = "Read unread mail and summarise it.",
    trigger: d.Trigger | None = None,
    delivery: str = "email: you@example.com",
    drafted: tuple[str, ...] = ("name", "description", "instructions", "trigger", "delivery"),
    missing: tuple[str, ...] = (
        "Needs gmail.send: add it in Agents → Tools → Connectors, then press Draft again.",
        "Needs pack:faq: add it in Agents → Tools → Knowledge, then press Draft again.",
    ),
    notes: tuple[str, ...] = ("Set github.create_issue to ask because it writes.",),
) -> agent_draft.Draft:
    defn = d.AgentDef(
        name=name,
        kind="personal",
        path=Path.home() / ".whyline" / "agents" / f"{name}.toml",
        root=root,
        instructions=instructions,
        runner="claude",
        description=description,
        trigger=trigger or d.Trigger(kind="weekdays", at="08:00"),
    )
    return agent_draft.Draft(
        defn=defn,
        missing=missing,
        drafted=drafted,
        notes=notes,
        delivery=delivery,
    )


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    from whyline import account

    monkeypatch.setattr(account, "agent_status", lambda root: STATUS)
    monkeypatch.setattr(mac_input, "available", lambda: True)
    monkeypatch.setattr(telegram, "known_chats", lambda: {})
    return home


async def test_describe_it_and_form_filled_from_draft(tmp_path, monkeypatch):
    sample = _sample_draft(tmp_path)
    monkeypatch.setattr(agent_draft, "create", lambda *a, **kw: sample)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(
            AgentTemplateScreen([], root=tmp_path, status=STATUS),
            app._new_agent_template_chosen,
        )
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, AgentTemplateScreen)
        assert "What should it do, when, and where should the answer go?" in str(
            screen.query_one("#nt-describe-hint", Static).renderable
        )
        assert str(screen.query_one("#nt-describe-example", Static).renderable).strip()
        screen.query_one("#nt-describe", TextArea).load_text("Summarise my inbox every weekday.")
        screen.query_one("#nt-draft", Button).press()
        await _until(pilot, lambda: isinstance(app.screen, NewAgentScreen), "NewAgentScreen opened")

        form = app.screen
        assert isinstance(form, NewAgentScreen)
        assert "Drafted from your description. Check each section before saving." in str(
            form.query_one("#na-draft-banner", Static).renderable
        )
        assert form.query_one("#na-name", Input).value == "inbox-digest"
        assert form.query_one("#na-description", Input).value == "Daily inbox summary."
        assert form.query_one("#na-instructions", TextArea).text == "Read unread mail and summarise it."
        assert form.query_one("#na-when", Select).value == "weekdays"
        assert form.query_one("#na-at", Input).value == "08:00"
        assert form.query_one("#na-email", Input).value == "you@example.com"
        assert form.query_one("#na-drafted-name", Static).display is True
        assert form.query_one("#na-drafted-description", Static).display is True
        assert form.query_one("#na-drafted-skills", Static).display is False
        assert form.query_one("#na-draft-missing").display is True
        assert form.query_one("#na-draft-notes").display is True


async def test_drafted_marks_cleared_on_edit(tmp_path):
    sample = _sample_draft(tmp_path)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(NewAgentScreen(tmp_path, STATUS, draft=sample))
        await pilot.pause()
        form = app.screen
        assert form.query_one("#na-drafted-name", Static).display is True
        assert form.query_one("#na-drafted-description", Static).display is True
        assert form.query_one("#na-drafted-instructions", Static).display is True
        assert form.query_one("#na-drafted-trigger", Static).display is True

        form.query_one("#na-name", Input).value = "my-digest"
        form.query_one("#na-description", Input).value = "Edited description."
        form.query_one("#na-instructions", TextArea).load_text("Edited instructions.")
        await pilot.pause()

        assert form.query_one("#na-drafted-name", Static).display is False
        assert form.query_one("#na-drafted-description", Static).display is False
        assert form.query_one("#na-drafted-instructions", Static).display is False
        assert form.query_one("#na-drafted-trigger", Static).display is True


async def test_missing_box_buttons_open_tools_tab(tmp_path):
    sample = _sample_draft(tmp_path)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(NewAgentScreen(tmp_path, STATUS, draft=sample))
        await pilot.pause()
        form = app.screen

        form.query_one("#na-missing-open-0", Button).press()
        await _until(pilot, lambda: isinstance(app.screen, ToolsScreen), "ToolsScreen connectors")
        await pilot.pause()
        assert app.screen.query_one("#tl-tabs", TabbedContent).active == "tl-connectors"
        app.screen.dismiss(None)
        await pilot.pause()

        form.query_one("#na-missing-open-1", Button).press()
        await _until(pilot, lambda: isinstance(app.screen, ToolsScreen), "ToolsScreen knowledge")
        await pilot.pause()
        assert app.screen.query_one("#tl-tabs", TabbedContent).active == "tl-knowledge"


async def test_redraft_keeps_hand_edits(tmp_path, monkeypatch):
    initial = _sample_draft(tmp_path)
    calls: list[dict] = []

    def fake_create(description, *, kind, repo_root=None, run_fn=None, base=None, keep=()):
        calls.append({"description": description, "base": base, "keep": tuple(keep)})
        return _sample_draft(
            tmp_path,
            name="overwritten-name",
            description="Overwritten description.",
            instructions="Updated instructions for 9am.",
            trigger=d.Trigger(kind="daily", at="09:00"),
            drafted=("name", "description", "instructions", "trigger"),
        )

    monkeypatch.setattr(agent_draft, "create", fake_create)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(NewAgentScreen(tmp_path, STATUS, draft=initial))
        await pilot.pause()
        form = app.screen

        form.query_one("#na-name", Input).value = "hand-edited-name"
        form.query_one("#na-description", Input).value = "Hand-edited description."
        await pilot.pause()

        form.query_one("#na-redraft-input", Input).value = "Run daily at 09:00 instead."
        form.query_one("#na-redraft", Button).press()
        await _until(
            pilot,
            lambda: form.query_one("#na-instructions", TextArea).text == "Updated instructions for 9am.",
            "redraft applied",
        )

        assert len(calls) == 1
        assert calls[0]["description"] == "Run daily at 09:00 instead."
        assert set(calls[0]["keep"]) == {"name", "description"}
        assert calls[0]["base"].defn.name == "hand-edited-name"
        assert form.query_one("#na-name", Input).value == "hand-edited-name"
        assert form.query_one("#na-description", Input).value == "Hand-edited description."
        assert form.query_one("#na-when", Select).value == "daily"
        assert form.query_one("#na-at", Input).value == "09:00"
        assert form.query_one("#na-drafted-name", Static).display is False
        assert form.query_one("#na-drafted-description", Static).display is False
        assert form.query_one("#na-drafted-instructions", Static).display is True


async def test_draft_cancel_ignores_late_result(tmp_path, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    sample = _sample_draft(tmp_path)

    def slow_create(*args, **kwargs):
        started.set()
        release.wait(timeout=5)
        return sample

    monkeypatch.setattr(agent_draft, "create", slow_create)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(AgentTemplateScreen([], root=tmp_path, status=STATUS))
        await pilot.pause()
        screen = app.screen
        screen.query_one("#nt-describe", TextArea).load_text("Watch my inbox.")
        screen.query_one("#nt-draft", Button).press()
        await _until(pilot, started.is_set, "worker started")

        assert "Drafting…" in str(screen.query_one("#nt-draft-status", Static).renderable)
        assert screen.query_one("#nt-draft-cancel", Button).display is True

        screen.query_one("#nt-draft-cancel", Button).press()
        await pilot.pause()
        release.set()
        await pilot.pause(0.1)

        assert isinstance(app.screen, AgentTemplateScreen)
        assert screen.query_one("#nt-describe", TextArea).text == "Watch my inbox."
        assert screen.query_one("#nt-draft", Button).disabled is False


async def test_draft_closed_window_ignores_late_result(tmp_path, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    sample = _sample_draft(tmp_path)

    def slow_create(*args, **kwargs):
        started.set()
        release.wait(timeout=5)
        return sample

    monkeypatch.setattr(agent_draft, "create", slow_create)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(AgentTemplateScreen([], root=tmp_path, status=STATUS))
        await pilot.pause()
        screen = app.screen
        screen.query_one("#nt-describe", TextArea).load_text("Watch my inbox.")
        screen.query_one("#nt-draft", Button).press()
        await _until(pilot, started.is_set, "worker started")

        screen.query_one("#nt-cancel", Button).press()
        await pilot.pause()
        release.set()
        await pilot.pause(0.1)

        assert not isinstance(app.screen, NewAgentScreen)


async def test_failed_draft_shows_error_and_keeps_text(tmp_path, monkeypatch):
    def fail_create(*args, **kwargs):
        raise agent_draft.DraftError("No assistant configured.")

    monkeypatch.setattr(agent_draft, "create", fail_create)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(AgentTemplateScreen([], root=tmp_path, status=STATUS))
        await pilot.pause()
        screen = app.screen
        screen.query_one("#nt-describe", TextArea).load_text("Keep this description.")
        screen.query_one("#nt-draft", Button).press()
        await _until(
            pilot,
            lambda: screen.query_one("#nt-draft-error", Static).display,
            "error displayed",
        )

        assert isinstance(app.screen, AgentTemplateScreen)
        assert "No assistant configured." in str(
            screen.query_one("#nt-draft-error", Static).renderable
        )
        assert screen.query_one("#nt-describe", TextArea).text == "Keep this description."
        assert screen.query_one("#nt-draft", Button).disabled is False


async def test_agents_list_opens_telegram_draft_and_removes_on_discard(tmp_path, monkeypatch):
    from whyline.console.agents_screens import AgentsListScreen
    from whyline.ideas import bot as ideas_bot

    ideas_home = tmp_path / "ideas"
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(ideas_home))
    draft_id, draft_path = ideas_bot.save_pending_draft(_sample_draft(tmp_path))
    assert draft_path.is_file()

    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(AgentsListScreen([]))
        await pilot.pause()
        assert isinstance(app.screen, AgentsListScreen)
        label = str(app.screen.query_one("#al-telegram-draft-label").renderable)
        assert label == "1 draft from Telegram"

        app.screen.query_one("#al-open-draft", Button).press()
        await _until(pilot, lambda: isinstance(app.screen, NewAgentScreen), "NewAgentScreen opened")

        form = app.screen
        assert isinstance(form, NewAgentScreen)
        assert form.query_one("#na-name", Input).value == "inbox-digest"
        assert form.query_one("#na-description", Input).value == "Daily inbox summary."
        assert draft_path.is_file()

        # Discarding (Cancel) removes the pending draft
        form.query_one("#na-cancel", Button).press()
        await pilot.pause()
        assert not draft_path.exists()
        assert ideas_bot.load_pending_draft(draft_id) is None


async def test_agents_list_telegram_draft_removed_on_save(tmp_path, monkeypatch):
    from whyline.console.agents_screens import AgentsListScreen, ReviewScreen
    from whyline.ideas import bot as ideas_bot

    ideas_home = tmp_path / "ideas"
    monkeypatch.setenv("WHYLINE_IDEAS_HOME", str(ideas_home))
    draft_id, draft_path = ideas_bot.save_pending_draft(_sample_draft(tmp_path))
    assert draft_path.is_file()

    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(AgentsListScreen([]))
        await pilot.pause()
        app.screen.query_one("#al-open-draft", Button).press()
        await _until(pilot, lambda: isinstance(app.screen, NewAgentScreen), "NewAgentScreen opened")

        form = app.screen
        assert isinstance(form, NewAgentScreen)
        form.query_one("#na-next", Button).press()
        await _until(pilot, lambda: isinstance(app.screen, ReviewScreen), "ReviewScreen opened")
        assert draft_path.is_file()

        app.screen.query_one("#rv-save", Button).press()
        await pilot.pause()
        assert not draft_path.exists()
        assert ideas_bot.load_pending_draft(draft_id) is None
