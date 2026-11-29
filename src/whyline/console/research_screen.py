"""Research mode: ask a question, follow the job, read past reports, ask more.

Every action calls the function the matching ``whyline research`` command calls
(``jobs.create`` and ``cli.start``, ``plan.edit``, ``cli.cancel``,
``followup.ask``, ``agents.choose`` and ``agents.probe``), so a job started here
runs as the same detached child."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Input,
    Label,
    Select,
    SelectionList,
    Static,
    TextArea,
)

from whyline.research import agents, cli, followup, jobs, plan as research_plan, run

REFRESH_SECONDS = 2
_ACTIVE = ("planning", "running", "writing")
_DEPTH_OPTIONS = [("Standard", "standard"), ("Quick", "quick"), ("Deep", "deep")]
_NOT_CHECKED = "not checked"


def _settings_path() -> Path:
    return jobs.home() / "console.json"


def default_depth() -> str:
    try:
        value = json.loads(_settings_path().read_text(encoding="utf-8")).get("depth")
    except (OSError, ValueError, AttributeError):
        return "standard"
    return value if value in jobs.DEPTHS else "standard"


def save_default_depth(depth: str) -> None:
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"depth": depth}), encoding="utf-8")
    os.replace(tmp, path)


def open_path(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(path))  # type: ignore[attr-defined]
        return
    subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)


def board_text(job: jobs.Job, *, now: datetime | None = None) -> str:
    """The progress lines for one running job, read from its folder."""
    rounds_max, minutes_max, _sources_max = run.BUDGETS.get(job.depth, run.BUDGETS["standard"])
    saved = run._load_rounds(job)
    plan = research_plan.load(job)
    if job.state == "planning":
        shown_round = "planning"
    elif job.state == "running":
        shown_round = f"round {min(job.rounds + 1, rounds_max)} of {rounds_max}"
    else:
        shown_round = f"round {job.rounds} of {rounds_max}"
    current = ""
    if saved and saved[-1]["open_questions"]:
        current = saved[-1]["open_questions"][0]
    elif plan and plan.questions:
        current = plan.questions[min(job.rounds, len(plan.questions) - 1)]
    sources = {s.n: s for data in saved for s in data["sources"]}
    read = sum(1 for s in sources.values() if s.read == "read")
    findings = [f for data in saved for f in data["findings"]]
    checked = sum(1 for f in findings if f.mark == "checked")
    try:
        began = datetime.fromisoformat(job.started)
        stamp = now or datetime.now(began.tzinfo)
        minutes = max(0, int((stamp - began).total_seconds() // 60))
    except ValueError:
        minutes = 0
    return "\n".join([
        f"State: {job.state}",
        f"Round: {shown_round}",
        f"Now: {current or '(nothing yet)'}",
        f"Sources read: {read} of {len(sources)}",
        f"Quotes checked: {checked} of {len(findings)}",
        f"Minutes: {minutes} of {minutes_max}",
    ])


def _attach(screen, field_id: str, path: Path) -> None:
    """Put a file in a form's attachment tray the way its Attach button would."""
    from whyline.console import attachments as att
    from whyline.console.attachments_ui import AttachmentsField

    try:
        field = screen.query_one(field_id, AttachmentsField)
        field.pending.clear()
        field.pending.add(att.Attachment(
            id=secrets.token_hex(4), name=path.name, path=path, kind=att._kind(path),
            size=path.stat().st_size, source="picker"))
        field.refresh_view()
    except Exception:
        pass


