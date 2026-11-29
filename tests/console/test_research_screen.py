"""The Research mode: the mode button, Start, the board, plan review, follow-ups,
the two hand-offs and Set up."""

from __future__ import annotations

import json
from dataclasses import asdict

import pytest
from textual.widgets import Button, Checkbox, DataTable, Input, Select, SelectionList, Static, TextArea

from whyline.agents import capabilities
from whyline.console import research_screen, tui
from whyline.console.attachments_ui import AttachmentsField
from whyline.console.research_screen import ResearchScreen, ResearchSetupScreen
from whyline.research import agents, cli, followup, jobs
from whyline.research.report import Finding, Source

pytestmark = [
    pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed"),
    pytest.mark.asyncio,
]

SIZE = (150, 60)


@pytest.fixture(autouse=True)
def research_home(tmp_path, monkeypatch):
    home = tmp_path / "research"
    monkeypatch.setattr(jobs, "home", lambda: home)
    return home


@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "start", lambda job_id: calls.append(job_id))
    return calls


def _text(screen, selector) -> str:
    return str(screen.query_one(selector, Static).render())


def _make_job(state="done", report=None, **kwargs) -> jobs.Job:
    job = jobs.create("How do heat pumps work?", **kwargs)
    job.state = state
    jobs.save(job)
    if report is not None:
        (job.path / "report.md").write_text(report, encoding="utf-8")
    return job


async def _open(app, pilot) -> ResearchScreen:
    screen = ResearchScreen()
    app.push_screen(screen)
    await pilot.pause()
    return screen


async def test_mode_button_opens_research(tmp_path):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        order = [b.id for b in app.query("#modes Button")]
        assert order[-2:] == ["mode-workflows", "mode-research"]
        await pilot.click("#mode-research")
        await pilot.pause()
        assert app.session.mode == "research"
        shown = {b.id for b in app.query("#controls Button") if b.display}
        assert {"research-open", "research-setup"} <= shown
        assert "see-files" not in shown
        await pilot.click("#research-open")
        await pilot.pause()
        assert isinstance(app.screen, ResearchScreen)


async def test_set_up_button_opens_setup(tmp_path):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.click("#mode-research")
        await pilot.pause()
        await pilot.click("#research-setup")
        await pilot.pause()
        assert isinstance(app.screen, ResearchSetupScreen)


async def test_depth_lists_standard_first(tmp_path):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        depth = screen.query_one("#rs-depth", Select)
        assert depth.value == "standard"
        assert [value for _label, value in depth._options] == ["standard", "quick", "deep"]


async def test_start_creates_a_job_and_starts_the_child(tmp_path, monkeypatch, started):
    made = []
    real = jobs.create

    def create(question, **kwargs):
        made.append((question, kwargs))
        return real(question, **kwargs)

    monkeypatch.setattr(jobs, "create", create)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        screen.query_one("#rs-question", TextArea).text = "How do heat pumps work?"
        screen.query_one("#rs-depth", Select).value = "quick"
        screen.query_one("#rs-start", Button).press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert made == [("How do heat pumps work?",
                         {"depth": "quick", "packs": [], "review_plan": False})]
        assert started == [jobs.list()[0].id]
        assert screen.query_one("#rs-board-box").display is True
        assert screen.query_one("#rs-form-box").display is False


async def test_start_with_a_bad_question_says_why(tmp_path, started):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        screen.query_one("#rs-start", Button).press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "characters" in _text(screen, "#rs-status")
        assert started == []


async def test_board_shows_the_job_json_fields(tmp_path, started):
    job = _make_job("running", depth="standard")
    job.rounds = 1
    jobs.save(job)
    (job.path / "plan.json").write_text(
        json.dumps({"questions": ["What is a heat pump?", "How efficient are they?"]}),
        encoding="utf-8")
    rounds = job.path / "rounds"
    rounds.mkdir()
    findings = [Finding("a", 1, "q", mark="checked"), Finding("b", 2, "q", mark="not_found"),
                Finding("c", 1, "q", mark="checked")]
    sources = [Source(1, "One", "https://a.example", read="read"),
               Source(2, "Two", "https://b.example", read="blocked")]
    (rounds / "1.json").write_text(json.dumps({
        "n": 1, "agent": "claude", "gap": False, "seconds": 5,
        "findings": [asdict(f) for f in findings], "sources": [asdict(s) for s in sources],
        "open_questions": ["How efficient are they?"],
    }), encoding="utf-8")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        board = _text(screen, "#rs-board")
        assert "State: running" in board
        assert "Round: round 2 of 3" in board
        assert "Now: How efficient are they?" in board
        assert "Sources read: 1 of 2" in board
        assert "Quotes checked: 2 of 3" in board
        assert "Minutes: 0 of 30" in board
        assert screen.query_one("#rs-cancel", Button).display is True


