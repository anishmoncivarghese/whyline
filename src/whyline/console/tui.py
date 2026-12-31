"""whyline console's mouse-enabled TUI, built on Textual.

Import-guarded exactly like editor.py guards prompt_toolkit, so the rest
of the console package stays importable and testable without the [ui]
extra installed. Reuses ConsoleSession/SessionEvent/adapters.py and
repl.py's dispatch() completely unchanged -- this module is a rendering
layer, not a second implementation of the console's logic.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

_RAAID_KIND_ORDER = (
    ("risk", "risk", "risks"),
    ("assumption", "assumption", "assumptions"),
    ("action", "action", "actions"),
    ("issue", "issue", "issues"),
    ("dependency", "dependency", "dependencies"),
)


def _format_raaid_added(added: dict) -> str:
    """Format `RAAID: 2 added (1 risk, 1 action)`; empty when nothing was added."""
    counts: dict[str, int] = {}
    for key, value in (added or {}).items():
        name = key.value if hasattr(key, "value") else str(key)
        n = int(value or 0)
        if n > 0:
            counts[name] = counts.get(name, 0) + n
    total = sum(counts.values())
    if total <= 0:
        return ""
    parts = []
    for key, singular, plural in _RAAID_KIND_ORDER:
        n = counts.get(key, 0)
        if n > 0:
            parts.append(f"{n} {singular if n == 1 else plural}")
    return f"RAAID: {total} added ({', '.join(parts)})"

try:
    from textual import events
    from textual.app import App, ComposeResult
    from textual.containers import Horizontal, Vertical, VerticalScroll
    from textual.css.query import NoMatches
    from textual.message import Message
    from textual.screen import ModalScreen, Screen
    from rich.text import Text
    from textual.widgets import (
        Button, Checkbox, DirectoryTree, Footer, Header, Input, Label, RichLog,
        Select, Static, TextArea,
    )
    from textual.widgets._select import SelectOverlay
    from whyline.console.pr_panel import PullRequestPanel

    TUI_AVAILABLE = True
except ImportError:
    App = ModalScreen = Screen = Input = Message = TextArea = object  # placeholder bases so the classes can still be defined
    NoMatches = LookupError
    ComposeResult = None
    Horizontal = Vertical = VerticalScroll = None
    Button = Checkbox = DirectoryTree = Footer = Header = Label = RichLog = Select = None
    Static = Text = None
    events = None
    TUI_AVAILABLE = False

from whyline import paths
from whyline.console import (
    adapters,
    attachments as att,
    awake,
    crashlog,
    file_follow,
    mac_input,
    plan_job,
    relay_ops,
    repo_setup,
    update,
)
from whyline.console.file_pane import RepoTree, active_plan_file
from whyline.console.attachments_ui import (
    AttachMenuScreen,
    AttachmentTray,
    AttachmentsField,
    needs_warning,
    status_text,
)
from whyline.console.relay_process import RelayProcess
from whyline.console.repl import (
    BRAINSTORM_AGENTS,
    NO_SUBSCRIPTIONS,
    RESET_BUSY_TEXT,
    _HOME_REFUSAL,
    _RELAY_MISSING,
    _UNSET,
    _accepts_kwarg,
    _agents_command as agents_command_event,
    _is_home,
    _run_login,
    after_login,
    backup_chain_sentence,
    busy_label,
    clear_chat_override,
    dispatch,
    handle_slash_command,
    home_repo_warning,
    login_argv,
    NO_RELEASE_PAUSE,
    provider_enabled,
    strip_relay_prefix,
    named_row,
    repo_switch_warning,
    reset_failover_text,
    run_result_text,
    switch_repo,
    unknown_command_text,
)
from whyline.console.session import ConsoleSession, SessionEvent

ROUND_CAP_HINT = f"Raise the cap with Add {relay_ops.ADD_ROUNDS} rounds, or set it in Set up."
_PREFIX = {"error": "⚠ ", "pause": "⏸ ", "input": "› "}

_MODES = ("chat", "relay", "agents", "assistant", "workflows", "research")
# Agents widgets arrive with the Agents plan. Until then these ids match nothing.
_MODE_BUTTONS = {
    "chat": ("model", "brainstorm", "history"),
    "relay": ("relay-run", "relay-plan", "relay-setup", "relay-resume", "relay-issues", "relay-check",
              "relay-release", "relay-rehearse", "relay-queue", "relay-docs"),
    "agents": (
        "agents-new",
        "agents-list",
        "agents-runs",
        "agents-scheduler",
        "agents-jobs",
        "agents-tools",
    ),
    "assistant": ("assistant-inbox", "assistant-ideas", "assistant-open", "assistant-check"),
    "workflows": ("workflows-library", "workflows-new", "workflows-runs"),
    "research": ("research-open", "research-setup"),
}
_PAUSE_FLAG_SECONDS = 10
_PAUSE_BUTTONS = ("pause", "pausing", "pause-now", "pause-cancel")
_SHARED_BUTTONS = ("see-files", "awake", "stop", "help", "copy", "settings")
# Files shows the plan and the files an agent is changing; Agents and
# Assistant work on no checkout, so it has nothing to show there.
_HIDDEN_SHARED = {
    "agents": {"see-files"}, "assistant": {"see-files"}, "workflows": {"see-files"},
    "research": {"see-files"},
}
_AWAKE_ON_TEXT = (
    "The Mac stays awake until you turn this off, even after the console closes. "
    "Closing the lid still sleeps it unless it is plugged into a display."
)
_SLASH_HINT = "/status /timeline /note /decisions /handoff /model /timeout /repo /help"

# Brainstorming makes one full agent turn per selected model and phase. Keep
# the bound explicit in the UI so a single stalled provider cannot hold the
# whole console indefinitely.
BRAINSTORM_TIMEOUT_OPTIONS = (15, 30, 45, 60)

# Native clipboard commands, tried in order. OSC 52 (what Textual's
# copy_to_clipboard sends) is ignored by several terminals -- macOS Terminal
# among them, and iTerm2 unless enabled -- so it said "copied" while nothing
# reached the clipboard.
_CLIPBOARD_COMMANDS = (
    ["pbcopy"],
    ["wl-copy"],
    ["xclip", "-selection", "clipboard"],
    ["xsel", "--clipboard", "--input"],
    ["clip"],
)


def _system_copy(text: str) -> bool:
    """Put `text` on the system clipboard with the platform's own command;
    False when none is available or it failed."""
    for argv in _CLIPBOARD_COMMANDS:
        if shutil.which(argv[0]) is None:
            continue
        try:
            result = subprocess.run(argv, input=text, text=True, capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            return True
    return False
_SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def _short_path(path: Path) -> str:
    """`~/proj` when `path` is under the home directory, else a posix path."""
    try:
        resolved = Path(path).expanduser().resolve()
    except OSError:
        resolved = Path(path)
    try:
        home = Path.home().resolve()
    except OSError:
        return resolved.as_posix()
    shown = resolved.as_posix()
    home_s = home.as_posix()
    if shown == home_s:
        return "~"
    prefix = home_s + "/"
    if shown.startswith(prefix):
        return "~/" + shown[len(prefix):]
    return shown


# The dropdown is narrow; /model keeps the full wording.
_CB_SHORT_LABELS = {"installed (login not checked)": "login unchecked"}
# Action row on the agent menu once Backup has left the row.
_CB_BACKUP_MENU = "backup-menu"
_CB_TIMEOUT_OPTIONS: list[tuple[str, int | str]] = [
    ("5m", 300),
    ("15m", 900),
    ("30m", 1800),
    ("45m", 2700),
    ("60m", 3600),
    ("none", "none"),
]


def _cb_options(status: dict) -> list[tuple[str, str]]:
    """Enabled providers only: available first, then unusable ones with `!`."""
    available: list[tuple[str, str]] = []
    unavailable: list[tuple[str, str]] = []
    for agent, info in status.items():
        if not isinstance(info, dict):
            info = {}
        if not provider_enabled(info):
            continue
        detail = info.get("label", "")
        label = f"{agent} · {_CB_SHORT_LABELS.get(detail, detail)}"
        if info.get("available"):
            available.append((label, agent))
        else:
            unavailable.append((label, f"!{agent}"))
    return available + unavailable


def _cb_select_options(status: dict) -> list[tuple[str, str]]:
    """Options for the agent Select; never a silent Claude fallback."""
    return _cb_options(status) or [("No subscriptions", "")]


def _cb_status_key(status: dict) -> tuple[tuple[str, bool, bool, str], ...]:
    """Enablement, availability and labels. The saved agent, model and repo are separate."""
    key = []
    for agent, info in status.items():
        if not isinstance(info, dict):
            info = {}
        key.append((
            str(agent),
            provider_enabled(info),
            bool(info.get("available")),
            str(info.get("label") or ""),
        ))
    return tuple(key)


def _cb_match_option(current: object, options: list[tuple[str, str]]) -> str:
    """The same agent in `options`, keeping or dropping the unavailable `!`."""
    values = [value for _label, value in options]
    if not values:
        return ""
    if isinstance(current, str) and current != _CB_BACKUP_MENU:
        name = current[1:] if current.startswith("!") else current
        for candidate in (name, f"!{name}"):
            if candidate in values:
                return candidate
    return options[0][1]


def _cb_agent_name(value: object) -> str:
    """The agent id, without the unavailable `!` marker."""
    if isinstance(value, str) and value.startswith("!"):
        return value[1:]
    return str(value)


_CB_OTHER = "\x00other"
_CB_UNSAVED = "not saved yet"


def _model_rejected(value: str) -> bool:
    """A custom model id with a space or a quote is refused on Save.

    An empty value is "default", which clears the agent's model.
    """
    return any(ch.isspace() or ch in "\"'" for ch in value)


def _cb_dedupe(names) -> tuple[str, ...]:
    """First occurrence of each non-empty name, in order."""
    seen: set[str] = set()
    out: list[str] = []
    for name in names:
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return tuple(out)


class _OtherModelInput(Input):
    """The custom model id box beside the model dropdown; Esc backs out."""

    BINDINGS = [("escape", "cancel_other", "Back")]

    def action_cancel_other(self) -> None:
        self.app._cb_cancel_other()


# The Resume button's label while the relay waits on a release task.
MARK_RELEASED = "Mark released…"


class ConfirmScreen(ModalScreen):
    """A yes/no dialog; dismisses with True only for the confirm button."""

    DEFAULT_CSS = """
    ConfirmScreen { align: center middle; }
    ConfirmScreen > Vertical {
        width: 70; height: auto; padding: 1 2;
        border: thick $warning; background: $surface;
    }
    ConfirmScreen Label { width: 100%; }
    ConfirmScreen Horizontal { height: auto; margin-top: 1; }
    ConfirmScreen Button { margin-right: 2; }
    """

    def __init__(self, message: str, confirm_label: str, cancel_label: str = "Cancel") -> None:
        super().__init__()
        self._message = message
        self._confirm_label = confirm_label
        self._cancel_label = cancel_label

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label(self._message),
            Horizontal(
                Button(self._confirm_label, id="confirm", variant="warning"),
                Button(self._cancel_label, id="cancel"),
            ),
        )

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        event.stop()
        self.dismiss(event.button.id == "confirm")


class FreshStartScreen(ModalScreen):
    """Shown when `gitflow.before_start` returns `behind_dirty` or `diverged`."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    FreshStartScreen { align: center middle; }
    FreshStartScreen > Vertical {
        width: 76; height: auto; padding: 1 2;
        border: thick $warning; background: $surface;
    }
    FreshStartScreen Label { width: 100%; }
    FreshStartScreen Horizontal { height: auto; margin-top: 1; }
    FreshStartScreen Button { margin-right: 2; }
    """

    def __init__(self, fresh) -> None:
        super().__init__()
        self._fresh = fresh

    def compose(self) -> ComposeResult:
        buttons = []
        if self._fresh.state == "diverged":
            buttons.append(Button("Push them first", id="fresh-push", variant="primary"))
        buttons.append(Button("Start anyway", id="fresh-anyway", variant="warning"))
        buttons.append(Button("Cancel", id="fresh-cancel"))
        yield Vertical(
            Label(self._fresh.detail or f"Checkout is {self._fresh.state}."),
            Horizontal(*buttons),
        )

    def action_cancel(self) -> None:
        self.dismiss("cancel")

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        event.stop()
        mapping = {
            "fresh-push": "push",
            "fresh-anyway": "anyway",
            "fresh-cancel": "cancel",
        }
        self.dismiss(mapping.get(event.button.id, "cancel"))


class ReleaseTaskScreen(ConfirmScreen):
    """The "Release done…" popup: "run" starts the release here, "done" and
    "skip" answer the paused release task, None cancels."""

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label(self._message),
            Horizontal(
                Button("Run Release", id="run-release", variant="primary"),
                Button(self._confirm_label, id="confirm", variant="warning"),
                Button("Skip", id="skip"),
                Button(self._cancel_label, id="cancel"),
            ),
        )

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        event.stop()
        self.dismiss({"run-release": "run", "confirm": "done", "skip": "skip"}.get(event.button.id))


class RoundCapScreen(ModalScreen):
    """Sets the round cap; dismisses with ("resume" | "save", value) or None."""

    DEFAULT_CSS = """
    RoundCapScreen { align: center middle; }
    RoundCapScreen > Vertical {
        width: 70; height: auto; padding: 1 2;
        border: thick $warning; background: $surface;
    }
    RoundCapScreen Label { width: 100%; }
    RoundCapScreen Horizontal { height: auto; margin-top: 1; }
    RoundCapScreen Button { margin-right: 2; }
    """

    def __init__(self, current: int) -> None:
        super().__init__()
        self._current = current

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label(f"Round cap is {self._current}. New cap (1 to 99):"),
            Input(value=str(self._current), type="integer", max_length=2, id="round-cap-value"),
            Horizontal(
                Button("Save and resume", id="round-cap-resume", variant="success"),
                Button("Save only", id="round-cap-save", variant="primary"),
                Button("Cancel", id="round-cap-cancel"),
            ),
        )

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        event.stop()
        action = {"round-cap-resume": "resume", "round-cap-save": "save"}.get(event.button.id or "")
        if action is None:
            self.dismiss(None)
            return
        self.dismiss((action, self.query_one("#round-cap-value", Input).value))


class QuitRelayScreen(ModalScreen):
    """Asked on quit while the relay is running: leave it running, stop it
    after the current agent, or stay."""

    DEFAULT_CSS = """
    QuitRelayScreen { align: center middle; }
    QuitRelayScreen > Vertical {
        width: 70; height: auto; padding: 1 2; border: thick $warning; background: $surface;
    }
    QuitRelayScreen Horizontal { height: auto; margin-top: 1; }
    QuitRelayScreen Button { margin-right: 2; }
    """

    def __init__(self, label: str, awake_on: bool = False) -> None:
        super().__init__()
        self._label = label
        self._awake_on = awake_on
        self.keep_awake = True

    def compose(self) -> ComposeResult:
        rows = [
            Label(f"The relay is still working ({self._label}). Leave it running?"),
            Horizontal(
                Button("Pause safely and quit", id="quit-pause", variant="primary"),
                Button("Leave it running", id="quit-leave"),
                Button("Stop it, then quit", id="quit-stop", variant="warning"),
                Button("Cancel", id="quit-cancel"),
            ),
        ]
        if self._awake_on:
            # A choice, not an exit: the row above still decides when to quit.
            rows += [
                Label("Keep the Mac awake?"),
                Horizontal(
                    Button("Keep awake", id="quit-keep-awake", variant="primary"),
                    Button("Let it sleep", id="quit-let-sleep"),
                ),
            ]
        yield Vertical(*rows)

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        event.stop()
        if event.button.id in ("quit-keep-awake", "quit-let-sleep"):
            self.keep_awake = event.button.id == "quit-keep-awake"
            self.query_one("#quit-keep-awake", Button).variant = "primary" if self.keep_awake else "default"
            self.query_one("#quit-let-sleep", Button).variant = "default" if self.keep_awake else "primary"
            return
        choices = {"quit-pause": "pause", "quit-leave": "leave", "quit-stop": "stop"}
        self.dismiss(choices.get(event.button.id))


_COPY_VIEW_MAX_LINES = 5000
_COPY_VIEW_LEFT_OUT = "(earlier lines left out; Copy all copies everything)"
_COPY_LAST_FALLBACK_LINES = 200


def _transcript_text(events) -> str:
    return "\n".join(f"{_PREFIX.get(e.kind, '')}{e.text}" for e in events)


def _last_block_text(events) -> str:
    """The events after the last `input` event; the last 200 lines when
    the transcript has no `input` event."""
    events = list(events)
    for index in range(len(events) - 1, -1, -1):
        if events[index].kind == "input":
            return _transcript_text(events[index + 1:])
    return "\n".join(_transcript_text(events).split("\n")[-_COPY_LAST_FALLBACK_LINES:])


class _CopyArea(TextArea):
    """TextArea whose copy keys go to the CopyScreen, not its own copy action
    (which would copy straight to the clipboard and leave the view open)."""

    BINDINGS = [
        ("ctrl+c", "screen.copy_selection", "Copy selection"),
        ("super+c", "screen.copy_selection", "Copy selection"),
    ]


class CopyScreen(ModalScreen):
    """A selectable, read-only snapshot of the transcript with copy buttons.
    Dismisses with (text, done_message) to copy, or None."""

    DEFAULT_CSS = """
    CopyScreen { align: center middle; }
    CopyScreen > Vertical {
        width: 90%; height: 90%; padding: 1 2; border: thick $primary; background: $surface;
    }
    CopyScreen TextArea { height: 1fr; }
    CopyScreen Horizontal { height: auto; margin-top: 1; }
    CopyScreen Button { margin-right: 2; }
    """

    BINDINGS = [
        ("escape", "close", "Close"),
        ("ctrl+c", "copy_selection", "Copy selection"),
        ("super+c", "copy_selection", "Copy selection"),
    ]

    def __init__(self, events, crash: tuple[str, str] | None = None) -> None:
        super().__init__()
        self._events = list(events)  # a snapshot: later lines do not move the view
        self._full = _transcript_text(self._events)
        self._crash = crash

    def _shown_text(self) -> str:
        lines = self._full.split("\n")
        if len(lines) <= _COPY_VIEW_MAX_LINES:
            return self._full
        return "\n".join([_COPY_VIEW_LEFT_OUT, *lines[-_COPY_VIEW_MAX_LINES:]])

    def compose(self) -> ComposeResult:
        buttons = [
            Button("Copy selection", id="copy-selection", variant="primary", disabled=True),
            Button("Copy all", id="copy-all"),
            Button("Copy last block", id="copy-last"),
        ]
        if self._crash:
            buttons.append(Button("Copy crash log", id="copy-crash"))
        buttons.append(Button("Close", id="copy-close"))
        yield Vertical(
            Label("Select text with the mouse or Shift+arrows, then Copy selection."),
            _CopyArea(self._shown_text(), id="copy-text", read_only=True, soft_wrap=True),
            Horizontal(*buttons),
        )

    def on_mount(self) -> None:
        area = self.query_one("#copy-text", TextArea)
        area.move_cursor(area.document.end)
        area.focus()

    def on_text_area_selection_changed(self, event) -> None:
        self.query_one("#copy-selection", Button).disabled = not event.text_area.selected_text

    def _finish(self, text: str, done: str) -> None:
        self.dismiss((text, done))

    def _copy_selected(self) -> None:
        selected = self.query_one("#copy-text", TextArea).selected_text
        if selected:
            self._finish(selected, f"Copied {len(selected.splitlines())} lines to clipboard.")

    def action_copy_selection(self) -> None:
        self._copy_selected()

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        event.stop()
        button = event.button.id
        if button == "copy-selection":
            self._copy_selected()
        elif button == "copy-all":
            self._finish(self._full, "Transcript copied to clipboard.")
        elif button == "copy-last":
            text = _last_block_text(self._events)
            self._finish(text, f"Copied {len(text.splitlines())} lines to clipboard.")
        elif button == "copy-crash" and self._crash:
            header, body = self._crash
            text = header if not body else f"{header}\n{body}"
            self._finish(text, "Crash log copied to clipboard.")
        else:
            self.dismiss(None)


class QuitAwakeScreen(ModalScreen):
    """Asked on quit while Awake is on and no relay is running."""

    DEFAULT_CSS = """
    QuitAwakeScreen { align: center middle; }
    QuitAwakeScreen > Vertical {
        width: 70; height: auto; padding: 1 2; border: thick $warning; background: $surface;
    }
    QuitAwakeScreen Horizontal { height: auto; margin-top: 1; }
    QuitAwakeScreen Button { margin-right: 2; }
    """

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label("Keep the Mac awake?"),
            Horizontal(
                Button("Keep awake", id="quit-keep-awake", variant="primary"),
                Button("Let it sleep", id="quit-let-sleep"),
                Button("Cancel", id="quit-cancel"),
            ),
        )

    def on_mount(self) -> None:
        self.query_one("#quit-keep-awake", Button).focus()

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        event.stop()
        choices = {"quit-keep-awake": "keep", "quit-let-sleep": "sleep"}
        self.dismiss(choices.get(event.button.id))


_TEST_PLANNER_TIP = "Tip: a different agent from the Drafter catches more."


class _BrainstormChoice(dict):
    """Brainstorm form dict with `.test_planner` attribute so `**choice` unpacks
    only the kwargs `adapters.run_brainstorm` accepts."""

    test_planner: str = ""


_WRITE_UP_NOTE = (
    "The test plan and test cases are written when you make a plan from this "
    "brainstorm (Relay → Plan)."
)


def brainstorm_field_widgets(
    status: dict,
    default_final: str,
    root: Path | None = None,
    session: str | None = None,
    *,
    with_test_planner: bool,
    keep_disabled_ids: bool = True,
) -> list:
    """Topic, models, passes, final writer, timeout, and attachments -- shared by the
    Brainstorm popup and the Plan popup's brainstorm source.

    Disabled providers are not shown. `keep_disabled_ids` (the default) still
    mounts hidden, unchecked boxes so Plan's existing per-id `#bs-*` queries
    resolve without this task editing relay_screens.py. BrainstormScreen
    passes False and omits those ids entirely.
    """
    enabled = [
        agent for agent in BRAINSTORM_AGENTS if provider_enabled(status.get(agent))
    ]
    boxes = []
    if not enabled:
        boxes.append(Static(NO_SUBSCRIPTIONS, id="bs-empty", markup=False))
    for agent in BRAINSTORM_AGENTS:
        info = status.get(agent) or {}
        if provider_enabled(info):
            boxes.append(
                Checkbox(
                    f"{agent:<12} {info.get('label', '')}",
                    value=bool(info.get("available")),
                    disabled=not info.get("available"),
                    id=f"bs-{agent}",
                )
            )
            continue
        if keep_disabled_ids:
            box = Checkbox(
                f"{agent:<12} {info.get('label', '')}",
                value=False,
                disabled=True,
                id=f"bs-{agent}",
            )
            box.display = False
            boxes.append(box)
    default_test = ""
    if root is not None:
        try:
            planner_cfg = relay_ops.planner_agents(root)
            if len(planner_cfg) >= 3 and planner_cfg[2]:
                default_test = str(planner_cfg[2])
        except Exception:
            default_test = ""
    test_options: list[tuple[str, str]] = [("None", ""), *((a, a) for a in enabled)]
    final_value = default_final if default_final in enabled else (enabled[0] if enabled else "")
    fields = [
        Input(placeholder="Topic, e.g. how the relay should handle a failed Codex run",
              id="bs-topic"),
        Label("Models:", classes="field-label"),
        *boxes,
        Horizontal(Label("Review passes:", classes="field-label"), Input("1", id="bs-passes")),
    ]
    if enabled:
        fields.extend([
            Horizontal(
                Label("Final write-up:", classes="field-label"),
                Select([(a, a) for a in enabled], value=final_value,
                       allow_blank=False, id="bs-final"),
            ),
            Static(_WRITE_UP_NOTE, id="bs-write-up-note", markup=False),
        ])
        if with_test_planner:
            fields.extend([
                Horizontal(
                    Label("Test planner:", classes="field-label"),
                    Select(
                        test_options,
                        value=default_test if any(v == default_test for _, v in test_options) else "",
                        allow_blank=False,
                        id="bs-test-planner",
                    ),
                    id="bs-test-planner-row",
                ),
                Static(_TEST_PLANNER_TIP, id="bs-test-planner-tip", markup=False),
            ])
    fields.extend([
        Horizontal(
            Label("Per-agent timeout:", classes="field-label"),
            Select(
                [(f"{m} minutes", m) for m in BRAINSTORM_TIMEOUT_OPTIONS]
                + [("none", "none")],
                value=15, allow_blank=False, id="bs-timeout",
            ),
        ),
        AttachmentsField(root or Path("."), session or "", id="bs-attachments"),
    ])
    return fields


def _bound_query(query_one):
    """The owner's `query` when `query_one` is a bound method, else None."""
    owner = getattr(query_one, "__self__", None)
    query = getattr(owner, "query", None) if owner is not None else None
    return query if callable(query) else None


def _rendered_brainstorm_checkboxes(query_one) -> list[tuple[str, object]] | None:
    """Provider checkboxes that were actually composed, or None if unknown.

    Bound screens list Checkbox widgets so disabled (unrendered) ids are
    never queried. An unbound `query_one(selector)` callable has no owner
    `query`; callers then use the original per-id lookups.
    """
    query = _bound_query(query_one)
    if query is None or Checkbox is None:
        return None
    by_agent = {}
    for widget in query(Checkbox):
        if getattr(widget, "display", True) is False:
            continue
        ident = getattr(widget, "id", None) or ""
        if not ident.startswith("bs-"):
            continue
        agent = ident[3:]
        if agent in BRAINSTORM_AGENTS:
            by_agent[agent] = widget
    return [(agent, by_agent[agent]) for agent in BRAINSTORM_AGENTS if agent in by_agent]


def _brainstorm_checkbox_values(query_one) -> list[tuple[str, object]]:
    """Visible provider checkboxes from a bound owner, else per-id lookups."""
    rendered = _rendered_brainstorm_checkboxes(query_one)
    if rendered is not None:
        return rendered
    return [
        (agent, query_one(f"#bs-{agent}", Checkbox)) for agent in BRAINSTORM_AGENTS
    ]


def brainstorm_checked_agents(query_one) -> list[str]:
    """Ids of composed #bs-* checkboxes that are on.

    Bound owners never probe unrendered ids. Unbound query_one callables
    keep the original per-id BRAINSTORM_AGENTS lookups.
    """
    boxes = _brainstorm_checkbox_values(query_one)
    if not boxes:
        return []
    return [agent for agent, box in boxes if box.value]


def collect_brainstorm(query_one) -> "dict | str":
    """The brainstorm fields' values, or a message saying what's missing.
    `query_one` is the owning screen's query_one."""
    topic = query_one("#bs-topic", Input).value.strip()
    if not topic:
        return "Enter a topic."
    rendered = _brainstorm_checkbox_values(query_one)
    if not rendered:
        return NO_SUBSCRIPTIONS
    agents = [agent for agent, box in rendered if box.value]
    if not agents:
        return "Pick at least one model."
    raw = query_one("#bs-passes", Input).value.strip() or "0"
    if not raw.isdigit():
        return "Review passes must be a whole number (0 or more)."
    final = query_one("#bs-final", Select).value
    timeout = query_one("#bs-timeout", Select).value
    attachments = query_one("#bs-attachments", AttachmentsField).pending.paths()
    test_planner = ""
    try:
        raw_test = query_one("#bs-test-planner", Select).value
        if isinstance(raw_test, str):
            test_planner = raw_test
    except Exception:
        test_planner = ""
    choice = _BrainstormChoice(
        {
            "topic": topic,
            "agents": agents,
            "passes": int(raw),
            "final_agent": final if final in agents else agents[0],
            "attachments": attachments,
        }
    )
    choice.test_planner = test_planner
    if timeout == "none":
        choice["timeout_unlimited"] = True
        return choice
    if timeout not in BRAINSTORM_TIMEOUT_OPTIONS:
        return "Choose a timeout of 15, 30, 45, or 60 minutes, or none."
    choice["timeout_minutes"] = timeout
    choice["timeout_unlimited"] = False
    return choice


class BrainstormScreen(ModalScreen):
    """Collects topic, models, passes and the final model, then dismisses
    with them as a dict (or None when cancelled). Models the user can't use
    are shown, disabled, with the reason -- the same labels /model uses."""

    DEFAULT_CSS = """
    BrainstormScreen { align: center middle; }
    BrainstormScreen > Vertical {
        width: 84; max-width: 100%; height: auto; max-height: 100%; padding: 0 2;
        border: thick $accent; background: $surface;
    }
    BrainstormScreen #bs-fields { height: auto; max-height: 70vh; }  /* 1fr has no effect in an auto-height popup */
    BrainstormScreen Label { width: 100%; }
    BrainstormScreen Checkbox { border: none; height: 1; padding: 0 1; margin: 0; }
    /* Textual's own :focus rule adds a tall border, which on a one-line
       checkbox covers the label entirely; its label highlight is enough. */
    BrainstormScreen Checkbox:focus { border: none; }
    BrainstormScreen Horizontal { height: auto; }
    BrainstormScreen .field-label { width: 18; padding: 1 1 0 0; }
    BrainstormScreen #bs-passes { width: 10; }
    BrainstormScreen #bs-final { width: 30; }
    BrainstormScreen #bs-test-planner { width: 30; }
    BrainstormScreen #bs-test-planner-tip { color: $text-muted; height: auto; display: none; }
    BrainstormScreen #bs-timeout { width: 30; }
    BrainstormScreen #bs-error { color: $error; height: auto; }
    BrainstormScreen #bs-error.-empty { display: none; }
    BrainstormScreen #bs-buttons { margin-top: 1; }
    BrainstormScreen #bs-buttons Button { margin-right: 2; }
    """

    def __init__(self, status: dict, active: str) -> None:
        super().__init__()
        self._status = status
        self._enabled = [
            agent for agent in BRAINSTORM_AGENTS if provider_enabled(status.get(agent))
        ]
        self._usable = [
            agent for agent in self._enabled if (status.get(agent) or {}).get("available")
        ]
        self._default_final = active if active in self._usable else (
            self._usable[0] if self._usable else (self._enabled[0] if self._enabled else "")
        )

    def compose(self) -> ComposeResult:
        # Only the fields scroll; the error line and buttons stay pinned
        # below them, so Start can never be pushed out of view.
        fields = VerticalScroll(
            Label("Brainstorm: each model researches on its own, reviews the others, "
                  "then one writes it up in docs/brainstorm/."),
            *brainstorm_field_widgets(
                self._status,
                self._default_final,
                self.app.session.root,
                self.app._attach_session,
                with_test_planner=False,
                keep_disabled_ids=False,
            ),
            id="bs-fields",
        )
        if self._enabled:
            buttons = [
                Button("Start", id="bs-start", variant="success"),
                Button("Cancel", id="bs-cancel"),
            ]
        else:
            buttons = [
                Button("Open Settings", id="bs-open-settings", variant="primary"),
                Button("Cancel", id="bs-cancel"),
            ]
        yield Vertical(
            fields,
            Static("", id="bs-error", classes="-empty", markup=False),
            Horizontal(*buttons, id="bs-buttons"),
        )

    def on_mount(self) -> None:
        self.query_one("#bs-topic", Input).focus()
        self._sync_attachment_agents()
        self._sync_test_planner_tip()

    def _sync_test_planner_tip(self) -> None:
        try:
            tip = self.query_one("#bs-test-planner-tip", Static)
            test_val = self.query_one("#bs-test-planner", Select).value
        except Exception:
            return
        drafter = "codex"
        if getattr(self, "app", None) is not None and getattr(self.app, "session", None) is not None:
            try:
                drafter = relay_ops.planner_agents(self.app.session.root)[0]
            except Exception:
                drafter = "codex"
        tip.display = bool(test_val) and test_val == drafter

    def _sync_attachment_agents(self) -> None:
        try:
            field = self.query_one("#bs-attachments", AttachmentsField)
        except Exception:
            return
        agents = brainstorm_checked_agents(self.query_one)
        field.set_agents(agents)
        try:
            test_val = self.query_one("#bs-test-planner", Select).value
            if isinstance(test_val, str) and test_val and test_val not in agents:
                field.set_agents([*agents, test_val])
        except Exception:
            pass

    def on_select_changed(self, event: "Select.Changed") -> None:
        if event.select.id in ("bs-test-planner", "bs-final"):
            self._sync_test_planner_tip()
            self._sync_attachment_agents()

    def on_checkbox_changed(self, event: "Checkbox.Changed") -> None:
        if event.checkbox.id and event.checkbox.id.startswith("bs-"):
            self._sync_attachment_agents()

    def on_input_submitted(self, event: "Input.Submitted") -> None:
        event.stop()  # handled here; must not reach the console behind
        try:
            self.query_one("#bs-start", Button).press()
        except NoMatches:
            return

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        event.stop()
        if event.button.id == "bs-cancel":
            self.dismiss(None)
            return
        if event.button.id == "bs-open-settings":
            self.dismiss("open-settings")
            return
        chosen = self.collect()
        if isinstance(chosen, str):
            error = self.query_one("#bs-error", Static)
            error.update(chosen)
            error.remove_class("-empty")
            return
        field = self.query_one("#bs-attachments", AttachmentsField)
        risky = field.needs_confirmation()
        if risky:
            def answered(ok: bool) -> None:
                if ok:
                    self.dismiss(chosen)

            self.app.push_screen(
                ConfirmScreen(
                    f"{', '.join(risky)} get images as file paths only and may not see them.",
                    "Continue",
                ),
                answered,
            )
            return
        self.dismiss(chosen)

    def collect(self) -> "dict | str":
        """The form's values, or a message saying what's missing."""
        return collect_brainstorm(self.query_one)


class TuiUnavailable(RuntimeError):
    """textual is not installed."""


class PromptInput(Input):
    """The console's prompt. A paste that is only dropped files goes to the
    app instead of into the text (console attachments spec, section 2)."""

    class Dropped(Message):
        def __init__(self, text: str, paths: list[Path]) -> None:
            super().__init__()
            self.text, self.paths = text, paths

    def _on_paste(self, event: events.Paste) -> None:
        mode = getattr(getattr(self.app, "session", None), "mode", None)
        paths = att.dropped_paths(event.text) if mode == "chat" else None
        if paths:
            event.stop()
            event.prevent_default()
            self.post_message(self.Dropped(event.text, paths))


class FollowView(TextArea):
    """File viewer that notifies the app when the user scrolls."""

    def watch_scroll_x(self, old_value: float = 0.0, new_value: float = 0.0) -> None:
        if hasattr(super(), "watch_scroll_x"):
            super().watch_scroll_x(old_value, new_value)
        if hasattr(self, "app") and hasattr(self.app, "_note_file_scroll"):
            self.app._note_file_scroll()

    def watch_scroll_y(self, old_value: float = 0.0, new_value: float = 0.0) -> None:
        if hasattr(super(), "watch_scroll_y"):
            super().watch_scroll_y(old_value, new_value)
        if hasattr(self, "app") and hasattr(self.app, "_note_file_scroll"):
            self.app._note_file_scroll()


class _FileTree(RepoTree):
    """RepoTree without DirectoryTree's perpetual loader worker.

    DirectoryTree._loader waits on an empty queue forever. Existing
    console tests await ``app.workers.wait_for_complete()``, which
    would never return. ``reload_node`` already lists a directory on a
    short-lived thread worker.
    """

    def reload(self):
        from asyncio import Queue

        self._load_queue = Queue()
        return self.reload_node(self.root)

    async def _on_tree_node_expanded(self, event) -> None:
        event.stop()
        dir_entry = event.node.data
        if dir_entry is None:
            return
        if self._safe_is_dir(dir_entry.path):
            if dir_entry.loaded:
                return
            await self.reload_node(event.node)
        else:
            self.post_message(self.FileSelected(event.node, dir_entry.path))


def _retire_replaced_agent(repo_root: Path | None, agent_id: str, keep: Path) -> None:
    """Drop the definition and activation a rename left behind.

    Run folders stay under the old id. They are history, not a second agent.
    """
    from whyline.agents import definitions as d, state

    try:
        keep_resolved = keep.resolve()
    except OSError:
        keep_resolved = keep
    for item in d.discover(repo_root):
        if not isinstance(item, d.AgentDef) or item.agent_id != agent_id:
            continue
        try:
            same = item.path.resolve() == keep_resolved
        except OSError:
            same = item.path == keep
        if not same:
            item.path.unlink(missing_ok=True)
    state.remove(state.connect(), agent_id)


def _next_scheduled(rows) -> str:
    """The earliest active agent's next run, for the scheduler status line.

    `next_due` is already `YYYY-MM-DD HH:MM` from service.rows, so the
    string order is the time order. Paused and manual agents are not next.
    """
    chosen: tuple[str, str] | None = None
    for row in rows:
        if row.status != "active" or not row.next_due:
            continue
        label = getattr(row.defn, "label", "")
        if not label:
            continue
        candidate = (row.next_due, label)
        if chosen is None or candidate < chosen:
            chosen = candidate
    if chosen is None:
        return ""
    when, label = chosen
    return f"{label} {when}"


class WhylineConsoleApp(App):
    """The mouse-enabled console. Every widget dispatches through the same
    ConsoleSession/dispatch() path the keyboard REPL already uses."""

    BINDINGS = [("escape", "leave_plan", "Leave plan")]

    # Textual's default Button width is 16 columns; seven of them (Send,
    # Model, Route, History, Stop, Help, Copy) at that width would be
    # wider than an 80-column terminal -- the standard default, and what
    # Textual's own test harness uses. Without this, later buttons are
    # genuinely off-screen, not just visually cramped: real mouse clicks
    # (and Pilot.click in tests) can't reach them at all. Sizing buttons to
    # their label instead of a fixed width keeps the whole row within 80
    # columns comfortably.
    #
    # RichLog, TextArea and Horizontal all default to `height: 1fr` (see
    # Textual's own DEFAULT_CSS for each), so left alone they split the
    # screen into three equal bands: the transcript gets only a third of
    # the space, the prompt box gets a whole band for what is usually one
    # line of text, and the button row -- three rows tall by content --
    # sits inside a band just as tall as the transcript's, leaving a dead
    # strip of empty space beneath the buttons. Pinning every row but the
    # transcript to `auto` gives the transcript the rest of the screen and
    # puts the buttons flush above the footer.
    #
    # The prompt is an Input, not a TextArea: this project's pinned Textual
    # has no TextArea placeholder, and TextArea's Enter inserts a newline,
    # so there was neither a hint that the box was for typing nor a way to
    # send without reaching for the mouse.
    DEFAULT_CSS = """
    Horizontal > Button { min-width: 6; width: auto; }
    RichLog#transcript { height: 1fr; }
    #modes, #input-row, #controls { height: auto; }
    /* Dense mode bars wrap so every control
       stays inside 80 columns. Chat and Relay still fit on one row. */
    #controls.wrap {
      layout: grid;
      grid-columns: auto;
    }
    /* A button fills its column, so a short one leaves no gap beside a long one. */
    #controls.wrap > Button { width: 100%; }
    /* Only a bar wider than the window wraps; see _fit_controls. */
    /* One row. A wrapped prompt would push Save onto a second line. */
    #context-bar { height: 1; text-wrap: nowrap; }
    #modes-label { width: auto; padding: 1 1 0 1; }
    #cb-agent { width: 24; }
    /* The open list may be wider than the box, so no agent wraps. */
    #cb-agent > SelectOverlay { width: 36; }
    /* Hidden until a chat override differs from the saved primary. */
    #cb-failover { width: auto; height: 1; display: none; }
    #cb-backup { width: 18; }
    #cb-backup > SelectOverlay { width: 56; }
    #cb-backup-more { width: auto; height: 1; min-width: 2; }
    #cb-model { width: 18; }
    #cb-model > SelectOverlay { width: 36; }
    #cb-model-other { width: 18; display: none; }
    #cb-unsaved { width: auto; max-width: 48; color: $text-muted; }
    #cb-unsaved.-error { color: $error; }
    #cb-timeout { width: 10; }
    #cb-timeout > SelectOverlay { width: 14; }
    #cb-repo { width: 1fr; }
    #context-bar Label { padding: 0 0 0 1; height: 1; }
    #context-bar SelectCurrent { height: 1; text-wrap: nowrap; }
    /* Select, Input, Checkbox and Button draw a tall border (2-3 rows). In a
       one-row bar that clips them to their top edge, hiding every value, so
       flatten them to one row and mark each field with a background. */
    #context-bar Select, #context-bar Input, #context-bar Checkbox,
    #context-bar Button { height: 1; min-height: 1; border: none; }
    #context-bar SelectCurrent { border: none; padding: 0 1; background: $boost; }
    #context-bar Input { padding: 0 1; background: $boost; }
    #context-bar Input:focus, #context-bar Select:focus > SelectCurrent { background: $primary 30%; }
    #context-bar Checkbox { padding: 0 1; background: transparent; }
    #context-bar Button { padding: 0 1; min-width: 6; }
    #thinking { height: 1; padding: 0 1; color: $accent; display: none; }
    /* Scheduler status. Inbox is an Agents-mode button on #controls. */
    #agents-bar { height: auto; display: none; }
    #agents-approvals { display: none; }
    #agents-status { height: auto; width: 1fr; padding: 0 1; color: $text-muted; }
    #slash-hint { height: 1; padding: 0 1; color: $text-muted; display: none; }
    Input#prompt { width: 1fr; }
    #plan-actions { height: auto; display: none; }
    #plan-worktree-bar { height: auto; display: none; }
    #plan-worktree-label { width: 1fr; padding: 1 1; }
    #plan-worktree-back { display: none; }
    #plan-worktree-open { display: none; }
    #manual-actions { height: auto; display: none; }
    #pause-actions { height: auto; display: none; }
    #pause-continue-0, #pause-continue-1, #pause-continue-2 { display: none; }
    #pause-add-backup { display: none; }
    #docs-pause-after { display: none; }
    #pause-continue-note { display: none; width: auto; padding: 1 1; }
    #resolve-actions { height: auto; display: none; }
    #resolve-reply-row { height: auto; display: none; }
    #relay-resolve { display: none; }
    #relay-retry-stage { display: none; }
    #relay-check-apply { display: none; }
    #relay-check-stop { display: none; }
    /* Shown only once there is something to update to. */
    #update, #update-restart { display: none; }
    #split { height: 1fr; }
    #split.stacked { layout: vertical; }
    #console-column { width: 1fr; height: 1fr; }
    #file-pane { width: 1fr; height: 1fr; display: none; }
    #file-path { width: 1fr; height: 1; padding: 0 1; }
    #file-view { height: 1fr; min-height: 0; }
    #file-tree { height: 1fr; min-height: 0; display: none; }
    #file-pane Horizontal { height: auto; }
    #file-choices { width: 1fr; height: auto; }
    /* One row at 80x24: default 3-row buttons would push #file-view off. */
    #file-choices Button { height: 1; min-height: 1; border: none; padding: 0 1; }
    #file-working, #file-plan, #file-docs, #file-all, #file-chat, #file-raaid { display: none; }
    #file-docs-panel { height: 1fr; min-height: 0; display: none; }
    #relay-chat-panel { height: 1fr; min-height: 0; display: none; }
    """

    def __init__(self, *, root: Path, runner: Any = None) -> None:
        from whyline import model

        super().__init__()
        self.session = ConsoleSession(root=root)
        self.session.agent = model.resolve(root)[0]
        self.session._sync_timeout = self._cb_sync_timeout
        self._files_on: bool = False
        self._file_choice: str = "working"
        self._plan_shown_path: str | None = None
        self._plan_snap: file_follow.Snap | None = None
        self._plan_last_error: str | None = None
        # Shared with every other console through ~/.whyline/awake.json.
        self._awake: awake.Awake | None = awake.status()
        self._follow_base: dict[str, file_follow.Snap] = {}
        self._follow_order: list[str] = []
        self._follow_index: int | None = None
        self._follow_hold: bool = False
        self._follow_shown: dict[str, str] = {}
        self._follow_offset: int = 0
        self._follow_flying: bool = False
        self._follow_user_scrolled: bool = False
        self._follow_moving: bool = False
        self._follow_timer: Any = None
        self._follow_last_error: str | None = None
        self._dispatch_token: object | None = None
        self._cancel_event = None
        self._exec_after: tuple[str, list[str]] | None = None
        self._update_check = update.check
        self._update_problem = update.install_problem
        self._update_install = update.install
        self._update_offer: tuple[str, str | None, bool] | None = None  # version, notes, reinstall
        self._update_note: str | None = None
        self._update_running = False
        self._update_installed = False
        self._update_problem_text: Any = _UNSET
        self._update_timer: Any = None
        self._installed_version = update.installed_version
        self._noticed_version: str | None = None
        self._login_fn = _run_login
        self._busy_text = ""
        self._busy_since = 0.0
        self._spin = 0
        self._auto_cancel_event = None
        self._relay = None  # the RelayProcess started by Start/Resume, if any
        self._relay_label = ""
        self._relay_status: relay_ops.LiveStatus | None = None
        self._relay_status_read = float("-inf")  # monotonic time of the last read
        self._relay_progress: relay_ops.LiveProgress | None = None
        self._live_switches: dict[str, str] = {}  # role -> agent, switched here
        self._switch_note = ""
        self._switch_note_read = float("-inf")  # monotonic time of the last read
        self._clock = time.monotonic  # tests replace both clocks
        self._wall = lambda: datetime.now().astimezone()
        self._ask_cancel: Any = None  # set while Ask agent runs; Stop sets it
        self._ask_started = 0.0
        self._ask_agent_name = ""
        self._fix_session: Any = None  # the Resolve conversation for this pause
        self._external_relay: str | None = None  # a relay another console started
        self._antigravity_ok = False
        self._release_task: tuple[str, list[str]] | None = None
        self._release_for_task: str | None = None
        self._manual_task_id: str | None = None
        self._manual_checks: list[Any] = []
        self._manual_check: Any = None
        self._manual_fail_id: str | None = None
        self._manual_passed: bool = False
        self._raaid_seen_problems: set[str] = set()
        self._raaid_collector: Callable[[Path], Any] | None = None
        self._passed_manual_ids: set[str] = set()
        self._failed_manual_ids: set[str] = set()
        self._manual_exited: bool = False
        self._relay_launch_aborted: bool = False
        self._plan_state = ""  # "", "working", "review", "answering"
        self._plan_request: plan_job.PlanRequest | None = None
        self._plan_outcome: plan_job.Outcome | None = None
        self._approved_spec: Path | None = None
        self._setup_plan_hint: Path | None = None
        self._transcript: RichLog | None = None
        self._stale_pause: str | None = None
        self._run_flow = False
        self._pending = att.PendingAttachments()
        self._attach_session = att.session_name()
        self._sent_attachments: list = []
        self._cb_saved: tuple[str, str, str, tuple[str, ...]] | None = None
        self._cb_chain: tuple[str, ...] = ()
        self._cb_backup_real = "none"
        self._cb_backup_unreadable: str | None = None
        self._cb_agent_shown: str | None = None
        self._cb_model_prev = ""
        self._cb_status_seen: tuple[tuple[str, bool, str], ...] | None = None
        self._cb_refreshing = False
        self._agents_name: str | None = None
        self._editing_agent_id: str | None = None
        self._recovering_pause = False
        self._runner = runner
        self._auto_relay = False
        self._auto_request: plan_job.AutoRunRequest | None = None
        self._resolve_source: str = ""
        self._resolve_source_fail_lines: list[str] = []
        self._resolve_problems: list = []
        self._resolve_problem: Any = None
        self._resolve_running: bool = False
        self._fix_active: bool = False  # a Fix turn (worker or cleanup) is in flight
        self._check_active: bool = False  # a relay Check is asking the agent
        self._check_cancel: Any = None  # the running Check's cancel Event
        self._check_agent: str = ""  # the agent the Check is asking now
        self._check_started: float = 0.0
        self._check_result: Any = None  # its answer, while Apply when paused is on offer
        self._resume_fail_lines: list[str] = []
        self._last_relay_args: list[str] = []

    def __setattr__(self, name: str, value: Any) -> None:
        if (
            name == "_launch_relay"
            and callable(value)
            and not getattr(value, "_is_launch_relay_wrapper", False)
        ):
            orig = value

            def _wrapped(args: list[str], *a: Any, **kw: Any) -> Any:
                self._last_relay_args = list(args)
                return orig(args, *a, **kw)

            _wrapped._is_launch_relay_wrapper = True  # type: ignore[attr-defined]
            value = _wrapped
        super().__setattr__(name, value)

    def _main_widget(self, selector: str, expect_type=None):
        try:
            return self._main(selector, expect_type)
        except Exception:
            try:
                return self.query_one(selector, expect_type)
            except Exception:
                return None

    def _set_file_path(self, text: str) -> None:
        label = self._main_widget("#file-path", Static)
        if label is not None:
            label.update(text)

    def _sync_follow_buttons(self) -> None:
        earlier = self._main_widget("#file-earlier", Button)
        later = self._main_widget("#file-later", Button)
        if earlier is None or later is None:
            return
        if not self._follow_order or self._follow_index is None:
            earlier.disabled = True
            later.disabled = True
            return
        earlier.disabled = (self._follow_index <= 0)
        later.disabled = (self._follow_index >= len(self._follow_order) - 1)

    def _effective_file_choice(self) -> str:
        if self.session.mode == "relay":
            return self._file_choice
        if self._file_choice == "raaid":
            return "raaid"
        return "working"

    def _sync_file_choice_widgets(self) -> None:
        in_relay_files = bool(self._files_on) and self.session.mode == "relay"
        if self.session.mode != "relay" and self._file_choice not in ("working", "raaid"):
            self._file_choice = "working"
            self._hide_file_tree()
            self._show_newest_working_file()
        for name in ("working", "plan", "docs", "all", "chat"):
            button = self._main_widget(f"#file-{name}", Button)
            if button is None:
                continue
            button.display = in_relay_files
            button.variant = "success" if self._file_choice == name else "default"
        raaid_btn = self._main_widget("#file-raaid", Button)
        if raaid_btn is not None:
            raaid_btn.display = bool(self._files_on) and paths.is_initialised(self.session.root)
            raaid_btn.variant = "success" if self._file_choice == "raaid" else "default"
        show_nav = self._effective_file_choice() == "working"
        for selector in ("#file-earlier", "#file-later"):
            button = self._main_widget(selector, Button)
            if button is not None:
                button.display = show_nav

    def _set_chat_panel(self, shown: bool) -> None:
        self._set_docs_panel(False)
        self._set_raaid_panel(False)
        panel = self._main_widget("#relay-chat-panel")
        if panel is not None:
            panel.display = shown

    def _set_raaid_panel(self, shown: bool) -> None:
        panel = self._main_widget("#raaid-panel")
        if panel is not None:
            panel.display = shown

    def _set_docs_panel(self, shown: bool) -> None:
        panel = self._main_widget("#file-docs-panel")
        if panel is not None:
            panel.display = shown

    def _show_docs_panel(self) -> None:
        for selector in ("#file-view", "#file-tree"):
            widget = self._main_widget(selector)
            if widget is not None:
                widget.display = False
        self._set_chat_panel(False)
        from whyline.console.docs_screen import DocsTab
        from whyline.console.file_pane import linked_design, owning_set

        panel = self._main_widget("#file-docs-panel")
        if panel is None:
            pane = self._main_widget("#file-pane")
            if pane is None:
                return
            panel = DocsTab(id="file-docs-panel")
            pane.mount(panel)
        panel.display = True
        root = self.session.root
        owner = owning_set(root)
        design = None
        if owner is None:
            linked = linked_design(root)
            if linked is not None:
                design = (linked.relative_to(root).as_posix(), linked)
        self.call_after_refresh(panel.show_set, owner, design)

    def _show_chat_panel(self) -> None:
        for selector in ("#file-view", "#file-tree"):
            widget = self._main_widget(selector)
            if widget is not None:
                widget.display = False
        if self._main_widget("#relay-chat-panel") is None:
            from whyline.console.relay_chat_tab import RelayChatPanel

            pane = self._main_widget("#file-pane")
            if pane is None:
                return
            pane.mount(RelayChatPanel(self.session.root, id="relay-chat-panel"))
        self._set_chat_panel(True)

    def _show_raaid_panel(self) -> None:
        for selector in ("#file-view", "#file-tree"):
            widget = self._main_widget(selector)
            if widget is not None:
                widget.display = False
        self._set_chat_panel(False)
        if self._main_widget("#raaid-panel") is None:
            from whyline.console.raaid_tab import RaaidPanel

            pane = self._main_widget("#file-pane")
            if pane is None:
                return
            pane.mount(RaaidPanel(self.session.root, id="raaid-panel"))
        self._set_raaid_panel(True)

    def _hide_file_tree(self) -> None:
        self._set_chat_panel(False)
        tree = self._main_widget("#file-tree")
        if tree is not None:
            tree.display = False
        view = self._main_widget("#file-view")
        if view is not None:
            view.display = True

    def _show_file_tree(self) -> None:
        self._set_chat_panel(False)
        tree = self._main_widget("#file-tree")
        if tree is not None:
            tree.display = True
        view = self._main_widget("#file-view")
        if view is not None:
            view.display = False

    def _select_file_choice(self, choice: str) -> None:
        if choice == "docs":
            self._file_choice = "docs"
            self._sync_file_choice_widgets()
            self._show_docs_panel()
            return
        if choice == "chat":
            self._file_choice = "chat"
            self._sync_file_choice_widgets()
            self._show_chat_panel()
            return
        if choice == "raaid":
            self._file_choice = "raaid"
            self._sync_file_choice_widgets()
            self._show_raaid_panel()
            return
        if choice == "all":
            tree = self._main_widget("#file-tree")
            already_showing = tree is not None and tree.display
            self._file_choice = "all"
            self._sync_file_choice_widgets()
            if already_showing:
                return
            self._show_file_tree()
            return
        self._file_choice = choice
        self._sync_file_choice_widgets()
        if choice == "plan":
            self._hide_file_tree()
            self._load_plan()
        elif choice == "working":
            self._hide_file_tree()
            self._show_newest_working_file()

    def on_directory_tree_file_selected(self, event: DirectoryTree.FileSelected) -> None:
        control = getattr(event, "control", None)
        if getattr(control, "id", None) != "file-tree":
            return
        if self._effective_file_choice() != "all":
            return
        self._open_tree_file(Path(event.path))

    def action_open_chat_file(self, path: str, line: int = 1) -> None:
        from whyline.console.relay_screens import CheckReportScreen

        if isinstance(self.screen, CheckReportScreen):
            self.screen.dismiss(None)
        self._select_file_choice("working")
        self._open_tree_file(Path(path), line)

    def _open_tree_file(self, path: Path, line: int = 1) -> None:
        self._hide_file_tree()
        view = self._main_widget("#file-view", FollowView)
        relative = self._plan_relative(path)
        try:
            raw = Path(path).read_bytes()
        except FileNotFoundError:
            if view is not None:
                self._follow_moving = True
                try:
                    view.load_text("")
                    view.scroll_x = 0
                    view.scroll_y = 0
                finally:
                    self._follow_moving = False
            self._set_file_path("Deleted")
            return
        except OSError as exc:
            self._set_file_path(f"{relative}: {exc}")
            return
        notice = file_follow.classify(raw)
        if view is None:
            if notice is not None:
                self._set_file_path(f"{relative} — {notice}")
            else:
                self._set_file_path(relative)
            return
        self._follow_moving = True
        try:
            if notice is not None:
                view.load_text("")
                self._set_file_path(f"{relative} — {notice}")
            else:
                view.load_text(raw.decode("utf-8"))
                self._set_file_path(relative)
            view.scroll_x = 0
            view.scroll_y = 0
        finally:
            self._follow_moving = False
        if line > 1:
            self.call_after_refresh(self._scroll_file_to_line, view, line)

    def _scroll_file_to_line(self, view, line: int) -> None:
        self._follow_moving = True
        try:
            view.scroll_to(y=line - 1, animate=False)
        finally:
            self._follow_moving = False

    def _show_newest_working_file(self) -> None:
        self._plan_shown_path = None
        self._follow_hold = False
        self._follow_user_scrolled = False
        if not self._follow_order:
            self._follow_index = None
            self._set_file_path(
                "No file yet. A file opens here when an agent writes one."
            )
            view = self._main_widget("#file-view", FollowView)
            if view is not None:
                self._follow_moving = True
                try:
                    view.load_text("")
                    view.scroll_x = 0
                    view.scroll_y = 0
                finally:
                    self._follow_moving = False
            self._sync_follow_buttons()
            return
        path = self._follow_order[-1]
        self._follow_index = len(self._follow_order) - 1
        text = self._follow_shown.get(path, "")
        self._set_file_path(path)
        view = self._main_widget("#file-view", FollowView)
        if view is not None:
            self._follow_moving = True
            try:
                view.load_text(text)
                view.move_cursor((0, 0))
                view.scroll_cursor_visible()
            finally:
                self._follow_moving = False
        self._sync_follow_buttons()

    def _plan_relative(self, path: Path) -> str:
        try:
            return path.relative_to(self.session.root).as_posix()
        except ValueError:
            try:
                return path.resolve().relative_to(self.session.root.resolve()).as_posix()
            except Exception:
                return path.as_posix()

    def _show_plan_error(self, reason: str) -> None:
        if reason == self._plan_last_error:
            return
        self._set_file_path(reason)
        self._plan_last_error = reason

    def _poll_plan(self) -> None:
        path = active_plan_file(self.session.root)
        if path is None:
            if self._plan_shown_path is not None:
                self._load_plan()
            return
        try:
            st = path.stat()
        except OSError as exc:
            self._show_plan_error(f"{self._plan_relative(path)}: {exc}")
            return
        snap = file_follow.Snap(st.st_mtime_ns, st.st_size)
        if snap == self._plan_snap and self._plan_relative(path) == self._plan_shown_path:
            return
        self._load_plan()

    def _load_plan(self) -> None:
        view = self._main_widget("#file-view", FollowView)
        if view is None:
            return
        path = active_plan_file(self.session.root)
        if path is None:
            self._follow_moving = True
            try:
                view.load_text("")
                view.scroll_x = 0
                view.scroll_y = 0
            finally:
                self._follow_moving = False
            self._set_file_path("No plan yet.")
            self._plan_shown_path = None
            self._plan_snap = None
            self._plan_last_error = None
            return
        relative = self._plan_relative(path)
        try:
            raw = path.read_bytes()
            st = path.stat()
        except OSError as exc:
            self._show_plan_error(f"{relative}: {exc}")
            return
        snap = file_follow.Snap(st.st_mtime_ns, st.st_size)
        keep_scroll = (
            self._effective_file_choice() == "plan"
            and self._plan_shown_path == relative
        )
        sx, sy = view.scroll_x, view.scroll_y
        notice = file_follow.classify(raw)
        self._follow_moving = True
        try:
            if notice is not None:
                view.load_text("")
                self._set_file_path(f"{relative} — {notice}")
            else:
                view.load_text(raw.decode("utf-8"))
                self._set_file_path(relative)
            if keep_scroll:
                view.scroll_x = sx
                view.scroll_y = sy
            else:
                view.scroll_x = 0
                view.scroll_y = 0
        finally:
            self._follow_moving = False
        self._plan_shown_path = relative
        self._plan_snap = snap
        self._plan_last_error = None

    def _note_file_scroll(self) -> None:
        """Called by FollowView on scroll."""
        if not getattr(self, "_follow_moving", False):
            self._follow_user_scrolled = True

    def _on_file_earlier(self) -> None:
        if self._effective_file_choice() != "working":
            return
        if not self._follow_order:
            return
        if self._follow_index is None:
            self._follow_index = len(self._follow_order) - 1
        if self._follow_index > 0:
            self._follow_index -= 1
            self._follow_hold = True
            self._follow_user_scrolled = False
            path = self._follow_order[self._follow_index]
            newer = len(self._follow_order) - 1 - self._follow_index
            self._set_file_path(f"{path} · held · {newer} newer" if newer > 0 else path)
            text = self._follow_shown.get(path, "")
            view = self._main_widget("#file-view", FollowView)
            if view is not None:
                self._follow_moving = True
                try:
                    view.load_text(text)
                    view.move_cursor((0, 0))
                    view.scroll_cursor_visible()
                finally:
                    self._follow_moving = False
            self._sync_follow_buttons()

    def _on_file_later(self) -> None:
        if self._effective_file_choice() != "working":
            return
        if not self._follow_order or self._follow_index is None:
            return
        if self._follow_index < len(self._follow_order) - 1:
            self._follow_index += 1
            self._follow_user_scrolled = False
            path = self._follow_order[self._follow_index]
            if self._follow_index == len(self._follow_order) - 1:
                self._follow_hold = False
                self._set_file_path(path)
            else:
                newer = len(self._follow_order) - 1 - self._follow_index
                self._set_file_path(f"{path} · held · {newer} newer")
            text = self._follow_shown.get(path, "")
            view = self._main_widget("#file-view", FollowView)
            if view is not None:
                self._follow_moving = True
                try:
                    view.load_text(text)
                    view.move_cursor((0, 0))
                    view.scroll_cursor_visible()
                finally:
                    self._follow_moving = False
            self._sync_follow_buttons()

    def _watched_repos(self) -> list[Path]:
        root = self.session.root
        repos = [root]
        if self._relay_running() or (self._live_relay() is not None) or bool(getattr(self, "_external_relay", None)):
            try:
                from whyline_relay import loop as relay_loop, plan as relay_plan, state as relay_state

                st = relay_state.load(root)
                if st and st.plan and st.task_id:
                    plan_path = Path(st.plan)
                    if not plan_path.is_absolute():
                        plan_path = root / plan_path
                    if plan_path.is_file():
                        tasks = relay_plan.parse(plan_path.read_text(encoding="utf-8"))
                        task = relay_plan.find(tasks, st.task_id)
                        if task is not None:
                            t_repo = relay_loop.task_repo(root, task)
                            if t_repo:
                                t_res = t_repo.resolve()
                                if t_res != root.resolve() and t_res not in [r.resolve() for r in repos]:
                                    repos.append(t_repo)
            except Exception:
                pass
        return repos

    def _arm_follow(self) -> None:
        if self._follow_timer is not None:
            return
        self._follow_base = {}
        for repo in self._watched_repos():
            try:
                res = subprocess.run(
                    ["git", "-C", str(repo), *file_follow.porcelain_argv()],
                    capture_output=True,
                    check=True,
                )
                paths = file_follow.parse_porcelain_z(res.stdout)
                repo_res = repo.resolve()
                for rel in paths:
                    if file_follow.is_ignored(rel):
                        continue
                    cand = (repo / rel).resolve()
                    if not cand.is_relative_to(repo_res):
                        continue
                    try:
                        st = cand.stat()
                    except OSError:
                        continue
                    disp = file_follow.display_path(self.session.root, repo, rel)
                    self._follow_base[disp] = file_follow.Snap(st.st_mtime_ns, st.st_size)
            except Exception:
                pass
        # Files turned on mid-run: the agent's earlier writes are all in the
        # baseline, so the pane would wait for the next write. Leave the
        # newest one out and the first tick opens it.
        if self._follow_base:
            newest = max(self._follow_base, key=lambda p: self._follow_base[p].mtime_ns)
            del self._follow_base[newest]
        ledger = self.session.root / ".whyline" / "ledger.jsonl"
        try:
            self._follow_offset = ledger.stat().st_size if ledger.is_file() else 0
        except OSError:
            self._follow_offset = 0
        self._follow_flying = False
        try:
            self._follow_timer = self.set_interval(0.4, self._follow_tick)
        except RuntimeError:
            self._follow_timer = "active"

    def _disarm_follow(self) -> None:
        if self._follow_timer is not None:
            if hasattr(self._follow_timer, "stop"):
                self._follow_timer.stop()
            self._follow_timer = None
        self._follow_flying = False

    def _follow_tick(self) -> None:
        if self._effective_file_choice() == "plan":
            self._poll_plan()
        if self._follow_flying:
            return
        self._follow_flying = True
        self.run_worker(self._run_gather_follow, thread=True)

    def _run_gather_follow(self) -> None:
        try:
            baseline, offset, update = self._gather_follow()
        except Exception as exc:
            self.call_from_thread(self._on_gather_error, str(exc))
        else:
            self.call_from_thread(self._on_gather_result, baseline, offset, update)

    def _on_gather_error(self, reason: str) -> None:
        self._follow_flying = False
        if reason and reason != getattr(self, "_follow_last_error", None):
            self._follow_last_error = reason
            if self._effective_file_choice() not in ("plan", "all"):
                self._set_file_path(reason)

    def _on_gather_result(
        self,
        baseline: dict[str, file_follow.Snap],
        offset: int,
        update: file_follow.FollowUpdate | None,
    ) -> None:
        self._follow_flying = False
        self._follow_base = baseline
        self._follow_offset = offset
        self._follow_last_error = None
        if update is not None:
            self._apply_follow(update)

    def _gather_follow(self) -> tuple[dict[str, file_follow.Snap], int, file_follow.FollowUpdate | None]:
        import json

        root = self.session.root
        baseline = dict(self._follow_base)
        offset = self._follow_offset
        watched_repos = self._watched_repos()

        found_snaps: dict[str, tuple[Path, str, file_follow.Snap]] = {}
        for repo in watched_repos:
            argv = ["git", "-C", str(repo), *file_follow.porcelain_argv()]
            res = subprocess.run(argv, capture_output=True)
            if res.returncode != 0:
                err = res.stderr.decode("utf-8", errors="replace").strip() or f"git exit code {res.returncode}"
                raise RuntimeError(err)
            paths = file_follow.parse_porcelain_z(res.stdout)
            repo_res = repo.resolve()
            for rel in paths:
                if file_follow.is_ignored(rel):
                    continue
                try:
                    cand = (repo / rel).resolve()
                except OSError as exc:
                    raise RuntimeError(f"{rel}: {exc}")
                if not cand.is_relative_to(repo_res):
                    continue
                try:
                    st = cand.stat()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    raise RuntimeError(f"{rel}: {exc}")
                disp = file_follow.display_path(root, repo, rel)
                found_snaps[disp] = (repo, rel, file_follow.Snap(st.st_mtime_ns, st.st_size))

        ledger_path = root / ".whyline" / "ledger.jsonl"
        hints: list[str] = []
        new_offset = offset
        if ledger_path.is_file():
            try:
                sz = ledger_path.stat().st_size
                read_offset = offset if offset <= sz else 0
                with open(ledger_path, "rb") as f:
                    f.seek(read_offset)
                    blob = f.read()
                if blob:
                    last_nl = blob.rfind(b"\n")
                    if last_nl != -1:
                        complete = blob[:last_nl + 1]
                        new_offset = read_offset + len(complete)
                        for line in complete.splitlines():
                            line = line.strip()
                            if not line:
                                continue
                            try:
                                record = json.loads(line.decode("utf-8", errors="replace"))
                                if record.get("type") == "FileTouched" and record.get("path"):
                                    raw_p = record["path"]
                                    p = Path(raw_p)
                                    resolved_p = p if p.is_absolute() else (root / p).resolve()
                                    disp = None
                                    for repo in watched_repos:
                                        try:
                                            repo_res = repo.resolve()
                                            if resolved_p.is_relative_to(repo_res):
                                                rel_p = str(resolved_p.relative_to(repo_res))
                                                disp = file_follow.display_path(root, repo, rel_p)
                                                break
                                        except Exception:
                                            pass
                                    if disp is None:
                                        try:
                                            if resolved_p.is_relative_to(root.resolve()):
                                                disp = str(resolved_p.relative_to(root.resolve()))
                                            else:
                                                disp = raw_p
                                        except Exception:
                                            disp = raw_p
                                    hints.append(disp)
                            except Exception:
                                pass
            except OSError as exc:
                raise RuntimeError(f"ledger: {exc}")

        found: dict[str, tuple[file_follow.Snap, bytes]] = {}
        head: dict[str, str] = {}
        for disp, (repo, rel, snap) in found_snaps.items():
            if disp not in baseline or baseline[disp] != snap:
                full_path = repo / rel
                try:
                    raw = full_path.read_bytes()
                except OSError as exc:
                    raise RuntimeError(f"{disp}: {exc}")
                found[disp] = (snap, raw)
                try:
                    show_res = subprocess.run(
                        ["git", "-C", str(repo), "show", f"HEAD:{rel}"],
                        capture_output=True,
                        text=True,
                    )
                    head[disp] = show_res.stdout if show_res.returncode == 0 else ""
                except OSError:
                    head[disp] = ""

        new_baseline, update = file_follow.poll(baseline, found, hints, head)
        return new_baseline, new_offset, update

    def _apply_follow(self, update: file_follow.FollowUpdate) -> None:
        divert = self._effective_file_choice() in ("plan", "all")
        if update.notice is not None:
            if divert:
                return
            self._set_file_path(f"{update.path} — {update.notice}")
            view = self._main_widget("#file-view", FollowView)
            if view is not None:
                self._follow_moving = True
                try:
                    view.load_text("")
                finally:
                    self._follow_moving = False
            return

        if update.text is None:
            return

        if update.path not in self._follow_order:
            self._follow_order.append(update.path)

        if divert:
            self._follow_shown[update.path] = update.text
            return

        held_path = (
            self._follow_order[self._follow_index]
            if (
                self._follow_hold
                and self._follow_index is not None
                and 0 <= self._follow_index < len(self._follow_order)
            )
            else None
        )

        if self._follow_hold and held_path and held_path != update.path:
            self._follow_shown[update.path] = update.text
            newer = len(self._follow_order) - 1 - self._follow_index
            self._set_file_path(f"{held_path} · held · {newer} newer")
            self._sync_follow_buttons()
            return

        current_path = (
            self._follow_order[self._follow_index]
            if (self._follow_index is not None and 0 <= self._follow_index < len(self._follow_order))
            else None
        )

        if current_path != update.path:
            self._follow_user_scrolled = False

        self._follow_index = self._follow_order.index(update.path)
        if self._follow_index == len(self._follow_order) - 1:
            self._follow_hold = False

        is_same = (current_path == update.path)
        previous = self._follow_shown.get(update.path)
        self._follow_shown[update.path] = update.text

        if is_same and self._follow_user_scrolled:
            self._set_file_path(f"{update.path} — updated")
            view = self._main_widget("#file-view", FollowView)
            if view is not None:
                sx = view.scroll_x
                sy = view.scroll_y
                self._follow_moving = True
                try:
                    view.load_text(update.text)
                    view.scroll_x = sx
                    view.scroll_y = sy
                finally:
                    self._follow_moving = False
        else:
            if previous is None:
                target_line = update.changed_line
            else:
                target_line = file_follow.first_changed_line(previous, update.text)
            self._set_file_path(update.path)
            view = self._main_widget("#file-view", FollowView)
            if view is not None:
                self._follow_moving = True
                try:
                    view.load_text(update.text)
                    row = max(0, target_line - 1)
                    view.move_cursor((row, 0))
                    view.scroll_cursor_visible()
                finally:
                    self._follow_moving = False

        self._sync_follow_buttons()

    def _sync_split(self) -> None:
        try:
            split = self._main("#split")
            pane = self._main("#file-pane")
            col = self._main("#console-column")
        except (NoMatches, IndexError):
            return
        # Modes without a Files button hide the pane; it returns with the mode.
        pane.display = self._files_on and "see-files" not in _HIDDEN_SHARED.get(self.session.mode, set())
        self._sync_file_choice_widgets()
        stacked = self.size.width < 120
        split.set_class(stacked, "stacked")
        if stacked:
            if split.children and split.children[0] is not pane:
                split.move_child(pane, before=col)
        else:
            if split.children and split.children[0] is not col:
                split.move_child(col, before=pane)

    def on_mount(self) -> None:
        """Mirrors the plain REPL's own onboarding line (repl.py's `run`).
        The subtitle and the highlighted mode button say which mode is
        active; the console opens in Chat."""
        from whyline import projects

        try:
            projects.record(self.session.root)
        except OSError:
            pass
        self.run_worker(lambda: att.clean_old(self.session.root), thread=True)
        self._sync_mode_indicator()
        self._sync_worktree_bar()
        self._sync_split()
        self._cb_fit()
        self.set_interval(0.1, self._tick)
        self.set_interval(1.0, self._watch_external_relay)
        self.set_interval(1.0, self._pause_tick)
        self.set_interval(2.0, self._approvals_tick)
        self.set_interval(2.0, self._queue_title_tick)
        self.set_interval(update.NOTICE_EVERY_SECONDS, self._check_installed)
        self._check_installed()
        self._main("#prompt", Input).focus()
        self.render_event(
            SessionEvent(
                kind="output",
                text=(
                    "whyline console -- pick a mode above. Chat talks to an "
                    "agent, Relay drives whyline-relay, and /timeline (or "
                    "another whyline command after /) runs it from any mode. "
                    "Help explains the rest."
                ),
            )
        )
        warning = home_repo_warning(self.session.root, Path.cwd())
        if warning:
            self.render_event(SessionEvent(kind="error", text=warning))
        self.run_worker(self._look_for_update, thread=True)

    def _look_for_update(self) -> None:
        """Runs in a worker thread: both the PyPI request and `uv tool dir`
        can take seconds, and the console must not wait on either."""
        from whyline import __version__

        info = self._update_check(__version__)
        if info is not None:
            self._install_problem()
            self.call_from_thread(self._update_found, info)

    def _check_installed(self) -> None:
        """A newer whyline on disk than this console is running: say so and
        offer Restart. Logged once per version."""
        from whyline import __version__

        try:
            installed = self._installed_version()
        except Exception:
            installed = None
        if not installed or not update._newer(installed, __version__):
            return
        if self._noticed_version is not None and not update._newer(installed, self._noticed_version):
            return
        self._noticed_version = installed
        self.title = f"whyline {installed} is installed · restart to use it"
        self._update_offer = None
        try:
            self._main("#update", Button).display = False
            self._main("#update-restart", Button).display = True
        except (NoMatches, IndexError):
            pass
        self.render_event(SessionEvent(
            kind="output",
            text=f"whyline {installed} is installed; this console is {__version__}. "
                 "Press Restart to use it.",
        ))

    def _install_problem(self) -> str | None:
        """How whyline was installed when the console can't update it; None
        when it can. Asked once: the answer can't change while it runs."""
        if self._update_problem_text is _UNSET:
            try:
                self._update_problem_text = self._update_problem()
            except Exception as error:
                self._update_problem_text = (
                    f"The console could not tell how whyline was installed ({error})."
                )
        return self._update_problem_text

    def _update_found(self, info: "update.UpdateInfo") -> None:
        self.title = f"whyline {info.version} is available"
        self._offer_update(info.version, info.notes_url, reinstall=False)

    def _offer_update(self, version: str, notes_url: str | None, *, reinstall: bool) -> None:
        """Shows Update… when the console can install it itself. Otherwise
        Help says how whyline was installed, and nothing is offered."""
        if self._update_running or self._update_installed:
            return
        if self._noticed_version is not None and not update._newer(version, self._noticed_version):
            return  # already installed on disk: Restart is the way to use it
        if self._update_offer is not None and not self._update_offer[2]:
            return  # a newer release already on offer also restores what's missing
        problem = self._install_problem()
        if problem is not None:
            self._update_note = problem
            return
        self._update_offer = (version, notes_url, reinstall)
        try:
            button = self._main("#update", Button)
        except (NoMatches, IndexError):
            return
        if reinstall and not button.display:
            self.render_event(SessionEvent(
                kind="output", text=f"Update… below reinstalls whyline {version} to restore it."))
        button.display = True
        self._sync_update_button()
        if self._update_timer is None:
            self._update_timer = self.set_interval(1.0, self._sync_update_button)

    def _update_blocked(self) -> bool:
        return self._relay_running() or self._live_relay() is not None

    def _sync_update_button(self) -> None:
        try:
            button = self._main("#update", Button)
        except (NoMatches, IndexError):
            return
        blocked = self._update_blocked()
        button.disabled = blocked or self._update_running
        button.tooltip = update.RELAY_RUNNING if blocked else None

    def _open_update(self) -> None:
        if self._update_offer is None or self._update_running:
            return
        if self._update_blocked():
            self._sync_update_button()
            self.render_event(SessionEvent(kind="error", text=update.RELAY_RUNNING))
            return
        from whyline import __version__

        version, notes_url, reinstall = self._update_offer
        text = update.confirm_text(__version__, version, notes_url, reinstall=reinstall)
        self.push_screen(ConfirmScreen(text, "Update"), self._update_confirmed)

    def _update_confirmed(self, confirmed: bool) -> None:
        if not confirmed or self._update_offer is None:
            return
        if self._update_blocked():
            self.render_event(SessionEvent(kind="error", text=update.RELAY_RUNNING))
            return
        version, _notes, reinstall = self._update_offer
        self._update_running = True
        self._sync_update_button()
        self.render_event(SessionEvent(
            kind="output",
            text="Running: " + " ".join(update.install_argv(version, reinstall=reinstall)),
        ))

        def work() -> None:
            def line(text: str) -> None:
                self.call_from_thread(self.render_event, SessionEvent(kind="output", text=text))

            try:
                code = self._update_install(version, on_line=line, reinstall=reinstall)
            except Exception as error:
                self.call_from_thread(self.render_event, SessionEvent(kind="error", text=str(error)))
                code = 1
            self.call_from_thread(self._update_finished, version, code)

        self.run_worker(work, thread=True)

    def _update_finished(self, version: str, code: int) -> None:
        from whyline import __version__

        self._update_running = False
        if code != 0:
            self.render_event(SessionEvent(kind="error", text=update.failed_text(code, __version__)))
            self._sync_update_button()
            return
        self._update_offer = None
        self._update_installed = True
        self._main("#update", Button).display = False
        self._main("#update-restart", Button).display = True
        self.render_event(SessionEvent(kind="output", text=update.done_text(version)))

    def _restart_console(self) -> None:
        binary, argv = update.RESTART
        self._exec_after = (binary, list(argv))
        # Not action_quit: a running relay is left running, as after a quit
        # with "Leave it running", and the restarted console finds it.
        if self._relay is not None:
            self._relay.stop_following()
        self.exit()

    def _restore_release_task(self) -> bool:
        """Picks the release task back up from the relay's saved pause. The
        in-memory one is lost when the console restarts, which made `done`
        an unknown command. Never while a relay process is running."""
        if getattr(self, "_release_task", None):
            return True
        if self.session.mode != "relay" or (self._relay is not None and self._relay.running()):
            return False
        try:
            info = relay_ops.release_task(self.session.root)
        except Exception:
            info = None
        if info is None:
            return False
        self._release_task = info
        return True

    def _sync_mode_indicator(self) -> None:
        """The subtitle alone was easy to miss, so the current mode is also
        the highlighted mode button and shapes the prompt's placeholder."""
        mode = self.session.mode
        stage = getattr(self._plan_outcome, "stage", "plan") if self._plan_outcome else "plan"
        if self._plan_state == "review":
            suffix = f" · {stage} review"
        elif self._plan_state == "answering":
            suffix = " · answering"
        elif getattr(self, "_release_task", None):
            suffix = " · release"
        elif getattr(self, "_manual_checks", None):
            suffix = f" · manual {self._manual_checks[0].id}"
        else:
            suffix = ""
        if self._awake is not None:
            suffix += f" · Mac kept awake since {self._awake.started:%H:%M}"
        if getattr(self, "_queue_suffix", ""):
            suffix += f" · {self._queue_suffix}"
        self.sub_title = f"mode: {mode}{suffix}"
        for name in _MODES:
            button = self._main(f"#mode-{name}", Button)
            button.variant = "primary" if name == mode else "default"
        if self._plan_state == "review":
            if stage == "synthesis":
                placeholder = 'Type "approve" to write the spec, or say what to change'
            elif stage == "spec":
                placeholder = 'Type "approve" to save the spec and write the plan, or say what to change'
            else:
                placeholder = 'Type "approve", or say what to change (Enter to send)'
        elif self._plan_state == "answering":
            placeholder = "Type your answers (Enter to send)"
        elif getattr(self, "_manual_fail_id", None):
            placeholder = f"Failure note for {self._manual_fail_id} (Enter to send)"
        elif getattr(self, "_manual_checks", None):
            placeholder = (
                f"Manual check {self._manual_checks[0].id}: Pass or Fail, "
                f"or type manual {self._manual_checks[0].id} pass / fail <note>"
            )
        elif getattr(self, "_release_task", None):
            placeholder = 'Type "done" when finished, or "skip"'
        else:
            placeholder = self._placeholder(mode)
        self._main("#prompt", Input).placeholder = placeholder
        self._main("#plan-view", Button).label = {
            "synthesis": "View full",
            "spec": "View spec",
            "plan": "View draft",
        }.get(stage, "View draft")
        # A new saved agent or repo (/model, a switch, Run's setup) reloads
        # the whole bar. Availability alone (/model refresh, a login) rewrites
        # the agent list and leaves an unsaved edit where the user put it.
        if not self._cb_refreshing:
            if self._cb_saved != self._cb_saved_tuple():
                self._cb_refresh()
            else:
                self._cb_refresh_status()
        self._cb_sync_timeout()
        self._main("#attach", Button).disabled = self.session.mode != "chat"
        self._refresh_tray()
        if mode == "agents":
            self._refresh_agents_status()
        self._sync_relay_buttons()
        self._sync_mode_buttons()
        self._sync_file_choice_widgets()

    def _cb_sync_timeout(self) -> None:
        try:
            select = self._main("#cb-timeout", Select)
        except (NoMatches, IndexError):
            return
        if not getattr(select, "is_mounted", False):
            return
        legal = set(getattr(select, "_legal_values", ()))
        target = self.session.chat_timeout_seconds
        if (not legal or target in legal) and select.value != target:
            with self.prevent(Select.Changed):
                select.value = target

    def _sync_mode_buttons(self) -> None:
        """One place decides which bottom-bar buttons are on screen.
        Enable and disable stay in _sync_relay_buttons and the stop path."""
        wanted = set(_MODE_BUTTONS.get(self.session.mode, ())) | set(_SHARED_BUTTONS)
        wanted -= _HIDDEN_SHARED.get(self.session.mode, set())
        if not awake.available():
            wanted.discard("awake")
        self._main("#awake", Button).label = "Awake ●" if self._awake else "Awake"
        controls = self._main("#controls")
        for button in controls.query(Button):
            if button.id in (
                "relay-resolve", "relay-retry-stage", "relay-check-apply", "relay-check-stop", "update", "update-restart",
                "docs-pause-after", *_PAUSE_BUTTONS,
            ):
                continue
            button.display = button.id in wanted
        self._sync_pause_buttons()
        self._fit_controls()
        self._sync_split()
        self._main("#attach").display = self.session.mode == "chat"
        try:
            self._main("#agents-bar").display = self.session.mode == "agents"
        except (NoMatches, IndexError):
            return

    @property
    def _pause_requested(self) -> bool:
        """True only to bridge a click to the relay showing PAUSE."""
        return getattr(self, "_pause_flag", False)

    @_pause_requested.setter
    def _pause_requested(self, value: bool) -> None:
        self._pause_flag = bool(value)
        self._pause_flag_seen = False
        wall = getattr(self, "_wall", None)
        self._pause_flag_since = wall() if value and wall else None

    def _expire_pause_flag(self, kind: str) -> None:
        """Drop the click flag once the relay's own request is gone, or when
        it never showed within _PAUSE_FLAG_SECONDS."""
        if not self._pause_requested:
            return
        if kind == "pausing":
            self._pause_flag_seen = True
        elif kind == "none":
            since = getattr(self, "_pause_flag_since", None)
            late = since is not None and (self._wall() - since).total_seconds() > _PAUSE_FLAG_SECONDS
            if getattr(self, "_pause_flag_seen", False) or late:
                self._pause_requested = False

    def _pause_info(self) -> tuple[str, Any]:
        """The relay's pause state name and details; ("none", None) when it
        cannot be read."""
        try:
            info = relay_ops.pause_state(self.session.root)
            return str(getattr(info, "kind", None) or info.state), info
        except Exception:  # no relay installed, unreadable state
            return "none", None

    def _pause_state_name(self) -> str:
        """The relay's pause state, or "none" when it cannot be read."""
        return self._pause_info()[0]

    def _pausing_text(self, info: Any, fallback_agent: str = "") -> str:
        since = getattr(info, "since", None)
        agent = getattr(info, "agent", "") or fallback_agent or "the agent"
        so_far = ""
        if since is not None:
            secs = int((self._wall() - since).total_seconds())
            so_far = f" ({relay_ops._elapsed(secs)} so far)"
        return f"⏸ Pausing — letting {agent} finish its turn so nothing is lost{so_far}"

    def _paused_text(self, kind: str, info: Any) -> str:
        """The status line for a run paused by the user or cut off; "" for any
        other pause, which keeps today's text."""
        if kind == "paused_by_user":
            task = getattr(info, "task_id", "") or "its task"
            return (
                f"⏸ Paused by you at {task}, round {getattr(info, 'round', 0)} "
                "— press Resume to continue"
            )
        if kind == "cut_off":
            agent = getattr(info, "agent", "") or "the agent"
            try:
                from whyline_relay import state as relay_state

                saved = relay_state.load(self.session.root)
                count = len((saved.cut_off or {}).get("changed_files") or [])
            except Exception:
                count = 0
            noun = "changed file" if count == 1 else "changed files"
            return (
                f"⏸ Paused — {agent}'s turn was cut off; its {count} {noun} are kept. "
                "Press Resume to continue."
            )
        return ""

    def _note_pause_change(self, kind: str, running: bool) -> None:
        """One transcript line each time the pause state changes."""
        before = getattr(self, "_pause_seen", None)
        self._pause_seen = kind
        if before is None or before == kind:
            return
        line = ""
        if kind == "pausing":
            line = "Pause requested…"
        elif kind == "paused_by_user":
            line = "Paused by you."
        elif before == "pausing" and kind == "none" and running:
            line = "Pause withdrawn."
        if line:
            self.render_event(SessionEvent(kind="output", text=line))

    def _show_paused_line(self, kind: str, info: Any, running: bool) -> None:
        """Put the paused text on the status line while nothing else uses it."""
        try:
            thinking = self._main("#thinking", Static)
        except (NoMatches, IndexError):
            return
        text = "" if running or self._busy_text else self._paused_text(kind, info)
        if text:
            thinking.update(text)
            thinking.display = True
            self._paused_line = True
        elif getattr(self, "_paused_line", False):
            self._paused_line = False
            if not self._busy_text and not self._relay_label:
                thinking.display = False

    def _sync_pause_buttons(self) -> None:
        """Pause while a relay runs, Pausing… with Pause now and Keep going
        while it waits for the turn to end. A paused run shows the existing
        Resume instead, so every pause button is hidden then."""
        try:
            shown = {name: self._main(f"#{name}", Button) for name in _PAUSE_BUTTONS}
        except (NoMatches, IndexError):
            return
        running = self.session.mode == "relay" and (
            self._relay_running() or self._live_relay() is not None
        )
        if not running:
            self._pause_requested = False
        kind, info = self._pause_info()
        if running:
            self._expire_pause_flag(kind)
        pausing = running and (self._pause_requested or kind == "pausing")
        shown["pause"].display = running and not pausing
        for name in ("pausing", "pause-now", "pause-cancel"):
            shown[name].display = pausing
        self._fit_controls()
        if self.session.mode == "relay":
            effective = "pausing" if pausing else kind
            self._pause_info_now = (effective, info)
            self._note_pause_change(effective, running)
            self._show_paused_line(effective, info, running)

    def _pause_tick(self) -> None:
        self._quit_if_paused()
        if self.session.mode == "relay":
            self._sync_pause_buttons()
            try:
                self._sync_relay_buttons()  # enables Resume once a run has paused
            except (NoMatches, IndexError):  # a screen is mounting or closing
                pass
            self._battery_tick()
            self._wake_tick()

    def _wake_tick(self) -> None:
        from whyline import relaysafety
        from whyline.console import power

        watch = getattr(self, "_wake_watch", None)
        if watch is None:
            watch = self._wake_watch = power.WakeWatch(time.time, time.monotonic)
        slept = watch.tick()
        if slept is None:
            return
        try:
            if not (self._relay_running() or self._live_relay() is not None):
                return
            mode = relaysafety.load().on_wake
            if mode == "off":
                return
            try:
                agent = relay_ops.pause_state(self.session.root).agent
            except Exception:
                agent = ""
            text = power.wake_message(slept, agent)
            if mode == "pause":
                relay_ops.request_pause(self.session.root)
                self._pause_requested = True
        except Exception:
            return
        self.render_event(SessionEvent(kind="output", text=text))
        if mode == "pause":
            self._sync_pause_buttons()
            return

        def done(pause: bool | None) -> None:
            if pause:
                relay_ops.request_pause(self.session.root)
                self._pause_requested = True
                self._sync_pause_buttons()

        self.push_screen(ConfirmScreen(text, "Pause safely", "Keep going"), done)

    def _battery_tick(self) -> None:
        from whyline import relaysafety
        from whyline.console import power

        watch = getattr(self, "_battery_watch", None)
        if watch is None:
            watch = self._battery_watch = power.LowBatteryWatch()
        running = self._relay_running() or self._live_relay() is not None
        try:
            limit = relaysafety.load().battery_percent if running else None
            percent = watch.check(time.monotonic(), limit, running)
            if percent is None:
                return
            relay_ops.request_pause(self.session.root)
        except Exception:
            return
        self._pause_requested = True
        self.render_event(SessionEvent(kind="output", text=power.message(percent)))
        self._sync_pause_buttons()

    def _ask_pause_now(self) -> None:
        try:
            agent = relay_ops.pause_state(self.session.root).agent
        except Exception:
            agent = ""
        message = (
            f"Cut off {agent or 'the agent'}'s turn now? Its changed files are kept "
            "and the next turn continues from them."
        )

        def done(confirmed: bool | None) -> None:
            if confirmed:
                relay_ops.pause_now(self.session.root)
                self._pause_requested = True
                self._sync_pause_buttons()

        self.push_screen(ConfirmScreen(message, "Pause now"), done)

    def _ask_mark_released(self) -> None:
        """Mark released only marks the release task done; it publishes nothing."""
        task_id = (getattr(self, "_release_task", None) or ("the release task",))[0]
        message = (
            f"Mark {task_id} as released and finish the relay? "
            "Nothing is published by this button."
        )

        def done(answer: str | None) -> None:
            if not getattr(self, "_release_task", None):
                return
            if answer == "run":
                self._open_release_for_task()
            elif answer in ("done", "skip"):
                self._send_with(answer)

        self.push_screen(ReleaseTaskScreen(message, "Mark released"), done)

    def _fit_controls(self) -> None:
        """One row when the bar's buttons fit the window, else packed rows.

        Picks the fewest rows where every row fits; each grid column is as
        wide as its widest button, so a wide window is not spread out."""
        try:
            controls = self._main("#controls")
        except (NoMatches, IndexError):
            return
        widths = [
            max(6, len(str(button.label)) + 2)  # label plus one cell each side
            for button in controls.query(Button)
            if button.display
        ]
        available = controls.size.width or self.size.width
        if sum(widths) <= available or len(widths) < 2:
            controls.set_class(False, "wrap")
            return
        rows = len(widths)
        for tries in range(2, len(widths) + 1):
            columns = -(-len(widths) // tries)
            total = sum(
                max(widths[column::columns]) for column in range(columns)
            )
            if total <= available:
                rows = tries
                break
        columns = -(-len(widths) // rows)
        controls.set_class(True, "wrap")
        controls.styles.grid_size_columns = columns

    def _task_outcomes(self) -> tuple[str, list]:
        """The current or paused task and its round outcomes; empty on any failure."""
        try:
            task = relay_ops.current_task(self.session.root)
            return (task, relay_ops.task_rounds(self.session.root, task)) if task else ("", [])
        except Exception:  # no relay installed, unreadable state or ledger
            return ("", [])

    def _open_issues(self) -> None:
        task, rounds = self._task_outcomes()
        if not rounds:
            return
        if not self._files_on:
            self._files_on = True
            self._sync_split()
            self._cb_fit()
            self.call_after_refresh(self._cb_fit)
        self._select_file_choice("raaid")
        panel = self._main_widget("#raaid-panel")
        if panel is not None:
            panel.show_issues(task)

    def open_raaid_feature(self, slug: str | None = None) -> None:
        if not self._files_on:
            self._files_on = True
            self._sync_split()
            self._cb_fit()
            self.call_after_refresh(self._cb_fit)
        self._select_file_choice("raaid")
        panel = self._main_widget("#raaid-panel")
        if panel is not None:
            panel.show_feature(slug)

    def trigger_raaid_collect(self, root: Path | None = None) -> None:
        target = Path(root or self.session.root)

        def _run() -> None:
            try:
                if self._raaid_collector is not None:
                    result = self._raaid_collector(target)
                else:
                    from whyline.raaid import collect as raaid_collect

                    result = raaid_collect.collect(target)
            except Exception as exc:
                result = SimpleNamespace(added={}, closed={}, problems=[str(exc)])
            try:
                self.call_from_thread(self._finish_raaid_collect, result)
            except Exception:
                pass

        self.run_worker(_run, thread=True, exclusive=False, group="raaid-collect")

    def _finish_raaid_collect(self, result: Any) -> None:
        added_line = _format_raaid_added(getattr(result, "added", None) or {})
        if added_line:
            self.render_event(SessionEvent(kind="output", text=added_line))
        for problem in getattr(result, "problems", None) or []:
            text = str(problem).strip()
            if text and text not in self._raaid_seen_problems:
                self._raaid_seen_problems.add(text)
                self.render_event(SessionEvent(kind="output", text=f"RAAID: {text}"))
        panel = self._main_widget("#raaid-panel")
        if panel is not None and getattr(panel, "is_mounted", False):
            panel.reload()

    def _sync_relay_buttons(self) -> None:
        """Plan and Set up only make sense in Relay mode; Resume only when a
        run is paused and nothing is running."""
        in_relay = self.session.mode == "relay"
        running = self._relay is not None and self._relay.running()
        releasing = self._release_running()
        self._main("#relay-run", Button).disabled = not in_relay or running or releasing
        self._main("#relay-plan", Button).disabled = not in_relay
        self._main("#relay-setup", Button).disabled = not in_relay
        self._main("#relay-release", Button).disabled = (
            not in_relay
            or releasing
            or (running and not getattr(self, "_release_task", None))
        )
        self._main("#relay-rehearse", Button).disabled = (
            not in_relay
            or releasing
            or (running and not getattr(self, "_release_task", None))
        )
        try:
            paused = in_relay and relay_ops.paused_run(self.session.root)
        except Exception:  # no relay installed, unreadable state: not resumable
            paused = False
        try:
            stale = relay_ops.stale_pause(self.session.root) if paused else None
        except Exception:
            stale = None
        self._main("#relay-issues", Button).disabled = not (in_relay and self._task_outcomes()[1])
        self._main("#relay-check", Button).disabled = not (
            in_relay
            and (running or bool(paused) or self._live_relay() is not None)
            and not getattr(self, "_check_active", False)
        )
        self._main("#relay-check-stop", Button).display = (
            in_relay and bool(getattr(self, "_check_active", False))
        )
        self._main("#relay-check-apply", Button).display = (
            in_relay and getattr(self, "_check_result", None) is not None
        )
        resume = self._main("#relay-resume", Button)
        label_before = str(resume.label)
        if getattr(self, "_release_task", None):
            resume.label = MARK_RELEASED
            resume.disabled = running
            self._stale_pause = None
        elif getattr(self, "_manual_checks", None):
            resume.label = "Resume"
            resume.disabled = True
            self._stale_pause = None
        elif getattr(self, "_manual_passed", False):
            resume.label = "Resume"
            resume.disabled = running
            self._stale_pause = None
        elif stale:
            resume.label = "Clear old run"
            self._stale_pause = stale
            resume.disabled = not paused or running
        else:
            resume.label = "Resume"
            self._stale_pause = None
            resume.disabled = not paused or running
        if releasing:
            resume.disabled = True
        if str(resume.label) != label_before:
            # A width:auto button keeps its old width after a label change
            # (Textual 2.1), so "Release done…" showed as "Releas".
            resume.refresh(layout=True)
            self._fit_controls()

        try:
            self._main("#pause-actions").display = (
                in_relay
                and bool(paused)
                and not running
                and not getattr(self, "_release_task", None)
                and not getattr(self, "_manual_checks", None)
            )
            if self._main("#pause-actions").display:
                self._sync_continue_buttons()
        except (NoMatches, IndexError):
            pass

        try:
            resolve = self._main("#relay-resolve", Button)
        except (NoMatches, IndexError):
            resolve = None

        try:
            retry_stage = self._main("#relay-retry-stage", Button)
        except (NoMatches, IndexError):
            retry_stage = None

        show_resolve = False
        show_retry_stage = False
        if in_relay and not getattr(self, "_release_task", None):
            has_preflight_fails = bool(getattr(self, "_resume_fail_lines", None))
            has_diagnosed_pause = False
            if paused and not stale:
                try:
                    from whyline_relay import state as relay_state
                    from whyline.console import recovery

                    st = None
                    try:
                        st = relay_state.load(self.session.root)
                    except Exception:
                        pass
                    reason = st.paused_reason if st and st.paused_reason else ""
                    diag = recovery.diagnose(
                        self.session.root,
                        fail_lines=getattr(self, "_resume_fail_lines", []),
                        pause_reason=reason,
                    )
                    if diag:
                        has_diagnosed_pause = True
                except Exception:
                    pass
            show_resolve = has_preflight_fails or has_diagnosed_pause

            if paused and not running:
                try:
                    from whyline_relay import state as relay_state
                    from whyline.console import adapters

                    st = relay_state.load(self.session.root)
                    if st is not None and st.paused_reason:
                        if adapters.failure_kind(st.paused_reason) == "visit-cap":
                            show_retry_stage = True
                except Exception:
                    pass

        if resolve is not None:
            resolve.display = show_resolve
            resolve.disabled = not show_resolve or running or getattr(self, "_resolve_running", False)

        if retry_stage is not None:
            retry_stage.display = show_retry_stage
            retry_stage.disabled = not show_retry_stage or running or self._recovering_pause

    def _placeholder(self, mode: str) -> str:
        if mode == "relay":
            return "Relay: run (guided), doctor, status, start, resume (Enter to run)"
        if mode == "agents":
            return "Agents: list, run <name>, edit <name>, delete <name>, history <name>, pause/resume/accept <name>"
        if mode == "assistant":
            return "Use the buttons above, or message the bot on Telegram."
        if mode in ("workflows", "research"):
            return "Use the buttons above."
        agent = self.session.agent or "claude"
        return f"Message {agent}... (Enter to send)"

    def _refresh_agents_status(self) -> None:
        from whyline.agents import launchd, service

        mac = launchd.supported()
        try:
            self._main("#agents-scheduler", Button).disabled = not mac
        except (NoMatches, IndexError):
            pass
        on = mac and self._scheduler_on()
        try:
            # Short so Agents' row fits 80 columns with Awake; the status bar spells it out.
            self._main("#agents-scheduler", Button).label = "Schedule ●" if on else "Schedule"
        except (NoMatches, IndexError):
            pass
        if not mac:
            text = launchd.NEEDS_MACOS
        elif on:
            try:
                nxt = _next_scheduled(service.rows(self.session.root))
            except Exception as error:
                text = f"Scheduler: on · {error}"
            else:
                text = f"Scheduler: on · next: {nxt}" if nxt else "Scheduler: on"
        else:
            text = "Scheduler: off — turn it on to run agents on a schedule"
        from whyline.console import agents_screens

        waiting = self._pending_approvals()
        if waiting:
            text = agents_screens.waiting_text(waiting)
        try:
            button = self._main("#agents-approvals", Button)
            button.display = bool(waiting)
            button.label = f"Approvals {len(waiting)}"
        except (NoMatches, IndexError):
            pass
        try:
            self._main("#agents-status", Static).update(text)
        except (NoMatches, IndexError):
            return

    def _pending_approvals(self) -> list:
        from whyline.tools import approvals

        try:
            return approvals.pending()
        except Exception:
            return []

    def _approvals_tick(self) -> None:
        if self.session.mode == "agents":
            self._refresh_agents_status()

    def _open_approvals(self) -> None:
        from whyline.console import agents_screens

        self.push_screen(agents_screens.ApprovalsScreen(), lambda _: self._refresh_agents_status())

    def _open_inbox(self) -> None:
        from whyline.console.inbox_screen import IdeaInboxScreen

        self.push_screen(IdeaInboxScreen())

    def _open_ideas(self) -> None:
        from whyline.console.ideas_screen import IdeasScreen

        self.push_screen(IdeasScreen())

    def _open_tools(self) -> None:
        from whyline.console.tools_screens import ToolsScreen

        self.push_screen(ToolsScreen())

    def _open_assistant(self) -> None:
        from whyline.console.assistant_screen import AssistantScreen

        self.push_screen(AssistantScreen())

    def _open_workflows_library(self, select: str | None = None) -> None:
        from whyline.console.workflows_screens import LibraryScreen

        self.push_screen(LibraryScreen(self.session.root, select))

    def _open_workflows_runs(self) -> None:
        from whyline.console.workflows_screens import RunsScreen

        self.push_screen(RunsScreen(None, self.session.root))

    def _open_workflows_new(self) -> None:
        from whyline.console.workflows_screens import NewWorkflowScreen

        def created(name: str | None) -> None:
            if name:
                self._open_workflows_library(name)

        self.push_screen(NewWorkflowScreen(self.session.root), created)

    def _open_jobs(self) -> None:
        from whyline.console.jobs_screens import JobsHomeScreen

        self.push_screen(JobsHomeScreen())

    def _check_inbox(self) -> None:
        from whyline.console.inbox_screen import _doctor_text

        self.render_event(SessionEvent(kind="output", text=_doctor_text()))

    def _open_new_agent(self, existing=None, delivery=None, *, editing_id=None,
                        lock_name: bool = False, template: str | None = None,
                        allow_back: bool = False) -> None:
        from whyline.agents import templates
        from whyline.console import agents_screens, relay_ops

        if existing is None and delivery is None and editing_id is None and not allow_back:
            self._editing_agent_id = None
            self._template_agent_name = None
            self._new_agent_allow_back = False
            try:
                items = templates.list_templates()
            except Exception as error:
                self.render_event(SessionEvent(kind="error", text=str(error)))
                return
            self.push_screen(
                agents_screens.AgentTemplateScreen(items),
                self._new_agent_template_chosen,
            )
            return

        if (
            editing_id is None
            and template is None
            and existing is not None
            and existing.path.is_file()
        ):
            editing_id = existing.agent_id
        self._editing_agent_id = editing_id
        self._template_agent_name = template
        self._new_agent_allow_back = allow_back
        kwargs: dict = {
            "existing": existing,
            "delivery": delivery,
            "lock_name": lock_name,
        }
        if _accepts_kwarg(agents_screens.NewAgentScreen, "template"):
            kwargs["template"] = template
        if _accepts_kwarg(agents_screens.NewAgentScreen, "allow_back"):
            kwargs["allow_back"] = allow_back
        if _accepts_kwarg(agents_screens.NewAgentScreen, "is_edit"):
            kwargs["is_edit"] = editing_id is not None
        self.push_screen(
            agents_screens.NewAgentScreen(
                self.session.root,
                relay_ops.cached_agent_status(self.session.root),
                **kwargs,
            ),
            self._new_agent_done,
        )

    def _new_agent_template_chosen(self, chosen: str | None) -> None:
        if chosen is None:
            return
        if chosen in ("", "blank"):
            self._open_new_agent(allow_back=True)
            return
        template_name = chosen.removeprefix("template:")
        from whyline.agents import templates

        try:
            defn = templates.build(template_name)
        except Exception as error:
            self.render_event(SessionEvent(kind="error", text=str(error)))
            return
        self._open_new_agent(existing=defn, template=template_name, allow_back=True)

    def _new_agent_done(self, form) -> None:
        if form == "back":
            self._editing_agent_id = None
            self._template_agent_name = None
            self._new_agent_allow_back = False
            self._open_new_agent()
            return
        if form is None:
            self._editing_agent_id = None
            self._template_agent_name = None
            self._new_agent_allow_back = False
            return
        from whyline.agents import deliver, deliveries, service, state, telegram, templates
        from whyline.console import agents_screens

        defn, delivery = form.defn, form.delivery
        old_id = getattr(self, "_editing_agent_id", None)
        template_name = getattr(self, "_template_agent_name", None)
        allow_back = bool(getattr(self, "_new_agent_allow_back", False))

        def decided(choice) -> None:
            if choice != "save":
                # Back: reopen the form with everything that was typed,
                # still editing the agent that was opened.
                self._open_new_agent(
                    existing=defn,
                    delivery=delivery,
                    editing_id=old_id,
                    lock_name=True,
                    template=template_name,
                    allow_back=allow_back,
                )
                return
            try:
                if template_name:
                    if _accepts_kwarg(templates.create, "defn"):
                        saved = templates.create(
                            template_name, defn.name, defn.workdir or None, defn=defn,
                        )
                    else:
                        saved = templates.create(
                            template_name, defn.name, defn.workdir or None,
                        )
                    defn_out = saved if saved is not None else defn
                    if defn_out.path.is_file():
                        conn = state.connect()
                        try:
                            state.accept(conn, defn_out)
                        finally:
                            conn.close()
                else:
                    service.save_new(defn)
                    defn_out = defn
                if defn_out.gate:  # the check-in goes through the call `agents checkin add` makes
                    defn_out = service.save_checkin(
                        f"{defn_out.kind}:{defn_out.name}", gate=defn_out.gate,
                        gate_args=defn_out.gate_args,
                        every_minutes=defn_out.trigger.every_minutes or None,
                        active_hours=defn_out.active_hours, silent=defn_out.silent,
                        repo_root=self.session.root)
                deliveries.save(
                    defn_out.agent_id,
                    delivery,
                    known_chats=set(telegram.known_chats()),
                )
                if old_id and old_id != defn_out.agent_id:
                    # The new name is a new file. Retire the original so it
                    # does not stay accepted and runnable beside the new one.
                    _retire_replaced_agent(self.session.root, old_id, defn_out.path)
                    deliveries.remove(old_id)
            except Exception as error:
                self.render_event(SessionEvent(kind="error", text=str(error)))
                return
            shown = defn_out.path.as_posix().replace(Path.home().as_posix(), "~")
            self.render_event(SessionEvent(
                kind="output",
                text=f"Saved {defn_out.label} ({shown}) and accepted it on this Mac.",
            ))
            self._editing_agent_id = None
            self._template_agent_name = None
            self._new_agent_allow_back = False
            self._refresh_agents_status()

        text = service.describe(defn)
        extra = deliver.describe(delivery)
        if extra:
            text = text.rstrip() + " " + extra
        self.push_screen(
            agents_screens.ReviewScreen(defn, text, self._scheduler_on()),
            decided,
        )

    def _scheduler_on(self) -> bool:
        from whyline.agents import launchd

        if not launchd.supported():
            return False
        try:
            return bool(launchd.status().loaded)
        except Exception:
            return False

    def _toggle_scheduler(self) -> None:
        from whyline.agents import launchd

        if not launchd.supported():
            return
        if self._scheduler_on():
            self.push_screen(
                ConfirmScreen(
                    "Turn the scheduler off? Scheduled and folder agents stop until you turn it on again.",
                    "Turn off",
                ),
                self._scheduler_turned_off,
            )
            return
        try:
            launchd.turn_on()
        except Exception as error:
            self.render_event(SessionEvent(kind="error", text=str(error)))
            return
        self._scheduler_said(on=True)
        self._refresh_agents_status()

    def _scheduler_said(self, *, on: bool) -> None:
        """Say plainly what the switch just did, for every agent on this Mac."""
        from whyline.agents import service

        try:
            text = service.scheduler_summary(service.rows(self.session.root), on=on)
        except Exception:
            text = service.scheduler_summary([], on=on) if not on else "Scheduler on."
        self.render_event(SessionEvent(kind="output", text=text))

    def _scheduler_turned_off(self, yes: bool) -> None:
        if not yes:
            return
        from whyline.agents import launchd

        try:
            launchd.turn_off()
        except Exception as error:
            self.render_event(SessionEvent(kind="error", text=str(error)))
            return
        self._scheduler_said(on=False)
        self._refresh_agents_status()

    def _open_agents_list(self, follow: str = "detail") -> None:
        from whyline.agents import service
        from whyline.console.agents_screens import AgentsListScreen

        try:
            rows = service.rows(self.session.root)
        except Exception as error:
            self.render_event(SessionEvent(kind="error", text=str(error)))
            return
        self.push_screen(AgentsListScreen(rows), lambda name: self._agent_picked(name, follow))

    def _agent_picked(self, name: str | None, follow: str) -> None:
        if not name:
            return
        if name.startswith("delete-file:"):
            self._confirm_delete_file(Path(name.removeprefix("delete-file:")))
            return
        self._agents_name = name
        if follow == "history":
            self._open_runs(name)
        else:
            self._open_detail(name)

    def _open_agents_runs(self) -> None:
        if self._agents_name:
            self._open_runs(self._agents_name)
        else:
            self._open_agents_list(follow="history")

    def _open_detail(self, name: str) -> None:
        from whyline.agents import service
        from whyline.console.agents_screens import AgentDetailScreen

        try:
            row = named_row(name, self.session.root)
            text = service.describe(row.defn)
        except Exception as error:
            self.render_event(SessionEvent(kind="error", text=str(error)))
            return
        self._agents_name = name
        self.push_screen(
            AgentDetailScreen(row, text),
            lambda action: self._agent_action(name, action),
        )

    def _open_runs(self, name: str) -> None:
        from whyline.agents import service
        from whyline.console.agents_screens import RunsScreen

        try:
            row = named_row(name, self.session.root)
            runs = service.history(name, self.session.root)
        except Exception as error:
            self.render_event(SessionEvent(kind="error", text=str(error)))
            return
        self._agents_name = name
        holder: dict = {}
        screen = RunsScreen(
            row.defn.label, runs,
            on_resend=lambda run_id: self._agent_resend(name, run_id, holder.get("screen")))
        holder["screen"] = screen
        self.push_screen(screen)

    def _agent_resend(self, name: str, run_id: str, screen=None) -> None:
        from whyline.agents import deliver, records, service

        root = self.session.root

        def work() -> None:
            status = ""
            try:
                label = service.find(name, root).label
            except Exception:
                label = name
            try:
                results = service.resend(name, root, run_id)
                text = "  ".join(
                    f"{r['to']} {'✓' if r['ok'] else '✗'}" + ("" if r["ok"] else f" {r['detail']}")
                    for r in results) or "Nothing was sent: no deliveries set."
                record = records.load(run_id)
                if record is not None:
                    status = deliver.status_text(record)
                elif results:
                    status = "delivered: " + text
                event = SessionEvent(kind="output", text=f"{label}: resent — {text}")
            except Exception as error:
                text = str(error)
                event = SessionEvent(kind="error", text=f"{label}: resend failed — {text}")

            def apply() -> None:
                self.render_event(event)
                if screen is not None and screen.is_attached:
                    screen.resend_done(run_id, text, status)

            self.call_from_thread(apply)

        self.run_worker(work, thread=True)

    def _agent_action(self, name: str, action: str | None) -> None:
        from whyline.agents import service

        if not action:
            return
        if action == "run":
            self._open_run_agent(name)
            return
        if action == "history":
            self._open_runs(name)
            return
        if action == "edit":
            try:
                existing = service.find(name, self.session.root)
            except Exception as error:
                self.render_event(SessionEvent(kind="error", text=str(error)))
                return
            self._open_new_agent(existing=existing)
            return
        if action == "delete":
            self._confirm_delete_agent(name)
            return
        if action == "accept":
            from whyline.console.agents_screens import AcceptCallChangesScreen, changed_called_agents

            try:
                defn = service.find(name, self.session.root)
            except Exception:
                defn = None
            changed = changed_called_agents(defn, self.session.root) if defn is not None else []
            if defn is not None and changed:
                def _after_accept(answer: str | None) -> None:
                    if answer == "accept":
                        self.render_event(agents_command_event(self.session, f"accept {name}"))
                        self._refresh_agents_status()

                self.push_screen(
                    AcceptCallChangesScreen(defn, changed, self.session.root),
                    _after_accept,
                )
                return
            self.render_event(agents_command_event(self.session, f"accept {name}"))
            self._refresh_agents_status()
            return
        if action in ("pause", "resume"):
            self.render_event(agents_command_event(self.session, f"{action} {name}"))
            self._refresh_agents_status()

    def _confirm_delete_file(self, path: Path) -> None:
        """A broken agent file: not a valid agent, so delete_agent can't
        find it. Ask, then remove only that file."""
        shown = path.as_posix().replace(Path.home().as_posix(), "~", 1)

        def confirmed(yes: bool) -> None:
            if not yes:
                return
            try:
                path.unlink()
            except OSError as error:
                self.render_event(SessionEvent(kind="error", text=str(error)))
                return
            self.render_event(SessionEvent(kind="output", text=f"Deleted {shown}."))
            self._refresh_agents_status()

        self.push_screen(
            ConfirmScreen(f"Delete {shown}? It isn't a valid agent, so nothing runs from it.", "Delete"),
            confirmed,
        )

    def _confirm_delete_agent(self, name: str) -> None:
        from whyline.agents import service

        try:
            label = named_row(name, self.session.root).defn.label
        except Exception as error:
            self.render_event(SessionEvent(kind="error", text=str(error)))
            return

        def confirmed(yes: bool) -> None:
            if not yes:
                return
            try:
                service.delete(name, self.session.root)
            except Exception as error:
                self.render_event(SessionEvent(kind="error", text=str(error)))
                return
            if self._agents_name == name:
                self._agents_name = None
            self.render_event(SessionEvent(kind="output", text=f"Deleted {label}."))
            self._refresh_agents_status()

        self.push_screen(
            ConfirmScreen(
                f"Delete {label}? Its schedule stops and its file is removed.",
                "Delete",
            ),
            confirmed,
        )

    def _open_run_agent(self, name: str) -> None:
        from whyline.console.agents_screens import RunNowScreen

        try:
            defn = named_row(name, self.session.root).defn
        except Exception as error:
            self.render_event(SessionEvent(kind="error", text=str(error)))
            return

        def on_close(request_text: str | None) -> None:
            if request_text is None:
                return
            self._agent_run(name, request=request_text)

        self.push_screen(RunNowScreen(defn.label, getattr(defn, "starters", ())), on_close)

    def _agents_command(self, text: str) -> None:
        import re

        parts = text.split()
        if len(parts) >= 2 and parts[0] == "run":
            match = re.match(r"^\S+\s+(\S+)(?:\s+([\s\S]*))?$", text.strip())
            req = match.group(2) if match and match.group(2) else ""
            self._agent_run(parts[1], request=req)
            return
        if len(parts) == 2 and parts[0] == "history":
            self._open_runs(parts[1])
            return
        if len(parts) == 2 and parts[0] == "edit":
            self._agent_action(parts[1], "edit")
            return
        if len(parts) == 2 and parts[0] == "delete":
            self._confirm_delete_agent(parts[1])  # always asks first
            return
        self.render_event(agents_command_event(self.session, text))
        if parts and parts[0] in ("list", "pause", "resume", "accept"):
            self._refresh_agents_status()

    def _agent_run(self, name: str, *, request: str = "") -> None:
        from whyline.agents import records, service

        token = object()
        self._dispatch_token = token
        self._set_busy(True, f"agent {name}")
        root = self.session.root

        def in_thread() -> None:
            def progress(line: str) -> None:
                self.call_from_thread(self._agent_progress, line, token)

            try:
                if request:
                    rec = service.run_now(name, root, request=request, progress=progress)
                else:
                    rec = service.run_now(name, root, progress=progress)
            except Exception as error:
                self.call_from_thread(self._agent_failed, error, token)
                return
            final = ""
            try:
                final = records.read_final(rec.run_id)
            except OSError:
                final = ""
            self.call_from_thread(self._agent_done, name, rec, final, token)

        self.run_worker(in_thread, thread=True)

    def _agent_progress(self, line: str, token: object) -> None:
        if token is not self._dispatch_token:
            return
        self.render_event(SessionEvent(kind="output", text=f"agent · {line}"))
        self._busy_text = f"agent: {line}"

    def _agent_failed(self, error: BaseException, token: object) -> None:
        if token is not self._dispatch_token:
            return
        self._set_busy(False)
        self.render_event(SessionEvent(kind="error", text=str(error)))

    def _agent_done(self, name: str, rec, final: str, token: object) -> None:
        if token is not self._dispatch_token:
            return
        self._set_busy(False)
        self.render_event(SessionEvent(kind="output", text=run_result_text(name, rec)))
        shown = (final or "").strip()
        if shown:
            self.render_event(SessionEvent(kind="output", text=shown))
        self._refresh_agents_status()

    def _cb_load_chain(self) -> tuple[str, ...]:
        """The saved chain, unfiltered. A bad config is not an empty chain."""
        from whyline_relay import config as relay_config

        try:
            chain = tuple(relay_ops.read_backup(self.session.root))
        except (relay_config.ConfigError, OSError) as error:
            self._cb_backup_unreadable = str(error)
            return ()
        self._cb_backup_unreadable = None
        return chain

    def _cb_saved_tuple(self) -> tuple[str, str, str, tuple[str, ...]]:
        from whyline import model

        agent, model_name = model.resolve(self.session.root)
        return (agent, model_name, _short_path(self.session.root), self._cb_load_chain())

    def _cb_current(self) -> tuple[str, str, str, tuple[str, ...]]:
        raw = self._main("#cb-agent", Select).value
        if raw == _CB_BACKUP_MENU:
            raw = self._cb_agent_shown or ""
        if isinstance(raw, str) and raw.startswith("!"):
            agent = raw[1:]
        elif isinstance(raw, str):
            agent = raw
        else:
            agent = ""
        return (
            agent,
            self._cb_model_text(),
            self._main("#cb-repo", Input).value,
            self._cb_chain,
        )

    def _cb_model_text(self) -> str:
        """The model id: the dropdown's value, or the Other box when chosen."""
        value = self._main("#cb-model", Select).value
        if value == _CB_OTHER:
            return self._main("#cb-model-other", Input).value.strip()
        return value if isinstance(value, str) else ""

    def _cb_model_options(self, agent: str, saved: str) -> list[tuple[str, str]]:
        options = [("default", "")]
        listed = relay_ops.model_options_for_agent(agent) or []
        options.extend((label, value) for label, value in listed if value)
        if saved and saved not in {value for _, value in options}:
            options.append((f"{saved} (saved)", saved))
        options.append(("Other…", _CB_OTHER))
        return options

    def _cb_set_model(self, agent: str, model_name: str) -> None:
        """Show `agent`'s models with `model_name` chosen, Other box closed."""
        select = self._main("#cb-model", Select)
        other = self._main("#cb-model-other", Input)
        with self.prevent(Select.Changed, Input.Changed):
            select.set_options(self._cb_model_options(agent, model_name))
            select.value = model_name
            other.value = ""
        other.display = False
        select.display = True
        self._cb_model_prev = model_name

    def _cb_cancel_other(self) -> None:
        """Esc or an empty Other box: back to the previous choice."""
        select = self._main("#cb-model", Select)
        other = self._main("#cb-model-other", Input)
        legal = getattr(select, "_legal_values", ())
        with self.prevent(Select.Changed, Input.Changed):
            other.value = ""
            if self._cb_model_prev in legal:
                select.value = self._cb_model_prev
        other.display = False
        select.display = True
        select.focus()
        self._cb_mark_save()

    def _cb_backup_detail(self, name: str, status: dict) -> str:
        info = status.get(name) or {}
        if info.get("available"):
            return "available"
        return str(info.get("hint") or info.get("label") or "unavailable")

    def _cb_backup_options(self, saved_chain: tuple[str, ...], primary: str) -> list[tuple[str, str]]:
        """Automatic, None, installed agents, then Manage and maybe Reset.

        A saved name `relay_agents` does not list is appended before Manage
        so the closed control can still show that head.
        """
        from whyline import account
        from whyline_relay import failover

        root = self.session.root
        status = account.agent_status(root)
        if saved_chain:
            resolved = " → ".join(saved_chain)
        else:
            usable = relay_ops.usable_agents(root, status)
            staged = relay_ops.staged_backup(primary, usable)
            resolved = " → ".join(staged) if staged else "none"
        options: list[tuple[str, str]] = [
            (f"Automatic · {resolved}", "automatic"),
            ("None — no fallback", "none"),
        ]
        installed = [
            name
            for name in relay_ops.relay_agents(root)
            if provider_enabled(status.get(name))
        ]
        names = installed + [name for name in saved_chain if name not in installed]
        for name in names:
            options.append((f"{name} — {self._cb_backup_detail(name, status)}", name))
        options.append(("Manage chain…", "manage"))
        try:
            effective = failover.resolve_chat_agent(root, primary)
        except (OSError, ValueError):
            effective = primary
        if effective != primary:
            options.append((f"Reset failover (back to {primary})", "reset"))
        return options

    def _cb_set_backup_closed(self, select: Select, text: str) -> None:
        try:
            select.query_one("#label", Static).update(Text(text))
        except (NoMatches, IndexError):
            return

    def _cb_sync_backup_closed(self) -> None:
        """Head (and +N) for a saved chain. Automatic keeps its own row."""
        try:
            select = self._main("#cb-backup", Select)
            more = self._main("#cb-backup-more", Static)
        except (NoMatches, IndexError):
            return
        if self._cb_backup_unreadable:
            self._cb_set_backup_closed(select, self._cb_backup_unreadable)
            more.update("")
            more.display = False
            self._cb_after_backup_sync()
            return
        value = self._cb_backup_real
        chain = self._cb_chain
        if value == "automatic":
            prompt = "Automatic"
            for option, option_value in select._options:
                if option_value == "automatic":
                    prompt = str(option)
                    break
            self._cb_set_backup_closed(select, prompt)
            extra = 0
        elif not chain or value == "none":
            self._cb_set_backup_closed(select, "None")
            extra = 0
        else:
            self._cb_set_backup_closed(select, chain[0])
            extra = len(chain) - 1
        if extra:
            more.update(f"+{extra}")
            more.display = True
        else:
            more.update("")
            more.display = False
        self._cb_after_backup_sync()

    def _cb_bak_head(self) -> str:
        """What the narrow agent row says after `bak`.

        An empty chain is `none`. Automatic, while it is still the unsaved
        selection, prefixes that head with `auto`.
        """
        head = self._cb_chain[0] if self._cb_chain else "none"
        if self._cb_backup_real == "automatic":
            return f"auto {head}"
        return head

    def _cb_after_backup_sync(self) -> None:
        """Keep Backup off the row below 80, and refresh the agent menu."""
        if self.size.width < 80:
            try:
                self._main("#cb-backup-label", Label).display = False
                self._main("#cb-backup", Select).display = False
                self._main("#cb-backup-more", Static).display = False
            except (NoMatches, IndexError):
                pass
        self._cb_sync_agent_menu()

    def _cb_sync_agent_menu(self) -> None:
        """Below 80 each agent row names the backup head and offers Backup…"""
        try:
            select = self._main("#cb-agent", Select)
        except (NoMatches, IndexError):
            return
        from whyline import account

        status = account.agent_status(self.session.root)
        base = _cb_select_options(status)
        if self.size.width < 80:
            head = self._cb_bak_head()
            options = [
                (f"{_cb_agent_name(value)} · bak {head}", value)
                for _prompt, value in base
            ]
            options.append(("Backup…", _CB_BACKUP_MENU))
        else:
            options = list(base)
        listed = [
            (str(prompt), value)
            for prompt, value in select._options
            if value is not Select.BLANK
        ]
        if listed == options:
            return
        shown = select.value
        if shown == _CB_BACKUP_MENU:
            shown = self._cb_agent_shown
        chosen = _cb_match_option(shown, base)
        with self.prevent(Select.Changed):
            select.set_options(options)
            if select.value != chosen:
                select.value = chosen

    def _cb_restore_agent_select(self) -> None:
        """Put the agent menu back on the real agent after Backup…"""
        select = self._main("#cb-agent", Select)
        name = self._cb_agent_shown
        if not isinstance(name, str) or not name or name == _CB_BACKUP_MENU:
            name = self._cb_saved[0] if self._cb_saved else "claude"
        legal = set(getattr(select, "_legal_values", ()))
        target = name if name in legal else f"!{name}"
        if target not in legal:
            for _prompt, value in select._options:
                if value != _CB_BACKUP_MENU and value is not Select.BLANK:
                    target = value
                    break
            else:
                return
        with self.prevent(Select.Changed):
            if select.value != target:
                select.value = target

    def _cb_show_backup(self, chain: tuple[str, ...], real: str | None = None) -> None:
        """Show `chain` on the backup control. Does not post Select.Changed."""
        self._cb_chain = tuple(chain)
        select = self._main("#cb-backup", Select)
        legal = set(getattr(select, "_legal_values", ()))
        if real is None:
            real = chain[0] if chain else "none"
        self._cb_backup_real = real
        shown = real if real in legal else ("none" if "none" in legal else None)
        if shown is not None and select.value != shown:
            select.value = shown
        self._cb_sync_backup_closed()

    def _cb_choose_backup(self, value: str) -> None:
        """The chain this value would write. Manage and Reset never get here."""
        saved_chain = self._cb_saved[3] if self._cb_saved else ()
        primary = self._cb_saved[0] if self._cb_saved else "claude"
        if value == "automatic":
            if saved_chain:
                self._cb_chain = tuple(saved_chain)
            else:
                from whyline import account

                status = account.agent_status(self.session.root)
                usable = relay_ops.usable_agents(self.session.root, status)
                self._cb_chain = tuple(
                    relay_ops.staged_backup(primary, usable)
                )
        elif value == "none":
            self._cb_chain = ()
        else:
            self._cb_chain = _cb_dedupe((value, *self._cb_chain))
        self._cb_backup_real = value
        self._cb_sync_backup_closed()

    def _cb_restore_backup_select(self) -> None:
        select = self._main("#cb-backup", Select)
        previous = self._cb_backup_real
        legal = set(getattr(select, "_legal_values", ()))
        if previous not in legal:
            previous = "none" if "none" in legal else select._options[0][1]
        with self.prevent(Select.Changed):
            if select.value != previous:
                select.value = previous
        self._cb_sync_backup_closed()

    def _cb_reload_backup_options(self) -> None:
        """Rebuild Backup rows from the saved chain. Keep the real value.

        `set_options` snaps to the first row. The real value goes back
        afterwards, and the closed prompt is the head, not that row.
        """
        try:
            select = self._main("#cb-backup", Select)
        except (NoMatches, IndexError):
            return
        saved_chain = self._cb_saved[3] if self._cb_saved else ()
        primary = self._cb_saved[0] if self._cb_saved else "claude"
        shown = self._cb_backup_real
        self._cb_refreshing = True
        try:
            with self.prevent(Select.Changed):
                select.set_options(self._cb_backup_options(saved_chain, primary))
                legal = set(getattr(select, "_legal_values", ()))
                if shown not in legal:
                    shown = "none" if "none" in legal else select._options[0][1]
                    self._cb_backup_real = shown
                if select.value != shown:
                    select.value = shown
        finally:
            self._cb_refreshing = False
        self._cb_sync_backup_closed()

    def _cb_sync_failover(self) -> None:
        """`using {effective}` when chat has switched. Hidden on the primary."""
        from whyline_relay import failover

        try:
            label = self._main("#cb-failover", Label)
        except (NoMatches, IndexError):
            return
        primary = self._cb_saved[0] if self._cb_saved else ""
        effective = primary
        if primary:
            try:
                effective = failover.resolve_chat_agent(self.session.root, primary)
            except (OSError, ValueError):
                effective = primary
        if not primary or effective == primary:
            label.update("")
            label.display = False
        else:
            label.update(f"using {effective}")
            label.display = True
        # The label is about twelve columns. Give them back before the next paint.
        self._cb_fit()

    def _cb_reset_failover(self) -> None:
        """Clear the saved primary's chat override. Leave the chain and roles.

        The primary is the saved agent. An unsaved Agent edit is not the
        chat that failover switched. A live job does not clear.
        """
        if self._cb_chain_busy():
            self.render_event(SessionEvent(kind="error", text=RESET_BUSY_TEXT))
            return
        root = self.session.root
        primary = self._cb_saved[0] if self._cb_saved else "claude"
        chain = self._cb_saved[3] if self._cb_saved else ()
        try:
            clear_chat_override(root, primary)
        except OSError as error:
            self.render_event(SessionEvent(kind="error", text=str(error)))
            return
        self._cb_reload_backup_options()
        self._cb_sync_failover()
        self.render_event(SessionEvent(
            kind="output", text=reset_failover_text(primary, chain),
        ))

    def _cb_chain_busy(self) -> bool:
        if self._busy_text or self._plan_state or self._relay_running():
            return True
        try:
            return relay_ops.live_run(self.session.root) is not None
        except (OSError, ValueError):
            return False

    def _cb_open_chain_editor(self) -> None:
        from whyline import account
        from whyline.console.chain_editor import BackupChainScreen

        root = self.session.root
        try:
            installed = relay_ops.relay_agents(root)
        except (OSError, ValueError):
            installed = []
        status = account.agent_status(root)
        agents = [
            name for name in installed if provider_enabled(status.get(name))
        ]
        # Saved names stay unfiltered so a disabled head remains a stale row.
        chain = list(self._cb_chain)
        primary = self._cb_saved[0] if self._cb_saved else "claude"

        def fill() -> list[str]:
            current = account.agent_status(root)
            usable = [
                name
                for name in relay_ops.usable_agents(root, current)
                if provider_enabled(current.get(name))
            ]
            return relay_ops.staged_backup(primary, usable)

        screen = BackupChainScreen(
            agents,
            chain,
            fill,
            busy=self._cb_chain_busy(),
            on_reset=self._cb_reset_failover,
        )
        self.push_screen(screen, self._cb_backup_editor_done)
        # compose() loads the chain before the widget is mounted, and the
        # editor's own on_mount sync returns while is_mounted is still false.
        # Reload after the screen is up so the rows actually appear.
        self.call_after_refresh(lambda: self._cb_kick_editor(screen, chain, 8))

    def _cb_kick_editor(self, screen, chain: list[str], tries: int) -> None:
        if tries <= 0 or screen not in self.screen_stack:
            return
        if not screen.is_mounted:
            self.call_after_refresh(lambda: self._cb_kick_editor(screen, chain, tries - 1))
            return
        try:
            editor = screen.query_one("#bc-chain")
        except (NoMatches, IndexError):
            self.call_after_refresh(lambda: self._cb_kick_editor(screen, chain, tries - 1))
            return
        editor.load(list(chain))

    def _cb_backup_editor_done(self, order: list[str] | None) -> None:
        if order is None:
            self._cb_sync_backup_closed()
            return
        chain = _cb_dedupe(order)
        real = chain[0] if chain else "none"
        with self.prevent(Select.Changed):
            self._cb_show_backup(chain, real)
        self._cb_mark_save()

    def _cb_on_backup_changed(self, event: "Select.Changed") -> None:
        if self._cb_refreshing:
            return
        select = event.select
        if event.value != select.value:
            return
        value = event.value
        if not isinstance(value, str):
            return
        if value in ("manage", "reset"):
            self._cb_restore_backup_select()
            if value == "manage":
                self._cb_open_chain_editor()
            elif value == "reset":
                self._cb_reset_failover()
            return
        self._cb_choose_backup(value)
        self._cb_mark_save()

    def _cb_dirty(self) -> bool:
        if self._cb_saved is None:
            return False
        if self._cb_current() != self._cb_saved:
            return True
        # Ticked "all repos" is itself unsaved: otherwise the global default
        # cannot be written while agent, model and repo already match.
        try:
            return bool(self._main("#cb-global", Checkbox).value)
        except (NoMatches, IndexError):
            return False

    def _cb_mark_save(self) -> None:
        try:
            self._main("#cb-save", Button).disabled = not self._cb_dirty()
            self._cb_show_unsaved(_CB_UNSAVED if self._cb_unsaved() else "")
        except (NoMatches, IndexError):
            return

    def _cb_unsaved(self) -> bool:
        if self._cb_saved is None:
            return False
        current = self._cb_current()
        return current[:2] != self._cb_saved[:2]

    def _cb_show_unsaved(self, text: str, error: bool = False) -> None:
        label = self._main("#cb-unsaved", Label)
        label.update(text)
        label.set_class(error, "-error")
        label.display = bool(text)
        # The row is full at 120 columns: the note borrows the Repo box's
        # room, and a long error borrows Timeout's too. Save stays on screen.
        for name in ("#cb-repo-label", "#cb-repo"):
            self._main(name).display = not text
        if text:
            self._main("#cb-projects").display = False
        else:
            self._cb_fit()
        for name in ("#cb-timeout-label", "#cb-timeout"):
            self._main(name).display = not (text and error)

    def _model_for(self, agent: str) -> str:
        """This agent's model: the repo file, then the global file, then blank."""
        from whyline import model

        chosen = model.load(self.session.root).get(agent) or ""
        if isinstance(chosen, str) and chosen:
            return chosen
        glob = model.load_global()
        models = glob.get("models")
        if isinstance(models, dict):
            value = models.get(agent) or ""
            if isinstance(value, str):
                return value
        return ""

    def _cb_refresh(self) -> None:
        from whyline import account

        if self._cb_refreshing:
            return
        try:
            select = self._main("#cb-agent", Select)
            self._main("#cb-model", Select)
            repo_input = self._main("#cb-repo", Input)
        except (NoMatches, IndexError):
            return
        self._cb_refreshing = True
        try:
            status = account.agent_status(self.session.root)
            options = _cb_select_options(status)
            agent, model_name, repo_text, chain = self._cb_saved_tuple()
            chosen = _cb_match_option(agent, options)
            backup_options = self._cb_backup_options(chain, agent)
            self._cb_chain = chain
            with self.prevent(Select.Changed, Input.Changed):
                select.set_options(options)
                if select.value != chosen:
                    select.value = chosen
                self._cb_set_model(agent, model_name)
                repo_input.value = repo_text
                try:
                    backup = self._main("#cb-backup", Select)
                except (NoMatches, IndexError):
                    backup = None
                if backup is not None:
                    backup.set_options(backup_options)
                    self._cb_show_backup(chain)
            self._cb_agent_shown = agent
            self._cb_saved = (agent, model_name, repo_text, self._cb_chain)
            self._cb_status_seen = _cb_status_key(status)
            self._cb_sync_backup_closed()
            self._cb_sync_failover()
            self._cb_mark_save()
        finally:
            self._cb_refreshing = False

    def _cb_refresh_status(self) -> None:
        """Rewrite agent options after a status change, keeping unsaved edits."""
        from whyline import account

        if self._cb_refreshing:
            return
        try:
            select = self._main("#cb-agent", Select)
        except (NoMatches, IndexError):
            return
        status = account.agent_status(self.session.root)
        key = _cb_status_key(status)
        if key == self._cb_status_seen:
            return
        options = _cb_select_options(status)
        current = self._cb_agent_shown if select.value == _CB_BACKUP_MENU else select.value
        chosen = _cb_match_option(current, options)
        saved_chain = self._cb_saved[3] if self._cb_saved else ()
        primary = self._cb_saved[0] if self._cb_saved else "claude"
        self._cb_refreshing = True
        try:
            with self.prevent(Select.Changed):
                select.set_options(options)
                if select.value != chosen:
                    select.value = chosen
                try:
                    backup = self._main("#cb-backup", Select)
                except (NoMatches, IndexError):
                    backup = None
                if backup is not None:
                    backup.set_options(self._cb_backup_options(saved_chain, primary))
                    shown = self._cb_backup_real
                    legal = set(getattr(backup, "_legal_values", ()))
                    if shown not in legal:
                        shown = "none" if "none" in legal else backup._options[0][1]
                    if backup.value != shown:
                        backup.value = shown
            self._cb_status_seen = key
            self._cb_sync_backup_closed()
            self._cb_mark_save()
        finally:
            self._cb_refreshing = False

    def _cb_fit(self) -> None:
        """Below 100 columns the labels shrink so Save stays on screen."""
        try:
            width = self.size.width
            try:
                col = self._main("#console-column")
                if self._files_on and self.size.width >= 120:
                    if 0 < col.size.width < self.size.width:
                        width = col.size.width
                    else:
                        width = self.size.width // 2
                elif col.size.width > 0:
                    width = col.size.width
            except (NoMatches, IndexError):
                pass
            narrow = width < 100
            compact = width < 80
            self._main("#cb-agent-label", Label).update("A" if narrow else "Agent")
            self._main("#cb-model-label", Label).update("M" if narrow else "Model")
            self._main("#cb-timeout-label", Label).update("T" if narrow else "Timeout")
            self._main("#cb-repo-label", Label).update("R" if narrow else "Repo")
            try:
                failover_on = bool(self._main("#cb-failover", Label).display)
            except (NoMatches, IndexError):
                failover_on = False
            # Wide agent box is 24. A visible failover label needs those columns
            # back or Save leaves a 120-column row. Narrow rows are already 14.
            self._main("#cb-agent", Select).styles.width = 14 if narrow or failover_on else 24
            self._main("#cb-timeout", Select).styles.width = 8 if narrow else 10
            backup_label = self._main("#cb-backup-label", Label)
            backup_label.update("Bak" if narrow else "Backup")
            backup_label.display = not compact
            backup = self._main("#cb-backup", Select)
            backup.styles.width = 18 if width >= 110 else 14
            backup.display = not compact
            if compact:
                self._main("#cb-backup-more", Static).display = False
            # Backup at 18 plus the full labels and Timeout passes column 110;
            # Projects and the checkbox return once the row has room for all of them.
            self._main("#cb-projects", Button).display = width >= 130
            self._main("#cb-global", Checkbox).display = width >= 130
        except (NoMatches, IndexError):
            return
        if compact:
            self._cb_sync_agent_menu()
        else:
            self._cb_sync_backup_closed()

    def _cb_snap_back(self, name: str) -> None:
        from whyline import account

        info = account.agent_status(self.session.root).get(name) or {}
        hint = info.get("hint") or ""
        if hint:
            self.render_event(SessionEvent(kind="output", text=hint))
        select = self._main("#cb-agent", Select)
        saved = self._cb_saved[0] if self._cb_saved else "claude"
        legal = getattr(select, "_legal_values", ())
        target = saved if saved in legal else f"!{saved}"
        if target not in legal:
            target = saved
        if select.value != target:
            with self.prevent(Select.Changed):
                try:
                    select.value = target
                except Exception:
                    return
        self._cb_mark_save()

    def _cb_save(self) -> None:
        from whyline import model
        from whyline_relay import config as relay_config, gitcheck

        if self._cb_saved is None:
            return
        agent, model_name, repo_text, chain = self._cb_current()
        saved_agent, saved_model, saved_repo, saved_chain = self._cb_saved
        # Before the chain, the agent, the model, or the repo.
        if model_name == "" and self._main("#cb-model", Select).value == _CB_OTHER:
            self._cb_cancel_other()
            return
        agent_changed = (agent, model_name) != (saved_agent, saved_model)
        refusal = ""
        if _model_rejected(model_name):
            refusal = "A model name has no spaces"
        elif agent_changed and model_name:
            refusal = relay_ops.valid_model(agent, model_name) or ""
        if refusal:
            self.render_event(SessionEvent(kind="error", text=refusal))
            self._cb_show_unsaved(refusal, error=True)
            return
        repo_changed = repo_text != saved_repo
        global_too = bool(self._main("#cb-global", Checkbox).value)
        chain_changed = chain != saved_chain
        # "all repos" writes the global agent and model only.
        if chain_changed and not global_too:
            if self._cb_backup_unreadable:
                self.render_event(SessionEvent(
                    kind="error", text=self._cb_backup_unreadable))
                return
            if self._cb_chain_busy():
                self.render_event(SessionEvent(kind="error", text=RESET_BUSY_TEXT))
                return
            try:
                relay_ops.save_backup(self.session.root, list(chain))
            except (gitcheck.GitError, relay_config.ConfigError) as error:
                self.render_event(SessionEvent(kind="error", text=str(error)))
                return
            self.render_event(SessionEvent(
                kind="output", text=backup_chain_sentence(chain),
            ))
            saved_chain = chain
            with self.prevent(Select.Changed):
                self._cb_show_backup(chain)
        if agent_changed or global_too:
            if not agent:
                self._cb_saved = (saved_agent, saved_model, saved_repo, saved_chain)
                self._cb_mark_save()
                return
            model.set_default_agent(self.session.root, agent)
            model.set_one(self.session.root, agent, model_name)
            if global_too:
                model.save_global(agent, model_name)
            self.session.agent = agent
            shown = model_name or "default model"
            text = f"Default for this repo: {agent} · {shown}"
            if global_too:
                text += " (also for every repo without its own)"
            self.render_event(SessionEvent(kind="output", text=text))
            box = self._main("#cb-global", Checkbox)
            if box.value:
                box.value = False
            self._cb_agent_shown = agent
            self._cb_saved = (agent, model_name, saved_repo, saved_chain)
            self._cb_set_model(agent, model_name)
            self._cb_sync_failover()
        elif chain_changed and not global_too:
            self._cb_saved = (saved_agent, saved_model, saved_repo, saved_chain)
            self._cb_sync_failover()
        if not repo_text.strip():
            # An empty path does nothing: put the current repo back.
            self._cb_refresh()
            return
        if not repo_changed:
            self._cb_mark_save()
            self._sync_mode_indicator()
            return
        if self._relay_running() or self._plan_state or self._busy_text:
            self.render_event(SessionEvent(
                kind="error",
                text="Finish or stop the current job before switching repo.",
            ))
            self._cb_refresh()
            self._sync_mode_indicator()
            return
        try:
            insp = repo_setup.inspect(Path(repo_text.strip()))
        except OSError as error:
            self.render_event(SessionEvent(kind="error", text=str(error)))
            return
        if insp.kind == "home":
            self.render_event(SessionEvent(kind="error", text=_HOME_REFUSAL))
            self._cb_refresh()
            return
        if insp.kind == "nested":
            outer = _short_path(insp.outer) if insp.outer is not None else ""
            shown_path = _short_path(insp.path)
            self.render_event(SessionEvent(
                kind="error",
                text=(
                    f"{shown_path} is inside the repository {outer}. "
                    f"Use {outer}, or pick a folder outside it."
                ),
            ))
            return
        if insp.kind == "ready" and insp.path == Path(self.session.root).resolve():
            self._cb_refresh()
            return
        if insp.kind == "ready":
            path = insp.path
            self.push_screen(
                ConfirmScreen(repo_switch_warning(path), f"Switch to {path.name}"),
                lambda confirmed, target=path: self._switch_repo(target, confirmed),
            )
            return
        self.push_screen(
            ConfirmScreen(repo_setup.describe(insp), "Set up"),
            lambda confirmed, inspection=insp: self._cb_setup_answered(inspection, confirmed),
        )

    def _cb_setup_answered(self, insp, confirmed: bool) -> None:
        if not confirmed:
            self._cb_refresh()
            return
        self._cb_run_setup(insp)

    def _cb_run_setup(self, insp) -> None:
        def work() -> None:
            def progress(step: str) -> None:
                self.call_from_thread(
                    self.render_event,
                    SessionEvent(kind="output", text=f"setup · {step}"),
                )

            try:
                root = repo_setup.setup(
                    insp,
                    agents=relay_ops.relay_agents(root=None, which=shutil.which),
                    progress=progress,
                )
            except repo_setup.SetupError as error:
                self.call_from_thread(
                    self.render_event,
                    SessionEvent(kind="error", text=str(error)),
                )
                return
            self.call_from_thread(self._cb_setup_finished, root, insp)

        self.run_worker(work, thread=True)

    def _cb_setup_finished(self, root: Path, insp) -> None:
        # switch_repo directly: the user already confirmed. Don't cancel
        # workers here; this callback runs on the setup worker's thread bridge.
        self._pending.clear()
        self._sent_attachments = []
        self._attach_session = att.session_name()
        self._warned_once = False
        result = switch_repo(self.session, root)
        try:
            self._main("#transcript", RichLog).clear()
        except (NoMatches, IndexError):
            return
        self.render_event(result)
        self._sync_mode_indicator()
        self.run_worker(lambda: att.clean_old(root), thread=True)
        try:
            installed = relay_ops.relay_agents(insp.path)
        except Exception:
            installed = []
        self._with_antigravity("antigravity" in installed, lambda ok: None)

    def compose(self) -> ComposeResult:
        from whyline import account

        options = _cb_select_options(account.agent_status(self.session.root))
        self._transcript = RichLog(id="transcript", wrap=True)
        console_column = Vertical(
            Horizontal(
                Static("Mode:", id="modes-label"),
                Button("Chat", id="mode-chat"),
                Button("Relay", id="mode-relay"),
                Button("Agents", id="mode-agents"),
                Button("Assistant", id="mode-assistant"),
                Button("Workflows", id="mode-workflows"),
                Button("Research", id="mode-research"),
                id="modes",
            ),
            Horizontal(
                Label("Agent", id="cb-agent-label"),
                Select(options, allow_blank=False, id="cb-agent"),
                Label("", id="cb-failover"),
                Label("Backup", id="cb-backup-label").with_tooltip(
                    "Shared fallback: chat, brainstorm, and the relay"
                ),
                Select(
                    [("None — no fallback", "none")],
                    allow_blank=False,
                    id="cb-backup",
                ),
                Static("", id="cb-backup-more"),
                Label("Model", id="cb-model-label"),
                Select(
                    self._cb_model_options("claude", ""),
                    allow_blank=False,
                    id="cb-model",
                ),
                _OtherModelInput(placeholder="model id", id="cb-model-other"),
                Label("Timeout", id="cb-timeout-label"),
                Select(
                    _CB_TIMEOUT_OPTIONS,
                    value=self.session.chat_timeout_seconds,
                    allow_blank=False,
                    id="cb-timeout",
                ),
                Label("Repo", id="cb-repo-label"),
                Input(id="cb-repo"),
                Button("Projects", id="cb-projects"),
                Checkbox("all repos", id="cb-global"),
                Button("Save", id="cb-save", disabled=True),
                Label("", id="cb-unsaved"),
                id="context-bar",
            ),
            self._transcript,
            # Plain text: progress labels contain brackets ("[1/3] Codex ...")
            # that Textual would otherwise parse as markup and crash on.
            Static("", id="thinking", markup=False),
            Horizontal(
                Button("Approvals", id="agents-approvals", variant="warning"),
                Static("", id="agents-status"),
                id="agents-bar",
            ),
            Horizontal(
                Button("Approve", id="plan-approve", variant="success"),
                Button("View draft", id="plan-view"),
                Button("Discard", id="plan-discard", variant="warning"),
                id="plan-actions",
            ),
            Horizontal(
                Button("Pass", id="manual-pass", variant="success"),
                Button("Fail", id="manual-fail", variant="warning"),
                id="manual-actions",
            ),
            Horizontal(
                Static("", id="plan-worktree-label", markup=False),
                Button("Back", id="plan-worktree-back"),
                Button("Open it", id="plan-worktree-open", variant="primary"),
                id="plan-worktree-bar",
            ),
            PullRequestPanel(id="pr-panel"),
            Horizontal(
                Static("", id="pause-continue-note", markup=False),
                Button("", id="pause-continue-0", variant="success"),
                Button("", id="pause-continue-1", variant="success"),
                Button("", id="pause-continue-2", variant="success"),
                Checkbox("Also use as backup next time", True, id="pause-add-backup"),
                Button("Change agents", id="pause-change-agents", variant="primary"),
                Button(f"Add {relay_ops.ADD_ROUNDS} rounds and resume", id="pause-add-rounds", variant="success"),
                Button("Set round cap…", id="pause-set-rounds"),
                id="pause-actions",
            ),
            Horizontal(id="resolve-actions"),
            Horizontal(
                Input(placeholder="Reply to the agent, or type fix", id="resolve-reply"),
                Button("Reply", id="reply-send", variant="success"),
                id="resolve-reply-row",
            ),
            AttachmentTray(id="tray"),
            Static("", id="slash-hint"),
            Horizontal(
                PromptInput(id="prompt"),
                Button("Attach", id="attach"),
                Button("Send", id="send", variant="success"),
                id="input-row",
            ),
            # Shared buttons stay last so each mode's own buttons lead the row.
            Horizontal(
                Button("Model", id="model"),
                Button("Brainstorm", id="brainstorm"),
                Button("History", id="history"),
                Button("Run", id="relay-run", disabled=True),
                Button("Plan", id="relay-plan", disabled=True),
                Button("Set up", id="relay-setup", disabled=True),
                Button("Pause after this stage", id="docs-pause-after"),
                Button("Pause", id="pause"),
                Button("Pausing…", id="pausing", disabled=True),
                Button("Pause now", id="pause-now"),
                Button("Keep going", id="pause-cancel"),
                Button("Resume", id="relay-resume", disabled=True),
                Button("Issues", id="relay-issues", disabled=True),
                Button("Check", id="relay-check", disabled=True),
                Button("Stop", id="relay-check-stop"),
                Button("Apply when paused", id="relay-check-apply"),
                Button("Retry stage", id="relay-retry-stage", disabled=True),
                Button("Resolve", id="relay-resolve", disabled=True),
                Button("Release", id="relay-release", disabled=True),
                Button("Rehearse", id="relay-rehearse", disabled=True),
                Button("Queue", id="relay-queue"),
                Button("Docs", id="relay-docs"),
                Button("New", id="agents-new"),
                Button("Agents", id="agents-list"),
                Button("Runs", id="agents-runs"),
                Button("Schedule", id="agents-scheduler"),
                Button("Jobs", id="agents-jobs"),
                Button("Tools", id="agents-tools"),
                Button("Inbox", id="assistant-inbox"),
                Button("Ideas", id="assistant-ideas"),
                Button("Assistant…", id="assistant-open"),
                Button("Check", id="assistant-check"),
                Button("Library", id="workflows-library"),
                Button("New", id="workflows-new"),
                Button("Runs", id="workflows-runs"),
                Button("Research…", id="research-open"),
                Button("Set up", id="research-setup"),
                Button("Settings", id="settings"),
                Button("Files", id="see-files"),
                Button("Awake", id="awake"),
                Button("Stop", id="stop", disabled=True),
                Button("Help", id="help"),
                Button("Update…", id="update"),
                Button("Restart", id="update-restart", variant="success"),
                Button("Copy", id="copy"),
                id="controls",
            ),
            id="console-column",
        )
        file_pane = Vertical(
            Horizontal(
                Button("Working file", id="file-working", variant="success"),
                Button("Plan", id="file-plan"),
                Button("Docs", id="file-docs"),
                Button("All files", id="file-all"),
                Button("Chat", id="file-chat"),
                Button("RAAID", id="file-raaid"),
                id="file-choices",
            ),
            Horizontal(
                # Plain text: OSError reasons contain "[Errno N]" which
                # Textual would otherwise parse as markup and crash on.
                Static(
                    "No file yet. A file opens here when an agent writes one.",
                    id="file-path",
                    markup=False,
                ),
                Button("Earlier", id="file-earlier", disabled=True),
                Button("Later", id="file-later", disabled=True),
            ),
            FollowView(id="file-view", read_only=True, soft_wrap=False, show_line_numbers=True),
            _FileTree(self.session.root, id="file-tree"),
            id="file-pane",
        )
        yield Header()
        yield Horizontal(console_column, file_pane, id="split")
        yield Footer()

    def render_event(self, event: SessionEvent) -> None:
        self.session.record(event)
        if event.kind == "error" and event.text == _RELAY_MISSING:
            from whyline import __version__

            self._offer_update(__version__, None, reinstall=True)
        try:
            transcript = self._main("#transcript", RichLog)
        except (NoMatches, IndexError):  # the console is closing; the event is still recorded
            return
        if event.kind == "pause" and not getattr(self, "_manual_checks", None):
            try:
                self._main("#pause-actions").display = True
                self._last_pause_text = event.text
                self._sync_continue_buttons()
            except (NoMatches, IndexError):
                pass
        line = f"{_PREFIX.get(event.kind, '')}{event.text}"
        if event.kind == "pause" and relay_ops.is_round_cap_pause(event.text):
            line += f"\n{ROUND_CAP_HINT}"
        if event.kind == "output" and line.endswith("(Show report)"):
            from rich.style import Style

            link = Text(line)
            link.stylize(
                Style(meta={"@click": "app.show_check_report"}, underline=True, color="cyan"),
                len(line) - len("Show report)"), len(line) - 1,
            )
            transcript.write(link, expand=True)
            return
        # What you typed is set apart from replies, so the transcript reads
        # as a conversation rather than an unattributed log.
        transcript.write(
            Text(line, style="bold cyan") if event.kind == "input" else line,
            expand=True,
        )

    def on_button_pressed(self, event: "Button.Pressed") -> None:
        button_id = event.button.id
        if button_id == "cb-save":
            self._cb_save()
        elif button_id == "cb-projects":
            self._open_projects()
        elif button_id == "plan-worktree-back":
            self._back_to_project()
        elif button_id == "plan-worktree-open":
            self._open_plan_worktree()
        elif button_id == "send":
            self._send()
        elif button_id == "attach":
            self._open_attach_menu()
        elif button_id == "see-files":
            self._files_on = not self._files_on
            if self._files_on:
                if self.session.mode == "relay":
                    self._select_file_choice("working")
                if bool(self._busy_text) or self._relay_running() or (self._live_relay() is not None):
                    self._arm_follow()
            else:
                self._disarm_follow()
            self._sync_split()
            self._cb_fit()
            self.call_after_refresh(self._cb_fit)
        elif button_id in ("file-working", "file-plan", "file-docs", "file-all", "file-chat", "file-raaid"):
            self._select_file_choice(button_id.removeprefix("file-"))
        elif button_id == "file-docs-open":
            panel = self._main_widget("#file-docs-panel")
            if panel is not None and panel.slug:
                self.open_docs(panel.slug, panel.key or None)
        elif button_id == "file-earlier":
            self._on_file_earlier()
        elif button_id == "file-later":
            self._on_file_later()
        elif button_id == "stop":
            if self._ask_cancel is not None:
                self._stop_ask_agent()
                return
            self._disarm_follow()
            other = None if self._relay_running() else self._live_relay()
            if self._relay_running():
                self._auto_relay = False
                self._relay.interrupt()
                shown = f" ({self._relay_label.removeprefix('relay: ')})" if self._relay_label else ""
            elif other and relay_ops.interrupt_live_run(self.session.root):
                shown = f" ({other})"
            else:
                self._stop()
                return
            self.render_event(SessionEvent(
                kind="output",
                text=f"Stopping the relay{shown}: the current agent's turn is cut off "
                     "and the run pauses. Resume carries on from there.",
            ))
        elif button_id and button_id.startswith("mode-"):
            chosen = button_id.removeprefix("mode-")
            if chosen in ("assistant", "workflows", "research"):
                if self.session.mode != chosen:
                    self.session.mode = chosen
                    self.render_event(SessionEvent(kind="output", text=f"Mode is now {chosen}."))
                    self._sync_mode_indicator()
            else:
                self._handle_slash(f"/route {chosen}")
            if self.session.mode == "relay" and not getattr(self, "_release_task", None):
                if self._restore_release_task():
                    task_id, _ = self._release_task
                    self.render_event(SessionEvent(
                        kind="pause",
                        text=f'{task_id} is a release task waiting for you. '
                        'Type "done" when finished, or "skip".',
                    ))
                    self._sync_mode_indicator()
                    self._sync_relay_buttons()
            # Enter submits the prompt. A click would otherwise leave focus on the button.
            try:
                self._main("#prompt", Input).focus()
            except (NoMatches, IndexError):
                return
        elif button_id == "agents-new":
            self._open_new_agent()
        elif button_id == "agents-list":
            self._open_agents_list()
        elif button_id == "agents-runs":
            self._open_agents_runs()
        elif button_id == "agents-scheduler":
            self._toggle_scheduler()
        elif button_id == "agents-jobs":
            self._open_jobs()
        elif button_id == "agents-tools":
            self._open_tools()
        elif button_id == "agents-approvals":
            self._open_approvals()
        elif button_id == "assistant-inbox":
            self._open_inbox()
        elif button_id == "assistant-ideas":
            self._open_ideas()
        elif button_id == "assistant-open":
            self._open_assistant()
        elif button_id == "assistant-check":
            self._check_inbox()
        elif button_id == "workflows-library":
            self._open_workflows_library()
        elif button_id == "workflows-new":
            self._open_workflows_new()
        elif button_id == "workflows-runs":
            self._open_workflows_runs()
        elif button_id == "research-open":
            from whyline.console.research_screen import ResearchScreen

            self.push_screen(ResearchScreen())
        elif button_id == "research-setup":
            from whyline.console.research_screen import ResearchSetupScreen

            self.push_screen(ResearchSetupScreen())
        elif button_id == "awake":
            self._set_awake(None)
        elif button_id == "copy":
            self._copy_transcript()
        elif button_id == "settings":
            self._open_settings()
        elif button_id == "update":
            self._open_update()
        elif button_id == "update-restart":
            self._restart_console()
        elif button_id == "relay-run":
            self._run_flow_start()
        elif button_id == "relay-plan":
            self._open_relay_plan()
        elif button_id == "relay-setup":
            try:
                live = relay_ops.live_run(self.session.root)
            except Exception:
                live = None
            if live is not None:
                from whyline.console.relay_screens import RunAgentsScreen

                # live_run returns "<task>, <agent>"; the title wants the task only
                task = live.rsplit(", ", 1)[0]
                self.push_screen(RunAgentsScreen(
                    self.session.root, task, switch_fn=self._record_live_switch
                ))
            else:
                self._open_relay_setup(plan=self._setup_plan_hint)
        elif button_id in ("pause-change-agents", "change-agents"):
            self._open_relay_setup()
        elif button_id == "pause-add-rounds":
            self._change_round_cap("add", str(relay_ops.ADD_ROUNDS), resume=True)
        elif button_id == "pause-set-rounds":
            self.push_screen(
                RoundCapScreen(relay_ops.current_round_cap(self.session.root)),
                self._round_cap_chosen,
            )
        elif button_id and button_id.startswith("pause-continue-"):
            self._continue_with(button_id.removeprefix("pause-continue-"))

        elif button_id == "pause":
            relay_ops.request_pause(self.session.root)
            self._pause_requested = True
            self._sync_pause_buttons()
        elif button_id == "docs-pause-after":
            self._docs_pause_after()
        elif button_id == "pause-cancel":
            relay_ops.cancel_pause(self.session.root)
            self._pause_requested = False
            self._quit_when_paused = False
            self._sync_pause_buttons()
        elif button_id == "pause-now":
            self._ask_pause_now()
        elif button_id == "relay-resume":
            if getattr(self, "_release_task", None):
                self._ask_mark_released()
            elif getattr(self, "_stale_pause", None):
                task = self._stale_pause
                relay_ops.clear_pause(self.session.root)
                self.render_event(SessionEvent(
                    kind="output", text=f"Cleared the finished run {task}."))
                self._sync_relay_buttons()
            else:
                self._manual_passed = False
                self._launch_relay(["resume"])
        elif button_id == "relay-issues":
            self._open_issues()
        elif button_id == "relay-check":
            self._begin_check()
        elif button_id == "relay-check-stop":
            self._stop_check()
        elif button_id == "relay-check-apply":
            self._store_check_proposal()
        elif button_id == "relay-retry-stage":
            from whyline.console import recovery

            retry_args, unrelated = recovery.retry_stage_args(self.session.root)
            if unrelated:
                self.render_event(SessionEvent(
                    kind="output",
                    text="Retry stage cannot keep the draft; unrelated uncommitted files block it: "
                    + ", ".join(unrelated),
                ))
            self._launch_relay(retry_args)
        elif button_id == "relay-release":
            self._open_release()
        elif button_id == "relay-rehearse":
            self._start_rehearse()
        elif button_id == "relay-queue":
            self._open_queue()
        elif button_id == "relay-docs":
            self.open_docs()
        elif button_id == "relay-resolve":
            self._start_resolve_flow(source="resume")
        elif button_id == "reply-send":
            self._submit_resolve_reply()
        elif button_id and button_id.startswith("resolve-"):
            if button_id == "resolve-setup":
                self._main("#resolve-actions").display = False
                self._open_relay_setup()
            else:
                opt_id = button_id.removeprefix("resolve-")
                if opt_id.startswith("opt-"):
                    opt_id = opt_id.removeprefix("opt-")
                self._on_resolve_button_pressed(opt_id)
        elif button_id == "plan-approve":
            self._approve_plan()
        elif button_id == "plan-view":
            from whyline.console.relay_screens import PlanDraftScreen

            if self._plan_outcome:
                text = (
                    self._plan_outcome.text
                    if self._plan_outcome.stage == "synthesis"
                    else (
                        self._plan_outcome.draft.text
                        if self._plan_outcome.draft
                        else ""
                    )
                )
                if text:
                    self.push_screen(PlanDraftScreen(text))
        elif button_id == "plan-discard":
            self._discard_plan()
        elif button_id == "manual-pass":
            self._pass_manual_check()
        elif button_id == "manual-fail":
            self._start_fail_manual_check()
        elif button_id in ("model", "history", "help", "brainstorm"):
            self._handle_slash(f"/{button_id}")

    def on_input_submitted(self, event: "Input.Submitted") -> None:
        # Only the console's own message box sends; Enter in a dialog's
        # input (the brainstorm topic) is that dialog's business.
        if event.input.id == "prompt":
            self._send()
        elif event.input.id == "resolve-reply":
            self._submit_resolve_reply()
        elif event.input.id == "cb-model-other":
            if event.value.strip():
                self._cb_save()
            else:
                self._cb_cancel_other()
        elif event.input.id == "cb-repo":
            self._cb_save()

    def on_input_changed(self, event: "Input.Changed") -> None:
        if event.input.id in ("cb-model-other", "cb-repo"):
            self._cb_mark_save()
            return
        if event.input.id != "prompt":
            return
        hint = self._main("#slash-hint", Static)
        if event.value == "/":
            hint.update(_SLASH_HINT)
            hint.display = True
        else:
            hint.display = False

    def on_checkbox_changed(self, event: "Checkbox.Changed") -> None:
        if event.checkbox.id == "cb-global":
            self._cb_mark_save()

    def on_select_changed(self, event: "Select.Changed") -> None:
        select = event.select
        if select.id == "cb-backup":
            self._cb_on_backup_changed(event)
            return
        if select.id == "cb-timeout":
            if event.value is not Select.BLANK and event.value is not None:
                self.session.chat_timeout_seconds = (
                    "none" if event.value == "none" else int(event.value)
                )
            return
        if select.id == "cb-model":
            if event.value != select.value:
                return
            if event.value == _CB_OTHER:
                # The box takes the dropdown's place: the row has no spare room.
                other = self._main("#cb-model-other", Input)
                select.display = False
                other.display = True
                other.focus()
            else:
                self._main("#cb-model-other", Input).display = False
                self._cb_model_prev = event.value if isinstance(event.value, str) else ""
            self._cb_mark_save()
            return
        if select.id != "cb-agent":
            return
        # Textual queues Changed, so a refresh can move the value again
        # before this message runs. Ignore that stale value.
        if event.value != select.value:
            return
        value = event.value
        if value == _CB_BACKUP_MENU:
            self._cb_restore_agent_select()
            self._cb_open_chain_editor()
            return
        if isinstance(value, str) and value.startswith("!"):
            self._cb_snap_back(value[1:])
            return
        if isinstance(value, str):
            if self._cb_agent_shown != value:
                self._cb_set_model(value, self._model_for(value))
            self._cb_agent_shown = value
        self._cb_mark_save()

    def on_resize(self, event) -> None:
        self._sync_split()
        self._cb_fit()
        self._fit_controls()

    def query_one(self, selector: Any = None, *args: Any, **kwargs: Any) -> Any:
        if selector == "#change-agents":
            try:
                return super().query_one("#pause-change-agents", *args, **kwargs)
            except Exception:
                pass
        return super().query_one(selector, *args, **kwargs)

    def _main(self, selector: str, expect_type=None):
        """Query the console's own screen, never whichever dialog is on top.
        App.query_one searches the *active* screen, so with the brainstorm
        form or a confirmation open, looking up #prompt or #transcript
        crashed the console with NoMatches."""
        screen = self.screen_stack[0]
        if expect_type is None:
            return screen.query_one(selector)
        return screen.query_one(selector, expect_type)

    def _statuses(self) -> dict[str, str]:
        agent = self.session.agent or "claude"
        out = {}
        for item in self._pending.items:
            try:
                delivery = relay_ops.delivery_for(self.session.root, agent, item.kind)
            except Exception:
                delivery = "path-unverified"
            out[item.id] = status_text(agent, delivery)
        return out

    def _tray_text(self) -> str:
        statuses = self._statuses()
        return "  ".join(f"{i.name} {statuses[i.id]}" for i in self._pending.items)

    def _refresh_tray(self) -> None:
        try:
            tray = self._main("#tray", AttachmentTray)
        except (NoMatches, IndexError):  # the console is closing; a late worker has nothing to update
            return
        tray.show(self._pending.items, self._statuses())

    def on_attachment_tray_removed(self, message: AttachmentTray.Removed) -> None:
        self._pending.remove(message.attachment_id)
        self._refresh_tray()

    def on_prompt_input_dropped(self, message: PromptInput.Dropped) -> None:
        names = ", ".join(p.name for p in message.paths)

        def answered(attach: bool) -> None:
            prompt = self._main("#prompt", Input)
            if not attach:
                prompt.insert_text_at_cursor(message.text)
                prompt.focus()
                return
            root, session, pending = self.session.root, self._attach_session, self._pending

            def in_thread():
                staged = []
                try:
                    for path in message.paths:
                        item = att.stage(root, path, session=session, source="drop", pending=pending)
                        pending.add(item)
                        staged.append(item)
                except Exception as error:
                    self.call_from_thread(self.render_event, SessionEvent(kind="error", text=str(error)))
                self.call_from_thread(self._attached, staged)

            self.run_worker(in_thread, thread=True)

        count = len(message.paths)
        self.push_screen(ConfirmScreen(
            f"Attach {count} file{'s' if count > 1 else ''}? {names}", "Attach", "Keep as text"),
            answered)

    def _open_attach_menu(self) -> None:
        self.push_screen(AttachMenuScreen(), self._attach_chosen)

    def _attach_chosen(self, choice: str | None) -> None:
        self._main("#prompt", Input).focus()
        if choice is None:
            return
        self.attach_into(self._pending, choice, lambda: self._attached([]))

    def attach_into(self, pending, choice: str, on_done=None) -> None:
        root, session = self.session.root, self._attach_session

        def work():
            if choice == "pick":
                staged = []
                for p in mac_input.pick_files():
                    item = att.stage(root, p, session=session, source="picker", pending=pending)
                    pending.add(item)  # now, so the limits count it for the next file
                    staged.append(item)
                return staged
            target = root / ".whyline" / "attachments" / session / f"screenshot-{att.session_name()}.png"
            att.ensure_ignored(root)
            if not mac_input.paste_image(target):
                raise att.AttachmentError(
                    "The clipboard has no image. Take a screenshot to the clipboard "
                    "first (Cmd+Ctrl+Shift+4).")
            try:
                item = att.stage(root, target, session=session, source="clipboard", pending=pending)
                pending.add(item)
                return [item]
            finally:
                target.unlink(missing_ok=True)

        def in_thread():
            try:
                staged = work()
            except Exception as error:  # AttachmentError, PickerError
                self.call_from_thread(self.render_event, SessionEvent(kind="error", text=str(error)))
                if on_done:
                    self.call_from_thread(on_done)
                return
            if on_done:
                self.call_from_thread(on_done)

        self.run_worker(in_thread, thread=True)

    def _attached(self, staged: list) -> None:
        self._refresh_tray()
        self._main("#prompt", Input).focus()

    def _copy_transcript(self) -> None:
        """Pushes the whole transcript onto the system clipboard via OSC 52
        (App.copy_to_clipboard), since a mouse-driven click-drag selection
        is captured by the app itself here, not the terminal -- there is no
        text-selection support to fall back on in this project's pinned
        Textual version (see tui.py's own module docstring situation:
        RichLog predates Textual's text-selection feature). This works
        without the user needing to know their terminal's own
        bypass-selection modifier key."""
        if not self.session.transcript:
            self.render_event(SessionEvent(kind="output", text="(nothing to copy yet)"))
            return
        entry = crashlog.last()
        crash = entry if entry and crashlog.within_days(entry[0]) else None
        self.push_screen(CopyScreen(list(self.session.transcript), crash=crash), self._after_copy_view)

    def _after_copy_view(self, result) -> None:
        if result:
            text, done = result
            self.render_event(SessionEvent(kind="output", text=self._put_on_clipboard(text, done)))

    def copy_to_clipboard(self, text: str) -> None:
        """Every Copy button in every screen lands here. Try the system clipboard
        (pbcopy and friends) first: Textual's OSC 52 is ignored by macOS Terminal,
        so Security's Copy report said "Copied" while nothing arrived."""
        if _system_copy(text):
            return
        super().copy_to_clipboard(text)

    def _put_on_clipboard(self, text: str, done: str = "Transcript copied to clipboard.") -> str:
        """Copies `text` and returns the message to show: `done` when the
        system clipboard took it, else the honest OSC 52 caveat."""
        if _system_copy(text):
            return done
        self.copy_to_clipboard(text)
        return (
            "Sent the transcript to your terminal's clipboard (OSC 52). It may not "
            "have arrived: no system clipboard command was found, and some terminals "
            "ignore OSC 52 unless it's enabled in their settings."
        )

    def _stop(self) -> None:
        """Invalidates the current dispatch token (MTU6): whatever
        _dispatch_in_thread is running right now will still run to
        completion -- Python cannot forcibly interrupt it -- but its result
        will no longer match self._dispatch_token when it finally returns,
        so render_event is never called for it. This guarantee holds
        regardless of what worker.cancel() itself does or doesn't stop.
        worker.cancel() is still called below as a best-effort signal to
        Textual's own scheduler; verify its exact call shape (iterating
        self.workers vs. a single self.workers.cancel_all()) against your
        installed version."""
        cancel_event = getattr(self, "_cancel_event", None)
        if cancel_event is not None:
            cancel_event.set()
            self.render_event(SessionEvent(kind="output", text="Stopping…"))
        self._stop_check()
        release_cancel = getattr(self, "_release_cancel", None)
        if release_cancel is not None:
            release_cancel.set()
            self.render_event(SessionEvent(kind="output", text="Stopping the release…"))
        self._dispatch_token = object()
        self._sent_attachments = []
        if getattr(self, "_release_task", None):
            self._release_task = None
            self._sync_mode_indicator()
        if self._plan_state == "working":
            self._leave_plan()
            self._end_run_flow("Run stopped: no plan was saved.")
        if getattr(self, "_auto_cancel_event", None) is not None:
            self._auto_cancel_event.set()
            self._auto_cancel_event = None
            self._end_run_flow("Run stopped.")
        if getattr(self, "_auto_relay", False):
            self._auto_relay = False
        for worker in self.workers:
            worker.cancel()
        self._disarm_follow()
        if cancel_event is None and not self._release_running():
            self._set_busy(False)

    def _set_busy(self, busy: bool, label: str | None = None) -> None:
        """Enables Stop and shows the thinking line ("⠋ claude is thinking…
        12s") while a reply is pending, so a slow agent doesn't look like a
        frozen console."""
        self._main("#stop", Button).disabled = (
            not busy and not self._relay_running() and not self._external_relay
        )
        try:
            self._main("#cb-timeout", Select).disabled = (
                busy and not self._relay_running()
            )
        except (NoMatches, IndexError):
            pass
        thinking = self._main("#thinking", Static)
        if busy:
            self._busy_text = label or busy_label(self.session)
            self._busy_since = time.monotonic()
            thinking.display = True
            self._tick()
            if self._files_on:
                self._arm_follow()
        else:
            self._busy_text = ""
            if not self._relay_running():
                thinking.display = False
                self._disarm_follow()

    def _tick(self) -> None:
        label = self._busy_text or self._relay_label
        if not label or not self.screen_stack:
            return  # idle, or the app is shutting down
        self._spin = (self._spin + 1) % len(_SPINNER)
        elapsed = int(time.monotonic() - self._busy_since)
        if self._relay_label:
            self._refresh_relay_status()
        try:
            thinking = self._main("#thinking", Static)
        except NoMatches:
            # Quitting while a reply is still pending: the timer can fire
            # once more after the widgets are gone.
            return
        if self._relay_label:
            self._refresh_switch_note()
        note = self._switch_note
        progress = getattr(self, "_release_progress", None)
        if self._release_running() and progress is not None:
            from whyline.release import engine as release_engine

            step = min(progress.step_index + 1, progress.total)
            detail = getattr(self, "_release_detail", "") or progress.detail
            secs = int((self._wall() - progress.step_started_at).total_seconds())
            label = "rehearse" if getattr(self, "_release_rehearsing", False) else "release"
            thinking.update(
                f"{_SPINNER[self._spin]} {label}: v{self._release_choice.version} · "
                f"step {step} of {progress.total} ({release_engine.percent(progress)}%) · "
                f"{progress.title}{' · ' + detail if detail else ''} · "
                f"{relay_ops._elapsed(secs)}"
            )
            return
        if self._relay_status is not None and not self._busy_text:
            summary = relay_ops.format_live(
                self._relay_status, self._wall(), self._relay_progress
            )
            kind, info = getattr(self, "_pause_info_now", ("none", None))
            if kind == "pausing":
                # The plan % and task ticks stay: keep the status head.
                head = summary.split(" · ")[0]
                text = self._pausing_text(info, self._relay_status.agent)
                thinking.update(f"{_SPINNER[self._spin]} {text} · {head}{note}")
                return
            thinking.update(f"{_SPINNER[self._spin]} relay: {summary}{note}")
            return
        if getattr(self, "_check_active", False) and self._busy_text:
            secs = int(self._clock() - self._check_started)
            thinking.update(
                f"{_SPINNER[self._spin]} check: asking {self._check_agent} · {secs}s"
            )
            return
        if self._ask_cancel is not None and self._busy_text:
            secs = int(self._clock() - self._ask_started)
            what = "Fix agent" if self._fix_active else "Ask agent"
            thinking.update(
                f"{_SPINNER[self._spin]} {what}: {self._ask_agent_name} · "
                f"{secs // 60}:{secs % 60:02d}"
            )
            return
        docs_run = getattr(self, "_docs_run", None)
        if docs_run is not None and self._busy_text:
            pausing = f" · will pause after {docs_run['pause_after']}" if docs_run.get("pause_after") else ""
            thinking.update(
                f"{_SPINNER[self._spin]} docs: {docs_run['name']} · {docs_run['what']} · "
                f"{docs_run['agent']} · {relay_ops._elapsed(elapsed)}{pausing}{note}"
            )
            return
        thinking.update(f"{_SPINNER[self._spin]} {label}… {elapsed}s{note}")

    def _record_live_switch(self, role: str, agent: str, *, keep: bool) -> str:
        """The switch the Agents popup makes, remembered so the status line can
        say it is pending."""
        result = relay_ops.switch_live(self.session.root, role, agent, keep=keep)
        self._live_switches[role] = agent
        return result

    def _refresh_switch_note(self) -> None:
        """Rebuild the pending-switch note from run_roles, at most every 2 s
        (the RST-2 rate). A switch is dropped once the live marker shows its
        agent; a failed read keeps the last note."""
        if not self._live_switches:
            self._switch_note = ""
            return
        now = self._clock()
        if now - self._switch_note_read < 2.0:
            return
        self._switch_note_read = now
        try:
            from whyline_relay import running

            items = relay_ops.run_roles(self.session.root)
            marker = running.live(self.session.root)
        except Exception:
            return
        parts = []
        for item in items:
            agent = self._live_switches.get(item.role)
            if agent is None:
                continue
            shown = marker is not None and marker.role == item.role and marker.agent == agent
            if item.current == agent and not shown:
                parts.append(f" · {item.role} → {agent} from its next turn")
            else:  # shown by the marker, or overridden by another switch
                del self._live_switches[item.role]
        self._switch_note = "".join(parts)

    def _refresh_relay_status(self) -> None:
        """Re-read the live relay status, at most every 2 s; a failed read
        keeps the last value."""
        now = self._clock()
        if now - self._relay_status_read < 2.0:
            return
        self._relay_status_read = now
        try:
            self._relay_status = relay_ops.live_status(self.session.root)
        except Exception:
            pass

    def _send(self) -> None:
        prompt = self._main("#prompt", Input)
        text = prompt.value.strip()
        if not text:
            if getattr(self, "_manual_fail_id", None):
                self.render_event(
                    SessionEvent(
                        kind="error",
                        text=f"A failure note is required for {self._manual_fail_id} (fail needs a note).",
                    )
                )
            return
        if self._busy_text and not text.startswith("/"):
            # A new dispatch would replace the pending one's token, silently
            # discarding its result -- a whole brainstorm, possibly. The text
            # stays in the box so it can be sent once this finishes.
            self.render_event(SessionEvent(
                kind="output",
                text="Still working on the last request -- wait for it, or press Stop.",
            ))
            return
        if self.session.mode == "chat" and self._pending.items and not text.startswith("/"):
            missing = [a for a in self._pending.items if not a.path.exists()]
            if missing:
                self.render_event(SessionEvent(kind="error", text=(
                    f"{missing[0].name} is no longer available; remove it and attach it again.")))
                return
            agent = self.session.agent or "claude"
            secret_items = [a for a in self._pending.items if a.warning]
            unverified_items = [a for a in self._pending.items
                                if needs_warning(self._delivery_for(agent, a.kind))]
            if (secret_items or unverified_items) and not getattr(self, "_warned_once", False):
                parts = []
                if secret_items:
                    s_names = ", ".join(a.name for a in secret_items)
                    parts.append(f"{s_names} looks like a secret.")
                if unverified_items:
                    u_names = ", ".join(a.name for a in unverified_items)
                    parts.append(f"{agent} gets {u_names} as a file path and may not be able to view images.")
                message = " ".join(parts)
                def answered(ok: bool) -> None:
                    if ok:
                        self._warned_once = True
                        self._send_with(text)
                self.push_screen(ConfirmScreen(message, "Send anyway"), answered)
                return
        self._send_with(text)

    def _delivery_for(self, agent: str, kind: str) -> str:
        try:
            return relay_ops.delivery_for(self.session.root, agent, kind)
        except Exception:
            return "path-unverified"

    def _send_with(self, text: str) -> None:
        prompt = self._main("#prompt", Input)
        prompt.value = ""
        if self.session.mode == "chat" and self._pending.items and not text.startswith("/"):
            input_text = f"{text}\n📎 {', '.join(a.name for a in self._pending.items)}"
            self._sent_attachments = list(self._pending.items)
            attachments = [a.path for a in self._sent_attachments]
        else:
            input_text = text
            attachments = ()
        self.render_event(SessionEvent(kind="input", text=input_text))
        stripped_relay = strip_relay_prefix(text) or text
        first_word = stripped_relay.split(maxsplit=1)[0] if stripped_relay.strip() else ""
        if (
            getattr(self, "_manual_fail_id", None)
            and not text.startswith("/")
            and first_word != "manual"
        ):
            fail_id = self._manual_fail_id
            self._manual_fail_id = None
            self._sync_mode_indicator()
            self._run_manual_command(["manual", fail_id, "fail", text.strip()])
            return
        if (
            self.session.mode == "relay"
            and text.strip().lower() in ("done", "skip")
            and not getattr(self, "_release_task", None)
            and not self._restore_release_task()
        ):
            self.render_event(SessionEvent(kind="error", text=NO_RELEASE_PAUSE))
            return
        if getattr(self, "_release_task", None) and text.strip().lower() in ("done", "skip"):
            cmd = text.strip().lower()
            task_id, _ = self._release_task
            self._release_task = None
            self._sync_mode_indicator()
            self._launch_relay([cmd, task_id])
            return
        if (
            getattr(self, "_resolve_problem", None) is not None
            and self._main("#resolve-actions").display
            and not getattr(self, "_resolve_running", False)
            and not text.startswith("/")
        ):
            if text.strip().isdigit():
                idx = int(text.strip())
                if 1 <= idx <= len(self._resolve_problem.options):
                    opt = self._resolve_problem.options[idx - 1]
                    self._pick_resolve_option(opt)
                    return
        if self._plan_state in ("review", "answering") and not text.startswith("/"):
            self._plan_reply(text)
            return
        if self.session.mode == "relay":
            text = strip_relay_prefix(text) or text
            hint = self._relay_flag_hint(text.split())
            if hint is not None:
                self.render_event(SessionEvent(kind="error", text=hint))
                return
        if (self.session.mode == "relay" or getattr(self, "_manual_checks", None)) and first_word == "manual":
            self._handle_manual_input(stripped_relay)
            return
        rounds_cmd = relay_ops.parse_rounds_command(stripped_relay) if self.session.mode == "relay" else None
        if rounds_cmd is not None:
            self._change_round_cap(rounds_cmd[0], rounds_cmd[1], resume=False)
            return
        if self.session.mode == "relay" and (text.strip() == "run" or text.split() == ["start"]):
            self._run_flow_start()
            return
        first = text.split(maxsplit=1)[0]
        if self.session.mode == "relay" and first in ("start", "resume"):
            self._manual_passed = False
            self._launch_relay(text.split())
            return
        # Slash commands stay available in every mode, including Agents.
        if self.session.mode == "assistant" and not text.startswith("/"):
            self.render_event(SessionEvent(
                kind="output",
                text="Use the buttons above, or message the bot on Telegram.",
            ))
            return
        if self.session.mode in ("workflows", "research") and not text.startswith("/"):
            self.render_event(SessionEvent(kind="output", text="Use the buttons above."))
            return
        if self.session.mode == "agents" and not text.startswith("/"):
            self._agents_command(text)
            return

        if not self._handle_slash(text):
            if text.startswith("/"):
                # Never send an unrecognized command to the agent as a
                # message -- and never let it start a turn mid-brainstorm.
                self.render_event(SessionEvent(kind="error", text=unknown_command_text(text)))
                return
            self._dispatch_text(text, attachments=attachments)
            self._warned_once = False

    def _handle_slash(self, text: str) -> bool:
        """Handles a slash command synchronously on the main thread -- no
        worker needed, these are fast, local operations. Returns True if
        `text` was a recognized slash command (whether or not it also
        triggered a setup handoff), False otherwise, so _send() knows
        whether to fall through to an ordinary (possibly slow) dispatch()
        call in a worker."""
        command = text.strip()
        if command.split()[:1] == ["/awake"]:
            arg = command.removeprefix("/awake").strip().lower()
            if arg in ("", "on", "off"):
                self._set_awake({"": None, "on": True, "off": False}[arg])
            else:
                self.render_event(SessionEvent(kind="error", text="Use /awake, /awake on, or /awake off."))
            return True
        if command == "/queue":
            self._open_queue()
            return True
        if command == "/reset-backup" and self._cb_chain_busy():
            self.render_event(SessionEvent(kind="error", text=RESET_BUSY_TEXT))
            return True
        if self.session.mode == "chat" and command == "/paste":
            self._attach_chosen("paste")
            return True
        event = handle_slash_command(self.session, text)
        if event is None:
            return False
        if event.kind == "needs_setup":
            # Setup happens here now (Plan, then Set up), not in the
            # terminal wizard, so the console stays open.
            self.session.mode = "relay"
            self.render_event(SessionEvent(
                kind="output",
                text="Mode is now relay. No relay setup here yet -- use Plan, then Set up.",
            ))
            self._sync_mode_indicator()
            return True
        if event.kind == "needs_login":
            self._login(event.text)
            return True
        if event.kind == "confirm_repo":
            target = Path(event.text)
            self.push_screen(
                ConfirmScreen(repo_switch_warning(target), f"Switch to {target.name}"),
                lambda confirmed: self._switch_repo(target, confirmed),
            )
            return True
        if event.kind == "needs_brainstorm":
            from whyline import account

            self.push_screen(
                BrainstormScreen(account.agent_status(self.session.root),
                                 self.session.agent or ""),
                self._start_brainstorm,
            )
            return True
        self.render_event(event)
        if command == "/help" and self._update_note:
            self.render_event(SessionEvent(kind="output", text=self._update_note))
        if command == "/reset-backup" and event.kind == "output":
            self._cb_reload_backup_options()
            self._cb_sync_failover()
        self._sync_mode_indicator()
        return True

    def _open_projects(self) -> None:
        from whyline import projects
        from whyline.console.projects_screen import ProjectsScreen

        self.push_screen(
            ProjectsScreen(projects.list_projects(), current_root=self.session.root),
            self._projects_chosen,
        )

    def _projects_chosen(self, project) -> None:
        if project is None:
            return
        target = Path(project.path)
        if not target.is_dir():
            self.render_event(SessionEvent(kind="error", text=f"No such directory: {target}"))
            return
        if target.resolve() == Path(self.session.root).resolve():
            self.render_event(SessionEvent(kind="output", text=f"Already in {target.name}."))
            return
        if self._relay_running() or self._plan_state or self._busy_text:
            self.render_event(SessionEvent(
                kind="error",
                text="Finish or stop the current job before switching repo.",
            ))
            return
        self.push_screen(
            ConfirmScreen(repo_switch_warning(target), f"Switch to {target.name}"),
            lambda confirmed, chosen=target: self._switch_repo(chosen, confirmed),
        )

    def _switch_repo(self, target: Path, confirmed: bool) -> None:
        if not confirmed:
            self.render_event(SessionEvent(kind="output", text="Staying put."))
            self._cb_refresh()
            return
        self._leave_plan()
        self._stop()  # a reply still pending belongs to the old repository
        self._pending.clear()
        self._sent_attachments = []
        self._attach_session = att.session_name()
        self._warned_once = False
        self._worktree_project = None
        self._worktree_plan = ""
        result = switch_repo(self.session, target)
        self._main("#transcript", RichLog).clear()
        self.render_event(result)
        self._sync_mode_indicator()
        self._sync_worktree_bar()
        self.run_worker(lambda: att.clean_old(target), thread=True)

    def _sync_worktree_bar(self) -> None:
        from whyline.console import relay_process

        try:
            bar = self._main("#plan-worktree-bar")
            label = self._main("#plan-worktree-label", Static)
            back_btn = self._main("#plan-worktree-back", Button)
            open_btn = self._main("#plan-worktree-open", Button)
        except (NoMatches, IndexError):
            return
        project = getattr(self, "_worktree_project", None)
        plan = getattr(self, "_worktree_plan", "")
        if project is not None and self.session.root != project:
            label.update(f"Plan worktree: {plan} · {self.session.root}")
            back_btn.label = f"Back to {project.name}"
            back_btn.display = True
            open_btn.display = False
            bar.display = True
            self._sync_pr_panel()
            return
        wt = relay_process.active_plan_worktree(self.session.root)
        if wt is not None:
            wt_plan = wt.branch.removeprefix("relay/")
            self._worktree_open_target = wt.path
            self._worktree_open_plan = wt_plan
            label.update(f"{wt_plan} is running in its worktree")
            back_btn.display = False
            open_btn.display = True
            bar.display = True
            self._sync_pr_panel()
            return
        self._worktree_open_target = None
        self._worktree_open_plan = ""
        bar.display = False
        self._sync_pr_panel()

    def _sync_pr_panel(self) -> None:
        try:
            panel = self._main("#pr-panel", PullRequestPanel)
        except (NoMatches, IndexError):
            return
        project = getattr(self, "_worktree_project", None)
        project_name = project.name if project is not None else self.session.root.name
        panel.restore_from_worktree(self.session.root, project_name=project_name)

    def on_pull_request_panel_back_requested(self, _event: "PullRequestPanel.BackRequested") -> None:
        self._back_to_project()

    def on_pull_request_panel_ready_to_merge(self, event: "PullRequestPanel.ReadyToMerge") -> None:
        self.render_event(SessionEvent(kind="output", text=event.text))

    def on_pull_request_panel_auto_merged(self, event: "PullRequestPanel.AutoMerged") -> None:
        worktree = self.session.root
        project = getattr(self, "_worktree_project", None)
        if project is not None:
            self._back_to_project()
        elif event.result.worktree_removed:
            from whyline import merge as merge_mod

            resolved = merge_mod.project_root(worktree)
            if resolved.resolve() != worktree.resolve():
                self._worktree_project = resolved
                self._back_to_project()
        self.render_event(SessionEvent(kind="output", text=event.result.format_summary(automatic=True)))

    def _off_ui(self, work: Any, done: Any) -> None:
        """Run `work` in a thread, then `done(result, error)` back on the screen."""

        def body() -> None:
            result, error = None, None
            try:
                result = work()
            except Exception as exc:  # noqa: BLE001 - `done` says what went wrong
                error = exc
            try:
                self.call_from_thread(done, result, error)
            except Exception:  # noqa: BLE001 - the console closed meanwhile
                pass

        self.run_worker(body, thread=True)

    def _pr_panel_for(self, root: Path) -> "PullRequestPanel | None":
        """The pull request panel, when it is the one for `root`."""
        if self.session.root != root:
            return None
        try:
            return self._main("#pr-panel", PullRequestPanel)
        except (NoMatches, IndexError):
            return None

    def on_pull_request_panel_merge_requested(self, event: "PullRequestPanel.MergeRequested") -> None:
        from whyline import merge as merge_mod

        worktree = self.session.root
        project = getattr(self, "_worktree_project", None) or merge_mod.project_root(worktree)

        def done(result: Any, error: Exception | None) -> None:
            if error is not None:
                self.render_event(SessionEvent(kind="error", text=str(error)))
                panel = self._pr_panel_for(worktree)
                if panel is not None:
                    panel.merge_failed(str(error))
                return
            if self.session.root == worktree and project.resolve() != worktree.resolve():
                self._worktree_project = project
                self._back_to_project()
            self.render_event(SessionEvent(kind="output", text=result.format_summary()))

        self._off_ui(
            lambda: merge_mod.merge_plan(
                project, worktree, event.pr.number, allow_no_checks=event.allow_no_checks),
            done,
        )

    def on_pull_request_panel_rcr_requested(self, event: "PullRequestPanel.RcrRequested") -> None:
        """Why, Rerun, Ask an agent and Push changes for a pull request whose checks failed."""
        from whyline.release import ci_failure, pullrequest
        from whyline.release import ready as release_ready

        root = self.session.root
        number = event.pr.number
        if event.action == "push":
            self._open_plan_pr_after_relay(relay_ops.resolve_mode(root), root)
            return
        run = getattr(self, "_release_run", release_ready.default_run)

        def diagnose() -> Any:
            run_id = pullrequest.failed_run(root, number, run=run)
            if not run_id:
                raise pullrequest.PullRequestError(
                    "The failed check isn't a GitHub Actions run. Press Open to read it on GitHub.")
            return ci_failure.diagnose(root, run_id, run=run)

        def done(failure: Any, error: Exception | None) -> None:
            if error is not None:
                self.render_event(SessionEvent(kind="error", text=str(error)))
            elif event.action == "why":
                self.render_event(SessionEvent(kind="output", text=failure.text()))
            elif event.action == "rerun":
                self._rerun_pr_checks(root, number, failure, run)
            else:
                self._ask_about_failure(root, failure, run)

        self.render_event(SessionEvent(
            kind="output", text=f"Reading the failed checks of pull request #{number}…"))
        self._off_ui(diagnose, done)

    def _rerun_pr_checks(self, root: Path, number: int, failure: Any, run: Any) -> None:
        from whyline.console.release_screens import RerunTestsScreen
        from whyline.release import ci_failure

        def done(_result: Any, error: Exception | None) -> None:
            if error is not None:
                self.render_event(SessionEvent(kind="error", text=str(error)))
                return
            self.render_event(SessionEvent(
                kind="output", text=f"Rerunning the failed checks of pull request #{number}."))
            panel = self._pr_panel_for(root)
            if panel is not None:
                panel.refresh_checks()

        def go(ok: bool | None) -> None:
            if ok:
                self._off_ui(lambda: ci_failure.rerun(root, failure, run=run), done)

        if failure.cause == ci_failure.TESTS:
            self.push_screen(RerunTestsScreen(), go)
        else:
            go(True)

    def _open_plan_pr_after_relay(self, mode: str, root: Path | None = None) -> None:
        from whyline import gitflow
        from whyline.console import pr_panel
        from whyline.release import pullrequest

        root = root or self.session.root
        try:
            branch = pr_panel.current_branch(root)
            plan_path = pr_panel.resolve_plan_path(root)
            if not branch or not branch.startswith("relay/") or plan_path is None:
                return
            base = gitflow.default_branch(root)
            title = pr_panel.plan_title(plan_path)
            pr_body = pullrequest.body(root, plan_path=plan_path)
        except Exception as err:
            self.render_event(SessionEvent(kind="error", text=f"Could not prepare pull request: {err}"))
            return

        def ensure() -> Any:
            pr = pullrequest.ensure(root, branch, base, title, pr_body)
            pr_panel.save_pr(root, pr, branch=branch, base=base, title=title)
            return pr

        def ensured(pr: Any, err: Exception | None) -> None:
            if err is not None:
                self.render_event(SessionEvent(kind="error", text=f"Could not open pull request: {err}"))
                return
            self.render_event(SessionEvent(
                kind="output", text=f"Pull request #{pr.number} opened: {pr.url}"
            ))
            panel = self._pr_panel_for(root)
            if panel is not None:
                project = getattr(self, "_worktree_project", None)
                panel.show_pr(root, pr, project_name=project.name if project is not None else root.name)

        def pushed(_result: Any, err: Exception | None) -> None:
            if err is not None:
                self.render_event(SessionEvent(kind="error", text=f"Could not push {branch}: {err}"))
                return
            if mode in ("ask", "step"):
                self.push_screen(
                    ConfirmScreen(f"Open pull request for {title}?", "Open pull request"),
                    lambda ok: self._off_ui(ensure, ensured) if ok else None,
                )
            else:
                self._off_ui(ensure, ensured)

        def push() -> None:
            self._off_ui(lambda: pr_panel.push_branch(root, branch), pushed)

        if mode in ("ask", "step"):
            self.push_screen(
                ConfirmScreen(f"Push branch {branch} to origin?", "Push"),
                lambda ok: push() if ok else None,
            )
        else:
            push()

    def _back_to_project(self) -> None:
        project = getattr(self, "_worktree_project", None)
        if project is None:
            return
        self._worktree_project = None
        self._worktree_plan = ""
        result = switch_repo(self.session, project)
        self.render_event(result)
        self._sync_mode_indicator()
        self._sync_worktree_bar()

    def _open_plan_worktree(self) -> None:
        target = getattr(self, "_worktree_open_target", None)
        if target is None:
            return
        self._worktree_project = self.session.root
        self._worktree_plan = getattr(self, "_worktree_open_plan", "")
        result = switch_repo(self.session, target)
        self.render_event(result)
        self._sync_mode_indicator()
        self._sync_worktree_bar()

    def open_fix_review(self, root: Path | None = None) -> None:
        """Open the RAAID Fix ready review: from the RAAID header or a Fix ready waiting card."""
        from whyline.console.raaid_fix_screen import RaaidFixScreen

        self.push_screen(RaaidFixScreen(root or self.session.root), self._after_fix_review)

    def _after_fix_review(self, result) -> None:
        if not result:
            return
        kind, text = result
        if kind == "worktree" and text and Path(text).is_dir():
            self._switch_repo(Path(text), True)
        elif kind == "done":
            self.render_event(SessionEvent(kind="output", text=text))

    _ANTIGRAVITY_SKIP = (
        "Skipping Antigravity: this repo isn't trusted in its settings "
        "(Model → Antigravity to ask again)."
    )

    def _with_antigravity(self, uses: bool, proceed) -> None:
        """Before anything runs antigravity: trusted, go; declined for this
        repo, go without it; otherwise ask once (spec section 8)."""
        if not uses:
            proceed(True)
            return
        try:
            state = relay_ops.antigravity_state(self.session.root)
        except Exception:  # relay missing: let the run report it
            state = "trusted"
        if state == "trusted":
            proceed(True)
            return
        if state == "declined":
            self.render_event(SessionEvent(kind="output", text=self._ANTIGRAVITY_SKIP))
            proceed(False)
            return
        from whyline_relay import antigravity

        message = (
            "Antigravity can only read and edit files in folders listed in "
            f"{antigravity.settings_path()}, a setting for the whole machine. Add "
            f"{self.session.root} to it, and allow Antigravity's file and command tools?"
        )

        def answered(trusted: bool) -> None:
            if trusted:
                try:
                    relay_ops.trust_antigravity(self.session.root)
                except Exception as error:  # e.g. SettingsUnreadable
                    self.render_event(SessionEvent(kind="error", text=str(error)))
                    proceed(False)
                    return
                proceed(True)
                return
            relay_ops.decline_antigravity(self.session.root)
            self.render_event(SessionEvent(kind="output", text=self._ANTIGRAVITY_SKIP))
            proceed(False)

        self.push_screen(ConfirmScreen(message, "Trust it", "Not now"), answered)

    def _start_brainstorm(self, choice: "dict | None") -> None:
        if choice is None:
            return
        if choice == "open-settings":
            self._open_settings()
            return

        def proceed(allowed: bool) -> None:
            if not allowed:
                agents = [a for a in choice["agents"] if a != "antigravity"]
                if not agents:
                    self.render_event(SessionEvent(
                        kind="error", text="No model is left to brainstorm with."))
                    return
                final = choice["final_agent"]
                choice.update(agents=agents, final_agent=final if final in agents else agents[0])
            self._run_brainstorm_choice(choice)

        self._with_antigravity("antigravity" in choice["agents"], proceed)

    def _run_brainstorm_choice(self, choice: dict) -> None:
        # Replace the Chat cancel identity before this dispatch is current.
        # Stop leaves that event in place so the Chat worker can still report
        # Stopped.; once Brainstorm owns the turn, a late report must not
        # match and clear this busy state. A fresh Event: Brainstorm now
        # observes cancel between phases, and Stop waits for Stopped.
        import threading

        cancel_event = threading.Event()
        self._cancel_event = cancel_event
        names = ", ".join(choice["agents"])
        self.render_event(SessionEvent(
            kind="output",
            text=f"Brainstorming \"{choice['topic']}\" with {names} -- several full "
                 "agent turns, so this takes a while.",
        ))
        token = object()
        self._dispatch_token = token
        self._set_busy(True, "brainstorming")
        self.run_worker(
            lambda: self._brainstorm_in_thread(choice, token, cancel_event),
            thread=True,
        )

    def _brainstorm_in_thread(self, choice: dict, token: object, cancel_event=None) -> None:
        def progress(line: str) -> None:
            self.call_from_thread(self._brainstorm_progress, line, token)

        try:
            depth = choice.pop("research_depth", None)
            if depth:
                # Research first: its report goes to the brainstorm as an attachment.
                from whyline.ideas import brainstorm as idea_brainstorm

                try:
                    report = idea_brainstorm.run_research(
                        choice["topic"], depth, progress=progress, cancel_event=cancel_event)
                except idea_brainstorm.ResearchStopped as stopped:
                    self.call_from_thread(
                        self._finish_dispatch,
                        SessionEvent(kind="error", text=f"Research stopped: {stopped}"),
                        token, True, cancel_event)
                    return
                choice["attachments"] = [*choice.get("attachments", ()), report]
            root = self.session.root
            from whyline import worktrees
            from whyline_relay import running

            if running.live(root) is not None:
                # A relay owns this checkout; keep the Brainstorm's files apart.
                root = worktrees.make(root, "brainstorm", choice["topic"])
                branch = f"brainstorm/{root.name.removeprefix('brainstorm-')}"
                self.call_from_thread(
                    self.render_event,
                    SessionEvent(
                        kind="output",
                        text=f"A relay is running here, so this Brainstorm runs in "
                             f"{root} (branch {branch}).",
                    ),
                )
            result = adapters.run_brainstorm(
                root,
                progress=progress,
                cancel_event=cancel_event,
                **choice,
            )
        except Exception as error:  # an agent failure mid-run must not end the console
            result = SessionEvent(kind="error", text=f"Brainstorm stopped: {error}")
        self.call_from_thread(self._finish_dispatch, result, token, True, cancel_event)

    def _brainstorm_progress(self, line: str, token: object) -> None:
        if token is not self._dispatch_token:
            return
        self.render_event(SessionEvent(kind="output", text=f"· {line}"))
        self._busy_text = f"brainstorming: {line}"

    def _login(self, agent: str) -> None:
        """Steps the full-screen app aside so the agent's own login can use
        the real terminal (it may open a browser or ask for a code), then
        comes back and re-checks."""
        with self.suspend():
            code = self._login_fn(login_argv(agent))
        self.render_event(after_login(self.session, agent, code))
        # Login rechecks every agent without changing the saved tuple.
        self._sync_mode_indicator()

    def _open_settings(self) -> None:
        from pathlib import Path

        from whyline import account, delivery, gitflow, relaysafety
        from whyline.agents import defaults
        from whyline.console.settings_screen import ProviderSettingsScreen
        from whyline.relaychat import agent_choice
        from whyline.relaychat import settings as chat_settings

        root = self.session.root
        current = chat_settings.load(root)
        safety = relaysafety.load()
        self.push_screen(
            ProviderSettingsScreen(
                account.load_global() or {},
                account.check_provider,
                account.set_enabled_many,
                chat={
                    "choices": agent_choice.choices(root),
                    "agent": current.agent,
                    "timeout_seconds": current.timeout_seconds,
                    "snapshot_chars": current.snapshot_chars,
                },
                save_chat=lambda changes: chat_settings.save(root, **changes),
                safety={
                    "battery_percent": safety.battery_percent,
                    "on_wake": safety.on_wake,
                    "on_quit": safety.on_quit,
                },
                save_safety=relaysafety.save,
                agents={"folder": str(defaults.folder()), "home": str(Path.home())},
                save_agents=defaults.set_folder,
                start_from_latest=gitflow.start_from_latest(),
                save_start_from_latest=gitflow.save_start_from_latest,
                who_merges=delivery.who_merges(),
                save_who_merges=delivery.save_who_merges,
            ),
            self._settings_closed,
        )

    def _settings_closed(self, enabled: object) -> None:
        if enabled is None:
            return
        self._apply_settings()

    def _apply_settings(self) -> None:
        """Refresh pickers after a Settings Save; do not change mode or persist defaults."""
        from whyline import account, model

        status = account.agent_status(self.session.root)
        saved = model.resolve(self.session.root)[0]
        usable = [
            agent
            for agent in account.AGENT_ORDER
            if provider_enabled(status.get(agent))
            and (status.get(agent) or {}).get("available")
        ]
        any_enabled = any(
            provider_enabled(status.get(agent)) for agent in account.AGENT_ORDER
        )
        saved_enabled = provider_enabled(status.get(saved))
        saved_usable = saved_enabled and bool((status.get(saved) or {}).get("available"))
        current = self.session.agent or saved
        if not provider_enabled(status.get(current)):
            if saved_usable:
                self.session.agent = saved
            elif usable:
                self.session.agent = usable[0]
                if not saved_enabled:
                    self.render_event(SessionEvent(
                        kind="output",
                        text=(
                            "The saved agent is off in Settings; "
                            f"using {usable[0]} for this session."
                        ),
                    ))
            elif not any_enabled:
                self.render_event(SessionEvent(kind="error", text=NO_SUBSCRIPTIONS))
        elif current and (status.get(current) or {}).get("available"):
            self.session.agent = current
        self._cb_agent_shown = self.session.agent
        self._cb_status_seen = None
        self._cb_refresh_status()
        self._cb_reload_backup_options()
        self._sync_mode_indicator()

    def _dispatch_text(self, text: str, attachments=()) -> None:
        in_chat = self.session.mode == "chat"
        uses = in_chat and self.session.agent == "antigravity"
        timeout_seconds = (
            self.session.chat_timeout_seconds if in_chat else _UNSET
        )

        def proceed(allowed: bool) -> None:
            if not allowed:
                self.render_event(SessionEvent(
                    kind="error", text="Antigravity can't run here until this repo is trusted."))
                return
            import threading

            cancel_event = threading.Event() if in_chat else None
            self._cancel_event = cancel_event
            token = object()
            self._dispatch_token = token
            self._set_busy(True)
            def work(timeout=timeout_seconds, cancel_event=cancel_event) -> None:
                kwargs = {}
                if attachments:
                    kwargs["attachments"] = attachments
                if (
                    timeout is not _UNSET
                    and _accepts_kwarg(self._dispatch_in_thread, "timeout_seconds")
                ):
                    kwargs["timeout_seconds"] = timeout
                if _accepts_kwarg(self._dispatch_in_thread, "cancel_event"):
                    kwargs["cancel_event"] = cancel_event
                self._dispatch_in_thread(text, token, **kwargs)

            self.run_worker(work, thread=True)

        self._with_antigravity(uses, proceed)

    def _dispatch_in_thread(
        self,
        text: str,
        token: object,
        attachments=(),
        *,
        timeout_seconds: object = _UNSET,
        cancel_event=None,
    ) -> None:
        launched = True
        try:
            kwargs = {}
            if attachments:
                kwargs["attachments"] = attachments
            if (
                timeout_seconds is not _UNSET
                and _accepts_kwarg(dispatch, "timeout_seconds")
            ):
                kwargs["timeout_seconds"] = timeout_seconds
            if _accepts_kwarg(dispatch, "cancel_event"):
                kwargs["cancel_event"] = cancel_event
            result = dispatch(self.session, text, **kwargs)
        except Exception as error:  # a safety net beyond adapters.py's own handling
            result = SessionEvent(kind="error", text=str(error), accepted=False)
            launched = False
        else:
            launched = getattr(result, "accepted", True) and getattr(result, "launched", True)
        self.call_from_thread(
            self._finish_dispatch, result, token, launched, cancel_event
        )

    def _finish_dispatch(
        self,
        result: SessionEvent,
        token: object,
        launched: bool = True,
        cancel_event=None,
    ) -> None:
        # Checked here, on the main thread, rather than in the worker: a
        # Stop or newer dispatch that lands between the worker's check and
        # this call would otherwise still let a stale result through.
        text = getattr(result, "text", None)
        if (
            getattr(result, "kind", None) == "error"
            and isinstance(text, str)
            and text.startswith("Stopped.")
        ):
            if cancel_event is not getattr(self, "_cancel_event", None):
                return
            self._cancel_event = None
            self._set_busy(False)
            self.render_event(result)
            return
        if token is not self._dispatch_token:
            return
        if (
            cancel_event is not None
            and cancel_event is getattr(self, "_cancel_event", None)
        ):
            self._cancel_event = None
        self._set_busy(False)
        self.render_event(result)
        if launched and self._sent_attachments:
            for item in self._sent_attachments:
                self._pending.remove(item.id)
            self._refresh_tray()
        self._sent_attachments = []

    def _refuse_in_home(self) -> bool:
        if _is_home(self.session.root):
            self.render_event(SessionEvent(kind="error", text=_HOME_REFUSAL))
            return True
        return False

    def _doctor_agent_lines(self) -> list[str]:
        root = self.session.root
        try:
            from whyline_relay import config, preflight

            agent_kw = ("on PATH", "logged in", "login", "generic agent", "permission-bypass")
            checks = []
            try:
                all_checks = preflight.run(root)
                checks = [
                    c for c in all_checks
                    if any(kw in c.message for kw in agent_kw)
                ]
            except Exception:
                checks = []

            if not checks:
                settings = None
                try:
                    _, settings = preflight._relay_setup(root)
                except Exception:
                    settings = None
                if settings is None:
                    try:
                        settings = config.load(root)
                    except Exception:
                        settings = None
                if settings is not None:
                    try:
                        pchecks, _ = preflight._programs(settings)
                        checks.extend(pchecks)
                    except Exception:
                        pass
                    try:
                        runner = getattr(self, "runner", None)
                        lchecks = preflight._logins(
                            root,
                            settings,
                            runner=runner if callable(runner) else subprocess.run,
                        )
                        checks.extend(lchecks)
                    except Exception:
                        pass
                    try:
                        rchecks = preflight._role_checks(root, settings)
                        checks.extend(rchecks)
                    except Exception:
                        pass

            lines = []
            for check in checks:
                line = f"  {check.status:<4}  {check.message}"
                if check.status != "ok" and check.hint:
                    line += f"\n        fix: {check.hint}"
                lines.append(line)
            return lines
        except Exception:
            return []

    def _open_relay_plan(self, *, prefill: object | None = None) -> None:
        if self._refuse_in_home():
            return
        if not relay_ops.relay_agents(self.session.root):
            self._run_flow = False
            from whyline.console.relay_screens import NO_AGENTS_PLAN

            msg = NO_AGENTS_PLAN
            doctor_lines = self._doctor_agent_lines()
            if doctor_lines:
                msg = f"{msg}\n" + "\n".join(doctor_lines)
            self.render_event(SessionEvent(kind="output", text=msg))
            return
        if self._plan_state:
            self.render_event(SessionEvent(
                kind="error",
                text="A plan is already in progress: approve it, Discard it, or press Esc."))
            return
        from whyline import account
        from whyline.console.relay_screens import RelayPlanScreen

        self._pending_backlog_plan = prefill
        self.push_screen(
            RelayPlanScreen(
                self.session.root,
                account.agent_status(self.session.root),
                self.session.agent or "claude",
                sdlc=True,
                prefill=prefill,
            ),
            self._plan_chosen,
        )

    def _plan_chosen(self, result) -> None:
        pending_backlog = getattr(self, "_pending_backlog_plan", None)
        self._pending_backlog_plan = None
        if result is None:
            self._end_run_flow("Run cancelled.")
            return
        from whyline.console.relay_screens import DocsStart

        if isinstance(result, DocsStart):
            if pending_backlog is not None and getattr(pending_backlog, "row_id", ""):
                try:
                    from whyline.sdlc import backlog, workspace

                    docs = getattr(pending_backlog, "docs", None) or workspace.docs_root(self.session.root)
                    backlog.update(docs, pending_backlog.row_id, status=f"planned:{result.slug}")
                except Exception:
                    pass
            self._run_docs_set(result)
            return
        if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], plan_job.AutoRunRequest):
            request, fingerprint = result
            self._start_auto_job(request, fingerprint)
            return
        if isinstance(result, plan_job.PlanRequest):
            self._start_plan_job(result)
        else:
            self._plan_saved(result)

    def _run_docs_set(self, start) -> None:
        """Run a started document set in a thread, then open Docs where it stopped."""
        import threading

        from whyline.sdlc import runner

        cancel_event = threading.Event()
        self._auto_cancel_event = cancel_event
        token = object()
        self._dispatch_token = token
        root = self.session.root
        writer = self.session.agent or "claude"
        is_auto = False
        try:
            from whyline.sdlc import docset as docset_mod, workspace

            started = docset_mod.load(workspace.docs_root(root), start.slug)
            writer = str(started.roles.get("writer") or writer)
            is_auto = started.mode == "auto"
        except Exception:
            pass
        self._docs_run = {"name": start.name, "what": "starting", "agent": writer,
                          "slug": start.slug, "pause_after": ""}
        self._set_busy(True, f"docs: {start.name}")
        self._show_docs_pause(is_auto)

        def in_thread() -> None:
            def progress(line: str) -> None:
                self.call_from_thread(self._docs_progress, line, token)

            outcome, error = None, None
            try:
                from whyline.ideas import brainstorm as idea_brainstorm

                with idea_brainstorm.with_attachments(getattr(start, "attachments", ())):
                    outcome = runner.run(
                        root, start.slug, progress=progress, cancel_event=cancel_event)
            except Exception as caught:
                error = caught
            self.call_from_thread(self._docs_done, start, outcome, error, token)

        self.run_worker(in_thread, thread=True)

    def _show_docs_pause(self, show: bool) -> None:
        try:
            self._main("#docs-pause-after", Button).display = show
        except (NoMatches, IndexError):
            return
        self._fit_controls()

    def _docs_pause_after(self) -> None:
        """Switch the running set to Human in the loop; the runner reads the
        mode again between stages, so it stops after the current one."""
        run = getattr(self, "_docs_run", None)
        if run is None:
            return
        from whyline.sdlc import review

        try:
            found = review.set_mode(self.session.root, run["slug"], "human")
        except Exception as caught:
            self.render_event(SessionEvent(kind="error", text=f"Could not pause after this stage: {caught}"))
            return
        kind = str(found.stage or "")
        run["pause_after"] = {"prd": "PRD"}.get(kind, kind.capitalize() or "this stage")
        self._main("#docs-pause-after", Button).display = False
        self._fit_controls()

    def _docs_progress(self, line: str, token: object) -> None:
        if token is not self._dispatch_token:
            return
        self.render_event(SessionEvent(kind="output", text=f"docs · {line}"))
        run = getattr(self, "_docs_run", None)
        if run is not None:
            what, _, last = line.rpartition(" · ")
            run["what"] = what if what and last == run["agent"] else line
            self._busy_text = f"docs: {run['name']} · {run['what']}"

    def _docs_done(self, start, outcome, error, token: object) -> None:
        if token is not self._dispatch_token:
            return
        self._docs_run = None
        self._show_docs_pause(False)
        self._set_busy(False)
        self._auto_cancel_event = None
        if error is not None or outcome is None or outcome.state == "error":
            reason = str(error or (outcome.message if outcome else "")) or "stopped"
            self.render_event(SessionEvent(kind="error", text=f"Docs for {start.name}: {reason}"))
            return
        if outcome.state == "waiting_for_home":
            self._open_docs(start.slug, "", open_home=True)
            return
        if outcome.state in ("waiting", "questions"):
            self._open_docs(start.slug, outcome.stage)
            return
        self.render_event(SessionEvent(kind="output", text=f"Docs for {start.name}: {outcome.state}."))

    def _open_docs(self, slug: str, kind: str, *, open_home: bool = False,
                   resume: bool = False) -> None:
        """Open the Docs screen on a set and document."""
        try:
            from whyline.console.docs_screen import DocsScreen
        except ImportError:
            self.render_event(SessionEvent(
                kind="output", text=f"{slug} is waiting for review at {kind}."))
            return
        self.push_screen(
            DocsScreen(self.session.root, set_slug=slug, kind=kind or None,
                       open_home=open_home, resume=resume),
            self._docs_closed,
        )

    def _docs_closed(self, result: object) -> None:
        """Docs closes with a HomeResult when the project home was chosen, or
        PlanBacklogResult when Plan this was pressed on a backlog row."""
        from whyline.console.docs_screen import HomeResult, PlanBacklogResult

        if isinstance(result, PlanBacklogResult):
            self._open_relay_plan(prefill=result)
            return
        if not isinstance(result, HomeResult):
            return
        if result.changed:
            self._switch_repo(result.root, True)  # the user just chose it: no extra confirmation
        github = result.github
        if github is None:
            self._open_docs(result.slug, "", resume=True)
            return
        from whyline.sdlc import github_repo

        question = github_repo.describe(github.owner, github.repo, github.private)

        def answered(yes: bool) -> None:
            if not yes:
                self._open_docs(result.slug, "", resume=True)
                return
            self._create_github(result, github)

        self.push_screen(ConfirmScreen(question, "Yes", "No"), answered)

    def _create_github(self, result: object, github: object) -> None:
        from whyline.sdlc import github_repo

        root, slug = self.session.root, result.slug
        self._set_busy(True, "home · creating the GitHub repository")

        def in_thread() -> None:
            url, error = "", ""
            try:
                url = github_repo.create_repo(root, owner=github.owner, name=github.repo,
                             private=github.private, slug=slug)
            except Exception as caught:  # never stops the pipeline
                error = str(caught) or type(caught).__name__
            self.call_from_thread(self._github_done, result, url, error)

        self.run_worker(in_thread, thread=True)

    def _github_done(self, result: object, url: str, error: str) -> None:
        self._set_busy(False)
        if error:
            self.render_event(SessionEvent(
                kind="error", text=f"GitHub repository not created: {error}. "
                                   "The set carries on without a remote."))
        else:
            self.render_event(SessionEvent(kind="output", text=f"GitHub repository created: {url}"))
        self._open_docs(result.slug, "", resume=True)

    def _start_auto_job(self, request: plan_job.AutoRunRequest, fingerprint: str) -> None:
        import threading

        cancel_event = threading.Event()
        self._auto_cancel_event = cancel_event
        self._auto_relay = True
        self._auto_request = request
        token = object()
        self._dispatch_token = token
        self._set_busy(True, "auto")
        root = self.session.root

        def in_thread() -> None:
            def progress(line: str) -> None:
                self.call_from_thread(self._auto_progress, line, token)

            result = None
            error = None
            try:
                result = plan_job.run_auto(
                    root,
                    request,
                    fingerprint,
                    progress=progress,
                    cancel_event=cancel_event,
                    launcher=lambda args: self.call_from_thread(self._launch_relay, args, auto=True),
                    runner=getattr(self, "_runner", None),
                )
            except Exception as caught:
                error = caught
            if error is not None:
                self.call_from_thread(self._auto_failed, error, token)
                return
            self.call_from_thread(self._auto_done, result, token)

        self.run_worker(in_thread, thread=True)

    def _auto_progress(self, line: str, token: object) -> None:
        if token is not self._dispatch_token:
            return
        self.render_event(SessionEvent(kind="output", text=line))
        self._busy_text = line

    def _auto_failed(self, error: Exception, token: object) -> None:
        if token is not self._dispatch_token:
            return
        self._set_busy(False)
        self._auto_cancel_event = None
        self._auto_relay = False
        self.render_event(
            SessionEvent(
                kind="error",
                text=f"Auto run stopped: {error or error.__class__.__name__}.",
            )
        )
        self._end_run_flow("Run stopped.")

    def _auto_done(self, result: dict | None, token: object) -> None:
        if token is not self._dispatch_token:
            return
        self._set_busy(False)
        self._auto_cancel_event = None
        if isinstance(result, dict):
            if "pause" in result:
                reason = result["pause"].get("reason", "")
                self.render_event(SessionEvent(kind="pause", text=reason))
                self._auto_relay = False
            elif result.get("phase") == "stopped":
                self.render_event(SessionEvent(kind="output", text="Auto run stopped."))
                self._auto_relay = False
        if not self._relay_running():
            self._end_run_flow("Auto run finished.")

    def _plan_saved(self, path: Path | None, *, has_test_plan: bool = False) -> None:
        if path is None:
            return
        from whyline_relay import testplan

        self._setup_plan_hint = path
        shown = (path.relative_to(self.session.root) if path.is_relative_to(self.session.root) else path).as_posix()
        test_path = testplan.path_for(path)
        if has_test_plan or test_path.is_file():
            shown_test = (
                test_path.relative_to(self.session.root)
                if test_path.is_relative_to(self.session.root)
                else test_path
            ).as_posix()
            text = (
                f"Saved {shown} and {shown_test} and committed them. Next: Set up, to pick the plan and who "
                "implements, tests and reviews."
            )
        else:
            text = (
                f"Saved {shown} and committed it. Next: Set up, to pick the plan and who "
                "implements, tests and reviews."
            )
        self.render_event(SessionEvent(kind="output", text=text))
        self._sync_relay_buttons()
        if self._run_flow:
            self._open_relay_setup(guided=True, plan=path)


    # -- the plan job (spec section 4) ------------------------------------
    def _set_plan_state(self, state: str) -> None:
        self._plan_state = state
        self._main("#plan-actions").display = state == "review"
        self._sync_mode_indicator()

    def _start_plan_job(self, request: plan_job.PlanRequest) -> None:
        def proceed(allowed: bool) -> None:
            if not allowed:
                self.render_event(SessionEvent(
                    kind="error",
                    text="This plan needs Antigravity, which isn't trusted here. "
                         "Pick other agents in Plan."))
                return
            self._plan_request = request
            self._plan_outcome = None
            self._approved_spec = None
            self.render_event(SessionEvent(
                kind="output", text=f'Planning "{request.name}". Progress follows.'))
            root = self.session.root
            self._run_plan(lambda progress: plan_job.run_request(root, request, progress))

        test_planner = getattr(request, "test_planner", "") or getattr(
            getattr(request, "drafter", ""), "_test_planner", ""
        )
        agents = {str(request.drafter), str(request.reviewer), str(request.writer)}
        if test_planner:
            agents.add(str(test_planner))
        if request.brainstorm:
            agents |= set(request.brainstorm["agents"])
        self._with_antigravity("antigravity" in agents, proceed)

    def _run_plan(self, work) -> None:
        root = self.session.root
        token = object()
        self._dispatch_token = token
        self._set_plan_state("working")
        self._set_busy(True, "planning")

        def in_thread() -> None:
            def progress(line: str) -> None:
                self.call_from_thread(self._plan_progress, line, token)

            outcome = None
            error = None
            try:
                outcome = work(progress)
            except Exception as caught:  # agent missing, timeout, relay pause...
                error = caught
            try:
                relay_ops.clear_live_run(root)
            except Exception as cleanup_error:
                if error is None:
                    error = cleanup_error
            if error is not None:
                self.call_from_thread(self._plan_failed, error, token)
                return
            self.call_from_thread(self._plan_done, outcome, token)

        self.run_worker(in_thread, thread=True)

    def _plan_progress(self, line: str, token: object) -> None:
        if token is not self._dispatch_token:
            return
        self.render_event(SessionEvent(kind="output", text=f"plan · {line}"))
        self._busy_text = f"planning: {line}"

    def _plan_failed(self, error: Exception, token: object) -> None:
        if token is not self._dispatch_token:
            return
        self._set_busy(False)
        self._set_plan_state("")
        if self._approved_spec:
            root = self.session.root
            shown = (
                self._approved_spec.relative_to(root)
                if self._approved_spec.is_relative_to(root)
                else self._approved_spec
            ).as_posix()
            kept = f"{shown} is saved; open Plan → Resume draft to continue the plan."
        else:
            kept = "Anything drafted so far is kept -- open Plan and choose Resume draft to try again."
        self._leave_plan()
        self.render_event(SessionEvent(
            kind="error",
            text=f"Planning stopped: {error or error.__class__.__name__}. {kept}",
        ))
        self._end_run_flow("Run stopped: no plan was saved.")


    def _plan_done(self, outcome: plan_job.Outcome, token: object) -> None:
        if token is not self._dispatch_token:
            return
        self._set_busy(False)
        self._plan_outcome = outcome
        if outcome.kind == "questions":
            self.render_event(SessionEvent(kind="output", text=plan_job.questions_text(outcome)))
            self._set_plan_state("answering")
        else:
            name = self._plan_request.name if self._plan_request else "plan"
            if outcome.stage == "synthesis":
                text = plan_job.synthesis_text(outcome)
            elif outcome.stage == "spec":
                text = plan_job.spec_summary(outcome.draft, name)
            else:
                text = plan_job.summary(outcome.draft, name)
            self.render_event(SessionEvent(kind="output", text=text))
            self._set_plan_state("review")
        self._main("#prompt", Input).focus()

    def _plan_reply(self, text: str) -> None:
        root, outcome = self.session.root, self._plan_outcome
        if outcome is None:
            return
        if self._plan_state == "review":
            if text.strip().lower() == "approve":
                self._approve_plan()
                return
            if outcome.stage == "synthesis":
                self._run_plan(
                    lambda progress: plan_job.run_synthesis_change(
                        root, self._plan_request, outcome, text, progress
                    )
                )
                return
            self._run_plan(
                lambda progress: plan_job.run_revision(
                    root, outcome, text, progress
                )
            )
            return
        if outcome.stage == "synthesis":
            feedback = relay_ops.question_feedback(outcome.questions, text)
            self._run_plan(
                lambda progress: plan_job.run_synthesis_change(
                    root, self._plan_request, outcome, feedback, progress
                )
            )
            return
        self._run_plan(lambda progress: plan_job.run_answer(root, outcome, text, progress))

    def _approve_plan(self, replace: bool = False) -> None:
        root, request = self.session.root, self._plan_request
        outcome = self._plan_outcome
        if outcome is None or request is None:
            return

        if outcome.stage == "synthesis":
            self._run_plan(
                lambda progress: plan_job.run_spec_from_synthesis(
                    root, request, outcome, progress
                )
            )
            return

        if outcome.stage == "spec":
            draft = outcome.draft
            try:
                spec_path = relay_ops.approve_spec(
                    root, draft, request.name, replace=replace
                )
            except relay_ops.plan_exists_error():
                from whyline_relay import specs

                target = root / "docs" / "specs" / f"{specs._slug(request.name)}.md"
                shown = (
                    target.relative_to(root) if target.is_relative_to(root) else target
                ).as_posix()
                self.push_screen(
                    ConfirmScreen(f"{shown} already exists. Replace it?", "Replace"),
                    lambda confirmed: confirmed and self._approve_plan(replace=True),
                )
                return
            except ValueError as error:
                where = f" The draft is still at {draft.path}." if draft else ""
                self.render_event(
                    SessionEvent(kind="error", text=f"{error}.{where}")
                )
                return
            self._approved_spec = spec_path
            shown = (
                spec_path.relative_to(root)
                if spec_path.is_relative_to(root)
                else spec_path
            ).as_posix()
            self.render_event(
                SessionEvent(
                    kind="output",
                    text=f"Saved {shown} and committed it. Writing the plan from it…",
                )
            )
            self._run_plan(
                lambda progress: plan_job.run_plan_from_spec(
                    root, request, spec_path, progress
                )
            )
            return

        from whyline_relay import testplan

        draft = outcome.draft
        had_draft_testplan = (
            bool(relay_ops.planner_agents(root)[2])
            and draft is not None
            and getattr(draft, "path", None) is not None
            and testplan.path_for(draft.path).is_file()
        )
        spec_str = ""
        if self._approved_spec:
            spec_str = (
                self._approved_spec.relative_to(root)
                if self._approved_spec.is_relative_to(root)
                else self._approved_spec
            ).as_posix()
        try:
            kwargs = {"spec": spec_str} if spec_str else {}
            path = relay_ops.approve_plan(
                root,
                draft,
                request.name,
                replace=replace or request.replace,
                **kwargs,
            )
        except relay_ops.plan_exists_error():
            shown = relay_ops.plan_path(root, request.name).relative_to(root).as_posix()
            self.push_screen(
                ConfirmScreen(f"{shown} already exists. Replace it?", "Replace"),
                lambda confirmed: confirmed and self._approve_plan(replace=True),
            )
            return
        except ValueError as error:  # plan.PlanError: the draft isn't usable yet
            self.render_event(
                SessionEvent(
                    kind="error",
                    text=f"{error}. The draft is still at {draft.path}.",
                )
            )
            return
        self._leave_plan()
        self._plan_saved(path, has_test_plan=had_draft_testplan)

    def _discard_plan(self) -> None:
        if self._plan_outcome is not None:
            if self._plan_outcome.stage == "synthesis":
                pass
            elif self._plan_outcome.stage == "spec" or getattr(self._plan_outcome.draft, "source", "") == "spec":
                relay_ops.discard_spec(self.session.root)
            else:
                relay_ops.discard_draft(self.session.root, self._plan_outcome.draft)
        self._leave_plan()
        self.render_event(SessionEvent(kind="output", text="Draft discarded."))
        self._end_run_flow("Run stopped: no plan was saved.")

    def _leave_plan(self) -> None:
        self._plan_request = None
        self._plan_outcome = None
        self._approved_spec = None
        self._set_plan_state("")

    def action_leave_plan(self) -> None:
        if self._plan_state not in ("review", "answering"):
            return
        draft = self._plan_outcome.draft if self._plan_outcome else None
        self._leave_plan()
        where = f"It is still at {draft.path}." if draft else "Open Plan and choose Resume draft to come back."
        self.render_event(SessionEvent(kind="output", text=f"Left the plan. {where}"))
        self._end_run_flow("Run stopped: no plan was saved.")

    def _run_flow_start(self) -> None:
        """Run (spec 6a): which plan, then who does what, then check and start."""
        if self._refuse_in_home():
            return
        if self._relay_running():
            self.render_event(SessionEvent(kind="error", text="The relay is already running."))
            return
        if self._release_running():
            self.render_event(SessionEvent(kind="error", text="A release is running."))
            return
        if self._plan_state:
            self.render_event(SessionEvent(
                kind="error",
                text="A plan is already in progress: approve it, Discard it, or press Esc."))
            return
        self._run_flow = True
        if not relay_ops.list_plans(self.session.root):
            self.render_event(SessionEvent(kind="output", text="No plan yet -- let's make one."))
            self._open_relay_plan()
            return
        from whyline.console.relay_screens import RunChoiceScreen

        self.push_screen(RunChoiceScreen(), self._run_choice)

    def _run_choice(self, choice: str | None) -> None:
        if choice == "new":
            self._open_relay_plan()
        elif choice == "existing":
            self._open_relay_setup(guided=True)
        else:
            self._end_run_flow("Run cancelled.")

    def _end_run_flow(self, text: str) -> None:
        if self._run_flow:
            self._run_flow = False
            self.render_event(SessionEvent(kind="output", text=text))

    def _pause_text(self) -> str:
        text = getattr(self, "_last_pause_text", "") or ""
        if text:
            return text
        try:
            from whyline_relay import state as relay_state

            saved = relay_state.load(self.session.root)
            return saved.paused_reason if saved and saved.paused_reason else ""
        except Exception:
            return ""

    def _stage_role(self) -> str:
        """The role the saved RelayState.stage maps to through the configured
        pipeline (or the legacy stage names); empty when unknown."""
        try:
            from whyline_relay import config as relay_config, state as relay_state

            saved = relay_state.load(self.session.root)
            stage = getattr(saved, "stage", "") or ""
            if not stage:
                return ""
            pipe = relay_config.load(self.session.root).pipeline
            found = pipe.stages.get(stage) if pipe is not None else None
            if found is not None:
                return found.role
            return {"implement": "implementer", "test": "tester", "review": "reviewer"}.get(stage, "")
        except Exception:
            return ""

    def _paused_role(self, text: str) -> str:
        """The role of the paused stage. Falls back to a role the pause text
        names, then the limited agent's role, then the implementer."""
        staged = self._stage_role()
        if staged:
            return staged
        lowered = text.lower()
        for role in ("implementer", "tester", "reviewer"):
            if role in lowered:
                return role
        try:
            for row in relay_ops.run_roles(self.session.root):
                if row.current and lowered.startswith(row.current.lower()):
                    return row.role
        except Exception:
            pass
        return "implementer"

    def _sync_continue_buttons(self) -> None:
        """Continue with <agent> buttons on a limit, login or exhausted-chain
        pause; hidden for any other pause."""
        from whyline.console import recovery

        buttons = [self._main(f"#pause-continue-{i}", Button) for i in range(3)]
        note = self._main("#pause-continue-note", Static)
        box = self._main("#pause-add-backup")
        text = self._pause_text()
        limit_pause = bool(text) and (
            recovery._quota_text(text)
            or recovery._looks_logged_out(text)
            or "every backup in the chain is unavailable" in text
        )
        ready: list[str] = []
        why = ""
        if limit_pause:
            role = self._paused_role(text)
            try:
                ready = relay_ops.ready_for(self.session.root, role)[:3]
                if not ready:
                    why = ", ".join(
                        f"{row.agent} — {row.why}"
                        for row in relay_ops.agent_readiness(self.session.root)
                        if not row.ready
                    )
            except Exception:
                ready = []
            self._pause_role = role
        self._continue_agents = ready
        for i, button in enumerate(buttons):
            agent = ready[i] if i < len(ready) else ""
            button.label = f"Continue with {agent}" if agent else ""
            button.display = bool(agent)
        box.display = bool(ready)
        cap_pause = relay_ops.is_round_cap_pause(text)
        self._main("#pause-add-rounds", Button).display = cap_pause
        self._main("#pause-set-rounds", Button).display = cap_pause
        note.display = limit_pause and not ready
        if note.display:
            note.update(f"No other agent is ready: {why}" if why else "No other agent is ready")

    def _round_cap_chosen(self, choice: Any) -> None:
        if choice:
            action, value = choice
            self._change_round_cap("set", value, resume=action == "resume")

    def _change_round_cap(self, how: str, value: str, *, resume: bool) -> None:
        """Saves a new round cap (`set` to value, or `add` value), then optionally resumes."""
        root = self.session.root
        try:
            if how == "add":
                by = relay_ops.parse_max_rounds(value)
                old, new, task = relay_ops.add_rounds(root, by)
            else:
                old, new, task = relay_ops.raise_round_cap(root, value)
        except Exception as exc:
            self.render_event(SessionEvent(kind="error", text=str(exc)))
            return
        text = f"Round cap {old} → {new}"
        if resume:
            text += f"; resuming {task}." if task else "; resuming."
        else:
            text += "."
        self.render_event(SessionEvent(kind="output", text=text))
        if resume:
            self._manual_passed = False
            self._launch_relay(["resume"])

    def _continue_with(self, index: str) -> None:
        agents = getattr(self, "_continue_agents", [])
        agent = agents[int(index)] if index.isdigit() and int(index) < len(agents) else index
        if agent not in agents:
            return
        role = getattr(self, "_pause_role", "implementer")
        try:
            add_backup = bool(self._main("#pause-add-backup", Checkbox).value)
            args = relay_ops.switch_role(self.session.root, role, agent, add_backup)
        except Exception as exc:
            self.render_event(SessionEvent(kind="error", text=f"Could not switch {role}: {exc}"))
            return
        self.render_event(SessionEvent(kind="output", text=f"Switched {role} to {agent}; resuming."))
        self._manual_passed = False
        self._launch_relay(args)

    def _resume_should_allow_dirty(self) -> bool:
        try:
            from whyline_relay import gitcheck, state as relay_state

            saved = relay_state.load(self.session.root)
            if not saved or not saved.task_id:
                return False
            dirty = [
                p
                for p in gitcheck.dirty_paths(self.session.root)
                if not p.startswith(".whyline/relay/")
            ]
            return bool([p for p in dirty if p != ".whyline/decisions.md"])
        except Exception:
            return False

    def open_docs(self, set_slug: str | None = None, kind: str | None = None) -> None:
        """The Docs screen, optionally opened on a document set and document."""
        from whyline.console.docs_screen import DocsScreen

        self.push_screen(DocsScreen(self.session.root, set_slug=set_slug, kind=kind),
                         self._docs_closed)

    def _open_queue(self) -> None:
        if self._refuse_in_home():
            return
        from whyline.console.queue_screen import QueueScreen

        self.push_screen(QueueScreen(self.session.root), self._queue_closed)

    def _queue_closed(self, fix: str | None) -> None:
        """Open on the screen that fixes a held queue: the relay's Resolve or Release."""
        if fix == "release":
            self._open_release()
        elif fix == "relay":
            self._start_resolve_flow(source="resume")

    def _queue_title_tick(self) -> None:
        from whyline.console.queue_screen import title_suffix

        suffix = title_suffix(self.session.root)
        if suffix != getattr(self, "_queue_suffix", ""):
            self._queue_suffix = suffix
            self._sync_mode_indicator()

    def _open_release(self) -> None:
        if self._refuse_in_home():
            return
        from whyline.console.release_screens import ReleaseScreen

        self._release_for_task = None
        self.push_screen(
            ReleaseScreen(
                self.session.root,
                start_release=self._start_release,
                start_rehearse=self._start_rehearse,
            )
        )

    def _release_screen(self, *, checklist: list[str], auto_check: bool) -> Any:
        """A ReleaseScreen that shows a plan release task's checklist above the
        steps and, with auto_check, runs Check as soon as it opens. In auto
        mode a check with every item ✓ starts the release by itself."""
        from whyline.console.release_screens import ReleaseScreen
        from whyline.release import ready as release_ready

        class PlanReleaseScreen(ReleaseScreen):
            def on_mount(self) -> None:
                super().on_mount()
                if checklist:
                    lines = ["The plan's release task:"]
                    for i, item in enumerate(checklist, 1):
                        clean = re.sub(r"^(\d+\.|\*|-)\s*", "", item)
                        lines.append(f"   {i}. {clean}")
                    self.query_one("#release-body").mount(
                        Static("\n".join(lines), markup=False), before=0)
                if auto_check:
                    self._run_check()

            def _show_check(self, version: str, items: list) -> None:
                super()._show_check(version, items)
                if (
                    auto_check
                    and self._items is items
                    and self.chosen_mode() == "auto"
                    and release_ready.ok(items)
                ):
                    self._start()

        return PlanReleaseScreen(
            self.session.root,
            start_release=self._start_release,
            start_rehearse=self._start_rehearse,
        )

    def _open_release_for_task(self) -> None:
        """Run Release from a plan's release task: once the release finishes,
        the console sends `done <task>` the way typing it does."""
        if self._refuse_in_home() or not getattr(self, "_release_task", None):
            return
        task_id, checklist = self._release_task
        self._release_for_task = task_id
        self.push_screen(self._release_screen(checklist=checklist, auto_check=False))

    def _plan_release_due(self) -> bool:
        """True when the plan has no unticked task and the release config asks
        for a release after a plan."""
        from whyline.queue import state as queue_state
        from whyline.release import config as release_config

        try:
            queue = queue_state.load(self.session.root)
            if queue is not None and queue_state.active(queue):
                return False  # the queue releases each plan itself
            if not release_config.load(self.session.root).start_after_plan:
                return False
            plan = relay_ops.configured_plan(self.session.root)
            return any(
                info.total and info.done >= info.total and info.path == plan
                for info in relay_ops.list_plans(self.session.root)
            )
        except Exception:
            return False

    def _build_record_after_plan(self) -> None:
        """When the finished plan belongs to a document set, run its build-record stage once."""
        from whyline.sdlc import record

        if getattr(self, "_build_record_running", False):
            return
        try:
            plan = relay_ops.configured_plan(self.session.root)
            found = record.set_for_plan(self.session.root, plan)
            if found is None or not any(
                info.total and info.done >= info.total and info.path == plan
                for info in relay_ops.list_plans(self.session.root)
            ):
                return
        except Exception:
            return
        self._build_record_running = True
        root, slug = self.session.root, found.slug

        def work() -> None:
            try:
                from whyline.sdlc import docset as docset_mod, workspace

                docs = workspace.docs_root(root)
                record.record_amendments(root, docs, docset_mod.load(docs, slug))
                outcome = record.run_build_record(
                    root, slug,
                    progress=lambda text: self.call_from_thread(
                        self.render_event, SessionEvent(kind="output", text=text)
                    ),
                )
                text = (
                    f"Build record for {slug} approved."
                    if outcome == "approved"
                    else f"Build record for {slug} is waiting in Docs."
                )
            except Exception as error:
                text = f"Build record for {slug} failed: {error}"
            finally:
                self._build_record_running = False
            self.call_from_thread(self.render_event, SessionEvent(kind="output", text=text))

        self.run_worker(work, thread=True)

    def _release_after_plan(self) -> None:
        self._build_record_after_plan()
        if self._release_running() or not self._plan_release_due():
            return
        self._release_for_task = None
        self.push_screen(self._release_screen(checklist=[], auto_check=True))

    def _start_release(self, choice: Any) -> None:
        self._release_choice = choice
        self._run_release(resume=False)

    def _default_rehearse_choice(self) -> Any:
        from whyline.console.release_screens import ReleaseChoice
        from whyline.release import config as release_config
        from whyline.release import ready as release_ready
        from whyline.release import version as release_version

        cfg = release_config.load(self.session.root)
        current = release_version.starting(
            self.session.root, cfg, run=release_ready.default_run,
        )
        if not release_version.released(
            self.session.root, current, run=release_ready.default_run,
        ):
            version = current
        else:
            version = release_version.bump(current, "patch")
        return ReleaseChoice(version, cfg.mode)

    def _start_rehearse(self, choice: Any = None) -> None:
        import threading

        if self._refuse_in_home() or self._release_running():
            return
        if choice is None:
            try:
                choice = self._default_rehearse_choice()
            except Exception as exc:  # noqa: BLE001 - report instead of crashing console
                self.render_event(
                    SessionEvent(kind="error", text=f"Could not start rehearsal: {exc}")
                )
                return
        self._release_choice = choice
        self._release_active = True
        self._release_rehearsing = True
        self._release_cancel = threading.Event()
        self._release_progress = None
        self._release_detail = ""
        self._set_busy(True, f"rehearse v{choice.version}")
        self._sync_relay_buttons()
        cancel = self._release_cancel
        self.run_worker(lambda: self._rehearse_thread(choice, cancel), thread=True)

    def _rehearse_thread(self, choice: Any, cancel: Any) -> None:
        from whyline.release import config as release_config
        from whyline.release import rehearse as release_rehearse

        root = self.session.root

        def on_progress(progress: Any) -> None:
            self._release_progress = progress
            self._release_detail = ""
            self._release_say(f"rehearse · {progress.title}: {progress.detail}")

        try:
            cfg = release_config.load(root)
            runner = getattr(self, "_rehearse_run", None) or release_rehearse.run
            result = runner(
                root,
                cfg,
                choice.version,
                on_progress=on_progress,
                cancel_event=cancel,
                say=self._release_say,
            )
        except Exception as exc:  # noqa: BLE001 - show failure instead of crashing console
            result = release_rehearse.Rehearsal(
                ok=False,
                stopped_at="",
                failed=release_rehearse.FailedStep(title="Rehearsal", reason=str(exc)),
                version=choice.version,
                commits=(),
                notes=release_rehearse.RehearsalNotes(),
                checks=(),
                security=release_rehearse.SecurityCounts(),
                artifacts=(),
                would=(),
            )
        self.call_from_thread(self._rehearse_finished, result, choice)

    def _rehearse_finished(self, result: Any, choice: Any) -> None:
        from whyline.console.release_screens import RehearsalResultScreen, ReleaseChoice

        self._release_active = False
        self._release_rehearsing = False
        self._release_cancel = None
        self._release_progress = None
        self._set_busy(False)
        self._sync_relay_buttons()

        def release_now(version: str) -> None:
            self._start_release(ReleaseChoice(version, choice.mode))

        self.push_screen(RehearsalResultScreen(result, release_now=release_now))

    def _release_running(self) -> bool:
        return bool(getattr(self, "_release_active", False))

    def _run_release(self, *, resume: bool, rerun: bool = False) -> None:
        import threading

        if self._release_running():
            return
        self._release_active = True
        self._release_cancel = threading.Event()
        self._release_pr_flag = False
        self._release_stopped = False
        self._release_progress = None
        self._release_detail = ""
        choice = self._release_choice
        self._set_busy(True, f"release v{choice.version}")
        self._sync_relay_buttons()
        cancel = self._release_cancel
        self.run_worker(
            lambda: self._release_thread(choice, resume, cancel, rerun), thread=True)

    def _release_say(self, text: str) -> None:
        self.call_from_thread(self.render_event, SessionEvent(kind="output", text=text))

    def _release_ask(self, screen: Any, default: Any) -> Any:
        """Shows a popup from the release thread and waits for its answer."""
        import threading

        done = threading.Event()
        answer: list[Any] = []

        def finished(result: Any) -> None:
            answer.append(result)
            done.set()

        self.call_from_thread(self.push_screen, screen, finished)
        while not done.wait(0.1):
            if not self.is_running:
                return default
        return answer[0] if answer else default

    def _release_thread(
        self, choice: Any, resume: bool, cancel: Any, rerun: bool = False,
    ) -> None:
        from dataclasses import replace

        from whyline.console.release_screens import (
            EDIT, USE, ConfirmStepScreen, NotesReviewScreen,
        )
        from whyline.release import config as release_config
        from whyline.release import engine as release_engine
        from whyline.release import notes as release_notes
        from whyline.release import plan as release_plan
        from whyline.release import ready as release_ready

        root = self.session.root
        engine = getattr(self, "_release_engine", None) or release_engine

        def on_progress(progress: Any) -> None:
            self._release_progress = progress
            self._release_detail = ""
            self._release_say(f"release · {progress.title}: {progress.detail}")

        def on_detail(text: str) -> None:
            self._release_detail = text
            progress = self._release_progress
            title = progress.title if progress is not None else "release"
            self._release_say(f"release · {title}: {text}")

        done_lines = release_plan.done_checklist(root)
        done_shown: list[bool] = []

        def confirm(step: Any) -> bool:
            detail = ""
            checklist = ""
            if done_lines is not None and not done_shown:
                checklist = release_plan.done_text(done_lines)
            done_shown.append(True)
            if step.id == "bring-in-main":
                try:
                    detail = release_plan.bring_confirmation(
                        root, replace(release_config.load(root), mode=choice.mode))
                except Exception:  # noqa: BLE001 - no checkout or no network: title only
                    detail = ""
            return bool(self._release_ask(
                ConfirmStepScreen(step.title, step.irreversible, detail, checklist,
                                  release_plan.has_pending(done_lines) and bool(checklist)),
                False))

        def confirm_notes(path: Any, checked: Any = None) -> bool:
            while True:
                try:
                    text = Path(path).read_text(encoding="utf-8")
                except OSError:
                    text = ""
                current = replace(checked, text=text) if checked is not None else text
                answer = self._release_ask(NotesReviewScreen(path, current), "stop")
                if answer == USE:
                    return True
                if answer != EDIT:
                    break
                opener = getattr(self, "_release_open_file", None)
                if opener is None:
                    from whyline.console.ideas_screen import _open_with_macos as opener
                message = opener(Path(path))
                if message:
                    self._release_say(f"Could not open the notes: {message}")
            self._release_stopped = True
            cancel.set()
            return False

        def tracked(step: Any) -> Any:
            def run_step(cancel_event: Any) -> Any:
                try:
                    outcome = step.run(cancel_event)
                except Exception as exc:
                    if getattr(exc, "open_pr", False):
                        self._release_pr_flag = True
                    raise
                if step.id == "after" and update.is_whyline_project(root):
                    self.call_from_thread(self._check_installed)
                return outcome

            return replace(step, run=run_step)

        try:
            cfg = replace(release_config.load(root), mode=choice.mode)
            if getattr(choice, "notes_hint", ""):
                release_notes.save_hint(root, choice.version, choice.notes_hint)
            built = release_plan.build(
                root, cfg, choice.version,
                ask_agent=getattr(self, "_release_ask_agent", None),
                confirm_notes=confirm_notes, on_progress=on_detail, say=self._release_say,
                done_lines=done_lines,
            )
            steps = [tracked(step) for step in built.steps]
            if rerun:
                rerunner = getattr(self, "_release_rerun_fn", None) or engine.rerun_and_resume
                result = rerunner(
                    root, {step.id: step for step in steps},
                    run=getattr(self, "_release_run", release_ready.default_run),
                    mode=choice.mode, confirm=confirm, confirm_source="console",
                    on_progress=on_progress, cancel_event=cancel)
            elif resume:
                result = engine.resume(
                    root, {step.id: step for step in steps}, version=choice.version,
                    mode=choice.mode, confirm=confirm, confirm_source="console",
                    on_progress=on_progress, cancel_event=cancel)
            else:
                result = engine.run(
                    root, release_engine.Plan(built.version, steps), mode=choice.mode,
                    confirm=confirm, confirm_source="console",
                    on_progress=on_progress, cancel_event=cancel)
        except Exception as exc:  # a broken setup must not end the console
            result = release_engine.Result("error", str(exc))
        cleanup_candidates = release_plan.CleanupCandidates()
        if result.status == "done":
            try:
                finder = (
                    getattr(self, "_release_cleanup_candidates", None)
                    or release_plan.cleanup_candidates
                )
                cleanup_candidates = finder(
                    root, cfg, run=getattr(self, "_release_run", release_ready.default_run),
                )
            except Exception:  # noqa: BLE001 - cleanup check must not break a finished release
                cleanup_candidates = release_plan.CleanupCandidates()
        self.call_from_thread(self._release_finished, result, cleanup_candidates)

    def _release_finished(self, result: Any, cleanup: Any = None) -> None:
        self._release_active = False
        self._release_cancel = None
        self._release_progress = None
        self._set_busy(False)
        self._sync_relay_buttons()
        version = self._release_choice.version
        if result.status == "done":
            self.render_event(SessionEvent(kind="output", text=f"Release v{version} finished."))
            task = getattr(self, "_release_for_task", None)
            self._release_for_task = None
            if task and getattr(self, "_release_task", None):
                self._release_task = None
                self._sync_mode_indicator()
                self._launch_relay(["done", task])
            if cleanup is not None and not cleanup.empty:
                self._show_release_cleanup(cleanup)
        elif result.status == "failed" and not self._release_stopped:
            text = result.message
            if self._saved_failure() is None and self._release_choice.mode == "auto":
                text += "\nResolve is waiting in the Release window."
            self.render_event(SessionEvent(kind="error", text=text))
            self._show_release_failed(result.message)
        elif result.status == "error":
            self.render_event(SessionEvent(kind="error", text=result.message))
        else:
            self.render_event(SessionEvent(kind="output", text=result.message))

    def _show_release_cleanup(self, candidates: Any) -> None:
        from whyline.console.release_screens import ReleaseCleanupScreen

        run_cleanup = getattr(self, "_release_run_cleanup", None)
        self.push_screen(
            ReleaseCleanupScreen(self.session.root, candidates, run_cleanup=run_cleanup)
        )

    def _show_release_failed(self, message: str, *, fix_kept: bool = False) -> None:
        """The stopped-release window; Resolve… beside Resume unless CI failed."""
        from whyline.console.release_screens import ReleaseFailedScreen, ResolveScreen
        from whyline.release import config as release_config
        from whyline.release import ready as release_ready
        from whyline.release import resolve as release_resolve
        from whyline.release import state as release_state

        root = self.session.root
        self._release_stop_text = message
        failure = self._saved_failure()
        resolve = None
        if failure is None:
            try:
                saved = release_state.load(root)
            except Exception:  # noqa: BLE001 - no saved state: nothing to resolve
                saved = None
            kind = str(getattr(saved, "kind", "") or "")
            data = dict(getattr(saved, "data", None) or {})
            version = self._release_choice.version
            run = getattr(self, "_release_run", release_ready.default_run)
            fetch = getattr(self, "_release_fetch", release_ready.default_fetch)

            def resolve() -> Any:
                cfg = release_config.load(root)
                return ResolveScreen(
                    root, cfg, version, release_ready.ReadyItem(kind or "stop", False, message),
                    run=run, fetch=fetch,
                    explain=lambda: release_resolve.explain_stop(
                        root, cfg, version, kind, data, message, run=run, fetch=fetch))

        self.push_screen(
            ReleaseFailedScreen(message, self._release_pr_flag, failure, resolve=resolve,
                                fix_kept=fix_kept),
            self._release_failure_done,
        )

    def _saved_failure(self) -> Any:
        from whyline.release import ci_failure
        from whyline.release import state as release_state

        try:
            saved = release_state.load(self.session.root)
            return ci_failure.Failure.from_dict(saved.failure) if saved else None
        except Exception:
            return None

    def _release_failure_done(self, choice: Any) -> None:
        from whyline.console.release_screens import FixAsk

        if isinstance(choice, FixAsk):
            message = getattr(self, "_release_stop_text", "")
            self._begin_resolve_fix(
                choice, lambda kept: self._show_release_failed(message, fix_kept=kept))
        elif choice == "resume":
            self._run_release(resume=True)
        elif choice == "rerun":
            self._run_release(resume=True, rerun=True)
        elif choice == "open-pr":
            self._open_release_pr()
        elif choice == "ask":
            self._ask_release_agent()

    def _ask_release_agent(self) -> None:
        """Ask a read-only agent why the release failed, then show its answer."""
        from whyline.release import ready as release_ready

        failure = self._saved_failure()
        if failure is None:
            self.render_event(SessionEvent(kind="error", text="There is no failure to ask about."))
            return
        self._ask_about_failure(
            self.session.root, failure, getattr(self, "_release_run", release_ready.default_run))

    def _ask_about_failure(self, root: Path, failure: Any, run: Any) -> None:
        from whyline.release import ci_failure
        from whyline.release import plan as release_plan

        agent = ""
        try:
            from whyline.relaychat import agent_choice

            agent = agent_choice.pick(root, None).agent or ""
        except Exception:  # noqa: BLE001 - the name is only for the message
            pass
        ask_agent = (getattr(self, "_release_ask_agent", None)
                     or release_plan.default_ask_agent(root, in_repo=True))
        self.render_event(SessionEvent(kind="output", text=f"Asking {agent or 'the agent'}…"))
        self._set_busy(True, f"asking {agent or 'the agent'}")

        def work() -> None:
            try:
                answer = ci_failure.ask(root, failure, ask_agent=ask_agent, run=run)
            except Exception as exc:  # noqa: BLE001
                self.call_from_thread(self._release_answer_failed, str(exc))
                return
            self.call_from_thread(self._release_answered, failure, answer, agent)

        self.run_worker(work, thread=True)

    def _release_answer_failed(self, message: str) -> None:
        self._set_busy(False)
        self.render_event(SessionEvent(kind="error", text=f"The agent could not answer: {message}"))

    def _release_answered(self, failure: Any, answer: Any, agent: str) -> None:
        from whyline.console.release_screens import ReleaseAnswerScreen

        self._set_busy(False)
        self.render_event(SessionEvent(kind="output", text=answer.text))
        self.push_screen(
            ReleaseAnswerScreen(answer.text, answer.needs_fix, agent),
            lambda choice: self._release_answer_done(choice, failure, answer),
        )

    def _release_answer_done(self, choice: Any, failure: Any, answer: Any) -> None:
        if choice == "fix":
            self._begin_release_fix(failure, answer)

    def _begin_release_fix(self, failure: Any, answer: Any) -> None:
        """A Fix session for a failed release: it edits, each change waits for approval,
        and nothing is pushed."""
        from whyline.console import fixmode

        root = self.session.root
        say = lambda text: self.render_event(SessionEvent(kind="output", text=text))  # noqa: E731
        if fixmode.fix_level(root) == fixmode.LEVEL_SUGGEST:
            say("Your Fix level is Suggest, so the agent won't edit. "
                "Choose Fix with approval in Settings to let it.")
            return
        try:
            session = fixmode.open_session(
                root, fixmode.pause_id("release-ci", failure.run_id or failure.text()),
                self.session.agent or "")
        except Exception:  # noqa: BLE001
            session = fixmode.Session(pause_id="release-ci", agent=self.session.agent or "")
        if not session.turns:
            stamp = self._wall().isoformat()
            session.turns.append(
                fixmode.Turn("you", "The release's CI failed:\n" + failure.text(), stamp))
            session.turns.append(fixmode.Turn(session.agent or "agent", answer.text, stamp))
        self._run_release_fix(session, getattr(self._release_choice, "version", ""))

    def _begin_resolve_fix(self, ask: Any, on_done: Any) -> None:
        """Do this from Resolve: the same Fix turn, with the accepted proposal as its
        instruction. on_done(kept) runs when the user has chosen Keep or Undo."""
        from whyline.console import fixmode
        from whyline.release import ready as release_ready
        from whyline.release import resolve as release_resolve

        root = self.session.root
        say = lambda text: self.render_event(SessionEvent(kind="output", text=text))  # noqa: E731
        if fixmode.fix_level(root) == fixmode.LEVEL_SUGGEST:
            say("Your Fix level is Suggest, so the agent won't edit. "
                "Choose Fix with approval in Settings to let it.")
            return
        try:
            session = fixmode.open_session(
                root, fixmode.pause_id("release-resolve", ask.resolution.key),
                self.session.agent or "")
        except Exception:  # noqa: BLE001
            session = fixmode.Session(pause_id="release-resolve", agent=self.session.agent or "")
        session.turns.append(fixmode.Turn("you", ask.request, self._wall().isoformat()))
        run = getattr(self, "_release_run", release_ready.default_run)

        def finished(res: Any) -> None:
            if res is not None:
                try:
                    release_resolve.record_fix(root, ask.resolution, ask.text,
                                               str(getattr(res, "status", "")), run=run)
                except Exception:  # noqa: BLE001 - the record never blocks the fix
                    pass

        self._run_release_fix(session, "", on_done=on_done, on_result=finished)

    def _run_release_fix(self, session: Any, version: str, *, on_done: Any = None,
                         on_result: Any = None) -> None:
        import threading

        from whyline.console import fixmode, recovery
        from whyline_relay import setup as relay_setup

        root = self.session.root
        say = lambda text: self.render_event(SessionEvent(kind="output", text=text))  # noqa: E731
        chain: list[str] = []
        for name in [session.agent or "", *self._fix_backups(relay_setup, root)]:
            if name and name not in chain:
                chain.append(name)
        cancel = threading.Event()
        self._ask_cancel = cancel
        runner = self._runner or recovery._AUTO_RUNNER

        def progress(text: str) -> None:
            self.call_from_thread(self.render_event, SessionEvent(kind="output", text=text))

        def fix_thread() -> None:
            res = None
            try:
                res = fixmode.run_fix(
                    root, session, agent_chain=chain, runner=runner,
                    on_progress=progress, cancel_event=cancel)
            except Exception as exc:  # noqa: BLE001
                progress(f"Fix failed: {exc}")
            finally:
                if on_result is not None:
                    on_result(res)
                if on_done is None:
                    self.call_from_thread(self._release_fix_finished, res, cancel, version)
                else:
                    self.call_from_thread(
                        self._release_fix_finished, res, cancel, version, on_done)

        say(f"{chain[0] if chain else 'The agent'} is fixing…")
        self._set_busy(True, "fixing the release failure")
        self.run_worker(fix_thread, thread=True)

    def _release_fix_finished(self, res: Any, cancel: Any, version: str,
                              on_done: Any = None) -> None:
        """on_done(kept) is the Resolve path: it replaces the already-tagged note."""
        from whyline.console.release_screens import FIX_DONE_TEXT, ReleaseFixResultScreen

        self._ask_cancel = None
        self._set_busy(False)
        say = lambda text: self.render_event(SessionEvent(kind="output", text=text))  # noqa: E731
        if cancel.is_set() or res is None or res.status not in ("proposal", "violation"):
            say("Fix stopped; partial edits were undone." if cancel.is_set()
                else "No agent could make a guarded fix.")
            if on_done is not None:
                on_done(False)
            return

        def decided(answer: Any) -> None:
            from whyline.console import fixmode

            if answer == "undo" and res.snapshot is not None:
                try:
                    restored = fixmode.undo(self.session.root, res.snapshot)
                    say(f"Undid the fix: {len(restored)} path(s) restored.")
                except fixmode.FixModeError as exc:
                    say(f"Could not undo the fix: {exc}")
            elif res.status == "proposal":
                say("Changes kept. Nothing was pushed.")
            if on_done is not None:
                on_done(answer == "keep" and res.status == "proposal")
            else:
                say(FIX_DONE_TEXT.format(version=version))

        self.push_screen(ReleaseFixResultScreen(res), decided)

    def _open_release_pr(self) -> None:
        from whyline.release import config as release_config
        from whyline.release import github

        root = self.session.root
        opener = getattr(self, "_release_open_pr_fn", None) or github.open_pr

        def work() -> None:
            try:
                branch = release_config.load(root).branch
                event = SessionEvent(kind="output", text=f"Pull request: {opener(root, branch)}")
            except Exception as exc:
                event = SessionEvent(kind="error", text=str(exc))
            self.call_from_thread(self.render_event, event)

        self.run_worker(work, thread=True)

    def _open_relay_setup(self, guided: bool = False, plan: Path | None = None) -> None:
        if self._refuse_in_home():
            return
        from whyline.console.relay_screens import RelaySetupScreen

        try:
            paused = bool(relay_ops.paused_run(self.session.root))
        except Exception:
            paused = False

        self.push_screen(
            RelaySetupScreen(self.session.root, guided=guided, plan=plan, paused=paused),
            self._setup_done,
        )

    def _setup_done(self, choice: Any) -> None:
        if choice == "open-settings":
            self._run_flow = False
            self._open_settings()
            return
        if choice == "start":
            self._run_flow = False
            root = self.session.root
            self._launch_relay(relay_ops.start_args(root, relay_ops.configured_plan(root) or root))
        elif choice == "resume" or (isinstance(choice, tuple) and choice and choice[0] == "resume"):
            self._run_flow = False
            cleared_lines = choice[1] if isinstance(choice, tuple) and len(choice) > 1 else []
            for line in cleared_lines:
                self.render_event(SessionEvent(kind="output", text=line))
            self._manual_passed = False
            args = ["resume"]
            if isinstance(choice, tuple) and len(choice) > 2 and choice[2] == "allow-dirty":
                args.append("--allow-dirty")
            elif self._resume_should_allow_dirty():
                args.append("--allow-dirty")
            self._launch_relay(args)
        elif choice == "plan":
            self._run_flow = True
            self._open_relay_plan()
        elif isinstance(choice, tuple) and len(choice) == 2 and choice[0] == "resolve":
            self._run_flow = False
            self._start_resolve_flow(source="setup", fail_lines=choice[1])
        else:
            self._run_flow = False


    def _relay_running(self) -> bool:
        return self._relay is not None and self._relay.running()

    def _live_relay(self) -> str | None:
        try:
            return relay_ops.live_run(self.session.root)
        except Exception:
            return None

    def _watch_external_relay(self) -> None:
        """A relay outlives the console that started it. Keep Stop usable for
        one started by another console or a terminal."""
        live = None if self._relay_running() else self._live_relay()
        was_live = self._external_relay
        if live == self._external_relay or not self.screen_stack:
            return
        self._external_relay = live
        try:
            stop = self._main("#stop", Button)
        except NoMatches:
            return
        stop.disabled = not (self._busy_text or self._relay_running() or live)
        if live and not was_live:
            if self._files_on:
                self._arm_follow()
        elif not live and was_live:
            if not self._busy_text and not self._relay_running():
                self._disarm_follow()

    def _current_fail_lines(self) -> list[str]:
        fails = list(getattr(self, "_resolve_source_fail_lines", []))
        try:
            status = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=self.session.root,
                capture_output=True,
                text=True,
            ).stdout.strip()
            if not status:
                fails = [l for l in fails if "uncommitted changes" not in l]
        except Exception:
            pass
        try:
            from whyline_relay import running

            if running.live(self.session.root) is None:
                fails = [l for l in fails if "another relay is running here" not in l]
        except Exception:
            pass
        self._resolve_source_fail_lines = fails
        return fails

    def _start_resolve_flow(self, source: str, fail_lines: list[str] | None = None) -> None:
        from whyline.console import recovery
        from whyline_relay import state as relay_state

        if getattr(self, "_resolve_running", False):
            return

        self._resolve_source = source
        if fail_lines is not None:
            self._resolve_source_fail_lines = list(fail_lines)
        elif source == "resume":
            self._resolve_source_fail_lines = list(getattr(self, "_resume_fail_lines", []))
        else:
            self._resolve_source_fail_lines = []

        reason = ""
        if source == "resume":
            try:
                st = relay_state.load(self.session.root)
                if st and st.paused_reason:
                    reason = st.paused_reason
            except Exception:
                pass
            if not reason:
                reason = getattr(self, "_last_pause_text", "")

        fails = (
            list(self._resolve_source_fail_lines)
            if fail_lines is not None
            else self._current_fail_lines()
        )
        problems = recovery.diagnose(
            self.session.root,
            fail_lines=fails,
            pause_reason=reason,
        )
        self._resolve_problems = problems

        if not problems:
            if source == "setup":
                self.render_event(SessionEvent(kind="output", text="Resolved. Open Set up again and press Check."))
                self._show_resolve_setup_button()
            else:
                self.render_event(SessionEvent(kind="output", text="Resolved. Press Resume."))
                self._resume_fail_lines = []
                self._sync_relay_buttons()
            return

        problems[0] = self._offer_check_proposal(problems[0])
        self._resolve_problem = problems[0]
        self._show_resolve_problem(problems[0], is_first=True, count=len(problems))
        self._mount_resolve_buttons(problems[0])

    def _has_recognised_resume_problem(
        self, fail_lines: list[str], pause_text: str, text: str, code: int
    ) -> bool:
        from whyline.console import recovery
        from whyline_relay import state as relay_state

        saved_reason = ""
        try:
            st = relay_state.load(self.session.root)
            if st and st.paused_reason:
                saved_reason = st.paused_reason
        except Exception:
            pass

        reason = pause_text or saved_reason
        if fail_lines:
            diag = recovery.diagnose(
                self.session.root,
                fail_lines=fail_lines,
                pause_reason="",
            )
            has_dirty_line = any("uncommitted changes" in l for l in fail_lines)
            return any(
                p.id != "unknown"
                and (not p.id.startswith("dirty-") or has_dirty_line)
                for p in diag
            )

        if not reason:
            return False

        diag = recovery.diagnose(
            self.session.root,
            fail_lines=[],
            pause_reason=reason,
        )
        has_unrecognised_text = (
            bool(text.strip())
            and not pause_text
            and code != 2
            and "uncommitted changes" not in text.lower()
        )
        has_dirty_reason = (
            "dirty" in reason.lower() or "uncommitted changes" in reason.lower()
        )
        return any(
            p.id != "unknown"
            and (
                not p.id.startswith("dirty-")
                or not has_unrecognised_text
                or has_dirty_reason
            )
            for p in diag
        )

    def _show_resolve_problem(self, problem: Any, *, is_first: bool = False, count: int = 1) -> None:
        lines: list[str] = []
        if is_first:
            lines.append(f"Resolve: {count} problem(s)")
        lines.append(problem.summary)
        for ev in problem.evidence:
            lines.append(f"  {ev}")
        ordered_opts = sorted(problem.options, key=lambda o: not o.recommended)
        for idx, opt in enumerate(ordered_opts, 1):
            rec_str = " (recommended)" if opt.recommended else ""
            lines.append(f"  {idx}. {opt.label}{rec_str}")
        for line in lines:
            self.render_event(SessionEvent(kind="output", text=line))

    def _mount_resolve_buttons(self, problem: Any) -> None:
        try:
            row = self._main("#resolve-actions", Horizontal)
        except (NoMatches, IndexError):
            return
        row.remove_children()
        for child in list(row.children):
            row._nodes._remove(child)
        ordered_opts = sorted(problem.options, key=lambda o: not o.recommended)
        for opt in ordered_opts:
            variant = "success" if opt.recommended else "default"
            row.mount(Button(opt.label, id=f"resolve-{opt.id}", variant=variant))
        row.display = True

    def _show_resolve_setup_button(self) -> None:
        try:
            row = self._main("#resolve-actions", Horizontal)
        except (NoMatches, IndexError):
            return
        row.remove_children()
        for child in list(row.children):
            row._nodes._remove(child)
        row.mount(Button("Set up", id="resolve-setup", variant="primary"))
        row.display = True

    def _on_resolve_button_pressed(self, opt_id: str) -> None:
        if self._resolve_problem is None or getattr(self, "_resolve_running", False):
            return
        matched = next((opt for opt in self._resolve_problem.options if opt.id == opt_id), None)
        if matched is not None:
            self._pick_resolve_option(matched)

    def _pick_resolve_option(self, opt: Any) -> None:
        if getattr(self, "_resolve_running", False):
            return
        if opt.id == "cancel":
            self._close_resolve_flow()
            self.render_event(SessionEvent(kind="output", text="Resolve cancelled; nothing else was changed."))
            return
        if opt.confirm:
            def confirmed(yes: bool) -> None:
                if yes:
                    self._execute_resolve_option(opt)

            self.push_screen(
                ConfirmScreen(f"Run {opt.detail}?", confirm_label=opt.label),
                confirmed,
            )
            return
        self._execute_resolve_option(opt)

    def _close_resolve_flow(self) -> None:
        self._resolve_problem = None
        self._resolve_problems = []
        self._resolve_running = False
        self._hide_reply_box()
        try:
            self._main("#resolve-actions").display = False
        except (NoMatches, IndexError):
            pass
        self._sync_relay_buttons()

    def _execute_resolve_option(self, opt: Any) -> None:
        from whyline.console import recovery

        if getattr(self, "_resolve_running", False):
            return
        self._resolve_running = True
        try:
            for btn in self._main("#resolve-actions").query(Button):
                btn.disabled = True
        except (NoMatches, IndexError):
            pass
        self._sync_relay_buttons()

        if opt.id == "fix-it":
            self._resolve_running = False
            self._switch_to_fix()
            return

        if opt.id == "ask-agent":
            self._begin_ask(None)
            return

        if opt.id == "check-proposal":
            self._apply_check_proposal()
            return

        def in_thread() -> None:
            res = ""
            did_resume = False
            try:
                def launcher(args: list[str]) -> None:
                    nonlocal did_resume
                    did_resume = True
                    self.call_from_thread(self._launch_relay, args)

                res = recovery.apply(
                    self.session.root,
                    self._resolve_problem,
                    opt.id,
                    launch=launcher,
                )
            except Exception as exc:
                res = f"Resolve error: {exc}"
            finally:
                self.call_from_thread(self._resolve_option_finished, opt, res, did_resume)

        self.run_worker(in_thread, thread=True)

    def _begin_ask(self, reply: str | None) -> None:
        """Run Ask agent, or send `reply` as a follow-up to its last answer."""
        import inspect
        import threading

        from whyline.console import fixmode, recovery
        from whyline_relay import agents as relay_agents

        cancel = threading.Event()
        self._ask_cancel = cancel
        self._ask_started = self._clock()
        self._ask_agent_name = self.session.agent or "the agent"
        inner = self._runner or recovery._AUTO_RUNNER or relay_agents.run
        try:
            params = inspect.signature(inner).parameters.values()
            takes_cancel = any(
                p.name == "cancel_event" or p.kind is inspect.Parameter.VAR_KEYWORD
                for p in params
            )
        except (TypeError, ValueError):
            takes_cancel = False

        def stoppable_runner(*args: Any, **kwargs: Any) -> Any:
            # Stop sets `cancel`; the relay's runner then ends the
            # agent's whole process group (LSN-1).
            if cancel.is_set():
                raise relay_agents.AgentCancelled("Ask agent stopped")
            if takes_cancel:
                kwargs["cancel_event"] = cancel
            return inner(*args, **kwargs)

        def passed_over(agent: str, why: str, following: str | None) -> None:
            self.call_from_thread(self._ask_agent_passed_over, agent, why, following)

        extra: dict[str, Any] = {}
        if reply is not None:
            session = self._open_fix_session()
            extra = {"turns": list(session.turns), "reply": reply}
            if session.agent:
                extra["agent"] = session.agent
                self._ask_agent_name = session.agent
            session.turns.append(fixmode.Turn("you", reply, self._wall().isoformat()))
            self._save_fix_session()

        def ask_thread() -> None:
            ask_res = None
            try:
                ask_res = recovery.ask_agent(
                    self.session.root,
                    session=self.session,
                    runner=stoppable_runner,
                    fail_lines=self._current_fail_lines(),
                    problem=self._resolve_problem,
                    on_fallback=passed_over,
                    **extra,
                )
            except Exception:
                pass
            finally:
                self.call_from_thread(self._ask_agent_finished, ask_res, cancel)

        # The turn can take minutes; without the status line the
        # disabled buttons look like a frozen console.
        agent = self._ask_agent_name
        if reply is None:
            status = f"Asking {agent} to analyse the problem…"
        else:
            self.render_event(SessionEvent(kind="output", text=f"you › {reply}"))
            status = f"Asking {agent}…"
        self.render_event(SessionEvent(kind="output", text=status))
        self._set_busy(True, f"{agent} is analysing the problem")
        self.run_worker(ask_thread, thread=True)

    def _begin_fix(self) -> None:
        """Run one Fix turn: the agent may edit, the guard checks, then the
        result panel asks to approve, undo, ask again or stop."""
        import threading

        from whyline.console import fixmode, recovery
        from whyline_relay import setup as relay_setup

        session = self._open_fix_session()
        root = self.session.root
        chain: list[str] = []
        for name in [session.agent or self.session.agent or "", *self._fix_backups(relay_setup, root)]:
            if name and name not in chain:
                chain.append(name)
        cancel = threading.Event()
        self._ask_cancel = cancel
        self._ask_started = self._clock()
        self._ask_agent_name = chain[0] if chain else "the agent"
        self._resolve_running = True
        self._fix_active = True
        runner = self._runner or recovery._AUTO_RUNNER

        def progress(text: str) -> None:
            self.call_from_thread(
                self.render_event, SessionEvent(kind="output", text=text)
            )

        def fix_thread() -> None:
            res = None
            try:
                res = fixmode.run_fix(
                    root, session, agent_chain=chain, runner=runner,
                    on_progress=progress, cancel_event=cancel,
                )
            except Exception as exc:
                progress(f"Fix failed: {exc}")
            finally:
                self.call_from_thread(self._fix_finished, res, cancel)

        self.render_event(SessionEvent(kind="output", text=f"{self._ask_agent_name} is fixing…"))
        self._set_busy(True, f"{self._ask_agent_name} is fixing")
        self.run_worker(fix_thread, thread=True)

    def _begin_check(self) -> None:
        """Ask the main agent, read-only, how the running relay is doing.

        Nothing it suggests is applied; see _store_check_proposal."""
        import threading

        from whyline.console import fixmode, recovery
        from whyline_relay import setup as relay_setup

        if getattr(self, "_check_active", False):
            return
        root = self.session.root
        chain: list[str] = []
        for name in [self.session.agent or "", *self._fix_backups(relay_setup, root)]:
            if name and name not in chain:
                chain.append(name)
        self._check_active = True
        self._check_result = None
        cancel = threading.Event()
        self._check_cancel = cancel
        agent = chain[0] if chain else "the agent"
        self._check_agent = agent
        self._check_started = self._clock()
        runner = self._runner or recovery._AUTO_RUNNER

        def progress(text: str) -> None:
            self.call_from_thread(
                self.render_event, SessionEvent(kind="output", text=f"check › {text}")
            )

        def asking(name: str) -> None:
            self.call_from_thread(self._check_asking, name)

        def check_thread() -> None:
            res = None
            try:
                res = fixmode.run_check(
                    root, agent_chain=chain, runner=runner,
                    on_progress=progress, on_agent=asking, cancel_event=cancel,
                )
            except Exception as exc:
                res = fixmode.CheckResult(status="exhausted", note=f"Check failed: {exc}")
            finally:
                self.call_from_thread(self._check_finished, res)

        self.render_event(SessionEvent(kind="output", text=f"check › asking {agent}…"))
        self._set_busy(True, "check")
        self._sync_relay_buttons()
        self.run_worker(check_thread, thread=True)

    def _check_asking(self, agent: str) -> None:
        """Check moved on to `agent`: the busy line names it."""
        self._check_agent = agent
        self._tick()

    def _stop_check(self) -> None:
        cancel = getattr(self, "_check_cancel", None)
        if cancel is not None and getattr(self, "_check_active", False):
            cancel.set()

    def _check_finished(self, res: Any) -> None:
        self._check_active = False
        self._check_cancel = None
        self._check_result = None
        self._set_busy(False)
        if res is not None and res.status == "note" and res.note:
            from whyline.console import fixmode

            self._check_report = res
            self._check_seconds = max(0, int(self._clock() - self._check_started))
            mark = fixmode.check_health_line(res).split(" · ", 1)[0]
            self.render_event(SessionEvent(
                kind="output", text=f"check › {mark} — {res.headline or res.note} (Show report)"))
            if res.steps:
                self._check_result = res
                self.render_event(SessionEvent(
                    kind="output",
                    text="check › Apply when paused keeps its steps for the next pause. "
                    "Nothing is applied while the relay runs.",
                ))
            self.action_show_check_report()
        elif res is not None and res.status == "cancelled":
            self.render_event(SessionEvent(kind="output", text="check › stopped."))
        else:
            if res is not None and res.note:
                self.render_event(SessionEvent(kind="output", text=f"check › {res.note}"))
            elif res is not None and res.fallbacks:
                for name, why in res.fallbacks:
                    self.render_event(SessionEvent(kind="output", text=f"check › {name} {why}"))
            else:
                self.render_event(SessionEvent(kind="output", text="check › no agent could answer."))
        self._sync_relay_buttons()

    def action_show_check_report(self) -> None:
        """Open the last Check report (the transcript's Show report link)."""
        from whyline.console.relay_screens import CheckReportScreen

        res = getattr(self, "_check_report", None)
        if res is None or isinstance(self.screen, CheckReportScreen):
            return
        try:
            self.push_screen(
                CheckReportScreen(
                    self.session.root, res, getattr(self, "_check_seconds", None),
                    can_apply=getattr(self, "_check_result", None) is not None,
                ),
                self._after_check_report,
            )
        except Exception:  # noqa: BLE001 - no running screen stack to show it on
            pass

    def _after_check_report(self, choice: Any) -> None:
        if choice == "apply":
            self._store_check_proposal()
        elif choice == "ask":
            self._ask_about_check()
        elif choice == "again":
            self._begin_check()

    def _ask_about_check(self) -> None:
        """Put the report into Chat's history, then open Chat with the box focused."""
        from whyline.console import fixmode
        from whyline.relaychat import history, snapshot

        res = getattr(self, "_check_report", None)
        if res is None:
            return
        root = self.session.root
        try:
            run_id = snapshot.build(root, max_chars=1).run_id
        except Exception:  # noqa: BLE001
            run_id = None
        text = fixmode.check_report_text(res, getattr(self, "_check_seconds", None))
        try:
            history.append(root, run_id, "assistant", text, agent="check")
        except Exception as exc:  # noqa: BLE001
            self.render_event(
                SessionEvent(kind="output", text=f"check › could not add it to Chat: {exc}"))
            return
        existed = self._main_widget("#relay-chat-panel") is not None
        if not self._files_on:
            self._files_on = True
            self._sync_split()
            self._cb_fit()
        self._select_file_choice("chat")
        panel = self._main_widget("#relay-chat-panel")
        if existed and panel is not None:
            panel._load_log()

        def focus() -> None:
            box = self._main_widget("#chat-input")
            if box is not None:
                box.focus()

        self.call_after_refresh(focus)

    def _store_check_proposal(self) -> None:
        from whyline.console import fixmode

        res = getattr(self, "_check_result", None)
        if res is None:
            return
        try:
            fixmode.store_check_proposal(self.session.root, res.steps, res.note, res.agent)
        except Exception as exc:
            self.render_event(SessionEvent(kind="output", text=f"check › could not store it: {exc}"))
            return
        self._check_result = None
        self.render_event(SessionEvent(
            kind="output", text="check › stored; it will be offered at the next pause."))
        self._sync_relay_buttons()

    def _offer_check_proposal(self, problem: Any) -> Any:
        """The stored Check proposal, as one more option on a pause's problem."""
        import dataclasses

        from whyline.console import fixmode, recovery

        if fixmode.load_check_proposal(self.session.root) is None:
            return problem
        offer = recovery.Option(
            "check-proposal", "Apply check suggestion",
            "apply the steps a Check suggested earlier", recommended=False, confirm=True,
        )
        rest = [o for o in problem.options if o.id not in ("show", "cancel", "check-proposal")]
        tail = [o for o in problem.options if o.id in ("show", "cancel")]
        return dataclasses.replace(problem, options=[*rest, offer, *tail])

    def _apply_check_proposal(self) -> None:
        from whyline.console import fixmode, recovery

        root = self.session.root
        stored = fixmode.load_check_proposal(root)
        if stored is None:
            self._resolve_running = False
            self.render_event(SessionEvent(kind="output", text="No stored check suggestion."))
            return
        did_resume = False

        def in_thread() -> None:
            nonlocal did_resume

            def launcher(args: list[str]) -> None:
                nonlocal did_resume
                did_resume = True
                self.call_from_thread(self._launch_relay, args)

            try:
                out = recovery.apply_steps(root, stored["steps"], launch=launcher)
                message = str(out.message)
                if out.success:
                    fixmode.clear_check_proposal(root)
            except Exception as exc:
                message = f"Resolve error: {exc}"
            self.call_from_thread(self._fix_applied, message, did_resume)

        self.run_worker(in_thread, thread=True)

    @staticmethod
    def _fix_backups(relay_setup: Any, root: Any) -> list[str]:
        try:
            return list(relay_setup.read_backup(root))
        except Exception:
            return []

    def _fix_finished(self, res: Any, cancel: Any) -> None:
        from whyline.console.relay_screens import FixResultScreen

        self._ask_cancel = None
        self._fix_active = False
        self._resolve_running = False
        self._set_busy(False)
        stopped = cancel.is_set()
        if stopped or res is None or res.status not in ("proposal", "violation"):
            self.render_event(
                SessionEvent(
                    kind="output",
                    text="Fix stopped; partial edits were undone."
                    if stopped
                    else "No agent could make a guarded fix.",
                )
            )
            if self._resolve_problem is not None:
                self._mount_resolve_buttons(self._resolve_problem)
            self._sync_relay_buttons()
            return

        from whyline.console import fixmode

        if res.status == "proposal" and fixmode.fix_level(self.session.root) == fixmode.LEVEL_AUTO:
            self.render_event(SessionEvent(kind="output", text="Auto fix: checking the fix."))
            self._fix_decided(res, "approve")
            return

        def view_diff(path: str) -> None:
            self._open_tree_file(Path(self.session.root) / path)

        self.push_screen(
            FixResultScreen(res, view_diff=view_diff),
            lambda answer: self._fix_decided(res, answer),
        )

    def _fix_decided(self, res: Any, answer: Any) -> None:
        from whyline.console import fixmode, recovery

        root = self.session.root
        say = lambda text: self.render_event(SessionEvent(kind="output", text=text))  # noqa: E731
        if answer == "approve":
            self._resolve_running = True
            did_resume = False

            def in_thread() -> None:
                nonlocal did_resume
                def launcher(args: list[str]) -> None:
                    nonlocal did_resume
                    did_resume = True
                    self.call_from_thread(self._launch_relay, args)
                task = str(recovery._read_state_dict(root).get("task_id") or "")
                try:
                    checked = fixmode.verify(root, task)
                except Exception as exc:
                    checked = fixmode.VerifyResult(
                        False, tests_ok=False, output=f"The check could not run: {exc}"
                    )
                if not checked.ok:
                    self.call_from_thread(self._fix_check_failed, checked)
                    return
                try:
                    out = recovery.apply_steps(root, res.steps, launch=launcher)
                    message = str(out.message)
                    if out.success and did_resume:
                        message = f"Fix checked ({checked.summary()}); resuming {task or 'the relay'}."
                except Exception as exc:
                    message = f"Resolve error: {exc}"
                self.call_from_thread(self._fix_applied, message, did_resume)

            self.run_worker(in_thread, thread=True)
            return
        if answer == "undo" and res.snapshot is not None:
            try:
                restored = fixmode.undo(root, res.snapshot)
                say(f"Undid the fix: {len(restored)} path(s) restored.")
            except fixmode.FixModeError as exc:
                say(f"Could not undo the fix: {exc}")
        elif answer == "ask":
            say("Changes kept. Reply to ask again.")
            self._show_reply_box()
        else:
            say("Fix stopped." + (" Its changes were undone." if res.status == "violation" else " Changes kept."))
        if self._resolve_problem is not None:
            self._mount_resolve_buttons(self._resolve_problem)
        self._sync_relay_buttons()

    def _auto_fix_wanted(self, problem: Any) -> bool:
        """Auto fix runs in Auto when no rule-based fix applies, at Fix level Auto fix."""
        from whyline.console import fixmode, recovery, relay_ops

        if not getattr(self, "_auto_relay", False) or getattr(self, "_fix_active", False):
            return False
        if problem.id in recovery._HUMAN_KINDS or problem.id == "logged-out":
            return False
        root = self.session.root
        return (
            relay_ops.resolve_mode(root) == "auto"
            and fixmode.fix_level(root) == fixmode.LEVEL_AUTO
        )

    def _begin_auto_fix(
        self, problem: Any, problems: list[Any], task_id: str, round_num: int, reason: str
    ) -> None:
        """One guarded Auto fix turn off the UI thread; see fixmode.auto_fix."""
        import threading

        from whyline.console import fixmode, recovery
        from whyline_relay import setup as relay_setup

        session = self._open_fix_session()
        root = self.session.root
        chain: list[str] = []
        for name in [session.agent or self.session.agent or "", *self._fix_backups(relay_setup, root)]:
            if name and name not in chain:
                chain.append(name)
        cancel = threading.Event()
        self._ask_cancel = cancel
        self._ask_started = self._clock()
        self._ask_agent_name = chain[0] if chain else "the agent"
        self._resolve_running = True
        self._fix_active = True
        runner = self._runner or recovery._AUTO_RUNNER

        def say(text: str) -> None:
            self.call_from_thread(self.render_event, SessionEvent(kind="output", text=text))

        def launch(args: list[str]) -> None:
            self.call_from_thread(self._launch_relay, args, auto=True)

        def in_thread() -> None:
            outcome = fixmode.AutoFixOutcome("stopped", "Auto fix could not run")
            try:
                outcome = fixmode.auto_fix(
                    root, session, task=task_id, round_num=round_num, reason=reason,
                    agent_chain=chain, runner=runner, launch=launch,
                    on_progress=say, cancel_event=cancel,
                )
            except Exception as exc:
                outcome = fixmode.AutoFixOutcome("stopped", f"Auto fix failed: {exc}")
            finally:
                self.call_from_thread(self._auto_fix_finished, outcome, problem, problems)

        self.render_event(SessionEvent(kind="output", text=f"Auto fix: {self._ask_agent_name} is fixing…"))
        self._set_busy(True, f"{self._ask_agent_name} is fixing")
        self.run_worker(in_thread, thread=True)

    def _auto_fix_finished(self, outcome: Any, problem: Any, problems: list[Any]) -> None:
        self._ask_cancel = None
        self._fix_active = False
        self._resolve_running = False
        self._set_busy(False)
        if outcome.status == "applied":
            self.render_event(SessionEvent(kind="output", text=outcome.message))
            if outcome.resumed:
                self._close_resolve_flow()
                return
            self._sync_relay_buttons()
            return
        # Auto stops: say why, show the proposal, keep the conversation open.
        self._auto_relay = False
        self.render_event(SessionEvent(kind="output", text=f"Auto stopped: {outcome.reason}"))
        res = outcome.result
        if res is not None and (res.diagnosis or res.steps):
            from whyline.console import recovery

            lines = [res.diagnosis] if res.diagnosis else []
            lines += [f"  {i}. {recovery.format_step_label(s)}" for i, s in enumerate(res.steps, 1)]
            self.render_event(SessionEvent(kind="output", text="Proposal:\n" + "\n".join(lines)))
        self._resolve_problem = problem
        self._resolve_problems = problems
        self._resolve_source = "resume"
        self._show_resolve_problem(problem, is_first=True, count=len(problems))
        if outcome.check_failed and outcome.checked is not None:
            self._fix_check_failed(outcome.checked)  # keeps the conversation open
        else:
            self._mount_resolve_buttons(problem)
            self._show_reply_box()
        self._end_run_flow("Auto run stopped.")
        self._sync_relay_buttons()

    def _fix_check_failed(self, checked: Any) -> None:
        """A failed check goes back to the conversation; the snapshot stays for Undo."""
        from whyline.console import fixmode

        self._resolve_running = False
        session = self._open_fix_session()
        session.turns.append(
            fixmode.Turn("you", f"The check failed:\n{checked.output}", self._wall().isoformat())
        )
        self._save_fix_session()
        self.render_event(
            SessionEvent(
                kind="output",
                text=f"Fix check failed ({checked.summary()}); not continuing. "
                f"Undo is still available.\n{checked.output}",
            )
        )
        self._show_reply_box()
        if self._resolve_problem is not None:
            self._mount_resolve_buttons(self._resolve_problem)
        self._sync_relay_buttons()

    def _fix_applied(self, message: str, did_resume: bool) -> None:
        self._resolve_running = False
        self.render_event(SessionEvent(kind="output", text=message))
        if did_resume:
            self._close_resolve_flow()
            return
        if self._resolve_problem is not None:
            self._mount_resolve_buttons(self._resolve_problem)
        self._sync_relay_buttons()

    def _open_fix_session(self) -> Any:
        """This pause's conversation; a different pause starts a new one."""
        from whyline.console import fixmode
        from whyline_relay import state as relay_state

        root = self.session.root
        reason, at = "", ""
        try:
            st = relay_state.load(root)
            reason = st.paused_reason if st and st.paused_reason else ""
            at = str(relay_state.path(root).stat().st_mtime_ns)
        except Exception:
            pass
        pid = fixmode.pause_id(reason, at)
        current = self._fix_session
        if current is not None and current.pause_id == pid:
            return current
        agent = self.session.agent or ""
        try:
            self._fix_session = fixmode.open_session(root, pid, agent)
        except Exception:
            self._fix_session = fixmode.Session(pause_id=pid, agent=agent)
        return self._fix_session

    def _save_fix_session(self) -> None:
        from whyline.console import fixmode

        if self._fix_session is None:
            return
        try:
            fixmode.save_session(self.session.root, self._fix_session)
        except Exception:
            pass  # the conversation still works in memory

    def _record_agent_turn(self, res: Any) -> None:
        from whyline.console import fixmode

        session = self._open_fix_session()
        agent = res.agent or self._ask_agent_name
        session.agent = agent
        if res.explanation:
            session.turns.append(
                fixmode.Turn(agent, res.explanation, self._wall().isoformat())
            )
        self._save_fix_session()

    def _show_reply_box(self) -> None:
        try:
            self._main("#resolve-reply-row").display = True
            self._main("#resolve-reply", Input).value = ""
        except (NoMatches, IndexError):
            pass

    def _hide_reply_box(self) -> None:
        try:
            self._main("#resolve-reply-row").display = False
        except (NoMatches, IndexError):
            pass

    def _submit_resolve_reply(self) -> None:
        if self._resolve_problem is None or getattr(self, "_resolve_running", False):
            return
        try:
            box = self._main("#resolve-reply", Input)
        except (NoMatches, IndexError):
            return
        text = box.value.strip()
        if not text:
            return
        box.value = ""
        if text.lower() == "fix":
            self._switch_to_fix()
            return
        self._resolve_running = True
        try:
            for btn in self._main("#resolve-actions").query(Button):
                btn.disabled = True
        except (NoMatches, IndexError):
            pass
        self._hide_reply_box()
        self._sync_relay_buttons()
        self._begin_ask(text)

    def _switch_to_fix(self) -> None:
        """`fix` typed in the reply box, or Fix it: this pause moves to Fix."""
        from whyline.console import fixmode

        if fixmode.fix_level(self.session.root) == fixmode.LEVEL_SUGGEST:
            self._hide_reply_box()
            self.render_event(
                SessionEvent(kind="output", text="Fix level is Suggest, so the agent will answer without editing.")
            )
            self._begin_ask(None)
            return
        session = self._open_fix_session()
        session.level = fixmode.FIX
        self._save_fix_session()
        self._hide_reply_box()
        self.render_event(SessionEvent(kind="output", text="Fix mode is on for this pause."))
        self._begin_fix()

    def _resolve_option_finished(self, opt: Any, res: Any, did_resume: bool) -> None:
        from whyline.console import recovery
        from whyline_relay import state as relay_state

        self._resolve_running = False
        login_agent = ""
        if isinstance(res, recovery.LoginRequest):
            login_agent = res.agent
            self._login(res.agent)
            res = ""
        if isinstance(res, Screen):
            self._close_resolve_flow()
            self.push_screen(res, self._setup_done)
            return
        if res:
            self.render_event(SessionEvent(kind="output", text=res))

        if did_resume:
            self._close_resolve_flow()
            return

        if opt.id == "cancel":
            self._close_resolve_flow()
            return

        if opt.id == "show" and self._resolve_problem is not None:
            for ev in self._resolve_problem.evidence:
                self.render_event(SessionEvent(kind="output", text=f"  {ev}"))

        # Re-run recovery.diagnose for the same source
        fails = self._current_fail_lines()
        reason = ""
        if self._resolve_source == "resume":
            try:
                st = relay_state.load(self.session.root)
                if st and st.paused_reason:
                    reason = st.paused_reason
            except Exception:
                pass

        new_problems = recovery.diagnose(
            self.session.root,
            fail_lines=fails,
            pause_reason=reason,
        )
        if login_agent:
            from whyline import account

            info = account.agent_status(self.session.root).get(login_agent) or {}
            if info.get("available"):
                new_problems = [
                    p
                    for p in new_problems
                    if p.id != "logged-out" or login_agent not in p.summary
                ]

        prev_id = self._resolve_problem.id if self._resolve_problem else None
        problem_gone = not any(p.id == prev_id for p in new_problems)

        if problem_gone:
            self._hide_reply_box()
            if not new_problems:
                self._resolve_problem = None
                self._resolve_problems = []
                if self._resolve_source == "setup":
                    self.render_event(SessionEvent(kind="output", text="Resolved. Open Set up again and press Check."))
                    self._show_resolve_setup_button()
                else:
                    self.render_event(SessionEvent(kind="output", text="Resolved. Press Resume."))
                    self._resume_fail_lines = []
                    try:
                        self._main("#resolve-actions").display = False
                    except (NoMatches, IndexError):
                        pass
                    self._sync_relay_buttons()
                    try:
                        self._main("#relay-resume", Button).disabled = False
                    except (NoMatches, IndexError):
                        pass
            else:
                next_prob = new_problems[0]
                self._resolve_problems = new_problems
                self._resolve_problem = next_prob
                self._show_resolve_problem(next_prob, is_first=False, count=len(new_problems))
                self._mount_resolve_buttons(next_prob)
        else:
            try:
                for btn in self._main("#resolve-actions").query(Button):
                    btn.disabled = False
            except (NoMatches, IndexError):
                pass
            self._sync_relay_buttons()

    def _ask_agent_passed_over(self, agent: str, why: str, following: str | None) -> None:
        if following:
            text = f"{agent} {why}; asking {following}…"
            self._ask_agent_name = following
            self._set_busy(True, f"{following} is analysing the problem")
        else:
            text = f"{agent} {why}; no backup agent left to ask."
        self.render_event(SessionEvent(kind="output", text=text))

    def _stop_ask_agent(self) -> None:
        """Stop on the Relay row while Ask agent runs: end the agent and put
        the Resolve options back."""
        cancel = self._ask_cancel
        if cancel is None:
            return
        if self._fix_active:
            # A Fix turn can edit files: keep Resolve disabled until run_fix
            # has exited and restored the snapshot (_fix_finished).
            if not cancel.is_set():
                cancel.set()
                self._set_busy(True, "Stopping fix, undoing partial edits")
                self.render_event(SessionEvent(kind="output", text="Stopping the fix…"))
            return
        cancel.set()
        self._ask_cancel = None
        self._resolve_running = False
        self._set_busy(False)
        self.render_event(SessionEvent(kind="output", text="Ask agent stopped."))
        if self._resolve_problem is not None:
            self._mount_resolve_buttons(self._resolve_problem)
        self._sync_relay_buttons()

    def _ask_agent_finished(self, res: Any, cancel: Any = None) -> None:
        from whyline.console import recovery

        if cancel is not None and cancel.is_set():
            return  # Stop already put the options back
        self._ask_cancel = None
        self._resolve_running = False
        self._set_busy(False)
        # With no usable answer, the rule-based fixes stay on offer.
        kept = [
            recovery.Option(o.id, o.label, o.detail, recommended=False, confirm=o.confirm)
            for o in (self._resolve_problem.options if self._resolve_problem else [])
            if o.id not in ("show", "cancel", "ask-agent", "fix-it")
        ]

        # A real answer joins the conversation, opens the reply box and
        # offers Fix it beside the other options.
        fix_opts: list[Any] = []
        if res is not None and res.status in ("recommended", "unlisted", "human", "proposal"):
            import dataclasses

            record = getattr(self, "_record_agent_turn", None)
            if record is not None:
                record(res)
            if res.explanation:
                res = dataclasses.replace(
                    res, explanation=f"{res.agent or 'agent'} › {res.explanation}"
                )
            fix_opts = [
                recovery.Option(
                    "fix-it", "Fix it", "switch this pause to Fix",
                    recommended=False, confirm=False,
                )
            ]
            show_reply = getattr(self, "_show_reply_box", None)
            if show_reply is not None:
                show_reply()

        if res is None:
            self.render_event(SessionEvent(kind="output", text="Agent inquiry failed."))
            self.render_event(
                SessionEvent(
                    kind="output",
                    text="Check by hand: inspect problem details and logs.",
                )
            )
            show_opt = recovery.Option(
                "show", "Show evidence", "print the evidence again", recommended=False, confirm=False
            )
            cancel_opt = recovery.Option(
                "cancel", "Cancel", "cancel resolve", recommended=False, confirm=False
            )
            self._resolve_problem = recovery.Problem(
                id=self._resolve_problem.id if self._resolve_problem else "unknown",
                summary=self._resolve_problem.summary if self._resolve_problem else "Unknown problem",
                evidence=self._resolve_problem.evidence if self._resolve_problem else [],
                options=[*kept, *fix_opts, show_opt, cancel_opt],
            )
            self._mount_resolve_buttons(self._resolve_problem)
            self._sync_relay_buttons()
            return

        if res.status == "recommended" and res.option is not None:
            if res.explanation:
                self.render_event(SessionEvent(kind="output", text=res.explanation))
            show_opt = recovery.Option(
                "show", "Show evidence", "print the evidence again", recommended=False, confirm=False
            )
            cancel_opt = recovery.Option(
                "cancel", "Cancel", "cancel resolve", recommended=False, confirm=False
            )
            new_opts = [res.option, *fix_opts, show_opt, cancel_opt]
            self._resolve_problem = recovery.Problem(
                id=self._resolve_problem.id if self._resolve_problem else "unknown",
                summary=self._resolve_problem.summary if self._resolve_problem else "Unknown problem",
                evidence=self._resolve_problem.evidence if self._resolve_problem else [],
                options=new_opts,
            )
            for idx, opt in enumerate(new_opts, 1):
                rec_str = " (recommended)" if opt.recommended else ""
                self.render_event(SessionEvent(kind="output", text=f"  {idx}. {opt.label}{rec_str}"))
            self._mount_resolve_buttons(self._resolve_problem)
            self._sync_relay_buttons()
            return

        if res.status == "unlisted":
            if res.explanation:
                self.render_event(SessionEvent(kind="output", text=res.explanation))
            self.render_event(
                SessionEvent(
                    kind="output",
                    text=f"Agent recommended unlisted option '{res.recommendation}'; ignored.",
                )
            )
            self.render_event(
                SessionEvent(
                    kind="output",
                    text="Check by hand: inspect problem details and logs.",
                )
            )
            show_opt = recovery.Option(
                "show", "Show evidence", "print the evidence again", recommended=False, confirm=False
            )
            cancel_opt = recovery.Option(
                "cancel", "Cancel", "cancel resolve", recommended=False, confirm=False
            )
            self._resolve_problem = recovery.Problem(
                id=self._resolve_problem.id if self._resolve_problem else "unknown",
                summary=self._resolve_problem.summary if self._resolve_problem else "Unknown problem",
                evidence=self._resolve_problem.evidence if self._resolve_problem else [],
                options=[*kept, *fix_opts, show_opt, cancel_opt],
            )
            self._mount_resolve_buttons(self._resolve_problem)
            self._sync_relay_buttons()
            return

        if res.status == "modified":
            paths_str = ", ".join(res.changed_paths)
            self.render_event(
                SessionEvent(
                    kind="output",
                    text=f"Agent turn modified files: {paths_str}. Recommendation discarded.",
                )
            )
            self.render_event(
                SessionEvent(
                    kind="output",
                    text="Check by hand: inspect modified files and repository status.",
                )
            )
            show_opt = recovery.Option(
                "show", "Show evidence", "print the evidence again", recommended=False, confirm=False
            )
            cancel_opt = recovery.Option(
                "cancel", "Cancel", "cancel resolve", recommended=False, confirm=False
            )
            self._resolve_problem = recovery.Problem(
                id=self._resolve_problem.id if self._resolve_problem else "unknown",
                summary=self._resolve_problem.summary if self._resolve_problem else "Unknown problem",
                evidence=self._resolve_problem.evidence if self._resolve_problem else [],
                options=[*kept, *fix_opts, show_opt, cancel_opt],
            )
            self._mount_resolve_buttons(self._resolve_problem)
            self._sync_relay_buttons()
            return

        if res.status == "human":
            if res.explanation:
                self.render_event(SessionEvent(kind="output", text=res.explanation))
            self.render_event(
                SessionEvent(
                    kind="output",
                    text="Check by hand: manual intervention required.",
                )
            )
            show_opt = recovery.Option(
                "show", "Show evidence", "print the evidence again", recommended=False, confirm=False
            )
            cancel_opt = recovery.Option(
                "cancel", "Cancel", "cancel resolve", recommended=False, confirm=False
            )
            self._resolve_problem = recovery.Problem(
                id=self._resolve_problem.id if self._resolve_problem else "unknown",
                summary=self._resolve_problem.summary if self._resolve_problem else "Unknown problem",
                evidence=self._resolve_problem.evidence if self._resolve_problem else [],
                options=[*kept, *fix_opts, show_opt, cancel_opt],
            )
            self._mount_resolve_buttons(self._resolve_problem)
            self._sync_relay_buttons()
            return

        if res.status == "exhausted":
            why = dict(getattr(res, "fallbacks", []) or [])
            agents_str = (
                ", ".join(
                    f"{a} ({why[a]})" if a in why else a for a in res.agents_tried
                )
                if res.agents_tried
                else "none"
            )
            self.render_event(
                SessionEvent(
                    kind="output",
                    text=f"Exhausted recovery chain. Agents tried: {agents_str}.",
                )
            )
            self.render_event(
                SessionEvent(
                    kind="output",
                    text="Check by hand: inspect failure reason and logs.",
                )
            )
            show_opt = recovery.Option(
                "show", "Show evidence", "print the evidence again", recommended=False, confirm=False
            )
            cancel_opt = recovery.Option(
                "cancel", "Cancel", "cancel resolve", recommended=False, confirm=False
            )
            self._resolve_problem = recovery.Problem(
                id=self._resolve_problem.id if self._resolve_problem else "unknown",
                summary=self._resolve_problem.summary if self._resolve_problem else "Unknown problem",
                evidence=self._resolve_problem.evidence if self._resolve_problem else [],
                options=[*kept, *fix_opts, show_opt, cancel_opt],
            )
            self._mount_resolve_buttons(self._resolve_problem)
            self._sync_relay_buttons()
            return

    def _resolve_relay_pause(self) -> None:
        self._start_resolve_flow(source="resume")

    def _auto_resolve(self, pause_reason: str = "", fail_lines: list[str] | None = None) -> None:
        from whyline.console import recovery
        from whyline_relay import state as relay_state

        st = None
        try:
            st = relay_state.load(self.session.root)
        except Exception:
            pass

        task_id = (st.task_id if st and st.task_id else "") or "REC"
        round_num = (st.round if st and hasattr(st, "round") and st.round is not None else 1) or 1
        reason = pause_reason or (st.paused_reason if st and st.paused_reason else "")

        fails = list(fail_lines) if fail_lines is not None else list(getattr(self, "_resume_fail_lines", []))
        problems = recovery.diagnose(self.session.root, fail_lines=fails, pause_reason=reason)

        if not problems:
            self._sync_relay_buttons()
            return

        is_auto = getattr(self, "_auto_relay", False)

        if not recovery.allowed(self.session.root, task_id, round_num):
            stop_reason = f"Auto already tried this exact pause ({reason[:60]})"
            self.render_event(SessionEvent(kind="output", text=f"Auto stopped: {stop_reason}"))
            self._resolve_problem = problems[0]
            self._resolve_problems = problems
            self._resolve_source = "resume"
            self._show_resolve_problem(problems[0], is_first=True, count=len(problems))
            self._mount_resolve_buttons(problems[0])
            if is_auto:
                self._auto_relay = False
                self._end_run_flow("Auto run stopped.")
            self._sync_relay_buttons()
            return

        for problem in problems:
            opt = recovery.auto_option(problem)
            if opt is None:
                if self._auto_fix_wanted(problem):
                    self._begin_auto_fix(problem, problems, task_id, round_num, reason)
                    return
                stop_reason = problem.summary
                self.render_event(SessionEvent(kind="output", text=f"Auto stopped: {stop_reason}"))
                self._resolve_problem = problem
                self._resolve_problems = problems
                self._resolve_source = "resume"
                self._show_resolve_problem(problem, is_first=True, count=len(problems))
                self._mount_resolve_buttons(problem)
                if is_auto:
                    self._auto_relay = False
                    self._end_run_flow("Auto run stopped.")
                self._sync_relay_buttons()
                return

            self.render_event(
                SessionEvent(kind="output", text=f"resolve · auto · {problem.id} · {opt.id}")
            )
            did_resume = False

            def launcher(args: list[str]) -> None:
                nonlocal did_resume
                did_resume = True
                self._launch_relay(args, auto=is_auto)

            res_line = recovery.apply(
                self.session.root,
                problem,
                opt.id,
                launch=launcher,
            )
            if isinstance(res_line, recovery.LoginRequest):
                # Auto never starts a login; a login always needs a click.
                self.render_event(
                    SessionEvent(kind="output", text=f"Auto stopped: {problem.summary}")
                )
                self._resolve_problem = problem
                self._resolve_problems = problems
                self._resolve_source = "resume"
                self._show_resolve_problem(problem, is_first=True, count=len(problems))
                self._mount_resolve_buttons(problem)
                if is_auto:
                    self._auto_relay = False
                    self._end_run_flow("Auto run stopped.")
                self._sync_relay_buttons()
                return
            if res_line:
                self.render_event(SessionEvent(kind="output", text=res_line))

            # The option lets diagnose tell the fix already ran for this pause.
            recovery.record_attempt(
                self.session.root,
                task=task_id,
                round=round_num,
                kind="resolve-auto",
                agent="",
                verdict="resolved",
                option=opt.id,
            )

            self._resume_fail_lines = []
            if not did_resume and opt.id != "wait":
                self._launch_relay(["resume"], auto=is_auto)

            return

    def _recover_auto_relay(self, pause_reason: str = "") -> None:
        if self._recovering_pause:
            return
        self._recovering_pause = True
        self._set_busy(True, "auto")

        def in_thread() -> None:
            res = None
            try:
                def progress(line: str) -> None:
                    self.call_from_thread(self.render_event, SessionEvent(kind="output", text=line))

                launcher = lambda args: self.call_from_thread(self._launch_relay, args, auto=True)
                res = adapters.recover_pause(
                    self.session.root,
                    session=self.session,
                    progress=progress,
                    launcher=launcher,
                    pause_reason=pause_reason,
                    request=getattr(self, "_auto_request", None),
                    runner=getattr(self, "_runner", None),
                )
            except Exception as exc:
                res = exc
            finally:
                def done() -> None:
                    self._recovering_pause = False
                    self._set_busy(False)
                    is_resolved = (
                        res == "resolved"
                        or getattr(res, "verdict", None) == "resolved"
                    )
                    if not is_resolved:
                        self._auto_relay = False
                        try:
                            from whyline_relay import state as relay_state
                            st = relay_state.load(self.session.root)
                            reason = (st.paused_reason if st and st.paused_reason else "") or str(res)
                            task_id = (st.task_id if st and st.task_id else "") or "REC"
                            log_path = st.log_path if st and st.log_path else ""
                        except Exception:
                            reason = str(res)
                            task_id = "REC"
                            log_path = ""
                        pause_text = adapters.format_pause_text(
                            self.session.root,
                            task_id,
                            reason,
                            log_path,
                        )
                        self.render_event(SessionEvent(kind="pause", text=pause_text))
                        self._end_run_flow("Auto run stopped.")
                    self._sync_relay_buttons()

                self.call_from_thread(done)

        self.run_worker(in_thread, thread=True)

    def _parse_manual_pause(self, text: str) -> tuple[str, list[Any]] | None:
        from whyline_relay import testplan

        lines = text.strip().splitlines()
        start_idx = None
        task_id = ""
        for idx, raw in enumerate(lines):
            cleaned = raw.strip()
            if cleaned.startswith("Paused:"):
                cleaned = cleaned.removeprefix("Paused:").strip()
            if cleaned.startswith(testplan.MANUAL_PREFIX):
                task_id = cleaned.removeprefix(testplan.MANUAL_PREFIX).rstrip(":").strip()
                start_idx = idx + 1
                break
        if start_idx is None:
            return None
        scenarios: list[Any] = []
        for raw in lines[start_idx:]:
            line = raw.strip()
            if not line or line.startswith("Check ") or line.startswith("Resume with:"):
                continue
            head, sep, rest = line.partition(":")
            if not sep or " " in head.strip():
                continue
            scenario_id = head.strip()
            title_part, sep_steps, after_steps = rest.partition("| steps:")
            if sep_steps:
                steps_part, _sep_exp, exp_part = after_steps.partition("| expected:")
                steps = tuple(s.strip() for s in steps_part.split(";") if s.strip())
                expected = tuple(e.strip() for e in exp_part.split(";") if e.strip())
            else:
                steps = ()
                expected = ()
            scenarios.append(
                testplan.Scenario(
                    id=scenario_id,
                    title=title_part.strip(),
                    covers=(task_id,) if task_id else (),
                    kind="manual",
                    steps=steps,
                    expected=expected,
                    checked=False,
                )
            )
        return task_id, scenarios

    def _load_open_manual_checks(self, pause_text: str = "") -> tuple[str, list[Any]] | None:
        try:
            from whyline_relay import loop as relay_loop, testplan

            is_patched = getattr(relay_loop.manual_checks, "__module__", "") != "whyline_relay.loop"
            found = relay_loop.manual_checks(self.session.root)
            if found is not None:
                saved, pending = found
                task_id = getattr(saved, "task_id", "") or self._manual_task_id or "release"
                has_disk_tests = False
                try:
                    plan_path = relay_loop._plan_file(self.session.root, saved)
                    has_disk_tests = testplan.path_for(plan_path).is_file()
                except Exception:
                    has_disk_tests = True
                if pending or has_disk_tests or is_patched:
                    return task_id, list(pending)
        except Exception:
            pass
        if pause_text:
            return self._parse_manual_pause(pause_text)
        return None

    def _order_manual_checks(self, checks: list[Any]) -> list[Any]:
        remaining = [c for c in checks if c.id not in self._passed_manual_ids]
        unfailed = [
            c
            for c in remaining
            if c.id not in self._failed_manual_ids
            and not (getattr(c, "note", None) or "").startswith("FAILED ")
        ]
        failed = [
            c
            for c in remaining
            if c.id in self._failed_manual_ids
            or (getattr(c, "note", None) or "").startswith("FAILED ")
        ]
        return unfailed + failed

    def _format_manual_pause(self, task_id: str, checks: list[Any]) -> str:
        from whyline_relay import testplan

        base = testplan.pause_reason(task_id or "release", checks)
        if checks:
            return f"{base}\nCheck {checks[0].id}: Pass or Fail."
        return base

    def _show_manual_checks(self, task_id: str, checks: list[Any]) -> None:
        ordered = self._order_manual_checks(checks)
        self._manual_fail_id = None
        if ordered:
            self._manual_task_id = task_id or self._manual_task_id or "release"
            self._manual_checks = ordered
            self._manual_check = ordered[0]
            self._manual_passed = False
            self.render_event(
                SessionEvent(
                    kind="pause",
                    text=self._format_manual_pause(self._manual_task_id, ordered),
                )
            )
            try:
                row = self._main("#manual-actions")
                row.display = True
                for btn in row.query(Button):
                    btn.active_effect_duration = 0
                    btn.remove_class("-active")
            except (NoMatches, IndexError):
                pass
        else:
            self._manual_task_id = None
            self._manual_checks = []
            self._manual_check = None
            self._manual_passed = True
            try:
                self._main("#manual-actions").display = False
            except (NoMatches, IndexError):
                pass
            self.render_event(
                SessionEvent(
                    kind="output",
                    text="All manual checks passed. Press Resume to release.",
                )
            )
        self._sync_mode_indicator()
        self._sync_relay_buttons()

    def _clear_manual_checks(self) -> None:
        self._manual_task_id = None
        self._manual_checks = []
        self._manual_check = None
        self._manual_fail_id = None
        self._manual_passed = False
        self._passed_manual_ids.clear()
        self._failed_manual_ids.clear()
        try:
            self._main("#manual-actions").display = False
        except (NoMatches, IndexError):
            pass

    def _pass_manual_check(self) -> None:
        if not self._manual_checks or self._relay_running():
            return
        check = self._manual_checks[0]
        self._manual_fail_id = None
        self._sync_mode_indicator()
        self._run_manual_command(["manual", check.id, "pass"])

    def _start_fail_manual_check(self) -> None:
        if not self._manual_checks or self._relay_running():
            return
        check = self._manual_checks[0]
        self._manual_fail_id = check.id
        self.render_event(
            SessionEvent(
                kind="output",
                text=f"Why did {check.id} fail? Type a note in the prompt.",
            )
        )
        self._sync_mode_indicator()
        try:
            self._main("#prompt", Input).focus()
        except (NoMatches, IndexError):
            pass

    def _handle_manual_input(self, text: str) -> None:
        self._manual_fail_id = None
        parts = text.split(maxsplit=3)
        if len(parts) == 1:
            self._run_manual_command(["manual"])
            return
        if len(parts) == 2:
            self.render_event(
                SessionEvent(
                    kind="error",
                    text=f"say pass or fail, for example: whyline relay manual {parts[1]} pass",
                )
            )
            self._sync_mode_indicator()
            return
        scenario_id, action = parts[1], parts[2].lower()
        note = parts[3].strip() if len(parts) > 3 else ""
        if action == "pass":
            args = ["manual", scenario_id, "pass"] + ([note] if note else [])
            self._run_manual_command(args)
            return
        if action == "fail":
            if not note:
                self._manual_fail_id = scenario_id
                self.render_event(
                    SessionEvent(
                        kind="error",
                        text=f"A failure note is required for {scenario_id} (fail needs a note).",
                    )
                )
                self._sync_mode_indicator()
                return
            self._run_manual_command(["manual", scenario_id, "fail", note])
            return
        self.render_event(
            SessionEvent(
                kind="error",
                text=f"say pass or fail, for example: whyline relay manual {scenario_id} pass",
            )
        )
        self._sync_mode_indicator()

    def _run_manual_command(self, args: list[str]) -> None:
        self._manual_exited = False
        self._relay_launch_aborted = False
        self._launch_relay(args)
        if (
            not self._relay_running()
            and not self._manual_exited
            and not self._relay_launch_aborted
        ):
            self._refresh_manual_after_command(args, code=0, text="")

    def _refresh_manual_after_command(
        self, args: list[str], *, code: int, text: str
    ) -> None:
        if code != 0:
            err = text.strip() or f"The relay stopped with exit code {code}."
            self.render_event(SessionEvent(kind="error", text=err))
            self._sync_relay_buttons()
            return
        if len(args) >= 3 and args[0] == "manual":
            scenario_id, action = args[1], args[2].lower()
            if action == "pass":
                self._passed_manual_ids.add(scenario_id)
                self._failed_manual_ids.discard(scenario_id)
            elif action == "fail":
                self._failed_manual_ids.add(scenario_id)
        loaded = self._load_open_manual_checks(pause_text=text)
        if loaded is not None:
            task_id, checks = loaded
        elif "All manual checks passed" in text or "No open manual checks" in text:
            task_id = self._manual_task_id or "release"
            checks = []
        else:
            task_id = self._manual_task_id or "release"
            checks = list(self._manual_checks)
        self._show_manual_checks(task_id, checks)

    @staticmethod
    def _relay_flag_hint(args: list[str]) -> str | None:
        KNOWN_FLAGS = {
            "--allow-dirty",
            "--as-rejection",
            "--retry-stage",
            "--skip-checks",
            "--dry-run",
            "--allow-main",
            "--max-rounds",
            "--plan-format",
        }
        for i in range(len(args) - 1):
            if args[i].startswith("--") and not args[i + 1].startswith("-"):
                combined = f"{args[i]}-{args[i + 1]}"
                if combined in KNOWN_FLAGS:
                    return f"Did you mean {combined}?"
        return None

    def _prompt_fresh_start(self, fresh, args: list[str], *, auto: bool = False) -> None:
        def on_choice(choice: str | None) -> None:
            if choice == "anyway":
                self._launch_relay(args, auto=auto, _skip_fresh=True)
            elif choice == "push":
                def on_confirm(ok: bool | None) -> None:
                    if not ok:
                        return
                    from whyline import gitflow

                    pushed, err = gitflow.push(self.session.root)
                    if not pushed:
                        self.render_event(SessionEvent(
                            kind="error", text=f"Push failed: {err}"
                        ))
                        return
                    self._launch_relay(args, auto=auto, _skip_fresh=False)

                self.push_screen(
                    ConfirmScreen(
                        f"{fresh.detail}. Push them to GitHub now?",
                        "Push",
                    ),
                    on_confirm,
                )

        self.push_screen(FreshStartScreen(fresh), on_choice)

    def _launch_relay(
        self, args: list[str], *, auto: bool = False, _skip_fresh: bool = False
    ) -> None:
        """Start/Resume, from a button or typed. One relay at a time: ours,
        or one started elsewhere (a terminal) that running.live still sees."""
        hint = self._relay_flag_hint(args)
        if hint is not None:
            self.render_event(SessionEvent(kind="error", text=hint))
            return
        try:
            self._main("#pause-actions").display = False
        except (NoMatches, IndexError):
            pass
        self._auto_relay = auto
        self._last_relay_args = list(args)
        self._relay_launch_aborted = True
        if self._refuse_in_home():
            return
        if args and args[0] == "start" and "--plan" not in args:
            try:
                has_plan = bool(relay_ops.list_plans(self.session.root))
            except Exception:
                has_plan = True  # let the relay itself report the problem
            if not has_plan:
                self.render_event(SessionEvent(kind="error", text="No plan yet. Use Plan first."))
                return
        roles = relay_ops.current_roles(self.session.root)
        uses = "antigravity" in (
            roles["implementer"], roles["tester"], roles["reviewer"], *roles["backup"]
        )
        if uses and not getattr(self, "_antigravity_ok", False):
            def proceed(allowed: bool) -> None:
                if allowed:
                    self._antigravity_ok = True
                    self._launch_relay(args, auto=auto)
                else:
                    self.render_event(SessionEvent(
                        kind="error",
                        text="The relay gives Antigravity a role, but this repo isn't "
                             "trusted for it. Change the role in Set up, or choose it "
                             "there again to be asked."))

            self._with_antigravity(True, proceed)
            return
        self._antigravity_ok = False
        if self._relay_running():
            self.render_event(SessionEvent(kind="error", text="The relay is already running."))
            return
        other = relay_ops.live_run(self.session.root)
        if other:
            self.render_event(SessionEvent(
                kind="error", text=f"A relay is already running here ({other})."))
            return
        if args and args[0] == "start" and not _skip_fresh and not auto:
            from whyline import gitflow

            fresh = gitflow.before_start(self.session.root)
            if fresh.state in ("updated", "offline", "off_main"):
                if fresh.detail:
                    self.render_event(SessionEvent(kind="output", text=fresh.detail))
            elif fresh.state in ("behind_dirty", "diverged"):
                self._prompt_fresh_start(fresh, args, auto=auto)
                return
        from whyline.console import relay_process

        try:
            launch = relay_process.prepare_worktree_launch(self.session.root, args)
        except (RuntimeError, OSError) as error:
            self.render_event(SessionEvent(
                kind="error", text=f"Could not prepare the plan's worktree: {error}"))
            return
        if launch.switched:
            origin_root = self.session.root
            self._worktree_project = origin_root
            self._worktree_plan = launch.plan
            switch_repo(self.session, launch.root)
            self._sync_mode_indicator()
            self._sync_worktree_bar()
        args = launch.args
        self._relay_root = self.session.root
        self._pause_requested = False
        self._quit_when_paused = False
        self._relay = RelayProcess(
            self.session.root, args,
            on_line=lambda line: self.call_from_thread(self._relay_line, line),
            on_exit=lambda code, text: self.call_from_thread(self._relay_finished, code, text),
        )
        try:
            self._relay.start()
        except OSError as error:
            self._relay = None
            self.render_event(SessionEvent(
                kind="error", text=f"Could not start the relay ({' '.join(args)}): {error}"))
            return
        self._relay_launch_aborted = False
        if self._files_on:
            self._arm_follow()
        self._relay_label = f"relay: {' '.join(args)}"
        self._busy_since = time.monotonic()
        self.render_event(SessionEvent(
            kind="output", text=f"Running `whyline relay {' '.join(args)}`. Progress follows."))
        self._main("#thinking", Static).display = True
        self._main("#stop", Button).disabled = False
        self._sync_relay_buttons()
        self._awake_hint()

    def _awake_hint(self) -> None:
        from whyline.console import power

        try:
            hint = power.awake_hint(power.battery(), awake.status() is not None)
        except Exception:
            return
        if hint:
            self.render_event(SessionEvent(kind="output", text=hint))

    def _relay_line(self, line: str) -> None:
        self.render_event(SessionEvent(kind="output", text=f"relay · {line}"))
        live = relay_ops.live_run(getattr(self, "_relay_root", None) or self.session.root)
        if live:
            self._relay_label = f"relay: {live}"
        self._refresh_relay_status()
        self._relay_progress = relay_ops.feed_progress(
            self._relay_progress, self._relay_status, line
        )
        if re.search(r"ticked \S+ in the plan", line):
            self.trigger_raaid_collect()

    def _relay_finished(self, code: int, text: str) -> None:
        self._relay = None
        self._relay_label = ""
        self._relay_status = None
        self._relay_progress = None
        self._relay_status_read = float("-inf")
        self._live_switches = {}
        self._switch_note = ""
        self._switch_note_read = float("-inf")
        self._manual_exited = True
        if not self._busy_text:
            self._main("#thinking", Static).display = False
            self._main("#stop", Button).disabled = True
            self._disarm_follow()
        relay_root = getattr(self, "_relay_root", None) or self.session.root
        self._relay_root = None
        last_args = list(getattr(self, "_last_relay_args", ()))
        self._last_relay_args = []
        if relay_root != self.session.root and relay_root.is_dir():
            from whyline.console import pr_panel

            if code == 0 and pr_panel.is_plan_worktree(relay_root) and pr_panel.plan_all_done(relay_root):
                # Finished while the user was elsewhere: open its pull request and leave them there.
                self.render_event(SessionEvent(
                    kind="output", text=f"Relay finished in {relay_root.name}."))
                if getattr(self, "_auto_relay", False):
                    self._auto_relay = False
                    self._end_run_flow("Auto run finished.")
                self._open_plan_pr_after_relay(relay_ops.resolve_mode(relay_root), relay_root)
                self._sync_relay_buttons()
                return
            # It needs an answer, and everything below reads the open folder.
            self.render_event(SessionEvent(
                kind="output", text=f"The relay stopped, so the console is back in {relay_root.name}."))
            self._worktree_project = self.session.root
            self._worktree_plan = pr_panel.current_branch(relay_root).removeprefix("relay/")
            self.render_event(switch_repo(self.session, relay_root))
            self._sync_mode_indicator()
            self._sync_worktree_bar()
        if last_args and last_args[0] == "manual":
            self._refresh_manual_after_command(last_args, code=code, text=text)
            return
        if not getattr(self, "_resolve_running", False):
            self._resolve_problem = None
            self._resolve_problems = []
            try:
                self._main("#resolve-actions").display = False
            except (NoMatches, IndexError):
                pass
        fail_lines = adapters.preflight_fail_lines(text)
        if fail_lines:
            self._resume_fail_lines = fail_lines
        elif code == 0:
            self._resume_fail_lines = []
        # Only the relay's own final pause counts. Agents that print tui.py or
        # a plan echo "release task for you: " into the run's output, so the
        # marker anywhere else must never start a release task.
        pause_text = ""
        lines = text.strip().splitlines()
        for index in range(len(lines) - 1, -1, -1):
            if lines[index].startswith("Paused:"):
                pause_text = "\n".join(
                    [lines[index].removeprefix("Paused:").strip(), *lines[index + 1:]]
                ).strip()
                break
        if not pause_text and text.strip().startswith(("release task for you: ", "Manual checks before ")):
            pause_text = text.strip()
        if not pause_text and code != 0:
            try:
                from whyline_relay import state as relay_state
                saved = relay_state.load(self.session.root)
                if saved and saved.paused_reason and (
                    saved.paused_reason.startswith(("release task for you: ", "Manual checks before "))
                    or code == 2
                ):
                    pause_text = saved.paused_reason
            except Exception:
                pass
        self._last_pause_text = pause_text

        if pause_text.startswith("Manual checks before "):
            self._auto_relay = False
            self._release_task = None
            self._passed_manual_ids.clear()
            self._failed_manual_ids.clear()
            loaded = self._load_open_manual_checks(pause_text=pause_text)
            if loaded is not None:
                task_id, checks = loaded
            else:
                task_id, checks = "release", []
            self._show_manual_checks(task_id, checks)
            self.trigger_raaid_collect()
            return

        self._clear_manual_checks()

        if pause_text.startswith("release task for you: "):
            self._auto_relay = False
            task_info = relay_ops.release_task(self.session.root)
            if task_info is None:
                lines = pause_text.splitlines()
                task_id = lines[0].removeprefix("release task for you:").strip()
                checklist = [l.strip() for l in lines[1:] if l.strip()]
                task_info = (task_id, checklist)
            self._release_task = task_info
            task_id, checklist = task_info
            checklist_lines = [f"{task_id} is a release task for you:"]
            for i, item in enumerate(checklist, 1):
                clean = re.sub(r"^(\d+\.|\*|-)\s*", "", item)
                checklist_lines.append(f"   {i}. {clean}")
            checklist_lines.append('Type "done" when finished, or "skip".')
            self.render_event(SessionEvent(kind="pause", text="\n".join(checklist_lines)))
            self._sync_mode_indicator()
            self._sync_relay_buttons()
            self.trigger_raaid_collect()
            return

        mode = relay_ops.resolve_mode(self.session.root)
        is_auto = getattr(self, "_auto_relay", False)
        event = adapters.classify_relay_output(self.session.root, text, code)
        is_pause = bool(pause_text) or event.kind == "pause"

        is_dirty_fail = code != 0 and (
            "working tree has uncommitted changes" in text
            or "uncommitted changes" in text
        )
        is_preflight_fail = bool(fail_lines) or is_dirty_fail

        if mode == "auto" and (is_pause or is_preflight_fail):
            if is_pause:
                self.trigger_raaid_collect()
            self._auto_resolve(pause_reason=pause_text or text, fail_lines=fail_lines)
            return

        if is_auto and (is_pause or is_dirty_fail):
            if is_pause:
                self.trigger_raaid_collect()
            self._recover_auto_relay(pause_reason=pause_text or text)
            return

        if is_auto:
            self._auto_relay = False
            if event.kind == "output":
                self.render_event(SessionEvent(kind="output", text="Relay finished."))
                self._end_run_flow("Auto run finished.")
                self.trigger_raaid_collect()
                if code == 0 and not (last_args and last_args[0] in ("done", "skip")):
                    from whyline.console import pr_panel

                    if pr_panel.is_plan_worktree(self.session.root) and pr_panel.plan_all_done(self.session.root):
                        self._open_plan_pr_after_relay(mode)
                    else:
                        self._release_after_plan()
            else:
                self.render_event(SessionEvent(
                    kind="error",
                    text=f"The relay stopped with exit code {code}. Its full output is in "
                         ".whyline/relay/logs/console-run.log.",
                ))
                self._end_run_flow("Run stopped.")
            self._sync_relay_buttons()
            return

        if event.kind == "pause":
            self.render_event(event)
            self.trigger_raaid_collect()
        elif event.kind == "output":
            self.render_event(SessionEvent(kind="output", text="Relay finished."))
            self.trigger_raaid_collect()
            if code == 0 and not (last_args and last_args[0] in ("done", "skip")):
                from whyline.console import pr_panel

                if pr_panel.is_plan_worktree(self.session.root) and pr_panel.plan_all_done(self.session.root):
                    self._open_plan_pr_after_relay(mode)
                else:
                    self._release_after_plan()
        else:
            self.render_event(SessionEvent(
                kind="error",
                text=f"The relay stopped with exit code {code}. Its full output is in "
                     ".whyline/relay/logs/console-run.log.",
            ))
        self._sync_relay_buttons()

        is_resume_launch = bool(last_args) and last_args[0] in ("resume", "done")
        if (
            is_resume_launch
            and code != 0
            and mode != "auto"
            and self._has_recognised_resume_problem(fail_lines, pause_text, text, code)
        ):
            self.render_event(
                SessionEvent(
                    kind="output",
                    text="Resume could not start; here is what Resolve found.",
                )
            )
            self._start_resolve_flow(source="resume", fail_lines=fail_lines)

    def _relay_visible(self) -> bool:
        return self._relay_running() or self._live_relay() is not None

    def _pause_and_quit(self, keep_awake: bool = True) -> None:
        """Ask the relay to pause between turns, then quit once it has."""
        try:
            relay_ops.request_pause(self.session.root)
        except Exception as err:
            self.render_event(SessionEvent(kind="output", text=f"Could not pause: {err}"))
            return
        self._pause_requested = True
        self._quit_when_paused = True
        self._pause_quit_keep_awake = keep_awake
        self._sync_pause_buttons()
        self._quit_if_paused()

    def _quit_if_paused(self) -> None:
        if not getattr(self, "_quit_when_paused", False):
            return
        kind = self._pause_state_name()
        if kind in ("paused_by_user", "cut_off") or (
            kind != "pausing" and not self._relay_visible()
        ):
            self._quit_when_paused = False
            self._quit_choice("leave", self._pause_quit_keep_awake)

    async def action_quit(self) -> None:
        # Another console may have turned it off since this one last looked.
        self._awake = awake.status()
        if self._relay_visible():
            from whyline import relaysafety

            try:
                on_quit = relaysafety.load().on_quit
            except Exception:
                on_quit = "ask"
            if on_quit == "pause":
                self._pause_and_quit()
                return
            if on_quit == "leave":
                self._quit_choice("leave", True)
                return
            screen = QuitRelayScreen(self._relay_label or "relay", awake_on=self._awake is not None)
            self.push_screen(screen, lambda choice: self._quit_choice(choice, screen.keep_awake))
            return
        if self._awake is not None:
            self.push_screen(QuitAwakeScreen(), self._quit_awake_choice)
            return
        self._quit_now()

    def _quit_awake_choice(self, choice: "str | None") -> None:
        if choice is None:
            return
        if choice == "sleep":
            awake.stop()
        self._quit_now()

    def _quit_now(self) -> None:
        if getattr(self, "_auto_cancel_event", None) is not None:
            from whyline.console import auto_run

            auto_run.close_console(self.session.root, self._auto_cancel_event)
        self.exit()

    def _quit_choice(self, choice: "str | None", keep_awake: bool = True) -> None:
        if choice is None:
            return
        if choice == "pause":
            self._pause_and_quit(keep_awake)
            return
        if not keep_awake:
            awake.stop()
        if self._relay is not None:
            if choice == "stop":
                self._relay.interrupt()
            self._relay.stop_following()
        self.exit()

    def _set_awake(self, want: "bool | None") -> None:
        """None toggles. Reads the shared record first, so a console that
        is out of date never starts a second caffeinate or misses one."""
        if not awake.available():
            self.render_event(SessionEvent(
                kind="error", text="Keeping the Mac awake needs macOS's caffeinate."))
            return
        self._awake = awake.status()
        if want is None:
            want = self._awake is None
        if want and self._awake is None:
            self._awake = awake.start()
            if self._awake is None:
                self.render_event(SessionEvent(kind="error", text="caffeinate did not start."))
            else:
                self.render_event(SessionEvent(kind="output", text=_AWAKE_ON_TEXT))
        elif want:
            self.render_event(SessionEvent(
                kind="output", text=f"The Mac is already kept awake (since {self._awake.started:%H:%M})."))
        else:
            stopped = awake.stop()
            self._awake = None
            self.render_event(SessionEvent(
                kind="output",
                text="The Mac can sleep again." if stopped else "The Mac was not being kept awake.",
            ))
        self._sync_mode_indicator()



def _exec(binary: str, argv: list[str]) -> None:
    os.execvp(binary, argv)


_TEXTUAL_MISSING = (
    "The mouse TUI needs textual, which is missing from this "
    "install. Run: uv tool install --reinstall whyline"
)


def _offer_reinstall(ask, print_fn, install, problem) -> bool:
    """Without textual there is no screen to click, so the same Reinstall is
    a terminal question. True once the reinstall succeeded."""
    from whyline import __version__

    try:
        if problem() is not None:
            return False
        answer = ask(f"{_TEXTUAL_MISSING}\nReinstall whyline {__version__} now? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        return False
    if answer.strip().lower() not in ("y", "yes"):
        return False
    print_fn("Running: " + " ".join(update.install_argv(__version__, reinstall=True)))
    code = install(__version__, on_line=print_fn, reinstall=True)
    if code != 0:
        print_fn(update.failed_text(code, __version__))
        return False
    return True


def launch(root: Path, *, exec_fn=None, ask=None, print_fn=print,
           install=None, problem=None) -> None:
    if exec_fn is None:
        exec_fn = _exec
    if not TUI_AVAILABLE:
        import sys

        if ask is None and sys.stdin.isatty():
            ask = input
        if ask is not None and _offer_reinstall(
            ask, print_fn, install or update.install, problem or update.install_problem
        ):
            exec_fn(*update.RESTART)
            return
        raise TuiUnavailable(_TEXTUAL_MISSING)
    app = WhylineConsoleApp(root=root)
    try:
        app.run()
    except KeyboardInterrupt:
        return
    except Exception as error:
        import traceback as _traceback

        _traceback.print_exception(error)
        _report_crash(error, print_fn)
        return
    stored = getattr(app, "_exception", None)
    if stored is not None and getattr(app, "return_code", None):
        if not isinstance(stored, KeyboardInterrupt):
            _report_crash(stored, print_fn)
        return
    if app._exec_after is not None:
        binary, argv = app._exec_after
        exec_fn(binary, argv)


def _report_crash(error: BaseException, print_fn) -> None:
    """Write the crash log and the short terminal line. Textual's traceback
    is already on the terminal when it stores the error instead of raising."""
    from whyline import __version__

    try:
        crashlog.record(error, version=__version__)
    except OSError:
        pass
    print_fn(crashlog.terminal_message(error))
