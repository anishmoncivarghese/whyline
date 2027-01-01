"""Settings → Claude connector screen for the Whyline console."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Callable

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static

from whyline.connector import agents, claude_app, codex_app, jobs, settings

_LOG_LIMIT = 20


def _format_status(app_status: claude_app.AppStatus) -> str:
    if app_status.whyline_path:
        return f"Status: {app_status.state} ({app_status.whyline_path})"
    return f"Status: {app_status.state}"


def _format_path_saved(saved_at: str | None) -> str:
    date_text = saved_at[:10] if saved_at else "never"
    return f"Agents' PATH saved from your shell on {date_text}"


def _format_agents(rows: list[agents.AgentStatus]) -> str:
    if not rows:
        return "No agents found."
    lines = []
    for row in rows:
        detail = "ready" if row.ready else row.why
        lines.append(f"{row.name}: {detail}")
    return "\n".join(lines)


def _format_projects(project_map: dict[str, Path]) -> str:
    if not project_map:
        return "No projects configured."
    return "\n".join(f"{name}: {project_map[name]}" for name in sorted(project_map))


def read_recent_log(log_path: Path | None = None, limit: int = _LOG_LIMIT) -> list[dict]:
    """Return up to the last ``limit`` parsed entries from the connector log."""
    path = log_path if log_path is not None else jobs._log_path()
    if not path.is_file():
        return []
    try:
        raw_lines = [
            line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
    except OSError:
        return []
    entries: list[dict] = []
    for line in raw_lines[-limit:]:
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            entries.append(item)
    return entries


def _format_log(entries: list[dict]) -> str:
    if not entries:
        return "No requests yet."
    lines = []
    for entry in entries:
        when = str(entry.get("time") or "-")
        agent = str(entry.get("agent") or "-")
        project = str(entry.get("project") or "-")
        state = str(entry.get("state") or "-")
        seconds = entry.get("seconds")
        secs_text = "-" if seconds is None else f"{seconds}s"
        lines.append(f"{when}  {agent}  {project}  {state}  {secs_text}")
    return "\n".join(lines)


class ConfirmRemoveScreen(ModalScreen[bool]):
    """Confirmation dialog before removing whyline from the Claude app."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    ConfirmRemoveScreen { align: center middle; }
    ConfirmRemoveScreen > Vertical {
        width: 60; max-width: 90%; height: auto;
        padding: 1 2; border: thick $warning; background: $surface;
    }
    ConfirmRemoveScreen #cc-confirm-buttons { height: auto; margin-top: 1; }
    ConfirmRemoveScreen #cc-confirm-buttons Button { margin-right: 1; }
    """

    def __init__(self, client: str = "Claude desktop app") -> None:
        super().__init__()
        self._client = client

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label(f"Remove whyline from {self._client}?"),
            Horizontal(
                Button("Remove", id="cc-confirm-remove", variant="error"),
                Button("Cancel", id="cc-confirm-cancel"),
                id="cc-confirm-buttons",
            ),
        )

    def action_cancel(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "cc-confirm-remove":
            self.dismiss(True)
        elif event.button.id == "cc-confirm-cancel":
            self.dismiss(False)


class ConnectorScreen(ModalScreen[None]):
    """Settings → Claude connector modal screen."""

    BINDINGS = [("escape", "close", "Close")]

    DEFAULT_CSS = """
    ConnectorScreen { align: center middle; }
    ConnectorScreen > Vertical {
        width: 100; max-width: 90%; height: auto; max-height: 100%;
        padding: 0 1; border: thick $accent; background: $surface;
    }
    ConnectorScreen #cc-body { height: auto; max-height: 70vh; }
    ConnectorScreen .cc-section-title { text-style: bold; margin-top: 1; }
    ConnectorScreen #cc-title { text-style: bold; }
    ConnectorScreen #cc-notice { height: auto; color: $success; }
    ConnectorScreen #cc-error { height: auto; color: $error; }
    ConnectorScreen Horizontal { height: auto; }
    ConnectorScreen .cc-row { height: auto; }
    ConnectorScreen .cc-row Button { margin-right: 1; min-width: 8; width: auto; }
    ConnectorScreen .cc-label { width: 32; height: 3; padding: 0 1; content-align: left middle; }
    ConnectorScreen Input { width: 12; height: 3; }
    ConnectorScreen #cc-buttons { height: auto; margin-top: 1; }
    ConnectorScreen #cc-buttons Button { margin-right: 1; min-width: 8; width: auto; }
    """

    def __init__(
        self,
        *,
        open_repos: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._open_repos = open_repos
        self._codex_busy = False

    def compose(self) -> ComposeResult:
        try:
            cfg = settings.load()
        except settings.SettingsError:
            cfg = settings.ConnectorSettings()
        app_status = claude_app.status()
        agent_rows = agents.readiness()
        project_map = settings.projects()
        log_entries = read_recent_log()

        yield Vertical(
            Label("Whyline connectors", id="cc-title"),
            VerticalScroll(
                Static(_format_status(app_status), id="cc-status", markup=False),
                Horizontal(
                    Button("Add to Claude", id="cc-add", variant="primary"),
                    Button("Remove", id="cc-remove", variant="error"),
                    classes="cc-row",
                ),
                Static(
                    _format_path_saved(app_status.path_saved_at),
                    id="cc-path-saved",
                    markup=False,
                ),
                Horizontal(
                    Button("Update", id="cc-update"),
                    classes="cc-row",
                ),
                Label("Codex · full software lifecycle", classes="cc-section-title"),
                Static(_format_status(codex_app.status()), id="cc-codex-status", markup=False),
                Static("Plan, implement, test, review and release through Whyline.", markup=False),
                Horizontal(
                    Button("Add to Codex", id="cc-codex-add", variant="primary"),
                    Button("Update", id="cc-codex-update"),
                    Button("Remove", id="cc-codex-remove"),
                    classes="cc-row",
                ),
                Horizontal(Button("Workflows", id="cc-workflows"), classes="cc-row"),
                Label("Agents", classes="cc-section-title"),
                Static(_format_agents(agent_rows), id="cc-agents", markup=False),
                Label("Projects", classes="cc-section-title"),
                Static(_format_projects(project_map), id="cc-projects", markup=False),
                Horizontal(
                    Button("Manage projects", id="cc-manage-projects"),
                    classes="cc-row",
                ),
                Label("Limits", classes="cc-section-title"),
                Horizontal(
                    Label("Max running (1-6)", classes="cc-label"),
                    Input(value=str(cfg.max_running), id="cc-max-running"),
                    classes="cc-row",
                ),
                Horizontal(
                    Label("Ask timeout (minutes, 1-30)", classes="cc-label"),
                    Input(value=str(cfg.ask_minutes), id="cc-ask-minutes"),
                    classes="cc-row",
                ),
                Horizontal(
                    Button("Save limits", id="cc-save-limits", variant="success"),
                    classes="cc-row",
                ),
                Label("Recent log", classes="cc-section-title"),
                Static(_format_log(log_entries), id="cc-log", markup=False),
                id="cc-body",
            ),
            Static("", id="cc-notice", markup=False),
            Static("", id="cc-error", markup=False),
            Horizontal(
                Button("Close", id="cc-close"),
                id="cc-buttons",
            ),
        )

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        button_id = event.button.id
        if button_id == "cc-close":
            self.action_close()
        elif button_id == "cc-add":
            self._do_add()
        elif button_id == "cc-remove":
            self.app.push_screen(ConfirmRemoveScreen(), self._on_remove_confirmed)
        elif button_id == "cc-update":
            self._do_add()
        elif button_id == "cc-manage-projects":
            self._manage_projects()
        elif button_id == "cc-save-limits":
            self._save_limits()
        elif button_id in ("cc-codex-add", "cc-codex-update"):
            self._codex_change()
        elif button_id == "cc-codex-remove":
            self.app.push_screen(ConfirmRemoveScreen("Codex"),
                                 lambda confirmed: self._codex_change(remove=True) if confirmed else None)
        elif button_id == "cc-workflows":
            from whyline.console.workflow_screen import WorkflowScreen
            self.app.push_screen(WorkflowScreen())

    def _codex_change(self, *, remove: bool = False) -> None:
        """Codex's config CLI runs off the UI thread; both clients use shared setup functions."""
        if self._codex_busy:
            return
        self._set_error("")
        executable = shutil.which("whyline")
        if not remove and executable is None:
            self._set_error("whyline isn't on your PATH")
            return
        path_env = os.environ.get("PATH", "")
        self._codex_busy = True
        self._set_notice("Updating Codex connection…")
        def work():
            try:
                message = codex_app.remove() if remove else codex_app.add(executable, path_env)
            except (ValueError, OSError) as exc:
                message, error = "", str(exc)
            else:
                error = ""
            if self.is_attached:
                self.app.call_from_thread(self._codex_finished, message, error)
        self.run_worker(work, thread=True, group="codex-connector", exclusive=True)

    def _codex_finished(self, message: str, error: str) -> None:
        self._codex_busy = False
        if self.is_attached:
            self._set_notice(message)
            self._set_error(error)
            self._update_static("#cc-codex-status", _format_status(codex_app.status()))

    def _do_add(self) -> None:
        self._set_error("")
        whyline_path = shutil.which("whyline")
        if whyline_path is None:
            self._set_notice("")
            self._set_error("whyline isn't on your PATH")
            return
        try:
            message = claude_app.add(whyline_path, os.environ.get("PATH", ""))
        except claude_app.ClaudeAppError as exc:
            self._set_notice("")
            self._set_error(str(exc))
            return
        self._set_notice(message)
        self._refresh_view()

    def _on_remove_confirmed(self, confirmed: bool | None) -> None:
        if not confirmed or not self.is_attached:
            return
        self._set_error("")
        try:
            message = claude_app.remove()
        except claude_app.ClaudeAppError as exc:
            self._set_notice("")
            self._set_error(str(exc))
            return
        self._set_notice(message)
        self._refresh_view()

    def _manage_projects(self) -> None:
        self._set_error("")
        if self._open_repos is not None:
            self._open_repos()
            return
        from whyline.console.inbox_screen import IdeaInboxScreen
        self.app.push_screen(IdeaInboxScreen(), lambda _: self._refresh_view() if self.is_attached else None)

    def _save_limits(self) -> None:
        self._set_error("")
        max_raw = self.query_one("#cc-max-running", Input).value.strip()
        ask_raw = self.query_one("#cc-ask-minutes", Input).value.strip()
        if not max_raw.isdecimal():
            self._set_notice("")
            self._set_error("max_running must be a whole number from 1 to 6")
            return
        if not ask_raw.isdecimal():
            self._set_notice("")
            self._set_error("ask_minutes must be a whole number from 1 to 30")
            return
        updated = settings.ConnectorSettings(
            max_running=int(max_raw),
            ask_minutes=int(ask_raw),
        )
        try:
            settings.save(updated)
        except settings.SettingsError as exc:
            self._set_notice("")
            self._set_error(str(exc))
            return
        self._set_notice("Limits saved.")

    def _refresh_view(self) -> None:
        if not self.is_attached:
            return
        app_status = claude_app.status()
        agent_rows = agents.readiness()
        project_map = settings.projects()
        log_entries = read_recent_log()
        self._update_static("#cc-status", _format_status(app_status))
        self._update_static("#cc-path-saved", _format_path_saved(app_status.path_saved_at))
        self._update_static("#cc-agents", _format_agents(agent_rows))
        self._update_static("#cc-projects", _format_projects(project_map))
        self._update_static("#cc-log", _format_log(log_entries))

    def _set_notice(self, text: str) -> None:
        self._update_static("#cc-notice", text)

    def _set_error(self, text: str) -> None:
        self._update_static("#cc-error", text)

    def _update_static(self, selector: str, text: str) -> None:
        try:
            self.query_one(selector, Static).update(text)
        except NoMatches:
            return
