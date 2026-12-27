"""Modal screen listing recorded Whyline projects."""

from __future__ import annotations

from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Label, Static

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

    def action_close(self) -> None:
        self.dismiss(None)