class ResearchScreen(ModalScreen):
    """Start research on the left; reports and follow-up questions on the right."""

    BINDINGS = [("escape", "close", "Close")]

    DEFAULT_CSS = """
    ResearchScreen { align: center middle; }
    ResearchScreen > Vertical {
        width: 140; max-width: 100%; height: 100%; max-height: 100%;
        padding: 0 1; border: thick $accent; background: $surface;
    }
    ResearchScreen #rs-panes { height: 1fr; }
    ResearchScreen #rs-left { width: 1fr; padding-right: 1; }
    ResearchScreen #rs-right { width: 1fr; }
    ResearchScreen TextArea { height: 6; }
    ResearchScreen #rs-packs { height: auto; max-height: 6; }
    ResearchScreen #rs-board, ResearchScreen #rs-status, ResearchScreen #rs-plan-error,
    ResearchScreen #rs-answer { height: auto; }
    ResearchScreen #rs-reports { height: 8; }
    ResearchScreen #rs-report-box { height: 1fr; border: round $primary; }
    ResearchScreen #rs-board-box, ResearchScreen #rs-plan-box { height: auto; display: none; }
    ResearchScreen #rs-form-box { height: auto; }
    ResearchScreen .rs-row { height: auto; }
    ResearchScreen .rs-row Button { margin-right: 1; }
    ResearchScreen #rs-ask-input { width: 1fr; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._active_id: str | None = None
        self._shown_id: str | None = None
        self._plan_for: str | None = None

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label("Research"),
            Horizontal(
                VerticalScroll(
                    Vertical(
                        Label("Question"),
                        TextArea(id="rs-question"),
                        Label("Depth"),
                        Select(_DEPTH_OPTIONS, value=default_depth(), allow_blank=False,
                               id="rs-depth"),
                        Label("Knowledge packs"),
                        SelectionList[str](*self._pack_options(), id="rs-packs"),
                        Checkbox("Show me the plan first", id="rs-plan-first"),
                        Button("Start", id="rs-start", variant="primary"),
                        id="rs-form-box",
                    ),
                    Vertical(
                        Static("", id="rs-board", markup=False),
                        Button("Cancel", id="rs-cancel"),
                        id="rs-board-box",
                    ),
                    Vertical(
                        Label("Sub-questions"),
                        Vertical(id="rs-plan-lines"),
                        Button("Add line", id="rs-plan-add"),
                        Static("", id="rs-plan-error", markup=False),
                        Horizontal(
                            Button("Start", id="rs-plan-start", variant="primary"),
                            Button("Cancel", id="rs-plan-cancel"),
                            classes="rs-row",
                        ),
                        id="rs-plan-box",
                    ),
                    Static("", id="rs-status", markup=False),
                    id="rs-left",
                ),
                Vertical(
                    DataTable(id="rs-reports", cursor_type="row"),
                    VerticalScroll(Static("", id="rs-report", markup=False), id="rs-report-box"),
                    Horizontal(
                        Input(placeholder="Ask a follow-up question", id="rs-ask-input"),
                        Button("Ask", id="rs-ask"),
                        classes="rs-row",
                    ),
                    Static("", id="rs-answer", markup=False),
                    Horizontal(
                        Button("Open file", id="rs-open"),
                        Button("Use in brainstorm", id="rs-brainstorm"),
                        Button("Make a plan from this", id="rs-make-plan"),
                        classes="rs-row",
                    ),
                    id="rs-right",
                ),
                id="rs-panes",
            ),
            Button("Close", id="rs-close"),
        )

    def on_mount(self) -> None:
        self.query_one("#rs-reports", DataTable).add_columns("Date", "Depth", "State", "Question")
        for job in jobs.list():
            if job.state in _ACTIVE or job.state == "plan_review":
                self._active_id = job.id
                break
        self._reload_reports()
        self._refresh()
        self.set_interval(REFRESH_SECONDS, self._refresh)

    def action_close(self) -> None:
        self.dismiss(None)

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def _pack_options() -> list[tuple[str, str]]:
        from whyline.tools import knowledge

        try:
            return [(p.name, p.name) for p in knowledge.list_packs()]
        except Exception:
            return []

    def _say(self, text: str) -> None:
        self.query_one("#rs-status", Static).update(text)

    def _work(self, fn, then) -> None:
        """Run ``fn`` off the screen's thread, then ``then(result, error)`` on it."""
        def target() -> None:
            try:
                result, error = fn(), None
            except Exception as exc:  # shown to the person, never raised into the app
                result, error = None, exc
            self.app.call_from_thread(then, result, error)

        self.run_worker(target, thread=True)

    # -- left side ----------------------------------------------------------

    def _refresh(self) -> None:
        if self._active_id is None:
            self._show_left("form")
            return
        try:
            job = jobs.load(self._active_id)
        except KeyError:
            self._active_id = None
            self._show_left("form")
            return
        if job.state == "plan_review" and (
                self._plan_for == job.id or research_plan.load(job) is not None):
            self._show_left("plan")
            if self._plan_for != job.id:
                self._load_plan_lines(job)
        elif job.state == "plan_review":
            self._show_left("board")
            self.query_one("#rs-board", Static).update(
                "Planning… the sub-questions appear here when they are ready.\n"
                + board_text(job))
        elif job.state in _ACTIVE:
            self._show_left("board")
            self.query_one("#rs-board", Static).update(board_text(job))
        else:
            self._active_id = None
            self._plan_for = None
            self._show_left("form")
            self._say(f"Research {job.id} is {job.state}."
                      + (f" {job.error}" if job.error else ""))
            self._reload_reports(select=job.id)
            return
        self._reload_reports()

    def _show_left(self, which: str) -> None:
        for name in ("form", "board", "plan"):
            self.query_one(f"#rs-{name}-box").display = name == which

    def _load_plan_lines(self, job: jobs.Job) -> None:
        self._plan_for = job.id
        box = self.query_one("#rs-plan-lines", Vertical)
        box.remove_children()
        loaded = research_plan.load(job)
        for line in (loaded.questions if loaded else (job.question,)):
            box.mount(Input(value=line, classes="rs-plan-line"))

    def _plan_lines(self) -> list[str]:
        values = [i.value.strip() for i in self.query(".rs-plan-line").results(Input)]
        return [v for v in values if v]

    def _start(self) -> None:
        question = self.query_one("#rs-question", TextArea).text
        depth = self.query_one("#rs-depth", Select).value
        packs = list(self.query_one("#rs-packs", SelectionList).selected)
        review = self.query_one("#rs-plan-first", Checkbox).value
        self._say("Starting…")

        def create() -> jobs.Job:
            job = jobs.create(question, depth=depth, packs=packs, review_plan=review)
            cli.start(job.id)
            return job

        def done(job, error) -> None:
            if error is not None:
                self._say(str(error))
                return
            self._active_id = job.id
            self._say(f"Research {job.id} started. It runs on its own.")
            self.query_one("#rs-question", TextArea).clear()
            self._refresh()

        self._work(create, done)

    def _start_plan(self) -> None:
        if self._active_id is None:
            return
        try:
            job = jobs.load(self._active_id)
            research_plan.edit(job, self._plan_lines())
        except (KeyError, ValueError) as error:
            self.query_one("#rs-plan-error", Static).update(str(error))
            return
        cli.start(job.id)
        self.query_one("#rs-plan-error", Static).update("")
        self._plan_for = None
        self._say("Plan saved. The research runs on its own.")
        self._refresh()

    def _cancel(self) -> None:
        job_id = self._active_id
        if job_id is None:
            return
        self._say("Cancelling…")

        def done(result, error) -> None:
            self._say(str(error) if error is not None else result)
            self._plan_for = None
            self._refresh()

        self._work(lambda: cli.cancel(job_id), done)

    # -- right side ---------------------------------------------------------

    def _reload_reports(self, select: str | None = None) -> None:
        table = self.query_one("#rs-reports", DataTable)
        wanted = select or self._shown_id
        table.clear()
        for job in jobs.list():
            try:
                date = datetime.fromisoformat(job.started).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                date = job.started[:16]
            table.add_row(date, job.depth, job.state, Text(job.question[:60], no_wrap=True),
                          key=job.id)
        if wanted is None:
            return
        try:
            table.move_cursor(row=table.get_row_index(wanted))
        except Exception:
            return
        if select is not None or self._shown_id is None:
            self._show_report(wanted)

    def _show_report(self, job_id: str) -> None:
        self._shown_id = job_id
        try:
            text = (jobs.home() / job_id / "report.md").read_text(encoding="utf-8")
        except OSError:
            text = "No report yet."
        self.query_one("#rs-report", Static).update(text)
        self.query_one("#rs-answer", Static).update("")

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        event.stop()
        key = event.row_key.value if event.row_key is not None else None
        if key and key != self._shown_id:
            self._show_report(key)

    def _ask(self) -> None:
        job_id = self._shown_id
        field = self.query_one("#rs-ask-input", Input)
        question = field.value
        answer = self.query_one("#rs-answer", Static)
        if job_id is None:
            answer.update("Pick a report first.")
            return
        answer.update("Asking…")

        def done(result, error) -> None:
            answer.update(str(error) if error is not None else result)
            if error is None:
                field.value = ""

        self._work(lambda: followup.ask(job_id, question), done)

    def _report_path(self) -> Path | None:
        answer = self.query_one("#rs-answer", Static)
        if self._shown_id is None:
            answer.update("Pick a report first.")
            return None
        path = jobs.home() / self._shown_id / "report.md"
        if not path.is_file():
            answer.update("This job has no report yet.")
            return None
        return path

    def _brainstorm(self, path: Path) -> None:
        from whyline import account
        from whyline.console.tui import BrainstormScreen

        app = self.app
        screen = BrainstormScreen(account.agent_status(app.session.root),
                                  app.session.agent or "")
        app.push_screen(screen, app._start_brainstorm)
        screen.call_after_refresh(_attach, screen, "#bs-attachments", path)

    def _make_plan(self, path: Path) -> None:
        from whyline import account
        from whyline.console.relay_screens import RelayPlanScreen

        app = self.app
        screen = RelayPlanScreen(app.session.root, account.agent_status(app.session.root),
                                 app.session.agent or "claude", sdlc=True)
        app.push_screen(screen, app._plan_chosen)
        screen.call_after_refresh(_attach, screen, "#rp-attachments", path)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button = event.button.id
        if button == "rs-close":
            self.action_close()
        elif button == "rs-start":
            self._start()
        elif button in ("rs-cancel", "rs-plan-cancel"):
            self._cancel()
        elif button == "rs-plan-add":
            self.query_one("#rs-plan-lines", Vertical).mount(Input(classes="rs-plan-line"))
        elif button == "rs-plan-start":
            self._start_plan()
        elif button == "rs-ask":
            self._ask()
        elif button in ("rs-open", "rs-brainstorm", "rs-make-plan"):
            path = self._report_path()
            if path is None:
                return
            if button == "rs-open":
                open_path(path)
            elif button == "rs-brainstorm":
                self._brainstorm(path)
            else:
                self._make_plan(path)


