"""Assistant actions, reminders, and recent request history for the console."""

from __future__ import annotations

from datetime import date, datetime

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
)

from whyline import credentials
from whyline.agents import gates
from whyline.ideas import (
    actions,
    brief,
    confirm,
    feedback,
    memory,
    notes,
    recall,
    reminders,
    requests,
    router,
    store,
    telegram_in,
    tidy,
    triggers,
    waiting,
)

NO_ALLOWED_CHAT = "No allowed Telegram chat to deliver reminders."


def _cell(value: object) -> Text:
    """Render database values literally rather than as Rich markup."""
    return Text("" if value is None else str(value), no_wrap=True, end="")


def _approvals(action: actions.Action) -> list[tuple[str, str]]:
    allowed = actions.APPROVALS
    if action.writes or action.min_approval == "tap":
        allowed = ("tap",)
    return [(value, value) for value in allowed]


class AssistantScreen(ModalScreen):
    """Stage assistant policy changes, reminders, and show recent requests."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    AssistantScreen { align: center middle; }
    AssistantScreen > Vertical {
        width: 110; max-width: 100%; height: 100%; max-height: 100%;
        padding: 0 1; border: thick $accent; background: $surface;
    }
    AssistantScreen #as-body { height: 1fr; }
    AssistantScreen .as-section { text-style: bold; margin-top: 1; }
    AssistantScreen .as-action { height: 3; }
    AssistantScreen .as-action Checkbox {
        width: 23; height: 1; border: none; padding: 0 1; margin: 1 0;
    }
    AssistantScreen .as-action Checkbox:focus { border: none; }
    AssistantScreen .as-summary { width: 1fr; height: 3; padding: 1 1; }
    AssistantScreen .as-action Select { width: 12; }
    AssistantScreen .as-reminder-row { height: 3; }
    AssistantScreen .as-reminder-due { width: 18; padding: 1 1; }
    AssistantScreen .as-reminder-text { width: 1fr; padding: 1 1; }
    AssistantScreen .as-reminder-cancel { min-width: 8; width: auto; margin-right: 1; }
    AssistantScreen #as-reminders-empty { padding: 1 1; color: $text-muted; }
    AssistantScreen #as-reminder-add-row { height: auto; margin-top: 1; }
    AssistantScreen #as-reminder-when { width: 22; margin-right: 1; }
    AssistantScreen #as-reminder-text { width: 1fr; margin-right: 1; }
    AssistantScreen #as-reminder-add { min-width: 8; width: auto; margin-right: 1; }
    AssistantScreen #as-reminder-error { height: auto; max-height: 3; color: $error; }
    AssistantScreen #as-reminder-error.-empty { display: none; }
    AssistantScreen .as-memory-row { height: 3; }
    AssistantScreen .as-memory-num { width: 4; padding: 1 0; }
    AssistantScreen .as-memory-text { width: 1fr; padding: 1 1; }
    AssistantScreen .as-memory-edit-input { width: 1fr; margin-right: 1; }
    AssistantScreen .as-memory-edit { min-width: 8; width: auto; margin-right: 1; }
    AssistantScreen .as-memory-forget { min-width: 8; width: auto; margin-right: 1; }
    AssistantScreen .as-memory-save { min-width: 8; width: auto; margin-right: 1; }
    AssistantScreen .as-memory-cancel-edit { min-width: 8; width: auto; margin-right: 1; }
    AssistantScreen #as-memory-empty { padding: 1 1; color: $text-muted; }
    AssistantScreen #as-memory-controls { height: auto; margin-top: 1; }
    AssistantScreen #as-memory-add-text { width: 1fr; margin-right: 1; }
    AssistantScreen #as-memory-add { min-width: 8; width: auto; margin-right: 1; }
    AssistantScreen #as-memory-clear { min-width: 10; width: auto; margin-right: 1; }
    AssistantScreen #as-memory-error { height: auto; max-height: 3; color: $error; }
    AssistantScreen #as-memory-error.-empty { display: none; }
    AssistantScreen #as-notes-day { width: 20; margin-top: 1; }
    AssistantScreen .as-note-row { height: 3; }
    AssistantScreen .as-note-num { width: 4; padding: 1 0; }
    AssistantScreen .as-note-text { width: 1fr; padding: 1 1; }
    AssistantScreen .as-note-delete { min-width: 12; width: auto; margin-right: 1; }
    AssistantScreen #as-notes-empty { padding: 1 1; color: $text-muted; }
    AssistantScreen #as-notes-search-row { height: auto; margin-top: 1; }
    AssistantScreen #as-notes-search { width: 1fr; margin-right: 1; }
    AssistantScreen #as-notes-search-btn { min-width: 8; width: auto; margin-right: 1; }
    AssistantScreen #as-notes-search-results { height: auto; max-height: 10; }
    AssistantScreen #as-notes-search-results.-empty { display: none; }
    AssistantScreen #as-notes-settings-row { height: auto; margin-top: 1; }
    AssistantScreen #as-notes-settings-row > * { margin-right: 1; }
    AssistantScreen #as-notes-tidy-at { width: 14; }
    AssistantScreen #as-notes-keep { width: 10; }
    AssistantScreen #as-notes-tidy-now { min-width: 10; width: auto; }
    AssistantScreen #as-notes-tidy-status { height: auto; max-height: 4; }
    AssistantScreen #as-notes-tidy-status.-empty { display: none; }
    AssistantScreen #as-notes-error { height: auto; max-height: 3; color: $error; }
    AssistantScreen #as-notes-error.-empty { display: none; }
    AssistantScreen .as-tidy-row { height: 3; }
    AssistantScreen .as-tidy-text { width: 1fr; padding: 1 1; }
    AssistantScreen .as-tidy-btn { min-width: 8; width: auto; margin-right: 1; }
    AssistantScreen .as-tidy-done { padding: 0 1; color: $text-muted; }
    AssistantScreen .as-worktree-row { height: 3; }
    AssistantScreen .as-worktree-text { width: 1fr; padding: 1 1; }
    AssistantScreen .as-worktree-open { min-width: 8; width: auto; margin-right: 1; }
    AssistantScreen .as-worktree-remove { min-width: 8; width: auto; margin-right: 1; }
    AssistantScreen #as-worktrees-empty { padding: 1 1; color: $text-muted; }
    AssistantScreen #as-worktree-error { height: auto; max-height: 3; color: $error; }
    AssistantScreen #as-worktree-error.-empty { display: none; }
    AssistantScreen #as-brief-calendars { height: auto; max-height: 8; margin-top: 1; }
    AssistantScreen #as-brief-calendars.-empty { display: none; }
    AssistantScreen #as-brief-access { height: auto; margin-top: 1; }
    AssistantScreen #as-brief-grant { width: auto; margin-top: 1; }
    AssistantScreen #as-brief-scheduled { height: auto; margin-top: 1; }
    AssistantScreen #as-brief-grant-scheduled { width: auto; margin-top: 1; }
    AssistantScreen #as-brief-result { height: auto; max-height: 20; }
    AssistantScreen #as-brief-result.-empty { display: none; }
    AssistantScreen #as-brief-mailboxes { height: auto; max-height: 8; margin-top: 1; }
    AssistantScreen #as-brief-mailboxes.-empty { display: none; }
    AssistantScreen #as-brief-grant-mail { width: auto; margin-top: 1; }
    AssistantScreen #as-brief-mail-result { height: auto; max-height: 20; }
    AssistantScreen #as-brief-mail-result.-empty { display: none; }
    AssistantScreen .as-open-settings { width: auto; }
    AssistantScreen .as-open-settings.-hidden { display: none; }
    AssistantScreen #as-brief-setup-warning { height: auto; margin-top: 1; color: $warning; }
    AssistantScreen #as-brief-setup-row { height: auto; margin-top: 1; }
    AssistantScreen #as-brief-setup-row > * { margin-right: 1; }
    /* Border and padding take 4 cells; HH:MM and the cursor need 6. */
    AssistantScreen #as-brief-at { width: 12; }
    AssistantScreen #as-brief-runner, AssistantScreen #as-brief-backup,
    AssistantScreen #as-brief-chat { width: 24; }
    AssistantScreen #as-brief-setup-result { height: auto; max-height: 4; }
    AssistantScreen #as-brief-setup-result.-empty { display: none; }
    AssistantScreen #as-history { height: 12; min-height: 4; }
    AssistantScreen #as-routes { height: 12; min-height: 4; }
    AssistantScreen #as-router-facts-row { height: auto; }
    AssistantScreen #as-router-facts { width: 16; }
    AssistantScreen #as-route-wrong { height: auto; }
    AssistantScreen #as-route-wrong Button { min-width: 8; width: auto; margin-right: 1; }
    AssistantScreen #as-route-result { height: auto; max-height: 3; }
    AssistantScreen #as-route-result.-empty { display: none; }
    AssistantScreen #as-error { height: auto; max-height: 3; color: $error; }
    AssistantScreen #as-error.-empty { display: none; }
    AssistantScreen #as-check-result { height: auto; max-height: 12; }
    AssistantScreen #as-check-result.-empty { display: none; }
    AssistantScreen .as-trigger-row { height: 3; }
    AssistantScreen .as-trigger-text { width: 1fr; padding: 1 1; }
    AssistantScreen .as-trigger-btn { min-width: 8; width: auto; margin-right: 1; }
    AssistantScreen #as-triggers-empty { padding: 1 1; color: $text-muted; }
    AssistantScreen #as-trigger-new-row1,
    AssistantScreen #as-trigger-new-row2,
    AssistantScreen #as-trigger-new-row3,
    AssistantScreen #as-trigger-endpoint-row { height: auto; margin-top: 1; }
    AssistantScreen #as-trigger-new-row1 > *,
    AssistantScreen #as-trigger-new-row2 > *,
    AssistantScreen #as-trigger-new-row3 > *,
    AssistantScreen #as-trigger-endpoint-row > * { margin-right: 1; }
    AssistantScreen #as-trigger-name { width: 22; }
    AssistantScreen #as-trigger-source { width: 14; }
    AssistantScreen #as-trigger-action { width: 18; }
    AssistantScreen #as-trigger-gate { width: 20; }
    AssistantScreen #as-trigger-gate-args { width: 1fr; }
    AssistantScreen #as-trigger-every { width: 12; }
    AssistantScreen #as-trigger-action-args { width: 1fr; }
    AssistantScreen #as-trigger-port { width: 18; }
    AssistantScreen #as-trigger-status { height: auto; max-height: 6; }
    AssistantScreen #as-trigger-status.-empty { display: none; }
    AssistantScreen #as-trigger-error { height: auto; max-height: 3; color: $error; }
    AssistantScreen #as-trigger-error.-empty { display: none; }
    AssistantScreen #as-buttons { height: auto; margin-top: 1; }
    AssistantScreen #as-buttons Button { min-width: 8; width: auto; margin-right: 1; }
    """

    def __init__(self) -> None:
        super().__init__()
        conn = store.connect()
        try:
            self._initial = actions.policy(conn)
            self._history = requests.history(conn, limit=50)
            self._routes = router.history(conn, limit=router.HISTORY_LIMIT)
            self._reminders = reminders.pending(conn)
            self._memory = memory.show()
            self._waiting = waiting.settings(conn)
            self._reactions = feedback.enabled(conn)
            self._facts = router.facts(conn)
            self._auto_research = router.auto_research(conn)
            self._working_delay = feedback.working_delay(conn)
            self._waiting_cards = [
                (row["repo"], row["kind"], waiting.card_text(conn, row),
                 waiting.age(row))
                for row in waiting.open_cards(conn)
            ]
            self._brief_calendars = brief.selected(conn)
            self._brief_mailboxes = brief.mailboxes_selected(conn)
            self._brief_chats = telegram_in.allowed_chats(conn)
            self._editing_memory_line: int | None = None
            at = tidy.tidy_at(conn)
            self._tidy_at = f"{at[0]:02d}:{at[1]:02d}" if at is not None else "off"
            self._notes_keep = notes.keep_days(conn)
            self._tidy_proposal = self._load_tidy_proposal(conn)
            self._triggers = triggers.list_all(conn)
            from whyline.ideas import cli as ideas_cli
            self._trigger_port = ideas_cli.trigger_endpoint_port(conn)
        finally:
            conn.close()
        self._note_days = notes.days()
        self._selected_note_day: date | None = (
            self._note_days[0] if self._note_days else None
        )
        self._note_lines = (
            notes.read(self._selected_note_day) if self._selected_note_day else []
        )
        self._worktrees = self._load_worktrees()
        self._brief_providers = brief.eligible_providers()
        self._brief_agent = brief.current()
        # macOS answers for Mail only by asking, so this is the last Grant's result.
        self._mail_access = "not checked yet"

    @staticmethod
    def _load_worktrees() -> list:
        from whyline.ideas import cli as ideas_cli

        try:
            return ideas_cli.worktree_list()
        except Exception:
            return []

    def _make_worktree_row(self, i: int, item) -> Horizontal:
        from whyline.ideas import cli as ideas_cli

        return Horizontal(
            Static(
                ideas_cli.worktree_line(item),
                classes="as-worktree-text",
                markup=False,
            ),
            Button("Open", id=f"as-worktree-open-{i}", classes="as-worktree-open",
                   disabled=not item.exists),
            Button("Remove", id=f"as-worktree-remove-{i}", classes="as-worktree-remove"),
            id=f"as-worktree-{i}",
            classes="as-worktree-row",
        )

    def _worktree_rows(self) -> list:
        if not self._worktrees:
            return [Static("No worktrees.", id="as-worktrees-empty", markup=False)]
        return [self._make_worktree_row(i, w) for i, w in enumerate(self._worktrees)]

    def _make_reminder_row(self, reminder: reminders.Reminder) -> Horizontal:
        due = reminder.due_at.replace("T", " ")[:16]
        return Horizontal(
            Static(due, classes="as-reminder-due", markup=False),
            Static(reminder.text, classes="as-reminder-text", markup=False),
            Button(
                "Cancel",
                id=f"as-reminder-cancel-{reminder.id}",
                classes="as-reminder-cancel",
            ),
            id=f"as-reminder-{reminder.id}",
            classes="as-reminder-row",
        )

    def _make_memory_row(self, i: int, fact: str) -> Horizontal:
        if self._editing_memory_line == i:
            return Horizontal(
                Static(f"{i}.", classes="as-memory-num", markup=False),
                Input(value=fact, id=f"as-memory-edit-input-{i}", classes="as-memory-edit-input"),
                Button("Save", id=f"as-memory-save-{i}", classes="as-memory-save"),
                Button("Cancel", id=f"as-memory-cancel-edit-{i}", classes="as-memory-cancel-edit"),
                id=f"as-memory-{i}",
                classes="as-memory-row",
            )
        return Horizontal(
            Static(f"{i}.", classes="as-memory-num", markup=False),
            Static(fact, id=f"as-memory-text-{i}", classes="as-memory-text", markup=False),
            Button("Edit", id=f"as-memory-edit-{i}", classes="as-memory-edit"),
            Button("Forget", id=f"as-memory-forget-{i}", classes="as-memory-forget"),
            id=f"as-memory-{i}",
            classes="as-memory-row",
        )

    def reminder_cancel_button(self, reminder_id: int) -> Button:
        try:
            return self.query_one(f"#as-reminder-cancel-{reminder_id}", Button)
        except Exception:
            return self.query_one(f"#as-cancel-reminder-{reminder_id}", Button)

    def reminder_add_button(self) -> Button:
        try:
            return self.query_one("#as-reminder-add", Button)
        except Exception:
            return self.query_one("#as-add-reminder", Button)

    def memory_forget_button(self, n: int) -> Button:
        try:
            return self.query_one(f"#as-memory-forget-{n}", Button)
        except Exception:
            return self.query_one(f"#as-forget-memory-{n}", Button)

    def memory_edit_button(self, n: int) -> Button:
        try:
            return self.query_one(f"#as-memory-edit-{n}", Button)
        except Exception:
            return self.query_one(f"#as-edit-memory-{n}", Button)

    def memory_save_button(self, n: int) -> Button:
        try:
            return self.query_one(f"#as-memory-save-{n}", Button)
        except Exception:
            return self.query_one(f"#as-save-memory-{n}", Button)

    def memory_clear_button(self) -> Button:
        try:
            return self.query_one("#as-memory-clear", Button)
        except Exception:
            return self.query_one("#as-clear-memory", Button)

    def memory_add_button(self) -> Button:
        try:
            return self.query_one("#as-memory-add", Button)
        except Exception:
            return self.query_one("#as-add-memory", Button)

    def compose(self) -> ComposeResult:
        action_rows = []
        for name, action in actions.REGISTRY.items():
            saved = self._initial[name]
            action_rows.append(
                Horizontal(
                    Checkbox(name, value=saved["enabled"], id=f"as-enabled-{name}"),
                    Static(action.summary, markup=False, classes="as-summary"),
                    Select(
                        _approvals(action),
                        value=saved["approval"],
                        allow_blank=False,
                        id=f"as-approval-{name}",
                    ),
                    id=f"as-action-{name}",
                    classes="as-action",
                )
            )

        reminder_rows = []
        if not self._reminders:
            reminder_rows.append(
                Static("No reminders.", id="as-reminders-empty", markup=False)
            )
        else:
            for item in self._reminders:
                reminder_rows.append(self._make_reminder_row(item))

        memory_rows = []
        if not self._memory:
            memory_rows.append(
                Static("No memory.", id="as-memory-empty", markup=False)
            )
        else:
            for i, fact in enumerate(self._memory, 1):
                memory_rows.append(self._make_memory_row(i, fact))

        table = DataTable(id="as-history", cursor_type="row")
        table.add_column("Time", key="time")
        table.add_column("Channel", key="channel")
        table.add_column("Action", key="action")
        table.add_column("State", key="state")
        table.add_column("Error / result", key="outcome")
        for request in self._history:
            table.add_row(
                _cell(request.created_at),
                _cell(request.channel),
                _cell(request.action),
                _cell(request.state),
                _cell(request.error or request.result_path),
                key=str(request.id),
            )

        routes_table = DataTable(id="as-routes", cursor_type="row")
        routes_table.add_column("Time", key="time")
        routes_table.add_column("Text", key="text")
        routes_table.add_column("Route", key="route")
        routes_table.add_column("Agent", key="agent")
        routes_table.add_column("Seconds", key="seconds")
        for found in self._routes:
            routes_table.add_row(
                _cell(str(found["created"])[:16].replace("T", " ")),
                _cell(" ".join(str(found["text"]).split())[:60]),
                _cell(found["route"]),
                _cell(found["agent"]),
                _cell(f"{found['seconds']:.1f}"),
                key=str(found["id"]),
            )

        waiting_table = DataTable(id="as-waiting-cards", cursor_type="row")
        waiting_table.add_column("Repo", key="repo")
        waiting_table.add_column("Kind", key="kind")
        waiting_table.add_column("Text", key="text")
        waiting_table.add_column("Age", key="age")
        for repo, kind, text, age in self._waiting_cards:
            waiting_table.add_row(_cell(repo), _cell(kind), _cell(text), _cell(age))

        yield Vertical(
            Label("Assistant", id="as-title"),
            VerticalScroll(
                Label("Actions", classes="as-section", id="as-actions-title"),
                *action_rows,
                Label("Router", classes="as-section", id="as-router-title"),
                Horizontal(
                    Label("A brainstorm that needs facts"),
                    Select(
                        [(mode, mode) for mode in router.FACTS_MODES],
                        value=self._facts,
                        allow_blank=False,
                        id="as-router-facts",
                    ),
                    id="as-router-facts-row",
                ),
                Checkbox("Research without asking", value=self._auto_research, id="as-router-auto"),
                Label("Waiting on you", classes="as-section", id="as-waiting-title"),
                *[
                    Checkbox(kind, value=self._waiting[kind], id=f"as-waiting-{kind}")
                    for kind in waiting.KINDS
                ],
                waiting_table,
                Label("Feedback", classes="as-section", id="as-feedback-title"),
                Checkbox("Reactions", value=self._reactions, id="as-feedback-reactions"),
                Horizontal(
                    Label('"Working on it" after (seconds)'),
                    Input(value=str(self._working_delay), id="as-feedback-delay"),
                    id="as-feedback-delay-row",
                ),
                Label("Reminders", classes="as-section", id="as-reminders-title"),
                Vertical(*reminder_rows, id="as-reminders"),
                Horizontal(
                    Input(placeholder="When", id="as-reminder-when"),
                    Input(placeholder="Text", id="as-reminder-text"),
                    Button("Add", id="as-reminder-add"),
                    id="as-reminder-add-row",
                ),
                Static("", id="as-reminder-error", markup=False, classes="-empty"),
                Label("Memory", classes="as-section", id="as-memory-title"),
                Vertical(*memory_rows, id="as-memory"),
                Horizontal(
                    Input(placeholder="Fact", id="as-memory-add-text"),
                    Button("Add", id="as-memory-add"),
                    Button("Clear all", id="as-memory-clear"),
                    id="as-memory-controls",
                ),
                Static("", id="as-memory-error", markup=False, classes="-empty"),
                Label("Notes", classes="as-section", id="as-notes-title"),
                Select(
                    [(d.isoformat(), d.isoformat()) for d in self._note_days],
                    prompt="Day",
                    value=(
                        self._selected_note_day.isoformat()
                        if self._selected_note_day
                        else Select.BLANK
                    ),
                    allow_blank=True,
                    id="as-notes-day",
                ),
                Vertical(*self._note_line_rows(), id="as-notes-lines"),
                Horizontal(
                    Input(placeholder="Search notes and memory", id="as-notes-search"),
                    Button("Search", id="as-notes-search-btn"),
                    id="as-notes-search-row",
                ),
                Static("", id="as-notes-search-results", markup=False, classes="-empty"),
                Horizontal(
                    Label("Tidy at"),
                    Input(
                        value=self._tidy_at,
                        placeholder="HH:MM or off",
                        id="as-notes-tidy-at",
                    ),
                    Label("Keep days"),
                    Input(value=str(self._notes_keep), id="as-notes-keep"),
                    Button("Tidy now", id="as-notes-tidy-now"),
                    id="as-notes-settings-row",
                ),
                Static("", id="as-notes-tidy-status", markup=False, classes="-empty"),
                Static("", id="as-notes-error", markup=False, classes="-empty"),
                Vertical(*self._tidy_proposal_rows(), id="as-notes-proposal"),
                Label("Worktrees", classes="as-section", id="as-worktrees-title"),
                Vertical(*self._worktree_rows(), id="as-worktrees"),
                Static("", id="as-worktree-error", markup=False, classes="-empty"),
                Label("Morning brief", classes="as-section", id="as-brief-title"),
                Static("", id="as-brief-access", markup=False),
                Static("", id="as-brief-scheduled", markup=False),
                Button("Grant access for scheduled runs", id="as-brief-grant-scheduled"),
                SelectionList[str](
                    *self._calendar_options(self._brief_calendars),
                    id="as-brief-calendars",
                    classes="" if self._brief_calendars else "-empty",
                ),
                Button("Grant Calendar access and preview", id="as-brief-grant"),
                Static("", id="as-brief-result", markup=False, classes="-empty"),
                Button("Open System Settings", id="as-brief-open-settings",
                       classes="as-open-settings -hidden"),
                SelectionList[str](
                    *self._calendar_options(self._brief_mailboxes),
                    id="as-brief-mailboxes",
                    classes="" if self._brief_mailboxes else "-empty",
                ),
                Button("Grant Mail and Reminders access and preview", id="as-brief-grant-mail"),
                Static("", id="as-brief-mail-result", markup=False, classes="-empty"),
                Button("Open System Settings", id="as-brief-open-settings-mail",
                       classes="as-open-settings -hidden"),
                Static(brief.SEND_WARNING, id="as-brief-setup-warning", markup=False),
                *self._brief_setup_widgets(),
                Static("Also used to route messages.", id="as-brief-route-note", markup=False),
                Label("Triggers", classes="as-section", id="as-triggers-title"),
                Vertical(*self._trigger_rows(), id="as-triggers"),
                Horizontal(
                    Input(placeholder="Name", id="as-trigger-name"),
                    Select(
                        [(s, s) for s in triggers.SOURCES],
                        value="script",
                        allow_blank=False,
                        id="as-trigger-source",
                    ),
                    Select(
                        [(a, a) for a in triggers.ACTIONS],
                        value=triggers.ACTIONS[0],
                        allow_blank=False,
                        id="as-trigger-action",
                    ),
                    id="as-trigger-new-row1",
                ),
                Horizontal(
                    Select(
                        [(g, g) for g in sorted(gates.GATES)],
                        prompt="Gate",
                        allow_blank=True,
                        id="as-trigger-gate",
                    ),
                    Input(placeholder="Gate args (key=value, ...)", id="as-trigger-gate-args"),
                    Input(value="15", placeholder="Every (min)", id="as-trigger-every"),
                    id="as-trigger-new-row2",
                ),
                Horizontal(
                    Input(placeholder="Action args (key=value, ...)", id="as-trigger-action-args"),
                    Button("New trigger", id="as-trigger-add"),
                    id="as-trigger-new-row3",
                ),
                Horizontal(
                    Label("Endpoint", id="as-trigger-endpoint-label"),
                    Input(
                        value=str(self._trigger_port) if self._trigger_port else "",
                        placeholder="Port (1024-65535)",
                        id="as-trigger-port",
                    ),
                    Button(
                        "Turn off" if self._trigger_port else "Turn on",
                        id="as-trigger-endpoint-toggle",
                    ),
                    Button("Show token", id="as-trigger-endpoint-token"),
                    Button("New token", id="as-trigger-endpoint-rotate"),
                    id="as-trigger-endpoint-row",
                ),
                Static("", id="as-trigger-status", markup=False, classes="-empty"),
                Static("", id="as-trigger-error", markup=False, classes="-empty"),
                Label("Routing", classes="as-section", id="as-routes-title"),
                routes_table,
                Horizontal(
                    *[
                        Button(f"Wrong? {name}", id=f"as-route-wrong-{name}")
                        for name in router.REFILE_ROUTES
                    ],
                    id="as-route-wrong",
                ),
                Static("", id="as-route-result", markup=False, classes="-empty"),
                Label("History", classes="as-section", id="as-history-title"),
                table,
                id="as-body",
            ),
            Static("", id="as-error", markup=False, classes="-empty"),
            Static("", id="as-check-result", markup=False, classes="-empty"),
            Horizontal(
                Button("Check", id="as-check"),
                Button("Save", id="as-save", variant="success"),
                Button("Cancel", id="as-cancel"),
                id="as-buttons",
            ),
        )

    def _brief_setup_widgets(self) -> list:
        agent = self._brief_agent
        providers = [(name, name) for name in self._brief_providers]
        backups = [(name, name) for name in self._brief_providers]
        chats = [(self._chat_label(cid), cid) for cid in self._brief_chats]
        runner = Select(
            providers, prompt="Runner", id="as-brief-runner",
            value=agent.runner if agent and agent.runner in self._brief_providers
            else Select.BLANK,
        )
        backup_now = agent.backup[0] if agent and agent.backup else ""
        backup = Select(
            backups, prompt="Backup (none)", id="as-brief-backup",
            value=backup_now if backup_now in self._brief_providers else Select.BLANK,
        )
        saved_chat = brief.current_chat() if agent else None
        if saved_chat in self._brief_chats:
            chat_now = saved_chat
        else:
            chat_now = self._brief_chats[0] if self._brief_chats else Select.BLANK
        chat = Select(chats, prompt="Telegram chat", id="as-brief-chat", value=chat_now)
        return [
            Horizontal(
                Input(
                    value=agent.trigger.at if agent else "07:00",
                    placeholder="HH:MM", id="as-brief-at",
                ),
                runner,
                backup,
                chat,
                Button("Update" if agent else "Create morning brief", id="as-brief-setup"),
                id="as-brief-setup-row",
            ),
            Static("", id="as-brief-setup-result", markup=False, classes="-empty"),
        ]

    @staticmethod
    def _chat_label(chat_id: int) -> str:
        from whyline.agents import telegram

        try:
            label = telegram.known_chats().get(chat_id, "")
        except Exception:
            label = ""
        return f"{label} ({chat_id})" if label else str(chat_id)

    def _brief_setup(self) -> None:
        """Run the function `whyline idea brief setup` runs."""
        result = self.query_one("#as-brief-setup-result", Static)
        runner = self.query_one("#as-brief-runner", Select).value
        backup = self.query_one("#as-brief-backup", Select).value
        chat = self.query_one("#as-brief-chat", Select).value
        at = self.query_one("#as-brief-at", Input).value.strip()
        try:
            if runner is Select.BLANK:
                raise brief.SetupError("Choose a runner.")
            if chat is Select.BLANK:
                raise brief.SetupError("Choose an allowed Telegram chat.")
            defn = brief.setup(
                at=at,
                runner=str(runner),
                backup=() if backup is Select.BLANK else (str(backup),),
                chat_id=int(chat),
            )
        except (brief.SetupError, ValueError, OSError) as exc:
            result.update(str(exc))
        else:
            result.update(f"Morning brief set: weekdays at {defn.trigger.at}, {defn.runner}.")
            self._brief_agent = defn
            self.query_one("#as-brief-setup", Button).label = "Update"
        result.set_class(False, "-empty")

    def _refile_route(self, route: str) -> None:
        """Run the function `whyline idea routes refile` runs, on the selected row."""
        result = self.query_one("#as-route-result", Static)
        table = self.query_one("#as-routes", DataTable)
        try:
            key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
            route_id = int(key)
        except Exception:
            result.update("Select a routed message first.")
        else:
            conn = store.connect()
            try:
                result.update(router.refile(conn, route_id, route))
            except router.RefileError as exc:
                result.update(str(exc))
            finally:
                conn.close()
        result.set_class(False, "-empty")

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id == "as-cancel":
            event.stop()
            self.action_cancel()
        elif button_id == "as-check":
            event.stop()
            self._check()
        elif button_id == "as-save":
            event.stop()
            self._save()
        elif button_id.startswith("as-route-wrong-"):
            event.stop()
            self._refile_route(button_id.rsplit("-", 1)[1])
        elif button_id == "as-brief-grant":
            event.stop()
            self._brief_preview()
        elif button_id == "as-brief-setup":
            event.stop()
            self._brief_setup()
        elif button_id == "as-brief-grant-mail":
            event.stop()
            self._mail_preview()
        elif button_id == "as-brief-grant-scheduled":
            event.stop()
            self._show_scheduled(grant=True)
        elif button_id.startswith("as-worktree-open-"):
            event.stop()
            self._open_worktree(int(button_id.rsplit("-", 1)[1]))
        elif button_id.startswith("as-worktree-remove-"):
            event.stop()
            self._remove_worktree(int(button_id.rsplit("-", 1)[1]))
        elif button_id in ("as-brief-open-settings", "as-brief-open-settings-mail"):
            event.stop()
            self._open_settings(event.button)
        elif button_id in ("as-reminder-add", "as-add-reminder"):
            event.stop()
            self._add_reminder()
        elif button_id.startswith("as-reminder-cancel-") or button_id.startswith(
            "as-cancel-reminder-"
        ):
            event.stop()
            parts = button_id.split("-")
            try:
                reminder_id = int(parts[-1])
                self._cancel_reminder(reminder_id)
            except ValueError:
                pass
        elif button_id in ("as-memory-add", "as-add-memory"):
            event.stop()
            self._add_memory()
        elif button_id in ("as-memory-clear", "as-clear-memory"):
            event.stop()
            self._clear_all_memory()
        elif button_id.startswith("as-memory-edit-") or button_id.startswith("as-edit-memory-"):
            event.stop()
            parts = button_id.split("-")
            try:
                n = int(parts[-1])
                self._start_edit_memory(n)
            except ValueError:
                pass
        elif button_id.startswith("as-memory-save-") or button_id.startswith("as-save-memory-"):
            event.stop()
            parts = button_id.split("-")
            try:
                n = int(parts[-1])
                self._save_memory_edit(n)
            except ValueError:
                pass
        elif button_id.startswith("as-memory-cancel-edit-"):
            event.stop()
            self._cancel_edit_memory()
        elif button_id.startswith("as-memory-forget-") or button_id.startswith("as-forget-memory-"):
            event.stop()
            parts = button_id.split("-")
            try:
                n = int(parts[-1])
                self._forget_memory(n)
            except ValueError:
                pass
        elif button_id == "as-notes-search-btn":
            event.stop()
            self._search_notes()
        elif button_id == "as-notes-tidy-now":
            event.stop()
            self._tidy_now()
        elif button_id.startswith("as-note-delete-"):
            event.stop()
            try:
                n = int(button_id.rsplit("-", 1)[1])
                self._delete_note_line(n)
            except ValueError:
                pass
        elif button_id.startswith(("as-tidy-keep-", "as-tidy-skip-", "as-tidy-drop-", "as-tidy-leave-")):
            event.stop()
            parts = button_id.split("-")
            action = parts[2]
            try:
                idx = int(parts[3])
                self._apply_tidy_action(action, idx)
            except ValueError:
                pass
        elif button_id == "as-trigger-add":
            event.stop()
            self._add_trigger()
        elif button_id.startswith("as-trigger-fire-"):
            event.stop()
            self._fire_trigger(button_id[len("as-trigger-fire-"):])
        elif button_id.startswith("as-trigger-toggle-"):
            event.stop()
            self._toggle_trigger(button_id[len("as-trigger-toggle-"):])
        elif button_id.startswith("as-trigger-remove-"):
            event.stop()
            self._remove_trigger(button_id[len("as-trigger-remove-"):])
        elif button_id == "as-trigger-endpoint-toggle":
            event.stop()
            self._toggle_trigger_endpoint()
        elif button_id == "as-trigger-endpoint-token":
            event.stop()
            self._show_trigger_token()
        elif button_id == "as-trigger-endpoint-rotate":
            event.stop()
            self._rotate_trigger_token()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id != "as-notes-day":
            return
        event.stop()
        if event.value is Select.BLANK or not event.value:
            self._selected_note_day = None
            self._note_lines = []
        else:
            try:
                self._selected_note_day = date.fromisoformat(str(event.value))
            except ValueError:
                self._selected_note_day = None
                self._note_lines = []
            else:
                self._note_lines = notes.read(self._selected_note_day)
        self._refresh_note_lines()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "as-reminder-when":
            event.stop()
            text_input = self.query_one("#as-reminder-text", Input)
            if not text_input.value.strip():
                text_input.focus()
                return
            self._add_reminder()
        elif event.input.id == "as-reminder-text":
            event.stop()
            self._add_reminder()
        elif event.input.id == "as-memory-add-text":
            event.stop()
            self._add_memory()
        elif event.input.id == "as-notes-search":
            event.stop()
            self._search_notes()
        elif event.input.id and event.input.id.startswith("as-memory-edit-input-"):
            event.stop()
            n = int(event.input.id.removeprefix("as-memory-edit-input-"))
            self._save_memory_edit(n)

    def _check(self) -> None:
        from whyline.ideas import cli as ideas_cli

        # The same function `whyline idea doctor` runs. Read-only, so it
        # does not create a ledger the way store.connect would.
        conn = ideas_cli._read_only_conn()
        try:
            checks = ideas_cli.assistant_doctor(conn)
        finally:
            if conn is not None:
                conn.close()
        result = self.query_one("#as-check-result", Static)
        result.update(
            "\n".join(f"{c.level:<6} {c.name}: {c.detail}" for c in checks)
        )
        result.set_class(False, "-empty")

    @staticmethod
    def _calendar_options(
        names: list[str], chosen: list[str] | None = None
    ) -> list[tuple[str, str, bool]]:
        chosen = names if chosen is None else chosen
        return [(name, name, name in chosen) for name in names]

    def on_selection_list_selected_changed(
        self, event: SelectionList.SelectedChanged
    ) -> None:
        list_id = event.selection_list.id
        if list_id not in ("as-brief-calendars", "as-brief-mailboxes"):
            return
        event.stop()
        names = [str(value) for value in event.selection_list.selected]
        conn = store.connect()
        try:
            if list_id == "as-brief-calendars":
                brief.select(conn, names)
            else:
                brief.select_mailboxes(conn, names)
        finally:
            conn.close()
        if list_id == "as-brief-calendars":
            self._brief_calendars = names
        else:
            self._brief_mailboxes = names

    def _mail_preview(self) -> None:
        """Run the functions `whyline idea brief mail|tasks` run, with the user here.

        Mail and Reminders are tried separately, so a refusal for one still
        shows the other's result.
        """
        result = self.query_one("#as-brief-mail-result", Static)
        parts: list[str] = []
        refused: brief.AccessDenied | None = None
        try:
            mailed = brief.mail(brief.default_dir(), mailboxes=self._brief_mailboxes)
        except brief.CalendarError as exc:
            parts.append(str(exc))
            if isinstance(exc, brief.AccessDenied):
                refused = exc
                self._mail_access = "denied"
            else:
                self._mail_access = "error"
        except OSError as exc:
            parts.append(f"Could not write the brief: {exc}")
        else:
            running = "Mail is not running" not in mailed.text
            self._mail_access = "granted" if running else "not checked (Mail is not running)"
            parts.append(mailed.text.rstrip("\n"))
            picker = self.query_one("#as-brief-mailboxes", SelectionList)
            if mailed.calendars:
                picker.clear_options()
                picker.add_options(
                    self._calendar_options(list(mailed.calendars), self._brief_mailboxes)
                )
            picker.set_class(not mailed.calendars and not self._brief_mailboxes, "-empty")
        try:
            tasks = brief.reminders(brief.default_dir())
        except brief.CalendarError as exc:
            parts.append(str(exc))
            if isinstance(exc, brief.AccessDenied):
                refused = refused or exc
        except OSError as exc:
            parts.append(f"Could not write the brief: {exc}")
        else:
            parts.append(tasks.text.rstrip("\n"))
        self._offer_settings("#as-brief-open-settings-mail", refused)
        result.update("\n\n".join(parts))
        result.set_class(False, "-empty")
        self._show_access()

    def on_mount(self) -> None:
        self._show_access()
        self._show_scheduled()

    def _show_scheduled(self, *, grant: bool = False) -> None:
        """The scheduled-runs rows: the function `whyline idea brief access --scheduled` calls."""
        line = self.query_one("#as-brief-scheduled", Static)
        line.update("Scheduled runs: checking..." if not grant else "Scheduled runs: asking macOS...")
        here = brief.access_status()
        here["Mail"] = self._mail_access

        def work() -> str:
            try:
                found = brief.background_access(grant=grant)
            except brief.CalendarError as exc:
                return "\n".join(brief.access_rows(here, None, str(exc)))
            return "\n".join(brief.access_rows(here, found))

        def done(text: str) -> None:
            try:
                line.update(text)
            except Exception:  # the screen closed while the check ran
                pass

        def thread() -> None:
            text = work()
            try:
                self.app.call_from_thread(done, text)
            except Exception:
                pass

        self.run_worker(thread, thread=True, exclusive=False)

    def _show_access(self) -> None:
        """The Access line: the function `whyline idea brief access` prints."""
        states = brief.access_status()
        states["Mail"] = self._mail_access
        line = "Access: " + "   ".join(f"{name} {state}" for name, state in states.items())
        self.query_one("#as-brief-access", Static).update(line)

    def _offer_settings(self, selector: str, exc: Exception | None) -> None:
        """Show Open System Settings only after macOS refused access."""
        button = self.query_one(selector, Button)
        pane = getattr(exc, "pane", None) if isinstance(exc, brief.AccessDenied) else None
        button.settings_pane = pane
        button.set_class(pane is None, "-hidden")

    def _open_settings(self, button: Button) -> None:
        """The function `whyline idea brief open-settings` calls."""
        pane = getattr(button, "settings_pane", None)
        if not pane:
            return
        try:
            brief.open_settings(pane)
        except brief.CalendarError as exc:
            self.notify(str(exc), severity="error")

    def _brief_preview(self) -> None:
        """Run the function `whyline idea brief calendar` runs, with the user here.

        Running it from the console is what lets macOS show its Calendar
        permission prompt.
        """
        result = self.query_one("#as-brief-result", Static)
        try:
            made = brief.calendar(brief.default_dir(), calendars=self._brief_calendars)
        except brief.CalendarError as exc:
            result.update(str(exc))
            self._offer_settings("#as-brief-open-settings", exc)
        except OSError as exc:
            result.update(f"Could not write the brief: {exc}")
        else:
            self._offer_settings("#as-brief-open-settings", None)
            result.update(made.text.rstrip("\n"))
            picker = self.query_one("#as-brief-calendars", SelectionList)
            picker.clear_options()
            picker.add_options(
                self._calendar_options(list(made.calendars), self._brief_calendars)
            )
            picker.set_class(not made.calendars, "-empty")
        result.set_class(False, "-empty")
        self._show_access()

    def _set_error(self, message: str) -> None:
        error = self.query_one("#as-error", Static)
        error.update(message)
        error.set_class(not message, "-empty")

    def _set_reminder_error(self, message: str) -> None:
        try:
            error = self.query_one("#as-reminder-error", Static)
            error.update(message)
            error.set_class(not message, "-empty")
        except Exception:
            pass

    def _add_reminder(self) -> None:
        when_input = self.query_one("#as-reminder-when", Input)
        text_input = self.query_one("#as-reminder-text", Input)
        when_text = when_input.value.strip()
        text_text = text_input.value.strip()

        if not when_text:
            self._set_reminder_error(reminders.BAD_TIME)
            return

        now = datetime.now().astimezone().replace(tzinfo=None)
        try:
            due, rest = reminders.parse_when(when_text, now)
        except (reminders.TimeParseError, ValueError) as exc:
            self._set_reminder_error(str(exc))
            return

        body = (f"{rest} {text_text}" if rest else text_text).strip()
        if not body:
            self._set_reminder_error(reminders.BAD_TIME)
            return

        conn = store.connect()
        try:
            chats = telegram_in.allowed_chats(conn)
            if not chats:
                self._set_reminder_error(NO_ALLOWED_CHAT)
                return
            chat_id = chats[0]
            reminders.create(conn, chat_id, due, body, now=now)
        except (reminders.TimeParseError, ValueError) as exc:
            self._set_reminder_error(str(exc))
            return
        except Exception as exc:
            self._set_reminder_error(str(exc))
            return
        finally:
            conn.close()

        when_input.value = ""
        text_input.value = ""
        self._set_reminder_error("")
        self._refresh_reminders()

    def _cancel_reminder(self, reminder_id: int) -> None:
        conn = store.connect()
        try:
            reminders.cancel(conn, reminder_id)
        finally:
            conn.close()
        self._refresh_reminders()

    def _refresh_reminders(self) -> None:
        conn = store.connect()
        try:
            self._reminders = reminders.pending(conn)
        finally:
            conn.close()
        container = self.query_one("#as-reminders", Vertical)
        container.remove_children()
        for child in list(container.children):
            container._nodes._remove(child)
        if not self._reminders:
            container.mount(
                Static("No reminders.", id="as-reminders-empty", markup=False)
            )
        else:
            for item in self._reminders:
                container.mount(self._make_reminder_row(item))

    def _set_worktree_error(self, message: str) -> None:
        error = self.query_one("#as-worktree-error", Static)
        error.update(message)
        error.set_class(not message, "-empty")

    def _open_worktree(self, i: int) -> None:
        from whyline.console.ideas_screen import _open_with_macos

        if i >= len(self._worktrees):
            return
        problem = _open_with_macos(self._worktrees[i].path)
        self._set_worktree_error(problem)

    def _remove_worktree(self, i: int) -> None:
        from whyline import worktrees
        from whyline.ideas import cli as ideas_cli

        if i >= len(self._worktrees):
            return
        try:
            ideas_cli.remove_worktree(self._worktrees[i].path)
        except worktrees.WorktreeError as exc:
            self._set_worktree_error(str(exc))
            return
        self._set_worktree_error("")
        self._worktrees = self._load_worktrees()
        container = self.query_one("#as-worktrees", Vertical)
        container.remove_children()
        for child in list(container.children):
            container._nodes._remove(child)
        for row in self._worktree_rows():
            container.mount(row)

    def _set_memory_error(self, message: str) -> None:
        try:
            error = self.query_one("#as-memory-error", Static)
            error.update(message)
            error.set_class(not message, "-empty")
        except Exception:
            pass

    def _add_memory(self) -> None:
        text_input = self.query_one("#as-memory-add-text", Input)
        text = text_input.value.strip()
        if not text:
            return
        try:
            memory.add(text)
        except Exception as exc:
            self._set_memory_error(str(exc))
            return
        text_input.value = ""
        self._set_memory_error("")
        self._refresh_memory()

    def _forget_memory(self, n: int) -> None:
        try:
            memory.forget(n)
        except Exception as exc:
            self._set_memory_error(str(exc))
            return
        self._set_memory_error("")
        self._refresh_memory()

    def _start_edit_memory(self, n: int) -> None:
        self._editing_memory_line = n
        self._set_memory_error("")
        self._refresh_memory()

    def _save_memory_edit(self, n: int) -> None:
        try:
            edit_input = self.query_one(f"#as-memory-edit-input-{n}", Input)
            text = edit_input.value.strip()
            memory.edit(n, text)
        except Exception as exc:
            self._set_memory_error(str(exc))
            return
        self._editing_memory_line = None
        self._set_memory_error("")
        self._refresh_memory()

    def _cancel_edit_memory(self) -> None:
        self._editing_memory_line = None
        self._set_memory_error("")
        self._refresh_memory()

    def _clear_all_memory(self) -> None:
        from whyline.console.tui import ConfirmScreen

        def confirmed(yes: bool) -> None:
            if yes:
                try:
                    memory.clear()
                except Exception as exc:
                    self._set_memory_error(str(exc))
                    return
                self._set_memory_error("")
                self._refresh_memory()

        self.app.push_screen(
            ConfirmScreen("Clear all memory?", "Clear all"), confirmed
        )

    def _refresh_memory(self) -> None:
        self._memory = memory.show()
        container = self.query_one("#as-memory", Vertical)
        container.remove_children()
        for child in list(container.children):
            container._nodes._remove(child)
        if not self._memory:
            container.mount(
                Static("No memory.", id="as-memory-empty", markup=False)
            )
        else:
            for i, fact in enumerate(self._memory, 1):
                container.mount(self._make_memory_row(i, fact))

    @staticmethod
    def _load_tidy_proposal(conn) -> tidy.Tidy | None:
        proposal = tidy.load(conn, date.today())
        if proposal is not None:
            return proposal
        row = conn.execute(
            "SELECT key FROM kv WHERE key LIKE ? ORDER BY key DESC LIMIT 1",
            (f"{tidy.TIDY_PREFIX}%",),
        ).fetchone()
        if row is None:
            return None
        return tidy.load(conn, str(row["key"]).removeprefix(tidy.TIDY_PREFIX))

    def _note_line_rows(self) -> list:
        if not self._note_lines:
            return [Static("No notes.", id="as-notes-empty", markup=False)]
        return [
            Horizontal(
                Static(f"{i}.", classes="as-note-num", markup=False),
                Static(line, id=f"as-note-text-{i}", classes="as-note-text", markup=False),
                Button("Delete line", id=f"as-note-delete-{i}", classes="as-note-delete"),
                id=f"as-note-{i}",
                classes="as-note-row",
            )
            for i, line in enumerate(self._note_lines, 1)
        ]

    def _tidy_proposal_rows(self) -> list:
        proposal = self._tidy_proposal
        if proposal is None or not proposal.items:
            return []
        rows: list = [
            Static(
                f"Tidy proposal for {proposal.day}",
                id="as-tidy-proposal-header",
                markup=False,
            )
        ]
        for idx, item in enumerate(proposal.items):
            if item.status == "pending":
                if item.kind == "keep":
                    rows.append(
                        Horizontal(
                            Static(f"+ {item.text}", classes="as-tidy-text", markup=False),
                            Button("Keep", id=f"as-tidy-keep-{idx}", classes="as-tidy-btn"),
                            Button("Skip", id=f"as-tidy-skip-{idx}", classes="as-tidy-btn"),
                            id=f"as-tidy-item-{idx}",
                            classes="as-tidy-row",
                        )
                    )
                else:
                    rows.append(
                        Horizontal(
                            Static(f"- {item.text}", classes="as-tidy-text", markup=False),
                            Button("Drop", id=f"as-tidy-drop-{idx}", classes="as-tidy-btn"),
                            Button("Leave", id=f"as-tidy-leave-{idx}", classes="as-tidy-btn"),
                            id=f"as-tidy-item-{idx}",
                            classes="as-tidy-row",
                        )
                    )
            else:
                suffix = f" ({item.error})" if item.error else ""
                rows.append(
                    Static(
                        f"{item.status.capitalize()}: {item.text}{suffix}",
                        id=f"as-tidy-item-{idx}",
                        classes="as-tidy-done",
                        markup=False,
                    )
                )
        return rows

    def _set_notes_error(self, message: str) -> None:
        try:
            error = self.query_one("#as-notes-error", Static)
            error.update(message)
            error.set_class(not message, "-empty")
        except Exception:
            pass

    def _set_tidy_status(self, message: str) -> None:
        try:
            status = self.query_one("#as-notes-tidy-status", Static)
            status.update(message)
            status.set_class(not message, "-empty")
        except Exception:
            pass

    def _refresh_note_lines(self) -> None:
        container = self.query_one("#as-notes-lines", Vertical)
        container.remove_children()
        for child in list(container.children):
            container._nodes._remove(child)
        for row in self._note_line_rows():
            container.mount(row)

    def _refresh_tidy_proposal(self) -> None:
        container = self.query_one("#as-notes-proposal", Vertical)
        container.remove_children()
        for child in list(container.children):
            container._nodes._remove(child)
        for row in self._tidy_proposal_rows():
            container.mount(row)

    def _delete_note_line(self, n: int) -> None:
        day = self._selected_note_day
        if day is None:
            return
        self._set_notes_error("")

        def done(error: str, updated_days: list[date], lines: list[str]) -> None:
            try:
                if error:
                    self._set_notes_error(error)
                    return
                self._note_days = updated_days
                if day in updated_days:
                    self._selected_note_day = day
                    self._note_lines = lines
                else:
                    self._selected_note_day = updated_days[0] if updated_days else None
                    self._note_lines = (
                        notes.read(self._selected_note_day)
                        if self._selected_note_day
                        else []
                    )
                picker = self.query_one("#as-notes-day", Select)
                picker.set_options([(d.isoformat(), d.isoformat()) for d in self._note_days])
                picker.value = (
                    self._selected_note_day.isoformat()
                    if self._selected_note_day
                    else Select.BLANK
                )
                self._refresh_note_lines()
            except Exception:
                pass

        def thread() -> None:
            try:
                notes.remove_line(day, n)
                updated_days = notes.days()
                lines = notes.read(day) if day in updated_days else []
                err = ""
            except Exception as exc:
                updated_days = []
                lines = []
                err = str(exc) or exc.__class__.__name__
            try:
                self.app.call_from_thread(done, err, updated_days, lines)
            except Exception:
                pass

        self.run_worker(thread, thread=True, exclusive=False, exit_on_error=False)

    def _search_notes(self) -> None:
        query = self.query_one("#as-notes-search", Input).value.strip()
        result = self.query_one("#as-notes-search-results", Static)
        if not query:
            result.update("")
            result.set_class(True, "-empty")
            return
        conn = store.connect()
        try:
            hits = recall.search(conn, query)
        finally:
            conn.close()
        if not hits:
            result.update("No matches.")
        else:
            result.update("\n".join(f"[{h.source} {h.ref}] {h.text}" for h in hits))
        result.set_class(False, "-empty")

    def _tidy_now(self) -> None:
        self._set_notes_error("")
        self._set_tidy_status("Tidying...")

        def done(error: str, status: str, proposal: tidy.Tidy | None) -> None:
            try:
                if error:
                    self._set_tidy_status("")
                    self._set_notes_error(error)
                    return
                self._set_notes_error("")
                self._set_tidy_status(status)
                if proposal is not None:
                    self._tidy_proposal = proposal
                    self._refresh_tidy_proposal()
            except Exception:
                pass

        def thread() -> None:
            conn = None
            try:
                conn = store.connect()
                today = date.today()
                if not notes.read(today):
                    err, status, proposal = "", "Nothing to tidy today.", None
                else:
                    proposal = tidy.run_day(conn, today)
                    if proposal is None:
                        err, status = "", "Nothing to tidy today."
                    else:
                        err, status = "", f"Tidy proposal ready for {proposal.day}."
            except Exception as exc:
                err = str(exc) or exc.__class__.__name__
                status = ""
                proposal = None
            finally:
                if conn is not None:
                    conn.close()
            try:
                self.app.call_from_thread(done, err, status, proposal)
            except Exception:
                pass

        self.run_worker(thread, thread=True, exclusive=False, exit_on_error=False)

    def _apply_tidy_action(self, action: str, idx: int) -> None:
        proposal = self._tidy_proposal
        if proposal is None:
            return
        conn = store.connect()
        try:
            code = confirm.issue(
                conn,
                scope=tidy.CONFIRM_SCOPE,
                subject=f"{proposal.day}:{idx}",
                actor="0",
                ttl_minutes=tidy.CONFIRM_TTL_MINUTES,
            )
            ok, updated, _codes = tidy.apply_tap(
                conn,
                action=action,
                day=proposal.day,
                index=idx,
                code=code,
                chat_id=0,
            )
        except Exception as exc:
            self._set_notes_error(str(exc) or exc.__class__.__name__)
            return
        finally:
            conn.close()
        if ok and updated is not None:
            self._set_notes_error("")
            self._tidy_proposal = updated
            self._refresh_tidy_proposal()
            self._refresh_memory()

    def _make_trigger_row(self, item: triggers.Trigger) -> Horizontal:
        src = f"gate:{item.gate}" if item.source == "gate" else item.source
        state = "on" if item.enabled else "off"
        last = item.last_fired or "never"
        summary = (
            f"{item.name}  [{state}]  {src} -> {item.action}  "
            f"last={last}  today={item.fired_today}  dropped={item.dropped}"
        )
        return Horizontal(
            Static(summary, markup=False, classes="as-trigger-text"),
            Button(
                "Fire now",
                id=f"as-trigger-fire-{item.name}",
                classes="as-trigger-btn",
            ),
            Button(
                "Off" if item.enabled else "On",
                id=f"as-trigger-toggle-{item.name}",
                classes="as-trigger-btn",
            ),
            Button(
                "Remove",
                id=f"as-trigger-remove-{item.name}",
                classes="as-trigger-btn",
            ),
            id=f"as-trigger-row-{item.name}",
            classes="as-trigger-row",
        )

    def _trigger_rows(self) -> list:
        if not self._triggers:
            return [Static("No triggers.", id="as-triggers-empty", markup=False)]
        return [self._make_trigger_row(item) for item in self._triggers]

    def _set_trigger_error(self, message: str) -> None:
        widget = self.query_one("#as-trigger-error", Static)
        widget.update(message)
        widget.set_class(not message, "-empty")

    def _set_trigger_status(self, message: str) -> None:
        widget = self.query_one("#as-trigger-status", Static)
        widget.update(message)
        widget.set_class(not message, "-empty")

    @staticmethod
    def _split_kv_text(raw: str) -> list[str]:
        text = raw.strip()
        if not text:
            return []
        parts: list[str] = []
        for line in text.splitlines():
            for chunk in line.split(","):
                piece = chunk.strip()
                if not piece:
                    continue
                if "=" in piece or not parts:
                    parts.append(piece)
                else:
                    parts[-1] = f"{parts[-1]}, {piece}"
        return parts

    def _refresh_triggers(self) -> None:
        conn = store.connect()
        try:
            self._triggers = triggers.list_all(conn)
        finally:
            conn.close()
        container = self.query_one("#as-triggers", Vertical)
        container.remove_children()
        for child in list(container.children):
            container._nodes._remove(child)
        for row in self._trigger_rows():
            container.mount(row)

    def _add_trigger(self) -> None:
        from whyline.ideas import cli as ideas_cli

        name = self.query_one("#as-trigger-name", Input).value.strip()
        source = str(self.query_one("#as-trigger-source", Select).value)
        action = str(self.query_one("#as-trigger-action", Select).value)
        gate_val = self.query_one("#as-trigger-gate", Select).value
        gate_name = "" if gate_val is Select.BLANK else str(gate_val)
        gate_args_raw = self.query_one("#as-trigger-gate-args", Input).value
        action_args_raw = self.query_one("#as-trigger-action-args", Input).value
        every_raw = self.query_one("#as-trigger-every", Input).value.strip()

        try:
            action_args = ideas_cli.parse_kv_pairs(self._split_kv_text(action_args_raw))
            gate_args = ideas_cli.parse_kv_pairs(self._split_kv_text(gate_args_raw))
        except ValueError as exc:
            self._set_trigger_error(str(exc))
            return

        try:
            every = int(every_raw) if every_raw else 15
        except ValueError:
            self._set_trigger_error("Every (min) must be a whole number.")
            return

        conn = store.connect()
        try:
            chats = telegram_in.allowed_chats(conn)
            if not chats:
                self._set_trigger_error("No allowed Telegram chat configured.")
                return
            saved = triggers.save(
                conn,
                name=name,
                source=source,
                action=action,
                args=action_args,
                chat_id=chats[0],
                gate=gate_name if source == "gate" else "",
                gate_args=gate_args if source == "gate" else {},
                every_minutes=every,
            )
        except triggers.TriggerError as exc:
            self._set_trigger_error(str(exc))
            return
        finally:
            conn.close()

        self.query_one("#as-trigger-name", Input).value = ""
        self.query_one("#as-trigger-action-args", Input).value = ""
        self.query_one("#as-trigger-gate-args", Input).value = ""
        self._set_trigger_error("")
        self._set_trigger_status(f"Saved trigger {saved.name}.")
        self._refresh_triggers()

    def _fire_trigger(self, name: str) -> None:
        conn = store.connect()
        try:
            fired = triggers.fire(conn, name, by="console")
        finally:
            conn.close()
        if fired.unknown or fired.state == "refused":
            self._set_trigger_error(fired.detail)
            self._set_trigger_status("")
        else:
            self._set_trigger_error("")
            self._set_trigger_status(f"{fired.state}: {fired.detail}")
        self._refresh_triggers()

    def _toggle_trigger(self, name: str) -> None:
        current = next((item for item in self._triggers if item.name == name), None)
        if current is None:
            return
        conn = store.connect()
        try:
            updated = triggers.set_enabled(conn, name, not current.enabled)
        except LookupError as exc:
            self._set_trigger_error(str(exc))
            return
        finally:
            conn.close()
        self._set_trigger_error("")
        self._set_trigger_status(
            f"{updated.name}: {'on' if updated.enabled else 'off'}"
        )
        self._refresh_triggers()

    def _remove_trigger(self, name: str) -> None:
        conn = store.connect()
        try:
            removed = triggers.remove(conn, name)
        finally:
            conn.close()
        if not removed:
            self._set_trigger_error(f"no trigger {name}")
            return
        self._set_trigger_error("")
        self._set_trigger_status(f"Removed {name}.")
        self._refresh_triggers()

    def _toggle_trigger_endpoint(self) -> None:
        from whyline.ideas import cli as ideas_cli

        port_input = self.query_one("#as-trigger-port", Input)
        toggle_btn = self.query_one("#as-trigger-endpoint-toggle", Button)
        conn = store.connect()
        try:
            if self._trigger_port is not None:
                ideas_cli.trigger_endpoint_set(conn, None)
                self._trigger_port = None
                toggle_btn.label = "Turn on"
                self._set_trigger_error("")
                self._set_trigger_status("Endpoint turned off.")
            else:
                try:
                    saved = ideas_cli.trigger_endpoint_set(conn, port_input.value.strip())
                except ValueError as exc:
                    self._set_trigger_error(str(exc))
                    return
                self._trigger_port = saved
                toggle_btn.label = "Turn off"
                self._set_trigger_error("")
                self._set_trigger_status(f"Endpoint on 127.0.0.1:{saved}.")
        finally:
            conn.close()

    def _show_trigger_token(self) -> None:
        from whyline.ideas import cli as ideas_cli

        try:
            tok = ideas_cli.trigger_endpoint_show_token()
        except credentials.Locked as exc:
            self._set_trigger_error(str(exc))
            return
        if tok is None:
            self._set_trigger_error("")
            self._set_trigger_status(
                "Token already exists (shown once). Click New token to replace it."
            )
            return
        curl = ideas_cli.trigger_curl_example(self._trigger_port, tok)
        self._set_trigger_error("")
        self._set_trigger_status(f"Token (shown once): {tok}\n{curl}")

    def _rotate_trigger_token(self) -> None:
        from whyline.ideas import cli as ideas_cli

        try:
            tok = ideas_cli.trigger_endpoint_rotate_token()
        except credentials.Locked as exc:
            self._set_trigger_error(str(exc))
            return
        curl = ideas_cli.trigger_curl_example(self._trigger_port, tok)
        self._set_trigger_error("")
        self._set_trigger_status(f"New token (shown once): {tok}\n{curl}")

    def _save(self) -> None:
        changed = []
        for name in actions.REGISTRY:
            enabled = self.query_one(f"#as-enabled-{name}", Checkbox).value
            approval = self.query_one(f"#as-approval-{name}", Select).value
            current = {"enabled": bool(enabled), "approval": str(approval)}
            if current != self._initial[name]:
                changed.append((name, current))

        reactions = bool(self.query_one("#as-feedback-reactions", Checkbox).value)
        delay_text = self.query_one("#as-feedback-delay", Input).value.strip()
        try:
            delay = int(delay_text)
        except ValueError:
            delay = -1
        if not 0 <= delay <= 60:
            self._set_error("Working on it delay must be a whole number from 0 to 60")
            return

        tidy_at_text = self.query_one("#as-notes-tidy-at", Input).value.strip()
        keep_text = self.query_one("#as-notes-keep", Input).value.strip()
        try:
            keep_val = int(keep_text)
        except ValueError:
            msg = "keep period must be a whole number (0 or greater)"
            self._set_notes_error(msg)
            self._set_error(msg)
            return

        conn = store.connect()
        try:
            if tidy_at_text != self._tidy_at:
                saved_at = tidy.set_tidy_at(conn, tidy_at_text)
                self._tidy_at = saved_at or "off"
            if keep_val != self._notes_keep:
                notes.set_keep_days(conn, keep_val)
                self._notes_keep = keep_val
            if reactions != self._reactions:
                feedback.set_enabled(conn, reactions)
                self._reactions = reactions
            if delay != self._working_delay:
                feedback.set_working_delay(conn, delay)
                self._working_delay = delay
            facts = str(self.query_one("#as-router-facts", Select).value)
            if facts != self._facts:
                router.set_facts(conn, facts)
                self._facts = facts
            auto = bool(self.query_one("#as-router-auto", Checkbox).value)
            if auto != self._auto_research:
                router.set_auto_research(conn, auto)
                self._auto_research = auto
            for kind in waiting.KINDS:
                on = bool(self.query_one(f"#as-waiting-{kind}", Checkbox).value)
                if on != self._waiting[kind]:
                    waiting.set_enabled(conn, kind, on)
                    self._waiting[kind] = on
            for name, current in changed:
                actions.set_policy(
                    conn,
                    name,
                    enabled=current["enabled"],
                    approval=current["approval"],
                )
                self._initial[name] = current
        except Exception as error:
            msg = str(error) or error.__class__.__name__
            self._set_notes_error(msg)
            self._set_error(msg)
            return
        finally:
            conn.close()
        self.dismiss(True)
