"""The RAAID tab's header: Sources and Fixing settings, the live fix line, and Review fix."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Select, Static, Switch

from whyline.agents.definitions import DAYS
from whyline.raaid import cli as raaid_cli
from whyline.raaid import fixrun
from whyline.raaid import settings as raaid_settings

_FORM_CSS = """
{name} {{ align: center middle; }}
{name} #raaid-form-box {{ width: 80%; max-width: 90; height: auto; max-height: 90%;
    border: round $accent; padding: 1 2; background: $surface; overflow-y: auto; }}
{name} .raaid-row {{ height: auto; }}
{name} .raaid-row Label {{ width: 22; padding-top: 1; }}
{name} #raaid-form-buttons {{ height: auto; margin-top: 1; }}
{name} #raaid-form-buttons Button {{ margin-right: 1; }}
"""


def fix_line(state) -> str:
    """`Fixing: <stage> · <plan>` while a run has not ended, else nothing."""
    if state is None or state.stage in fixrun._ENDED:
        return ""
    return f"Fixing: {state.stage} · {state.plan}" if state.plan else f"Fixing: {state.stage}"


def _list(text: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in text.split(",") if part.strip())


class _SettingsForm(ModalScreen):
    """The fields every RAAID section shares: on, schedule, days and time."""

    BINDINGS = [("escape", "close", "Back")]

    def __init__(self, root: Path | str) -> None:
        super().__init__()
        self._root = Path(root)
        self._settings = raaid_settings.load(self._root)

    def _when(self, section, locked: bool = False) -> ComposeResult:
        with Horizontal(classes="raaid-row"):
            yield Label("On")
            yield Switch(value=section.on and not locked, id="raaid-on", disabled=locked)
        with Horizontal(classes="raaid-row"):
            yield Label("Schedule")
            yield Select([(s, s) for s in raaid_settings.SCHEDULES], value=section.schedule,
                         allow_blank=False, id="raaid-schedule")
        with Horizontal(classes="raaid-row"):
            yield Label("Days (weekly)")
            yield Input(",".join(section.days), id="raaid-days", placeholder=",".join(DAYS))
        with Horizontal(classes="raaid-row"):
            yield Label("At (24-hour)")
            yield Input(section.at, id="raaid-at")

    def _read_when(self) -> dict:
        return {
            "on": self.query_one("#raaid-on", Switch).value,
            "schedule": str(self.query_one("#raaid-schedule", Select).value),
            "days": _list(self.query_one("#raaid-days", Input).value),
            "at": self.query_one("#raaid-at", Input).value.strip(),
        }

    def _say(self, text: str) -> None:
        self.query_one("#raaid-form-message", Static).update(text)

    def action_close(self) -> None:
        self.dismiss(None)

    def _store(self, settings) -> bool:
        try:
            raaid_settings.save(self._root, settings)
        except raaid_settings.SettingsError as exc:
            self._say(str(exc))
            return False
        self._settings = settings
        return True

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "raaid-form-cancel":
            self.dismiss(None)
        elif event.button.id == "raaid-form-save":
            self._save()


class SourcesScreen(_SettingsForm):
    """Where items come from: the GitHub import and when it runs."""

    DEFAULT_CSS = _FORM_CSS.format(name="SourcesScreen")

    def compose(self) -> ComposeResult:
        section = self._settings.github
        with Vertical(id="raaid-form-box"):
            yield Label("Sources · GitHub issues")
            yield from self._when(section)
            with Horizontal(classes="raaid-row"):
                yield Label("Labels (comma)")
                yield Input(",".join(section.labels), id="raaid-labels")
            yield Static("", id="raaid-form-message", markup=False)
            with Horizontal(id="raaid-form-buttons"):
                yield Button("Save", id="raaid-form-save", variant="success")
                yield Button("Cancel", id="raaid-form-cancel")

    def _save(self) -> None:
        github = replace(self._settings.github, **self._read_when(),
                         labels=_list(self.query_one("#raaid-labels", Input).value))
        if self._store(replace(self._settings, github=github)):
            self.dismiss("saved")


_INTS = (("max_items", "Items per run"), ("max_minutes", "Minutes per run"),
         ("agent_budget", "Agent budget"), ("max_changed_lines", "Changed lines"))


class FixingScreen(_SettingsForm):
    """The weekly fix run: its switch, schedule and limits, and Fix now."""

    DEFAULT_CSS = _FORM_CSS.format(name="FixingScreen")

    def __init__(self, root: Path | str, *, available: tuple[bool, str] | None = None, start=None) -> None:
        super().__init__(root)
        self._available = available
        self._start = start or raaid_cli.start_fix

    def compose(self) -> ComposeResult:
        if self._available is None:
            self._available = raaid_settings.fix_available(self._root)
        ok, reason = self._available
        section = self._settings.fix
        with Vertical(id="raaid-form-box"):
            yield Label("Fixing")
            yield Static("" if ok else reason, id="raaid-fix-reason", markup=False)
            yield from self._when(section, locked=not ok)
            for key, label in _INTS:
                with Horizontal(classes="raaid-row"):
                    yield Label(label)
                    yield Input(str(getattr(section, key)), id=f"raaid-{key}")
            with Horizontal(classes="raaid-row"):
                yield Label("Never touch (comma)")
                yield Input(",".join(section.never_touch), id="raaid-never")
            yield Static("", id="raaid-form-message", markup=False)
            with Horizontal(id="raaid-form-buttons"):
                yield Button("Save", id="raaid-form-save", variant="success")
                yield Button("Fix now", id="raaid-fix-now", disabled=not ok)
                yield Button("Cancel", id="raaid-form-cancel")

    def _save(self) -> None:
        numbers = {}
        for key, label in _INTS:
            text = self.query_one(f"#raaid-{key}", Input).value.strip()
            if not text.isdigit():
                self._say(f"{label} must be a whole number")
                return
            numbers[key] = int(text)
        when = self._read_when()
        if not self._available[0]:
            when["on"] = False
        fix = replace(self._settings.fix, **when, **numbers,
                      never_touch=_list(self.query_one("#raaid-never", Input).value))
        if self._store(replace(self._settings, fix=fix)):
            self.dismiss("saved")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "raaid-fix-now":
            try:
                log = self._start(self._root)
            except Exception as exc:  # noqa: BLE001 - shown in the form
                self._say(f"Could not start: {exc}")
                return
            self.dismiss(("started", str(log)))
            return
        super().on_button_pressed(event)


class RaaidHeader(Horizontal):
    """Sources, Fixing and Review fix, and the line for a fix run that is going."""

    DEFAULT_CSS = """
    RaaidHeader { height: 3; }
    RaaidHeader Button { margin-right: 1; }
    RaaidHeader #raaid-fixline { padding: 1 1; }
    RaaidHeader #raaid-review { display: none; }
    RaaidHeader #raaid-review.-ready { display: block; }
    """

    def __init__(self, root: Path | str, **kwargs) -> None:
        super().__init__(**kwargs)
        self._root = Path(root)

    def compose(self) -> ComposeResult:
        yield Button("Sources", id="raaid-sources")
        yield Button("Fixing", id="raaid-fixing")
        yield Button("Review fix", id="raaid-review", variant="primary")
        yield Static("", id="raaid-fixline", markup=False)

    def on_mount(self) -> None:
        self.refresh_state()
        self.set_interval(3, self.refresh_state)

    def refresh_state(self) -> None:
        try:
            state = fixrun.load(self._root)
        except Exception:  # noqa: BLE001 - an unreadable state shows as no run
            state = None
        self.query_one("#raaid-fixline", Static).update(fix_line(state))
        self.query_one("#raaid-review", Button).set_class(
            state is not None and state.stage == "fix_ready", "-ready")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button = event.button.id
        if button == "raaid-sources":
            self.app.push_screen(SourcesScreen(self._root))
        elif button == "raaid-fixing":
            self.app.push_screen(FixingScreen(self._root), lambda _: self.refresh_state())
        elif button == "raaid-review":
            opener = getattr(self.app, "open_fix_review", None)
            if opener is not None:
                opener(self._root)
        else:
            return
        event.stop()


__all__ = ["RaaidHeader", "SourcesScreen", "FixingScreen", "fix_line"]
