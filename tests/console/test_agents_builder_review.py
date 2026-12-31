"""Console problems the agent-builder review found."""
import threading
from dataclasses import replace
from pathlib import Path

import pytest
from textual.widgets import Button, Input, Static, TextArea

from whyline.agents import definitions as d, draft as agent_draft, service
from whyline.console import agents_screens, tui
from whyline.console.agents_screens import AgentTestScreen, CallPickScreen, NewAgentScreen

from .test_new_agent_draft import STATUS, _sample_draft, _until, env  # noqa: F401

pytestmark = [
    pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed"),
    pytest.mark.asyncio,
]


def _with_calls(item, calls):
    return replace(item, defn=replace(item.defn, calls=calls))


async def test_a_redraft_brings_new_calls_and_keeps_edits_made_meanwhile(tmp_path, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def slow_create(*_a, **_k):
        started.set()
        release.wait(5)
        return _with_calls(_sample_draft(tmp_path, description="Drafted again.",
                                         instructions="New steps."), {"helper": "ask"})

    monkeypatch.setattr(agent_draft, "create", slow_create)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(NewAgentScreen(tmp_path, STATUS, draft=_sample_draft(tmp_path)))
        await pilot.pause()
        form = app.screen
        form.query_one("#na-redraft-input", Input).value = "ask the helper"
        form.query_one("#na-redraft", Button).press()
        await _until(pilot, started.is_set, "redraft started")
        form.query_one("#na-description", Input).value = "Typed while it was drafting."
        await pilot.pause()
        release.set()
        await _until(pilot, lambda: form.query_one("#na-instructions", TextArea).text == "New steps.",
                     "redraft applied")
        assert form.query_one("#na-description", Input).value == "Typed while it was drafting."
        assert "helper" in str(form.query_one("#na-calls-list", Static).renderable)


async def test_only_a_missing_item_that_names_a_tab_gets_a_button(tmp_path):
    sample = _sample_draft(tmp_path, missing=(
        "Needs agent writer: create it first, then press Draft again.",
        "Needs web.search: add it in Agents → Tools → Connectors, then press Draft again."))
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(NewAgentScreen(tmp_path, STATUS, draft=sample))
        await pilot.pause()
        assert [b.id for b in app.screen.query("#na-draft-missing Button")] == ["na-missing-open-1"]


async def test_closing_the_test_window_midway_keeps_the_console_open(tmp_path, monkeypatch):
    monkeypatch.setattr("whyline.agents.runner._cli_permitted", lambda _cli: True)
    started, release = threading.Event(), threading.Event()
    defn = replace(_sample_draft(tmp_path).defn, workdir=str(tmp_path))
    folders = []

    def run_fn(*_a, log_path, **_k):
        folders.append(Path(log_path).parent)
        started.set()
        release.wait(5)
        raise RuntimeError("stopped")

    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(AgentTestScreen(defn, run_fn=run_fn))
        await pilot.pause()
        app.screen.query_one("#at-run", Button).press()
        await _until(pilot, started.is_set, "test started")
        await pilot.press("escape")
        await pilot.pause()
        release.set()
        await _until(pilot, lambda: not folders[0].exists(), "folder removed")
        assert app.is_running and not isinstance(app.screen, AgentTestScreen)


async def test_a_test_that_breaks_shows_why(tmp_path, monkeypatch):
    def broken(*_a, **_k):
        raise OSError("no space left")

    monkeypatch.setattr(service, "test", broken)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(AgentTestScreen(_sample_draft(tmp_path).defn))
        await pilot.pause()
        app.screen.query_one("#at-run", Button).press()
        await _until(pilot, lambda: "no space left" in str(
            app.screen.query_one("#at-meta", Static).renderable), "the reason shown")
        assert app.screen.query_one("#at-run", Button).disabled is False


async def test_an_abandoned_telegram_draft_is_not_removed_by_another_agents_save(tmp_path, monkeypatch):
    monkeypatch.setattr(agents_screens, "_pending_telegram_draft", "old-draft")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(NewAgentScreen(tmp_path, STATUS, draft=_sample_draft(tmp_path)))
        await pilot.pause()
        await pilot.press("escape")  # given up without Discard
        await pilot.pause()
        assert agents_screens._pending_telegram_draft is None


async def test_a_personal_agent_is_not_offered_a_repositorys_agents(tmp_path):
    folder = tmp_path / ".whyline" / "agents"
    folder.mkdir(parents=True)
    (folder / "repo-helper.toml").write_text(
        'name = "repo-helper"\ndescription = "h"\ninstructions = "x"\nrunner = "claude"\n',
        encoding="utf-8")
    assert [a.name for a in d.discover(tmp_path)] == ["repo-helper"]
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 60)) as pilot:
        for kind, offered in (("personal", False), ("repo", True)):
            app.push_screen(CallPickScreen(tmp_path, {}, self_name="me", self_kind=kind))
            await pilot.pause()
            assert bool(app.screen.query("#cp-c-0")) is offered
            app.pop_screen()
            await pilot.pause()


async def test_a_late_change_event_from_a_redraft_is_not_the_users_edit(tmp_path):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(120, 100)) as pilot:
        app.push_screen(NewAgentScreen(tmp_path, STATUS, draft=_sample_draft(tmp_path)))
        await pilot.pause()
        form = app.screen
        form._redraft_succeeded(form._redraft_gen, _sample_draft(
            tmp_path, instructions="New steps.", trigger=d.Trigger(kind="daily", at="09:00")), set())
        form._enable_edit_tracking()  # a busy computer: before the change events arrive
        await pilot.pause()
        assert form._edited_fields == set()
        form.query_one("#na-instructions", TextArea).load_text("Mine.")
        form.query_one("#na-at", Input).value = "10:00"
        await pilot.pause()
        assert form._edited_fields == {"instructions", "trigger"}