async def test_board_follows_job_json_every_two_seconds(tmp_path, started):
    job = _make_job("running")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        assert research_screen.REFRESH_SECONDS == 2
        assert "State: running" in _text(screen, "#rs-board")
        job.state = "writing"
        jobs.save(job)
        screen._refresh()
        assert "State: writing" in _text(screen, "#rs-board")
        job.state = "done"
        jobs.save(job)
        screen._refresh()
        assert screen.query_one("#rs-form-box").display is True


async def test_cancel_calls_the_cli_cancel(tmp_path, monkeypatch, started):
    job = _make_job("running")
    seen = []
    monkeypatch.setattr(cli, "cancel", lambda job_id: seen.append(job_id) or "Cancelled.")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        screen.query_one("#rs-cancel", Button).press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert seen == [job.id]
        assert "Cancelled." in _text(screen, "#rs-status")


async def test_plan_review_saves_through_plan_edit(tmp_path, started):
    job = _make_job("plan_review", review_plan=True)
    (job.path / "plan.json").write_text(
        json.dumps({"questions": ["First?", "Second?"], "look_for": ["docs"]}), encoding="utf-8")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        assert screen.query_one("#rs-plan-box").display is True
        lines = list(screen.query(".rs-plan-line").results(Input))
        assert [i.value for i in lines] == ["First?", "Second?"]
        lines[0].value = "First, edited?"
        screen.query_one("#rs-plan-add", Button).press()
        await pilot.pause()
        added = list(screen.query(".rs-plan-line").results(Input))
        assert len(added) == 3
        added[2].value = "Third?"
        screen.query_one("#rs-plan-start", Button).press()
        await pilot.pause()
    saved = json.loads((job.path / "plan.json").read_text(encoding="utf-8"))
    assert saved["questions"] == ["First, edited?", "Second?", "Third?"]
    assert saved["look_for"] == ["docs"]
    assert jobs.load(job.id).state == "running"
    assert started == [job.id]


async def test_plan_review_waits_for_the_plan_then_shows_its_questions(tmp_path, started):
    job = _make_job("plan_review", review_plan=True)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        assert screen.query_one("#rs-board-box").display is True
        assert screen.query_one("#rs-plan-box").display is False
        assert "Planning" in _text(screen, "#rs-board")
        (job.path / "plan.json").write_text(
            json.dumps({"questions": ["Made one?", "Made two?"], "look_for": []}),
            encoding="utf-8")
        screen._refresh()
        await pilot.pause()
        assert screen.query_one("#rs-plan-box").display is True
        lines = list(screen.query(".rs-plan-line").results(Input))
        assert [i.value for i in lines] == ["Made one?", "Made two?"]


async def test_plan_review_with_no_lines_shows_the_error(tmp_path, started):
    job = _make_job("plan_review", review_plan=True)
    (job.path / "plan.json").write_text(
        json.dumps({"questions": ["First?"], "look_for": []}), encoding="utf-8")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        for line in screen.query(".rs-plan-line").results(Input):
            line.value = ""
        screen.query_one("#rs-plan-start", Button).press()
        await pilot.pause()
        assert "1 to 10" in _text(screen, "#rs-plan-error")
    assert jobs.load(job.id).state == "plan_review"
    assert started == []


async def test_plan_review_cancel_calls_cli_cancel(tmp_path, monkeypatch, started):
    job = _make_job("plan_review", review_plan=True)
    (job.path / "plan.json").write_text(
        json.dumps({"questions": ["First?"], "look_for": []}), encoding="utf-8")
    seen = []
    monkeypatch.setattr(cli, "cancel", lambda job_id: seen.append(job_id) or "Cancelled.")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        screen.query_one("#rs-plan-cancel", Button).press()
        await pilot.pause()
        await app.workers.wait_for_complete()
    assert seen == [job.id]


async def test_reports_list_and_show_without_markup(tmp_path, started):
    job = _make_job("done", report="# Heat pumps [bold]x[/bold]\n\nThey move heat.")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        table = screen.query_one("#rs-reports", DataTable)
        assert table.row_count == 1
        assert table.get_row_at(0)[1:3] == ["standard", "done"]
        table.move_cursor(row=0)
        await pilot.pause()
        report = screen.query_one("#rs-report", Static)
        assert "[bold]x[/bold]" in str(report.render())
        assert screen._shown_id == job.id


