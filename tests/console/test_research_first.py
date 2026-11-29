"""Research first: the New plan form's checkbox and depth, research before the
brainstorm, and a failed research that leaves the form filled."""

import subprocess

import pytest

from whyline.console import adapters, relay_ops, tui
from whyline.console.relay_screens import RelayPlanScreen
from whyline.console.session import SessionEvent
from whyline.ideas import brainstorm
from whyline.sdlc import docset, guard, runner, workspace

pytestmark = [
    pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed"),
    pytest.mark.asyncio,
]

STATUS = {
    agent: {"available": agent in ("claude", "codex"), "label": "ok"}
    for agent in ("claude", "codex", "antigravity", "grok")
}


@pytest.fixture(autouse=True)
def quiet(monkeypatch, tmp_path):
    monkeypatch.setattr(relay_ops, "pending_draft", lambda root: None)
    monkeypatch.setattr(relay_ops, "pending_spec", lambda root: None)
    monkeypatch.setattr(relay_ops, "brainstorm_docs", lambda root: [])
    monkeypatch.setattr(
        relay_ops, "relay_agents", lambda root=None, which=None: ["claude", "codex", "grok"]
    )
    monkeypatch.setattr(relay_ops, "planner_agents", lambda root: ("codex", "claude", ""))
    monkeypatch.setattr(workspace, "docs_root", lambda root: tmp_path)
    monkeypatch.setattr(guard, "check", lambda root: None)


async def _wait_for(pilot, condition, what):
    for _ in range(200):
        if condition():
            return
        await pilot.pause(0.05)
    raise AssertionError(f"never happened: {what}")


async def _open(app, pilot):
    screen = RelayPlanScreen(app.session.root, STATUS, "claude", sdlc=True)
    app.push_screen(screen, app._plan_chosen)
    await pilot.pause()
    return screen


def _fill(screen):
    screen.query_one("#rp-name", tui.Input).value = "Quiet ledger"
    screen.query_one("#rp-description").load_text("Find a quiet ledger")


def _error(screen):
    return str(screen.query_one("#rp-error", tui.Static).renderable)


async def test_research_first_checkbox_and_depth_select(tmp_path):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(110, 50)) as pilot:
        screen = await _open(app, pilot)
        assert screen.query_one("#rp-research-first").display
        assert not screen.query_one("#rp-research-depth-row").display
        assert screen.new_plan_options()["research_first"] is False
        screen.query_one("#rp-research-first", tui.Checkbox).value = True
        await pilot.pause()
        assert screen.query_one("#rp-research-depth-row").display
        screen.query_one("#rp-research-depth", tui.Select).value = "deep"
        options = screen.new_plan_options()
        assert options["research_first"] is True
        assert options["research_depth"] == "deep"
        screen.query_one("#rp-size", tui.Select).value = "small"
        await pilot.pause()
        assert screen.new_plan_options()["research_first"] is False


async def test_research_runs_before_the_set_and_the_report_is_attached(tmp_path, monkeypatch):
    report = tmp_path / "report.md"
    report.write_text("# findings\n", encoding="utf-8")
    seen = []

    def fake_research(topic, depth, *, progress=None, cancel_event=None):
        seen.append((topic, depth))
        progress("Round 1")
        return report

    monkeypatch.setattr(brainstorm, "run_research", fake_research)
    for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@example.com"),
                 ("config", "user.name", "t"), ("commit", "-q", "--allow-empty", "-m", "init")):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
    brainstormed = []
    monkeypatch.setattr(
        adapters, "run_brainstorm",
        lambda root, **choice: brainstormed.append(choice)
        or SessionEvent(kind="error", text="stop here"),
    )
    app = tui.WhylineConsoleApp(root=tmp_path)
    monkeypatch.setattr(app, "_open_docs", lambda slug, kind, **kw: None)
    async with app.run_test(size=(110, 50)) as pilot:
        screen = await _open(app, pilot)
        _fill(screen)
        screen.query_one("#rp-research-first", tui.Checkbox).value = True
        screen.query_one("#rp-research-depth", tui.Select).value = "quick"
        screen.query_one("#rp-brainstorm-first", tui.Checkbox).value = True
        screen.query_one("#rp-go", tui.Button).press()
        await _wait_for(pilot, lambda: brainstormed, "the brainstorm to start")
        lines = "".join(line.text for line in app.query_one("#transcript", tui.RichLog).lines)
    assert seen == [("Find a quiet ledger", "quick")]
    assert "Round 1" in lines
    [found] = docset.all_sets(tmp_path)
    assert f"Research report: {report}" in found.description
    # the real brainstorm adapter received the report in its attachment list
    assert report in brainstormed[0]["attachments"]


async def test_a_failed_research_stops_with_its_reason_and_keeps_the_form(tmp_path, monkeypatch):
    def failing(topic, depth, *, progress=None, cancel_event=None):
        raise brainstorm.ResearchStopped("no way to search the web")

    monkeypatch.setattr(brainstorm, "run_research", failing)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(110, 50)) as pilot:
        screen = await _open(app, pilot)
        _fill(screen)
        screen.query_one("#rp-research-first", tui.Checkbox).value = True
        screen.query_one("#rp-go", tui.Button).press()
        await _wait_for(pilot, lambda: "Research stopped" in _error(screen), "the failure")
        assert "no way to search the web" in _error(screen)
        assert app.screen is screen
        assert screen.query_one("#rp-name", tui.Input).value == "Quiet ledger"
        assert screen.query_one("#rp-description").text == "Find a quiet ledger"
    assert docset.all_sets(tmp_path) == []


async def test_brainstorm_start_researches_first_and_attaches_the_report(tmp_path, monkeypatch):
    report = tmp_path / "report.md"
    report.write_text("# findings\n", encoding="utf-8")
    monkeypatch.setattr(
        brainstorm, "run_research", lambda topic, depth, **kw: report
    )
    seen = []
    monkeypatch.setattr(
        adapters, "run_brainstorm",
        lambda root, *, progress, cancel_event=None, **choice: seen.append(choice)
        or SessionEvent(kind="output", text="done"),
    )
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(110, 40)) as pilot:
        app._run_brainstorm_choice(dict(
            topic="retry policy", agents=["claude"], passes=1, final_agent="claude",
            timeout_minutes=15, timeout_unlimited=False, attachments=[],
            research_depth="standard",
        ))
        await app.workers.wait_for_complete()
        await pilot.pause()
    assert seen[0]["attachments"] == [report]
    assert "research_depth" not in seen[0]


async def test_brainstorm_start_stops_when_research_fails(tmp_path, monkeypatch):
    def failing(topic, depth, **kw):
        raise brainstorm.ResearchStopped("cancelled")

    monkeypatch.setattr(brainstorm, "run_research", failing)
    seen = []
    monkeypatch.setattr(
        adapters, "run_brainstorm", lambda root, **kw: seen.append(kw)
    )
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(110, 40)) as pilot:
        app._run_brainstorm_choice(dict(
            topic="retry policy", agents=["claude"], passes=1, final_agent="claude",
            timeout_minutes=15, timeout_unlimited=False, attachments=[],
            research_depth="deep",
        ))
        await app.workers.wait_for_complete()
        await pilot.pause()
        lines = "".join(line.text for line in app.query_one("#transcript", tui.RichLog).lines)
    assert seen == []
    assert "Research stopped: cancelled" in lines
