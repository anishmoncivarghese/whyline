"""Modal screen listing recorded Whyline projects."""

from __future__ import annotations

from pathlib import Path
import sys

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static

from whyline import projects as projects_mod


def _github_label(project: projects_mod.Project) -> str:
    return projects_mod.github_owner_name(project.remote) or project.remote or "—"


def _release_label(project: projects_mod.Project) -> str:
    return project.last_release or "—"


def _parked_label(project: projects_mod.Project) -> str:
    return "Parked" if project.parked else "Active"


class ProjectsScreen(ModalScreen[projects_mod.Project | None]):
    """List recorded projects with folder, GitHub address, last release, Parked, and Open."""

    BINDINGS = [("escape", "close", "Close")]
    DEFAULT_CSS = """
    ProjectsScreen { align: center middle; }
    ProjectsScreen > Vertical {
        width: 96;
        max-width: 95%;
        height: auto;
        max-height: 85%;
        padding: 1 2;
        border: thick $accent;
        background: $surface;
    }
    ProjectsScreen #projects-title { text-style: bold; margin-bottom: 1; }
    ProjectsScreen #projects-scroll { height: auto; max-height: 24; }
    ProjectsScreen .project-row { height: auto; margin-bottom: 1; align-vertical: middle; }
    ProjectsScreen .project-info { width: 1fr; }
    ProjectsScreen .project-open { margin-left: 2; }
    ProjectsScreen .project-park { margin-left: 1; }
    ProjectsScreen .project-reopen { margin-left: 1; }
    ProjectsScreen #projects-footer { height: auto; margin-top: 1; }
    """

    def __init__(
        self,
        items: list[projects_mod.Project] | None = None,
        *,
        current_root: Path | None = None,
    ) -> None:
        super().__init__()
        self._items = list(items) if items is not None else projects_mod.list_projects()
        self._current_root = str(current_root.resolve()) if current_root is not None else ""

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Projects", id="projects-title")
            with VerticalScroll(id="projects-scroll"):
                if not self._items:
                    yield Static("No projects recorded yet.", id="projects-empty", markup=False)
                else:
                    for idx, item in enumerate(self._items):
                        summary = (
                            f"{item.path}\n"
                            f"  GitHub: {_github_label(item)}  |  "
                            f"Last release: {_release_label(item)}  |  "
                            f"Status: {_parked_label(item)}"
                        )
                        with Horizontal(classes="project-row", id=f"project-row-{idx}"):
                            yield Static(summary, classes="project-info", markup=False)
                            yield Button(
                                "Open",
                                id=f"project-open-{idx}",
                                classes="project-open",
                                variant="primary",
                            )
                            yield Button(
                                "Park…",
                                id=f"project-park-{idx}",
                                classes="project-park",
                                disabled=item.parked,
                            )
                            yield Button(
                                "Reopen…",
                                id=f"project-reopen-{idx}",
                                classes="project-reopen",
                                disabled=not item.parked,
                            )
            with Horizontal(id="projects-footer"):
                yield Button("Close", id="projects-close")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        btn_id = event.button.id or ""
        if btn_id == "projects-close":
            self.action_close()
            return
        if btn_id.startswith("project-open-"):
            try:
                idx = int(btn_id.removeprefix("project-open-"))
            except ValueError:
                return
            if 0 <= idx < len(self._items):
                self.dismiss(self._items[idx])
            return
        if btn_id.startswith("project-park-"):
            try:
                idx = int(btn_id.removeprefix("project-park-"))
            except ValueError:
                return
            if 0 <= idx < len(self._items):
                project = self._items[idx]
                self.app.push_screen(
                    ParkProjectScreen(project),
                    lambda parked: self._after_park(idx, parked),
                )
            return
        if btn_id.startswith("project-reopen-"):
            try:
                idx = int(btn_id.removeprefix("project-reopen-"))
            except ValueError:
                return
            if 0 <= idx < len(self._items):
                project = self._items[idx]
                self.app.push_screen(
                    ReopenProjectScreen(project),
                    self._after_reopen,
                )

    def _after_park(self, idx: int, parked: bool | None) -> None:
        if not parked or not (0 <= idx < len(self._items)):
            return
        refreshed = projects_mod.get(self._items[idx].key)
        if refreshed is not None:
            self._items[idx] = refreshed
        row_info = self.query_one(f"#project-row-{idx} .project-info", Static)
        item = self._items[idx]
        row_info.update(
            f"{item.path}\n"
            f"  GitHub: {_github_label(item)}  |  "
            f"Last release: {_release_label(item)}  |  "
            f"Status: {_parked_label(item)}"
        )
        self.query_one(f"#project-park-{idx}", Button).disabled = True
        self.query_one(f"#project-reopen-{idx}", Button).disabled = False

    def _after_reopen(self, reopened: projects_mod.Project | None) -> None:
        if reopened is not None:
            self.dismiss(reopened)

    def action_close(self) -> None:
        self.dismiss(None)