class ResearchSetupScreen(ModalScreen):
    """Main and backup agent, the default depth, and whether each can search the web."""

    BINDINGS = [("escape", "close", "Close")]

    DEFAULT_CSS = """
    ResearchSetupScreen { align: center middle; }
    ResearchSetupScreen > Vertical {
        width: 80; max-width: 100%; height: auto; max-height: 100%;
        padding: 1 2; border: thick $accent; background: $surface;
    }
    ResearchSetupScreen .rs-row { height: auto; }
    ResearchSetupScreen .rs-label { width: 18; padding: 1 1 0 0; }
    ResearchSetupScreen .rs-row Select { width: 30; }
    ResearchSetupScreen .rs-row Button { margin-left: 1; }
    ResearchSetupScreen .rs-search { padding: 1 1 0 1; width: 14; }
    ResearchSetupScreen #rs-setup-status { height: auto; color: $text-muted; }
    """

    def __init__(self) -> None:
        super().__init__()
        from whyline.agents import capabilities

        self._names = [n for n in sorted(capabilities.UNATTENDED_OK)
                       if capabilities.can_run_unattended(n)]

    @staticmethod
    def _search_text(name: str) -> str:
        found = agents.can_search(name)
        return _NOT_CHECKED if found is None else ("yes" if found else "no")

    def compose(self) -> ComposeResult:
        order = agents.order()
        main = order[0] if order else Select.BLANK
        backup = order[1] if len(order) > 1 else Select.BLANK
        options = [(n, n) for n in self._names]
        yield Vertical(
            Label("Research set up"),
            Horizontal(Label("Main agent", classes="rs-label"),
                       Select(options, value=main, prompt="None", id="rs-main"),
                       classes="rs-row"),
            Horizontal(Label("Backup agent", classes="rs-label"),
                       Select(options, value=backup, prompt="None", id="rs-backup"),
                       classes="rs-row"),
            Horizontal(Label("Default depth", classes="rs-label"),
                       Select(_DEPTH_OPTIONS, value=default_depth(), allow_blank=False,
                              id="rs-default-depth"),
                       classes="rs-row"),
            Label("Web search"),
            *[Horizontal(Label(n, classes="rs-label"),
                         Static(self._search_text(n), id=f"rs-search-{n}", classes="rs-search",
                                markup=False),
                         Button("Check web search", id=f"rs-check-{n}"),
                         classes="rs-row") for n in self._names],
            Static("", id="rs-setup-status", markup=False),
            Horizontal(Button("Save", id="rs-setup-save", variant="primary"),
                       Button("Close", id="rs-setup-close"), classes="rs-row"),
        )

    def action_close(self) -> None:
        self.dismiss(None)

    def _value(self, selector: str) -> str:
        value = self.query_one(selector, Select).value
        return value if isinstance(value, str) else ""

    def _save(self) -> None:
        main, backup = self._value("#rs-main"), self._value("#rs-backup")
        status = self.query_one("#rs-setup-status", Static)
        if main and main == backup:
            status.update("Pick a different backup, or none.")
            return
        agents.choose(main, backup)
        save_default_depth(self._value("#rs-default-depth") or "standard")
        status.update("Saved.")

    def _check(self, name: str) -> None:
        label = self.query_one(f"#rs-search-{name}", Static)
        status = self.query_one("#rs-setup-status", Static)
        label.update("checking…")

        def target() -> None:
            try:
                found, error = agents.probe(name), None
            except Exception as exc:
                found, error = None, exc
            self.app.call_from_thread(done, found, error)

        def done(_found, error) -> None:
            label.update(self._search_text(name))
            if error is not None:
                status.update(str(error))
            elif agents.can_search(name) is None:
                status.update(f"{name} gave no answer, so nothing was saved.")
            else:
                status.update("")

        self.run_worker(target, thread=True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button = event.button.id or ""
        if button == "rs-setup-close":
            self.action_close()
        elif button == "rs-setup-save":
            self._save()
        elif button.startswith("rs-check-"):
            self._check(button.removeprefix("rs-check-"))