async def test_ask_calls_followup_ask(tmp_path, monkeypatch, started):
    job = _make_job("done", report="# Report")
    seen = []
    monkeypatch.setattr(followup, "ask",
                        lambda job_id, question: seen.append((job_id, question)) or "Because [1].")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        screen.query_one("#rs-reports", DataTable).move_cursor(row=0)
        await pilot.pause()
        screen.query_one("#rs-ask-input", Input).value = "Why?"
        screen.query_one("#rs-ask", Button).press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert seen == [(job.id, "Why?")]
        assert "Because [1]." in _text(screen, "#rs-answer")


async def test_ask_shows_the_error(tmp_path, started):
    _make_job("done")  # no report.md
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        screen.query_one("#rs-ask-input", Input).value = "Why?"
        screen.query_one("#rs-ask", Button).press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "no report" in _text(screen, "#rs-answer")


async def test_open_file_opens_report_md(tmp_path, monkeypatch, started):
    job = _make_job("done", report="# Report")
    opened = []
    monkeypatch.setattr(research_screen, "open_path", opened.append)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        screen.query_one("#rs-open", Button).press()
        await pilot.pause()
    assert opened == [job.path / "report.md"]


async def test_use_in_brainstorm_opens_the_form_with_the_report(tmp_path, started):
    job = _make_job("done", report="# Report")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        screen.query_one("#rs-brainstorm", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, tui.BrainstormScreen)
        field = app.screen.query_one("#bs-attachments", AttachmentsField)
        assert field.pending.paths() == [job.path / "report.md"]


async def test_make_a_plan_opens_the_plan_form_with_the_report(tmp_path, started):
    from whyline.console.relay_screens import RelayPlanScreen

    job = _make_job("done", report="# Report")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        screen.query_one("#rs-make-plan", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, RelayPlanScreen)
        field = app.screen.query_one("#rp-attachments", AttachmentsField)
        assert field.pending.paths() == [job.path / "report.md"]


async def test_hand_off_without_a_report_opens_nothing(tmp_path, started):
    _make_job("done")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = await _open(app, pilot)
        screen.query_one("#rs-brainstorm", Button).press()
        await pilot.pause()
        assert app.screen is screen


async def test_set_up_saves_agents_and_default_depth(tmp_path, monkeypatch):
    monkeypatch.setattr(capabilities, "can_run_unattended", lambda name: True)
    monkeypatch.setattr(agents, "_assistant_pair", lambda: (None, None))
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = ResearchSetupScreen()
        app.push_screen(screen)
        await pilot.pause()
        assert _text(screen, "#rs-search-claude") == "not checked"
        screen.query_one("#rs-main", Select).value = "codex"
        screen.query_one("#rs-backup", Select).value = "claude"
        screen.query_one("#rs-default-depth", Select).value = "deep"
        screen.query_one("#rs-setup-save", Button).press()
        await pilot.pause()
        assert _text(screen, "#rs-setup-status") == "Saved."
    assert agents.order() == ["codex", "claude"]
    assert research_screen.default_depth() == "deep"


async def test_set_up_refuses_the_same_agent_twice(tmp_path, monkeypatch):
    monkeypatch.setattr(capabilities, "can_run_unattended", lambda name: True)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = ResearchSetupScreen()
        app.push_screen(screen)
        await pilot.pause()
        screen.query_one("#rs-main", Select).value = "codex"
        screen.query_one("#rs-backup", Select).value = "codex"
        screen.query_one("#rs-setup-save", Button).press()
        await pilot.pause()
        assert "different backup" in _text(screen, "#rs-setup-status")


async def test_set_up_check_web_search_runs_the_probe(tmp_path, monkeypatch):
    monkeypatch.setattr(capabilities, "can_run_unattended", lambda name: True)
    probed = []

    def probe(name):
        probed.append(name)
        agents._write({"search": {name: True}})
        return True

    monkeypatch.setattr(agents, "probe", probe)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = ResearchSetupScreen()
        app.push_screen(screen)
        await pilot.pause()
        screen.query_one("#rs-check-claude", Button).press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert probed == ["claude"]
        assert _text(screen, "#rs-search-claude") == "yes"
        assert _text(screen, "#rs-search-codex") == "not checked"


async def test_set_up_probe_with_no_answer_stays_not_checked(tmp_path, monkeypatch):
    monkeypatch.setattr(capabilities, "can_run_unattended", lambda name: True)
    monkeypatch.setattr(agents, "probe", lambda name: False)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=SIZE) as pilot:
        screen = ResearchSetupScreen()
        app.push_screen(screen)
        await pilot.pause()
        screen.query_one("#rs-check-claude", Button).press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert _text(screen, "#rs-search-claude") == "not checked"
        assert "no answer" in _text(screen, "#rs-setup-status")