class ParkProjectScreen(ModalScreen[bool]):
    """Show park blockers, or a summary and confirmation to park a project."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    ParkProjectScreen { align: center middle; }
    ParkProjectScreen > Vertical {
        width: 84;
        max-width: 95%;
        height: auto;
        max-height: 85%;
        padding: 1 2;
        border: thick $accent;
        background: $surface;
    }
    ParkProjectScreen #park-title { text-style: bold; margin-bottom: 1; }
    ParkProjectScreen #park-body { margin-bottom: 1; }
    ParkProjectScreen #park-error { color: $error; margin-bottom: 1; }
    ParkProjectScreen #park-confirm-input { margin-bottom: 1; }
    ParkProjectScreen #park-actions { height: auto; margin-top: 1; }
    ParkProjectScreen #park-confirm { margin-right: 1; }
    """

    def __init__(self, project: projects_mod.Project, *, platform: str | None = None) -> None:
        super().__init__()
        self._project = project
        self._platform = platform or sys.platform
        self._plan: projects_mod.ParkPlan | None = None
        self._finalized = False
        self._park_cancelled = False

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(f"Park {Path(self._project.path).name}", id="park-title")
            if self._plan is None:
                yield Static("Checking that everything is on GitHub…", id="park-body", markup=False)
                with Horizontal(id="park-actions"):
                    yield Button("Cancel", id="park-cancel")
            elif self._plan.blockers:
                lines = ["Cannot park this project yet:"] + [
                    f"• {b.detail}" for b in self._plan.blockers
                ]
                yield Static("\n".join(lines), id="park-body", markup=False)
                with Horizontal(id="park-actions"):
                    yield Button("Close", id="park-cancel")
            elif self._plan.error:
                yield Static(self._plan.error, id="park-body", markup=False)
                with Horizontal(id="park-actions"):
                    yield Button("Close", id="park-cancel")
            else:
                yield Static(self._plan.summary, id="park-body", markup=False)
                yield Static("", id="park-error", markup=False)
                if self._platform != "darwin":
                    yield Input(
                        placeholder=f"Type {Path(self._project.path).name} to confirm",
                        id="park-confirm-input",
                    )
                with Horizontal(id="park-actions"):
                    yield Button("Park", id="park-confirm", variant="error")
                    yield Button("Cancel", id="park-cancel")

    def _open_here(self) -> bool:
        """The console is working in this folder, or in one of its worktrees."""
        parked = Path(self._project.path).resolve()
        session = getattr(self.app, "session", None)
        folders = (getattr(session, "root", None), getattr(self.app, "_worktree_project", None))
        return any(folder is not None and Path(folder).resolve().is_relative_to(parked)
                   for folder in folders)

    def on_mount(self) -> None:
        if self._open_here():
            self._show(projects_mod.ParkPlan(
                resolved=Path(self._project.path), platform=self._platform,
                blockers=[projects_mod.Blocker(
                    "open", "This project is open here; open another project first")]))
            return
        # The check talks to GitHub and reads every file, so it runs off the screen thread.
        self.run_worker(self._prepare, thread=True)

    def _prepare(self) -> None:
        try:
            plan = projects_mod.prepare_park(self._project.path, platform=self._platform)
        except Exception as exc:  # noqa: BLE001 - shown, and nothing is parked
            plan = projects_mod.ParkPlan(
                resolved=Path(self._project.path), platform=self._platform, error=str(exc))
        if self._park_cancelled:
            projects_mod.cancel_park(plan)
            return
        try:
            self.app.call_from_thread(self._show, plan)
        except Exception:  # noqa: BLE001 - the console closed meanwhile
            projects_mod.cancel_park(plan)

    def _show(self, plan: projects_mod.ParkPlan) -> None:
        self._plan = plan
        self._finalized = bool(plan.blockers or plan.error)
        self.refresh(recompose=True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        btn_id = event.button.id or ""
        if btn_id == "park-cancel":
            self.action_cancel()
            return
        if btn_id == "park-confirm":
            if self._platform == "darwin":
                answer: object = True
            else:
                answer = self.query_one("#park-confirm-input", Input).value
            event.button.disabled = True
            self.query_one("#park-cancel", Button).disabled = True
            self.query_one("#park-error", Static).update("Parking…")
            self.run_worker(lambda: self._finish(answer), thread=True)

    def _finish(self, answer: object) -> None:
        try:
            result = projects_mod.finish_park(self._plan, answer, cleanup_on_cancel=False)
        except Exception as exc:  # noqa: BLE001
            result = projects_mod.ParkResult(parked=False, error=str(exc))
        self.app.call_from_thread(self._finished, result)

    def _finished(self, result: projects_mod.ParkResult) -> None:
        if result.parked:
            self._finalized = True
            if result.destination is not None and self._platform != "darwin":
                self.app.notify(f"Parked, but part of the folder could not be deleted: "
                                f"{result.destination}", severity="warning", timeout=20)
            self.dismiss(True)
            return
        # Only a wrong name can be tried again; anything else needs a fresh check.
        self.query_one("#park-confirm", Button).disabled = not result.cancelled
        self.query_one("#park-cancel", Button).disabled = False
        err = self.query_one("#park-error", Static)
        if result.blockers:
            err.update("\n".join(b.detail for b in result.blockers))
        elif result.error:
            err.update(result.error)
        elif result.cancelled:
            err.update(f"Type {Path(self._project.path).name} to confirm.")

    def _cleanup_if_unfinalized(self) -> None:
        self._park_cancelled = True
        if not self._finalized and self._plan is not None:
            self._finalized = True
            projects_mod.cancel_park(self._plan)

    def on_unmount(self) -> None:
        self._cleanup_if_unfinalized()

    def action_cancel(self) -> None:
        cancel = self.query("#park-cancel")
        if cancel and cancel.first(Button).disabled:
            return  # parking has started; let it finish
        self._cleanup_if_unfinalized()
        self.dismiss(False)


class ReopenProjectScreen(ModalScreen[projects_mod.Project | None]):
    """Ask where to clone a parked project, show progress, and return the reopened project."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    DEFAULT_CSS = """
    ReopenProjectScreen { align: center middle; }
    ReopenProjectScreen > Vertical {
        width: 84;
        max-width: 95%;
        height: auto;
        max-height: 85%;
        padding: 1 2;
        border: thick $accent;
        background: $surface;
    }
    ReopenProjectScreen #reopen-title { text-style: bold; margin-bottom: 1; }
    ReopenProjectScreen #reopen-dest-label { margin-bottom: 1; }
    ReopenProjectScreen #reopen-dest-input { margin-bottom: 1; }
    ReopenProjectScreen #reopen-status { margin-bottom: 1; }
    ReopenProjectScreen #reopen-error { color: $error; margin-bottom: 1; }
    ReopenProjectScreen #reopen-actions { height: auto; margin-top: 1; }
    ReopenProjectScreen #reopen-confirm { margin-right: 1; }
    """

    def __init__(self, project: projects_mod.Project) -> None:
        super().__init__()
        self._project = project

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(f"Reopen {self._project.key}", id="reopen-title")
            yield Label("Destination folder:", id="reopen-dest-label")
            yield Input(value=self._project.path, id="reopen-dest-input")
            yield Static("", id="reopen-status", markup=False)
            yield Static("", id="reopen-error", markup=False)
            with Horizontal(id="reopen-actions"):
                yield Button("Reopen", id="reopen-confirm", variant="primary")
                yield Button("Cancel", id="reopen-cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        btn_id = event.button.id or ""
        if btn_id == "reopen-cancel":
            self.action_cancel()
            return
        if btn_id == "reopen-confirm":
            dest_raw = self.query_one("#reopen-dest-input", Input).value.strip()
            dest = dest_raw or self._project.path
            status_widget = self.query_one("#reopen-status", Static)
            error_widget = self.query_one("#reopen-error", Static)
            error_widget.update("")
            status_widget.update("")
            event.button.disabled = True
            self.query_one("#reopen-cancel", Button).disabled = True
            self._lines = []
            self.run_worker(lambda: self._reopen(dest), thread=True)

    def _progress(self, msg: str) -> None:
        self._lines.append(msg)
        self.query_one("#reopen-status", Static).update("\n".join(self._lines))

    def _reopen(self, dest: str) -> None:
        """Clone and restore off the screen thread; both can take minutes."""
        app = self.app
        try:
            path = projects_mod.reopen(
                self._project.key,
                dest=dest,
                on_progress=lambda msg: app.call_from_thread(self._progress, msg),
                on_warning=lambda msg: app.call_from_thread(
                    app.notify, msg, severity="warning", timeout=15),
            )
        except Exception as exc:  # noqa: BLE001 - shown in the dialog
            app.call_from_thread(self._reopen_failed, str(exc))
            return
        app.call_from_thread(self._reopened, path)

    def _reopen_failed(self, reason: str) -> None:
        self.query_one("#reopen-error", Static).update(reason)
        self.query_one("#reopen-confirm", Button).disabled = False
        self.query_one("#reopen-cancel", Button).disabled = False

    def _reopened(self, reopened_path: Path) -> None:
        refreshed = projects_mod.get(self._project.key)
        if refreshed is None:
            refreshed = projects_mod.Project(
                key=self._project.key,
                path=str(reopened_path),
                remote=self._project.remote,
                branch=self._project.branch,
                last_release=self._project.last_release,
                parked=False,
                parked_at="",
                archive=self._project.archive,
            )
        self.dismiss(refreshed)

    def action_cancel(self) -> None:
        if self.query_one("#reopen-cancel", Button).disabled:
            return  # the clone is running; let it finish
        self.dismiss(None)
