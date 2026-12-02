"""The Queue screen: tick plans, set what follows each, order them and Start.

Every change goes through the ``whyline.queue.edit`` function the matching
``whyline queue`` command calls and is saved at once with ``state.save``; Start
calls ``whyline.queue.cli.start_queue``, the function ``whyline queue start``
calls."""

from __future__ import annotations

from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Label, Select, Static

from whyline.queue import cli as queue_cli
from whyline.queue import edit, state
from whyline.queue.state import Queue, QueueError

ASK_PUBLISH = "Ask me before publishing"
AUTO_PUBLISH = "Publish by itself"
LAST_NOTE = "The last plan always releases"
_AFTER_OPTIONS = [("Release", "release"), ("Carry on", "carry-on")]
_BUMP_OPTIONS = [("patch", "patch"), ("minor", "minor")]
_PUBLISH_OPTIONS = [(ASK_PUBLISH, "ask"), (AUTO_PUBLISH, "auto")]


def _title(info) -> str:
    try:
        for line in info.path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                return line[2:].strip() or info.name
    except (OSError, UnicodeDecodeError):
        pass
    return info.name


class QueueScreen(ModalScreen):
    """Pick the plans to run in a row, in order, and start the queue."""

    BINDINGS = [("escape", "close", "Close")]

    DEFAULT_CSS = """
    QueueScreen { align: center middle; }
    QueueScreen > Vertical {
        width: 100; max-width: 100%; height: 100%; max-height: 100%;
        padding: 0 1; border: thick $accent; background: $surface;
    }
    QueueScreen #qs-publish-row { height: 3; }
    QueueScreen #qs-publish-row Label { padding: 1 1 0 0; }
    QueueScreen #qs-publish { width: 34; }
    QueueScreen #qs-rows { height: 1fr; }
    QueueScreen .qs-row { height: auto; border-bottom: solid $panel; }
    QueueScreen .qs-line1 { height: 3; }
    QueueScreen .qs-line2 { height: 3; }
    QueueScreen .qs-tick { width: 6; min-width: 6; }
    QueueScreen .qs-title { width: 1fr; padding: 1 1 0 0; }
    QueueScreen .qs-after { width: 18; }
    QueueScreen .qs-bump { width: 14; }
    QueueScreen .qs-ask { width: 12; min-width: 12; }
    QueueScreen .qs-move { width: 8; min-width: 8; }
    QueueScreen .qs-note { height: auto; color: $warning; }
    QueueScreen #qs-warn-box { height: auto; max-height: 4; }
    QueueScreen #qs-warnings, QueueScreen #qs-count, QueueScreen #qs-message,
    QueueScreen #qs-result, QueueScreen #qs-question { height: auto; }
    QueueScreen #qs-message { color: $error; }
    QueueScreen #qs-buttons, QueueScreen #qs-confirm-buttons { height: 3; }
    QueueScreen #qs-confirm { height: auto; display: none; }
    """

    def __init__(self, root: Path | str, start=None) -> None:
        super().__init__()
        self.root = Path(root)
        self._qs_start = start or queue_cli.start_queue
        self._infos = {info.name: info for info in edit.candidates(self.root)}
        self._qs_order = edit.suggest_order(self.root, list(self._infos.values()))
        self._qs_index = {name: n for n, name in enumerate(self._qs_order)}
        self._paths = {name: queue_cli._plan_path(self.root, info)
                       for name, info in self._infos.items()}
        self._ask_pref: dict[str, bool] = {}
        self._noted: set[str] = set()
        self._confirming = False
        self._qs_started = False
        self._load_error = ""
        try:
            self._queue = queue_cli._load_for_edit(self.root) or Queue()
        except QueueError as exc:
            self._queue = Queue()
            self._load_error = str(exc)
        for item in self._queue.items:
            for name, path in self._paths.items():
                if item.plan == path:
                    self._ask_pref[name] = item.ask
        # A queued plan shows in the queue's order, ahead of the unticked ones.
        queued = [n for item in self._queue.items for n, p in self._paths.items() if p == item.plan]
        self._qs_order = queued + [n for n in self._qs_order if n not in queued]

    # --- layout ---------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Queue: plans to run in a row")
            with Horizontal(id="qs-publish-row"):
                yield Label("Publishing")
                yield Select(_PUBLISH_OPTIONS, value=self._queue.publish
                             if self._queue.publish in edit.PUBLISHES else "ask",
                             allow_blank=False, id="qs-publish")
            with VerticalScroll(id="qs-rows"):
                if not self._qs_order:
                    yield Static("No plans with tasks left.", markup=False)
                for name in self._qs_order:
                    yield self._compose_row(name)
            with VerticalScroll(id="qs-warn-box"):
                yield Static("", id="qs-warnings", markup=False)
            yield Static("", id="qs-count", markup=False)
            yield Static(self._load_error, id="qs-message", markup=False)
            yield Static("", id="qs-result", markup=False)
            with Vertical(id="qs-confirm"):
                yield Static("", id="qs-question", markup=False)
                with Horizontal(id="qs-confirm-buttons"):
                    yield Button("Start", id="qs-confirm-start", variant="warning")
                    yield Button("Ask me before each instead", id="qs-confirm-ask")
            with Horizontal(id="qs-buttons"):
                yield Button("Start", id="qs-start", variant="success")
                yield Button("Close", id="qs-close")

    def _compose_row(self, name: str) -> Vertical:
        i = self._qs_index[name]
        info = self._infos[name]
        row = Vertical(
            Horizontal(
                Checkbox("", id=f"qs-tick-{i}", classes="qs-tick"),
                Static(f"{_title(info)}  {info.done} of {info.total} tasks",
                       classes="qs-title", markup=False),
                classes="qs-line1",
            ),
            Horizontal(
                Select(_AFTER_OPTIONS, value="release", allow_blank=False,
                       id=f"qs-after-{i}", classes="qs-after"),
                Select(_BUMP_OPTIONS, value="patch", allow_blank=False,
                       id=f"qs-bump-{i}", classes="qs-bump"),
                Checkbox("Ask me", id=f"qs-ask-{i}", classes="qs-ask"),
                Button("Up", id=f"qs-up-{i}", classes="qs-move"),
                Button("Down", id=f"qs-down-{i}", classes="qs-move"),
                classes="qs-line2",
            ),
            Static(LAST_NOTE, id=f"qs-note-{i}", classes="qs-note", markup=False),
            id=f"qs-row-{i}", classes="qs-row",
        )
        return row

    def on_mount(self) -> None:
        self._qs_sync()

    # --- state -> widgets -----------------------------------------------------------

    def _qs_item(self, name: str):
        path = self._paths[name]
        for item in self._queue.items:
            if item.plan == path:
                return item
        return None

    def _last_ticked(self) -> str | None:
        last = None
        for item in self._queue.items:
            if item.state not in ("done", "skipped"):
                for name, path in self._paths.items():
                    if path == item.plan:
                        last = name
        return last

    def _qs_put(self, widget, value) -> None:
        if widget.value != value:
            widget.value = value

    def _qs_sync(self) -> None:
        asking = self._queue.publish == "ask"
        last = self._last_ticked()
        for name in self._qs_order:
            i = self._qs_index[name]
            item = self._qs_item(name)
            self._qs_put(self.query_one(f"#qs-tick-{i}", Checkbox), item is not None)
            after = self.query_one(f"#qs-after-{i}", Select)
            bump = self.query_one(f"#qs-bump-{i}", Select)
            ask = self.query_one(f"#qs-ask-{i}", Checkbox)
            if item is not None:
                self._qs_put(after, item.after)
                self._qs_put(bump, item.bump)
                self._ask_pref[name] = item.ask
            shown_after = after.value
            bump.display = shown_after == "release"
            self._qs_put(ask, True if asking else self._ask_pref.get(name, False))
            ask.disabled = asking
            self.query_one(f"#qs-note-{i}", Static).display = name in self._noted and name == last
            self.query_one(f"#qs-up-{i}", Button).disabled = name == self._qs_order[0]
            self.query_one(f"#qs-down-{i}", Button).disabled = name == self._qs_order[-1]
        self._noted &= {last} if last else set()
        self._sync_footer()

    def _sync_footer(self) -> None:
        lines: list[str] = []
        try:
            from whyline.release import config as release_config

            cfg = release_config.load(self.root)
            lines = edit.warnings(self.root, self._queue, release_cfg=cfg,
                                  security_settings=cfg.security)
        except Exception as exc:  # the warnings are advice; never block the screen
            lines = [f"The warnings could not be worked out: {exc}"]
        self.query_one("#qs-warnings", Static).update("\n".join(lines))
        self.query_one("#qs-warn-box").display = bool(lines)
        plans = sum(1 for item in self._queue.items if item.state not in ("done", "skipped"))
        self.query_one("#qs-count", Static).update(
            f"{plans} plans, {edit.releases(self._queue)} releases")

    def _qs_message(self, text: str) -> None:
        self.query_one("#qs-message", Static).update(text)

    # --- saving ---------------------------------------------------------------------

    def _qs_apply(self, make) -> bool:
        """Run one edit on the queue, save it, and show a refusal's reason."""
        try:
            new = make(self._queue)
            state.save(self.root, new)
        except QueueError as exc:
            self._qs_message(str(exc))
            self._qs_sync()
            return False
        self._queue = new
        self._qs_message(new.notice)
        return True

    def _qs_arrange(self, queue: Queue) -> Queue:
        """Move the ticked plans so the queue follows the order on screen."""
        wanted = [self._paths[n] for n in self._qs_order if self._paths[n] in
                  {item.plan for item in queue.items}]
        extra = [item.plan for item in queue.items if item.plan not in wanted]
        target = extra + wanted
        for position, plan in enumerate(target):
            if queue.items[position].plan != plan:
                queue = edit.move(queue, plan, position)
        return queue

    def _name_of(self, widget_id: str) -> str:
        return self._order_by_index()[int(widget_id.rsplit("-", 1)[1])]

    def _order_by_index(self) -> dict[int, str]:
        return {i: name for name, i in self._qs_index.items()}

    # --- events ---------------------------------------------------------------------

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        widget_id = event.checkbox.id or ""
        if widget_id.startswith("qs-tick-"):
            name = self._name_of(widget_id)
            if event.value == (self._qs_item(name) is not None):
                return
            if event.value:
                after = self.query_one(f"#qs-after-{self._qs_index[name]}", Select).value
                bump = self.query_one(f"#qs-bump-{self._qs_index[name]}", Select).value
                ask = self._ask_pref.get(name, False)
                if self._qs_apply(lambda q: self._qs_arrange(edit.add(
                        q, self._paths[name], after=after, bump=bump, ask=ask))):
                    if self._qs_item(name).after != after:
                        self._noted.add(name)
            else:
                self._qs_apply(lambda q: edit.remove(q, self._paths[name]))
            self._qs_sync()
        elif widget_id.startswith("qs-ask-"):
            name = self._name_of(widget_id)
            if self._queue.publish == "ask":
                return
            self._ask_pref[name] = event.value
            item = self._qs_item(name)
            if item is not None and item.ask != event.value:
                self._qs_apply(lambda q: edit.set_item(q, self._paths[name], ask=event.value))
            self._qs_sync()

    def on_select_changed(self, event: Select.Changed) -> None:
        widget_id = event.select.id or ""
        value = event.value
        if widget_id == "qs-publish":
            if value != self._queue.publish:
                self._qs_apply(lambda q: edit.set_publish(q, value))
            self._qs_sync()
            return
        if not widget_id.startswith(("qs-after-", "qs-bump-")):
            return
        name = self._name_of(widget_id)
        item = self._qs_item(name)
        if item is None:
            self._qs_sync()
            return
        if widget_id.startswith("qs-after-"):
            if item.after != value:
                if self._qs_apply(lambda q: edit.set_item(q, self._paths[name], after=value)):
                    if self._qs_item(name).after != value:
                        self._noted.add(name)
                    else:
                        self._noted.discard(name)
        elif item.bump != value:
            self._qs_apply(lambda q: edit.set_item(q, self._paths[name], bump=value))
        self._qs_sync()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id.startswith(("qs-up-", "qs-down-")):
            event.stop()
            self._qs_move(self._name_of(button_id), -1 if button_id.startswith("qs-up-") else 1)
        elif button_id == "qs-start":
            event.stop()
            self._press_start()
        elif button_id == "qs-confirm-start":
            event.stop()
            self._qs_confirm(False)
            self._run_start("auto")
        elif button_id == "qs-confirm-ask":
            event.stop()
            self._qs_confirm(False)
            if self._qs_apply(lambda q: edit.set_publish(q, "ask")):
                self._qs_put(self.query_one("#qs-publish", Select), "ask")
            self._qs_sync()
        elif button_id == "qs-close":
            event.stop()
            self.dismiss()

    def action_close(self) -> None:
        self.dismiss()

    def _qs_move(self, name: str, step: int) -> None:
        at = self._qs_order.index(name)
        to = at + step
        if not 0 <= to < len(self._qs_order):
            return
        order = list(self._qs_order)
        order[at], order[to] = order[to], order[at]
        old = self._qs_order
        self._qs_order = order
        if not self._qs_apply(self._qs_arrange):
            self._qs_order = old
            return
        other = order[at]
        rows = self.query_one("#qs-rows")
        mine = self.query_one(f"#qs-row-{self._qs_index[name]}")
        theirs = self.query_one(f"#qs-row-{self._qs_index[other]}")
        if step < 0:
            rows.move_child(mine, before=theirs)
        else:
            rows.move_child(mine, after=theirs)
        self._qs_sync()

    def _qs_confirm(self, show: bool) -> None:
        self._confirming = show
        self.query_one("#qs-confirm").display = show
        self.query_one("#qs-buttons").display = not show

    def _press_start(self) -> None:
        if self._qs_started:
            return
        self._qs_message("")
        self.query_one("#qs-result", Static).update("")
        if self._queue.publish == "auto" and self._queue.items:
            count = edit.releases(self._queue)
            self.query_one("#qs-question", Static).update(
                f"This queue will publish {count} releases without asking. "
                "Each one can't be undone.")
            self._qs_confirm(True)
            self.query_one("#qs-confirm-start", Button).focus()
            return
        self._run_start(None)

    def _run_start(self, publish: str | None) -> None:
        lines: list[str] = []

        def work() -> None:
            try:
                self._qs_start(self.root, publish=publish, yes=publish == "auto", say=lines.append)
            except QueueError as exc:
                self.app.call_from_thread(self._qs_finish, str(exc), False)
                return
            self.app.call_from_thread(self._qs_finish, "\n".join(lines), True)

        self.run_worker(work, thread=True, exclusive=True, group="qs-start")

    def _qs_finish(self, text: str, ok: bool) -> None:
        if ok:
            self._qs_started = True
            self.query_one("#qs-start", Button).disabled = True
        self.query_one("#qs-result" if ok else "#qs-message", Static).update(text)
