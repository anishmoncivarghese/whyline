"""The RAAID tab's header: Sources and Fixing settings, the live fix line, and Review fix."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import re
from typing import Callable
import webbrowser

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Label, Select, Static, Switch, TextArea

from whyline.agents.definitions import DAYS
from whyline.console import file_pane, relay_ops
from whyline.raaid import cli as raaid_cli
from whyline.raaid import collect as raaid_collect
from whyline.raaid import fixrun
from whyline.raaid import planstatus
from whyline.raaid import settings as raaid_settings
from whyline.raaid import store as raaid_store
from whyline.raaid.store import Kind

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
        yield Static("", id="raaid-collecting", markup=False)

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


EMPTY_LOG_TEXT = (
    "Nothing yet. Risks, assumptions, actions, issues and dependencies appear here "
    "as agents and reviews raise them."
)

_KIND_TABS: tuple[tuple[Kind, str], ...] = (
    (Kind.RISK, "Risks"),
    (Kind.ASSUMPTION, "Assumptions"),
    (Kind.ACTION, "Actions"),
    (Kind.ISSUE, "Issues"),
    (Kind.DEPENDENCY, "Dependencies"),
)

_TO_FIX_STATUSES = frozenset({"to_fix", "planned", "fixing", "fix_ready", "fix_failed"})

_COLUMNS: tuple[str, ...] = (
    "Id",
    "Severity",
    "Status",
    "Title",
    "Source",
    "Raised by",
    "Opened",
    "Plan",
    "Plan status",
)


def _plan_stem(plan: str | None) -> str:
    if not plan:
        return ""
    name = Path(plan).name
    if name.endswith(".plan.md"):
        return name.removesuffix(".plan.md")
    return Path(name).stem


def _norm_plan(root: Path, plan: str | Path | None) -> str:
    if not plan:
        return ""
    path = Path(plan)
    try:
        if path.is_absolute():
            return path.resolve().relative_to(root.resolve()).as_posix()
        return path.as_posix().lstrip("./")
    except ValueError:
        return path.as_posix()


def _feature_slug_for_plan(root: Path, active_plan: Path | None) -> str | None:
    if active_plan is None:
        return None
    active_rel = _norm_plan(root, active_plan)
    active_name = active_plan.name
    from whyline.sdlc import docset

    candidates: list[Path] = [root]
    try:
        from whyline.sdlc import workspace

        docs_root = workspace.docs_root(root)
        if docs_root not in candidates:
            candidates.append(docs_root)
    except Exception:
        pass

    for candidate in candidates:
        try:
            sets = docset.all_sets(candidate)
        except Exception:
            continue
        for ds in sets:
            plan_doc = ds.document("plan")
            if plan_doc is None:
                continue
            doc_path = str(plan_doc.get("path") or "")
            if not doc_path:
                continue
            if _norm_plan(root, doc_path) == active_rel or Path(doc_path).name == active_name:
                return ds.slug
    return None


def _opened_date(raised_at: str) -> str:
    if not raised_at:
        return ""
    return raised_at[:10] if len(raised_at) >= 10 else raised_at


def _format_source(source: dict) -> str:
    label = raaid_store.source_label(source)
    url = source.get("url")
    path = source.get("path")
    line = source.get("line")
    if url:
        return f"{label} ({url})"
    if path:
        return f"{label} ({path}:{line})" if line else f"{label} ({path})"
    return label


def _format_history(history: list[dict]) -> str:
    if not history:
        return "—"
    lines: list[str] = []
    for ev in history:
        at = str(ev.get("at") or "")
        kind = str(ev.get("event") or "")
        by = str(ev.get("by") or "")
        parts = [p for p in (at, kind, f"by {by}" if by else "") if p]
        extra: list[str] = []
        if ev.get("outcome"):
            extra.append(str(ev["outcome"]))
        if ev.get("status"):
            extra.append(str(ev["status"]))
        if ev.get("plan"):
            extra.append(f"plan={ev['plan']}")
        if ev.get("reason"):
            extra.append(str(ev["reason"]))
        line = " ".join(parts)
        if extra:
            line = f"{line} — {'; '.join(extra)}"
        lines.append(f"- {line}")
    return "\n".join(lines)


class AddItemScreen(ModalScreen):
    """Form to add a new RAAID item."""

    DEFAULT_CSS = _FORM_CSS.format(name="AddItemScreen")
    BINDINGS = [("escape", "close", "Back")]

    def __init__(
        self,
        root: Path | str,
        *,
        kind: Kind = Kind.RISK,
        title: str = "",
        detail: str = "",
        task: str | None = None,
        store=None,
    ) -> None:
        super().__init__()
        self._root = Path(root)
        self._kind = kind
        self._title = title
        self._detail = detail
        self._initial_task = task or ""
        self._store = store

    def compose(self) -> ComposeResult:
        severities = raaid_store.SEVERITIES[self._kind]
        sev_options = [(s, s) for s in severities] if severities else [("—", "")]
        sev_default = raaid_store.DEFAULT_SEVERITY[self._kind] or ""
        with Vertical(id="raaid-form-box"):
            yield Label("Add RAAID item")
            with Horizontal(classes="raaid-row"):
                yield Label("Kind")
                yield Select(
                    [(k.label, k.value) for k in Kind],
                    value=self._kind.value,
                    allow_blank=False,
                    id="raaid-add-kind",
                )
            with Horizontal(classes="raaid-row"):
                yield Label("Title")
                yield Input(self._title, id="raaid-add-title")
            with Horizontal(classes="raaid-row"):
                yield Label("Detail")
                yield Input(self._detail, id="raaid-add-detail")
            with Horizontal(classes="raaid-row", id="raaid-add-severity-row"):
                yield Label("Severity")
                yield Select(
                    sev_options,
                    value=sev_default,
                    allow_blank=False,
                    id="raaid-add-severity",
                )
            with Horizontal(classes="raaid-row"):
                yield Label("Task")
                yield Input(self._initial_task, id="raaid-add-task")
            yield Static("", id="raaid-form-message", markup=False)
            with Horizontal(id="raaid-form-buttons"):
                yield Button("Add", id="raaid-form-save", variant="success")
                yield Button("Cancel", id="raaid-form-cancel")

    def on_mount(self) -> None:
        self._sync_severity(self._kind)

    def _sync_severity(self, kind: Kind) -> None:
        row = self.query_one("#raaid-add-severity-row", Horizontal)
        sel = self.query_one("#raaid-add-severity", Select)
        severities = raaid_store.SEVERITIES[kind]
        if severities:
            row.display = True
            sel.set_options([(s, s) for s in severities])
            sel.value = raaid_store.DEFAULT_SEVERITY[kind] or severities[0]
        else:
            row.display = False

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "raaid-add-kind" and event.value is not None:
            self._sync_severity(Kind(str(event.value)))

    def action_close(self) -> None:
        self.dismiss(None)

    def _save(self) -> None:
        store = self._store or raaid_store
        kind = Kind(str(self.query_one("#raaid-add-kind", Select).value))
        title = self.query_one("#raaid-add-title", Input).value.strip()
        detail = self.query_one("#raaid-add-detail", Input).value
        task = self.query_one("#raaid-add-task", Input).value.strip() or None
        severity = (
            str(self.query_one("#raaid-add-severity", Select).value)
            if raaid_store.SEVERITIES[kind]
            else None
        )
        try:
            item = store.add(
                self._root,
                kind,
                title,
                detail=detail,
                severity=severity,
                task=task,
                by="you",
            )
        except ValueError as exc:
            self.query_one("#raaid-form-message", Static).update(str(exc))
            return
        self.dismiss(item)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "raaid-form-cancel":
            self.dismiss(None)
        elif event.button.id == "raaid-form-save":
            self._save()


class EditItemScreen(ModalScreen):
    """Form to edit an existing RAAID item."""

    DEFAULT_CSS = _FORM_CSS.format(name="EditItemScreen")
    BINDINGS = [("escape", "close", "Back")]

    def __init__(self, root: Path | str, item: raaid_store.Item, *, store=None) -> None:
        super().__init__()
        self._root = Path(root)
        self._item = item
        self._store = store

    def compose(self) -> ComposeResult:
        severities = raaid_store.SEVERITIES[self._item.kind]
        with Vertical(id="raaid-form-box"):
            yield Label(f"Edit {self._item.id}")
            with Horizontal(classes="raaid-row"):
                yield Label("Title")
                yield Input(self._item.title, id="raaid-edit-title")
            with Horizontal(classes="raaid-row"):
                yield Label("Detail")
                yield Input(self._item.detail, id="raaid-edit-detail")
            if severities:
                with Horizontal(classes="raaid-row", id="raaid-edit-severity-row"):
                    yield Label("Severity")
                    yield Select(
                        [(s, s) for s in severities],
                        value=self._item.severity or raaid_store.DEFAULT_SEVERITY[self._item.kind],
                        allow_blank=False,
                        id="raaid-edit-severity",
                    )
            yield Static("", id="raaid-form-message", markup=False)
            with Horizontal(id="raaid-form-buttons"):
                yield Button("Save", id="raaid-form-save", variant="success")
                yield Button("Cancel", id="raaid-form-cancel")

    def action_close(self) -> None:
        self.dismiss(None)

    def _save(self) -> None:
        store = self._store or raaid_store
        title = self.query_one("#raaid-edit-title", Input).value.strip()
        detail = self.query_one("#raaid-edit-detail", Input).value
        severity = (
            str(self.query_one("#raaid-edit-severity", Select).value)
            if raaid_store.SEVERITIES[self._item.kind]
            else None
        )
        try:
            updated = store.edit(
                self._root,
                self._item.id,
                title=title,
                detail=detail,
                severity=severity,
                by="you",
            )
        except ValueError as exc:
            self.query_one("#raaid-form-message", Static).update(str(exc))
            return
        self.dismiss(updated)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "raaid-form-cancel":
            self.dismiss(None)
        elif event.button.id == "raaid-form-save":
            self._save()


class CloseItemScreen(ModalScreen):
    """Form to close a RAAID item with an outcome and required reason."""

    DEFAULT_CSS = _FORM_CSS.format(name="CloseItemScreen")
    BINDINGS = [("escape", "close", "Back")]

    def __init__(self, root: Path | str, item: raaid_store.Item, *, store=None) -> None:
        super().__init__()
        self._root = Path(root)
        self._item = item
        self._store = store

    def compose(self) -> ComposeResult:
        outcomes = raaid_store.OUTCOMES[self._item.kind]
        with Vertical(id="raaid-form-box"):
            yield Label(f"Close {self._item.id}")
            with Horizontal(classes="raaid-row"):
                yield Label("Outcome")
                yield Select(
                    [(o, o) for o in outcomes],
                    value=outcomes[0],
                    allow_blank=False,
                    id="raaid-close-outcome",
                )
            with Horizontal(classes="raaid-row"):
                yield Label("Reason")
                yield Input("", id="raaid-close-reason", placeholder="Required")
            yield Static("", id="raaid-form-message", markup=False)
            with Horizontal(id="raaid-form-buttons"):
                yield Button("Close", id="raaid-form-save", variant="success")
                yield Button("Cancel", id="raaid-form-cancel")

    def action_close(self) -> None:
        self.dismiss(None)

    def _save(self) -> None:
        reason = self.query_one("#raaid-close-reason", Input).value.strip()
        if not reason:
            self.query_one("#raaid-form-message", Static).update("Reason is required")
            return
        outcome = str(self.query_one("#raaid-close-outcome", Select).value)
        store = self._store or raaid_store
        try:
            result = store.close(
                self._root,
                self._item.id,
                outcome=outcome,
                reason=reason,
                by="you",
            )
        except ValueError as exc:
            self.query_one("#raaid-form-message", Static).update(str(exc))
            return
        self.dismiss(result)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "raaid-form-cancel":
            self.dismiss(None)
        elif event.button.id == "raaid-form-save":
            self._save()


class FollowUpScreen(ModalScreen):
    """Prompt asking whether to raise a follow-up item after closing."""

    DEFAULT_CSS = _FORM_CSS.format(name="FollowUpScreen")
    BINDINGS = [("escape", "close", "Back")]

    def __init__(self, item: raaid_store.Item, follow_up_kind: Kind) -> None:
        super().__init__()
        self._item = item
        self._follow_up_kind = follow_up_kind

    def compose(self) -> ComposeResult:
        with Vertical(id="raaid-form-box"):
            yield Label(
                f"Raise a follow-up {self._follow_up_kind.value}?",
                id="raaid-followup-prompt",
            )
            with Horizontal(id="raaid-form-buttons"):
                yield Button("Yes", id="raaid-followup-yes", variant="success")
                yield Button("No", id="raaid-followup-no")

    def action_close(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "raaid-followup-yes":
            self.dismiss(True)
        elif event.button.id == "raaid-followup-no":
            self.dismiss(False)


class ReopenItemScreen(ModalScreen):
    """Form to reopen a closed RAAID item with a required reason."""

    DEFAULT_CSS = _FORM_CSS.format(name="ReopenItemScreen")
    BINDINGS = [("escape", "close", "Back")]

    def __init__(self, root: Path | str, item: raaid_store.Item, *, store=None) -> None:
        super().__init__()
        self._root = Path(root)
        self._item = item
        self._store = store

    def compose(self) -> ComposeResult:
        with Vertical(id="raaid-form-box"):
            yield Label(f"Reopen {self._item.id}")
            with Horizontal(classes="raaid-row"):
                yield Label("Reason")
                yield Input("", id="raaid-reopen-reason", placeholder="Required")
            yield Static("", id="raaid-form-message", markup=False)
            with Horizontal(id="raaid-form-buttons"):
                yield Button("Reopen", id="raaid-form-save", variant="success")
                yield Button("Cancel", id="raaid-form-cancel")

    def action_close(self) -> None:
        self.dismiss(None)

    def _save(self) -> None:
        reason = self.query_one("#raaid-reopen-reason", Input).value.strip()
        if not reason:
            self.query_one("#raaid-form-message", Static).update("Reason is required")
            return
        store = self._store or raaid_store
        try:
            updated = store.reopen(
                self._root,
                self._item.id,
                reason=reason,
                by="you",
            )
        except ValueError as exc:
            self.query_one("#raaid-form-message", Static).update(str(exc))
            return
        self.dismiss(updated)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "raaid-form-cancel":
            self.dismiss(None)
        elif event.button.id == "raaid-form-save":
            self._save()


_ISSUE_NUMBER = re.compile(r"^\s*\d+\.\s+")
_TASK_LINE = re.compile(r"^\s*[-*]\s+\[[ xX]\]\s+([A-Za-z0-9][A-Za-z0-9._-]*)")


def _plan_task_ids(active_plan: Path | None) -> list[str]:
    if active_plan is None:
        return []
    try:
        content = active_plan.read_text(encoding="utf-8")
    except OSError:
        return []
    try:
        from whyline_relay import plan as relay_plan

        return [t.task_id for t in relay_plan.parse(content)]
    except Exception:
        pass
    seen: set[str] = set()
    ids: list[str] = []
    for line in content.splitlines():
        match = _TASK_LINE.match(line)
        if match:
            tid = match.group(1)
            if tid not in seen:
                seen.add(tid)
                ids.append(tid)
    return ids


def _copy_text(item: raaid_store.Item) -> str:
    head = f"{item.id} · {item.title}"
    return f"{head}\n{item.detail}" if item.detail else head


class RaaidPanel(Vertical):
    """The RAAID tab panel: header, kind sub-tabs, filters, item table, and detail."""

    DEFAULT_CSS = """
    RaaidPanel { height: 1fr; }
    RaaidPanel #raaid-kinds { height: 3; }
    RaaidPanel #raaid-kinds Button { margin-right: 1; }
    RaaidPanel #raaid-filters { height: 3; }
    RaaidPanel #raaid-filters Button { margin-right: 1; }
    RaaidPanel #raaid-scope { width: 22; }
    RaaidPanel #raaid-rounds { height: auto; max-height: 14; border-bottom: solid $accent; padding: 0 1; display: none; }
    RaaidPanel #raaid-rounds-bar { height: 3; }
    RaaidPanel #raaid-rounds-bar Label { padding: 1 1 0 0; }
    RaaidPanel #raaid-rounds-task { width: 24; margin-right: 1; }
    RaaidPanel #raaid-rounds-bar Button { margin-right: 1; }
    RaaidPanel #raaid-rounds-text { height: 8; }
    RaaidPanel #raaid-empty { padding: 1 2; display: none; }
    RaaidPanel #raaid-table { height: 1fr; min-height: 5; }
    RaaidPanel #raaid-status { height: auto; padding: 0 1; }
    RaaidPanel #raaid-detail-box { height: 12; border-top: solid $accent; padding: 0 1; }
    RaaidPanel #raaid-detail-actions { height: 3; }
    RaaidPanel #raaid-detail-actions Button { margin-right: 1; }
    """

    def __init__(
        self,
        root: Path | str,
        *,
        collector: Callable[[Path], object] | None = None,
        open_file: Callable[[Path, int], None] | None = None,
        open_url: Callable[[str], object] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self._root = Path(root)
        self._collector = collector or raaid_collect.collect
        self._open_file_cb = open_file
        self._open_url_cb = open_url or webbrowser.open
        self._kind: Kind = Kind.RISK
        self._status_filter: str = "open"  # "open", "to_fix", "closed"
        self._scope: str = "all"  # "all", "plan", "feature"
        self._feature_slug: str | None = None  # a set picked in Docs; else the active plan's
        self._all_items: list[raaid_store.Item] = []
        self._visible_items: list[raaid_store.Item] = []
        self._selected_id: str | None = None
        self._last_mtime: int | None = None
        self._collecting: bool = False
        self._rounds_task: str | None = None
        self._rounds_text: str = ""
        self._updating_rounds_select: bool = False

    def compose(self) -> ComposeResult:
        yield RaaidHeader(self._root, id="raaid-header")
        with Horizontal(id="raaid-kinds"):
            for kind, label in _KIND_TABS:
                yield Button(
                    f"{label} 0",
                    id=f"raaid-kind-{kind.value}",
                    variant="success" if kind == self._kind else "default",
                )
        with Horizontal(id="raaid-filters"):
            yield Button("Open", id="raaid-status-open", variant="success")
            yield Button("To fix", id="raaid-status-to-fix")
            yield Button("Closed", id="raaid-status-closed")
            yield Select(
                [("This plan", "plan"), ("This feature", "feature"), ("All", "all")],
                value=self._scope,
                allow_blank=False,
                id="raaid-scope",
            )
            yield Button("Add", id="raaid-add", variant="primary")
        with Vertical(id="raaid-rounds"):
            with Horizontal(id="raaid-rounds-bar"):
                yield Label("Review rounds")
                yield Select([], allow_blank=True, id="raaid-rounds-task")
                yield Button("Copy all", id="raaid-rounds-copy-all")
                yield Button("Copy selected issue", id="raaid-rounds-copy-one")
            yield TextArea("", id="raaid-rounds-text", read_only=True, soft_wrap=True)
        yield Static(EMPTY_LOG_TEXT, id="raaid-empty", markup=False)
        yield DataTable(id="raaid-table", cursor_type="row")
        yield Static("", id="raaid-status", markup=False)
        with VerticalScroll(id="raaid-detail-box"):
            with Horizontal(id="raaid-detail-actions"):
                yield Button("Open source", id="raaid-open-source", disabled=True)
                yield Button("Edit", id="raaid-edit")
                yield Button("Close…", id="raaid-close")
                yield Button("Reopen", id="raaid-reopen")
                yield Button("Copy", id="raaid-copy")
                yield Button("Fix it", id="raaid-fix-it")
                yield Button("Don't fix", id="raaid-dont-fix")
                yield Button("To backlog", id="raaid-to-backlog")
            yield Static("", id="raaid-detail", markup=False)

    def on_mount(self) -> None:
        table = self.query_one("#raaid-table", DataTable)
        table.add_columns(*_COLUMNS)
        self.reload()
        self.start_collect()
        self.set_interval(1.0, self._check_mtime)

    def on_show(self) -> None:
        self.reload()
        self.start_collect()

    def _log_mtime(self) -> int | None:
        try:
            return raaid_store.log_path(self._root).stat().st_mtime_ns
        except OSError:
            return None

    def _check_mtime(self) -> None:
        current = self._log_mtime()
        if current != self._last_mtime:
            self.reload()

    def _set_collecting(self, active: bool) -> None:
        self._collecting = active
        try:
            self.query_one("#raaid-collecting", Static).update("Collecting…" if active else "")
        except Exception:
            pass

    def start_collect(self) -> None:
        if self._collecting:
            return
        self._set_collecting(True)
        self.run_worker(self._run_collect, thread=True, exclusive=False)

    def _run_collect(self) -> None:
        try:
            self._collector(self._root)
        except Exception:
            pass
        try:
            self.app.call_from_thread(self._finish_collect)
        except Exception:
            pass

    def _finish_collect(self) -> None:
        self._set_collecting(False)
        self.reload()

    def _sync_scope_control(self) -> Path | None:
        active = file_pane.active_plan_file(self._root)
        scope_select = self.query_one("#raaid-scope", Select)
        if active is None and not (self._scope == "feature" and self._feature_slug):
            if self._scope != "all":
                self._scope = "all"
            if scope_select.value != "all":
                scope_select.value = "all"
            scope_select.disabled = True
        else:
            scope_select.disabled = False
            if scope_select.value != self._scope:
                scope_select.value = self._scope
        return active

    def _items_in_scope(
        self, items: list[raaid_store.Item], active_plan: Path | None
    ) -> list[raaid_store.Item]:
        if self._scope == "feature" and self._feature_slug:
            return [item for item in items if item.set == self._feature_slug]
        if self._scope == "all" or active_plan is None:
            return list(items)
        active_rel = _norm_plan(self._root, active_plan)
        if self._scope == "plan":
            return [
                item
                for item in items
                if _norm_plan(self._root, item.source_plan) == active_rel
                or _norm_plan(self._root, item.fix_plan) == active_rel
            ]
        if self._scope == "feature":
            slug = _feature_slug_for_plan(self._root, active_plan)
            if not slug:
                return []
            return [item for item in items if item.set == slug]
        return list(items)

    def _matches_status(self, item: raaid_store.Item) -> bool:
        if self._status_filter == "open":
            return item.status == "open"
        if self._status_filter == "to_fix":
            return item.status != "closed" and item.fix_status in _TO_FIX_STATUSES
        if self._status_filter == "closed":
            return item.status == "closed"
        return True

    def reload(self) -> None:
        self._last_mtime = self._log_mtime()
        self._all_items = raaid_store.load(self._root)
        active_plan = self._sync_scope_control()
        scoped = self._items_in_scope(self._all_items, active_plan)

        # Update sub-tab open counts
        for kind, label in _KIND_TABS:
            count = sum(1 for item in scoped if item.kind == kind and item.status == "open")
            btn = self.query_one(f"#raaid-kind-{kind.value}", Button)
            btn.label = f"{label} {count}"
            btn.variant = "success" if kind == self._kind else "default"

        # Update status switch button variants
        for key, btn_id in (
            ("open", "#raaid-status-open"),
            ("to_fix", "#raaid-status-to-fix"),
            ("closed", "#raaid-status-closed"),
        ):
            self.query_one(btn_id, Button).variant = (
                "success" if self._status_filter == key else "default"
            )

        self._sync_rounds(active_plan)

        empty_widget = self.query_one("#raaid-empty", Static)
        table = self.query_one("#raaid-table", DataTable)
        detail_box = self.query_one("#raaid-detail-box", VerticalScroll)

        if not self._all_items:
            empty_widget.display = True
            table.display = False
            detail_box.display = False
            self._visible_items = []
            self._selected_id = None
            return

        empty_widget.display = False
        table.display = True
        detail_box.display = True

        # Filter by kind and status, newest first
        filtered = [
            item for item in scoped if item.kind == self._kind and self._matches_status(item)
        ]
        # Reverse first so ties preserve newest-appended first, then stable sort by raised_at desc
        filtered = sorted(
            reversed(filtered),
            key=lambda item: item.raised_at or "",
            reverse=True,
        )
        self._visible_items = filtered

        table.clear()
        for item in filtered:
            stem = _plan_stem(item.fix_plan)
            pstatus = planstatus.status(self._root, stem) if stem else ""
            table.add_row(
                item.id,
                item.severity or "",
                raaid_store.display_status(item),
                item.title,
                raaid_store.source_label(item.source),
                item.raised_by,
                _opened_date(item.raised_at),
                stem,
                pstatus,
                key=item.id,
            )

        if not filtered:
            self._selected_id = None
            self._render_detail(None)
            return

        selected = next((i for i in filtered if i.id == self._selected_id), filtered[0])
        self._selected_id = selected.id
        self._render_detail(selected)

    def _selected_item(self) -> raaid_store.Item | None:
        if not self._selected_id:
            return None
        return next((i for i in self._visible_items if i.id == self._selected_id), None)

    def _set_status(self, text: str) -> None:
        self.query_one("#raaid-status", Static).update(text)

    def _current_task(self) -> str | None:
        try:
            return relay_ops.current_task(self._root)
        except Exception:
            return None

    def show_feature(self, slug: str | None = None) -> None:
        """Show one document set's items: `slug`, or the active plan's set."""
        self._scope = "feature"
        self._feature_slug = slug or None
        if self.is_mounted:
            self.reload()

    def show_issues(self, task: str | None = None) -> None:
        self._kind = Kind.ISSUE
        self._scope = "plan"
        if task:
            self._rounds_task = task
        if self.is_mounted:
            self.reload()

    def _sync_rounds(self, active_plan: Path | None) -> None:
        show = self._kind == Kind.ISSUE and self._scope == "plan"
        rounds_box = self.query_one("#raaid-rounds", Vertical)
        rounds_box.display = show
        if not show:
            return

        tasks = _plan_task_ids(active_plan)
        current = self._current_task()
        if current and current not in tasks:
            tasks.append(current)
        if self._rounds_task and self._rounds_task not in tasks:
            tasks.append(self._rounds_task)

        if self._rounds_task in tasks:
            chosen = self._rounds_task
        elif current in tasks:
            chosen = current
        elif tasks:
            chosen = tasks[0]
        else:
            chosen = None
        self._rounds_task = chosen

        sel = self.query_one("#raaid-rounds-task", Select)
        self._updating_rounds_select = True
        try:
            sel.set_options([(t, t) for t in tasks])
            sel.value = chosen if chosen is not None else Select.BLANK
        finally:
            self._updating_rounds_select = False

        self._render_rounds_text()

    def _render_rounds_text(self) -> None:
        from whyline.console import relay_screens

        if self._rounds_task:
            try:
                rounds = relay_ops.task_rounds(self._root, self._rounds_task)
            except Exception:
                rounds = []
        else:
            rounds = []
        self._rounds_text = relay_screens.issues_text(rounds)
        self.query_one("#raaid-rounds-text", TextArea).load_text(self._rounds_text)

    def _copy_rounds_all(self) -> None:
        self.app.copy_to_clipboard(self._rounds_text)
        self._set_status("Issues copied to clipboard.")

    def _copy_rounds_selected(self) -> None:
        area = self.query_one("#raaid-rounds-text", TextArea)
        row = area.cursor_location[0]
        line = _ISSUE_NUMBER.sub("", area.document.get_line(row)).strip()
        if line:
            self.app.copy_to_clipboard(line)
            self._set_status("Copied 1 line to clipboard.")

    def _render_detail(self, item: raaid_store.Item | None) -> None:
        detail_widget = self.query_one("#raaid-detail", Static)
        open_btn = self.query_one("#raaid-open-source", Button)
        edit_btn = self.query_one("#raaid-edit", Button)
        close_btn = self.query_one("#raaid-close", Button)
        reopen_btn = self.query_one("#raaid-reopen", Button)
        copy_btn = self.query_one("#raaid-copy", Button)
        fix_btn = self.query_one("#raaid-fix-it", Button)
        dont_fix_btn = self.query_one("#raaid-dont-fix", Button)
        to_backlog_btn = self.query_one("#raaid-to-backlog", Button)

        if item is None:
            detail_widget.update("")
            open_btn.disabled = True
            for btn in (edit_btn, close_btn, reopen_btn, copy_btn, fix_btn, dont_fix_btn, to_backlog_btn):
                btn.display = False
            return

        source = item.source or {}
        has_source = bool(source.get("url") or source.get("path"))
        open_btn.disabled = not has_source

        edit_btn.display = True
        copy_btn.display = True
        close_btn.display = item.status == "open"
        reopen_btn.display = item.status == "closed"
        fix_btn.display = (
            item.status == "open"
            and item.kind in (Kind.ISSUE, Kind.ACTION)
            and item.fix_status in ("none", "fix_failed")
        )
        dont_fix_btn.display = item.status == "open" and item.fix_status == "to_fix"
        to_backlog_btn.display = item.kind == Kind.ACTION

        lines = [
            f"Title: {item.title}",
        ]
        if item.detail:
            lines.append(f"Detail: {item.detail}")
        if item.severity:
            lines.append(f"Severity: {item.severity}")
        lines.append(f"Source: {_format_source(source)}")
        lines.append(f"Raised: {item.raised_by} ({item.raised_at})" if item.raised_at else f"Raised: {item.raised_by}")
        if item.ticked_by or item.ticked_at:
            ticked = f"{item.ticked_by or ''} ({item.ticked_at})" if item.ticked_at else (item.ticked_by or "")
            lines.append(f"Ticked: {ticked.strip()}")
        if item.fix_reason:
            lines.append(f"Fix reason: {item.fix_reason}")
        lines.append("History:")
        lines.append(_format_history(item.history))
        detail_widget.update("\n".join(lines))

    def open_selected_source(self) -> bool:
        item = self._selected_item()
        if item is None:
            return False
        source = item.source or {}
        url = source.get("url")
        if url:
            self._open_url_cb(str(url))
            return True
        path_str = source.get("path")
        if path_str:
            target = Path(path_str)
            if not target.is_absolute():
                target = self._root / target
            line = int(source.get("line") or 1)
            if self._open_file_cb is not None:
                self._open_file_cb(target, line)
                return True
            opener = getattr(self.app, "action_open_chat_file", None)
            if opener is not None:
                opener(str(target), line)
                return True
        return False

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id != "raaid-table":
            return
        if event.row_key is None:
            return
        self._selected_id = str(event.row_key.value)
        self._render_detail(self._selected_item())

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id != "raaid-table":
            return
        if event.row_key is None:
            return
        self._selected_id = str(event.row_key.value)
        self._render_detail(self._selected_item())

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "raaid-rounds-task":
            if self._updating_rounds_select:
                return
            val = str(event.value) if event.value not in (None, Select.BLANK) else None
            if val != self._rounds_task:
                self._rounds_task = val
                self._render_rounds_text()
            return
        if event.select.id != "raaid-scope":
            return
        value = str(event.value) if event.value is not None else "all"
        if value != self._scope:
            self._scope = value
            self._feature_slug = None
            self.reload()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid.startswith("raaid-kind-"):
            kind_val = bid.removeprefix("raaid-kind-")
            self._kind = Kind(kind_val)
            self.reload()
            event.stop()
        elif bid == "raaid-status-open":
            self._status_filter = "open"
            self.reload()
            event.stop()
        elif bid == "raaid-status-to-fix":
            self._status_filter = "to_fix"
            self.reload()
            event.stop()
        elif bid == "raaid-status-closed":
            self._status_filter = "closed"
            self.reload()
            event.stop()
        elif bid == "raaid-open-source":
            self.open_selected_source()
            event.stop()
        elif bid == "raaid-add":
            self._open_add()
            event.stop()
        elif bid == "raaid-edit":
            self._open_edit()
            event.stop()
        elif bid == "raaid-close":
            self._open_close()
            event.stop()
        elif bid == "raaid-reopen":
            self._open_reopen()
            event.stop()
        elif bid == "raaid-copy":
            self._copy_selected()
            event.stop()
        elif bid == "raaid-fix-it":
            self._tick_selected()
            event.stop()
        elif bid == "raaid-dont-fix":
            self._untick_selected()
            event.stop()
        elif bid == "raaid-to-backlog":
            self._to_backlog()
            event.stop()
        elif bid == "raaid-rounds-copy-all":
            self._copy_rounds_all()
            event.stop()
        elif bid == "raaid-rounds-copy-one":
            self._copy_rounds_selected()
            event.stop()

    def _to_backlog(self) -> None:
        item = self._selected_item()
        if item is None or item.kind != Kind.ACTION:
            return
        from whyline.sdlc import backlog, workspace

        if not hasattr(backlog, "from_raaid"):
            self._set_status("Backlog RAAID import is not available.")
            return
        try:
            docs = workspace.docs_root(self._root)
        except Exception:
            docs = self._root
        try:
            row = backlog.from_raaid(docs, item)
        except Exception as exc:
            self._set_status(str(exc) or "Could not add to backlog.")
            return
        self._set_status(f"Added {row.id} to backlog.")

    def _open_add(
        self,
        *,
        kind: Kind | None = None,
        title: str = "",
        detail: str = "",
    ) -> None:
        screen = AddItemScreen(
            self._root,
            kind=kind or self._kind,
            title=title,
            detail=detail,
            task=self._current_task(),
        )
        self.app.push_screen(screen, lambda res: self.reload() if res is not None else None)

    def _open_edit(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        self.app.push_screen(
            EditItemScreen(self._root, item),
            lambda res: self.reload() if res is not None else None,
        )

    def _open_close(self) -> None:
        item = self._selected_item()
        if item is None:
            return

        def _after_close(result) -> None:
            if result is None:
                return
            self.reload()
            follow_up = getattr(result, "follow_up_kind", None)
            if follow_up is not None:
                def _after_followup(accepted: bool) -> None:
                    if accepted:
                        self._open_add(
                            kind=follow_up,
                            title=f"Follow-up to {item.id}: {item.title}",
                        )

                self.app.push_screen(FollowUpScreen(item, follow_up), _after_followup)

        self.app.push_screen(CloseItemScreen(self._root, item), _after_close)

    def _open_reopen(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        self.app.push_screen(
            ReopenItemScreen(self._root, item),
            lambda res: self.reload() if res is not None else None,
        )

    def _copy_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        self.app.copy_to_clipboard(_copy_text(item))
        self._set_status(f"Copied {item.id}")

    def _tick_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        try:
            raaid_store.tick(self._root, item.id, by="you")
        except ValueError as exc:
            self._set_status(str(exc))
            return
        self._set_status("")
        self.reload()

    def _untick_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        try:
            raaid_store.untick(self._root, item.id, by="you")
        except ValueError as exc:
            self._set_status(str(exc))
            return
        self._set_status("")
        self.reload()


__all__ = [
    "AddItemScreen",
    "CloseItemScreen",
    "EMPTY_LOG_TEXT",
    "EditItemScreen",
    "FixingScreen",
    "FollowUpScreen",
    "RaaidHeader",
    "RaaidPanel",
    "ReopenItemScreen",
    "SourcesScreen",
    "fix_line",
]
