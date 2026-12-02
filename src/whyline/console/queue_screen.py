"""The Queue screen: tick plans, set what follows each, order them and Start.

Every change goes through the ``whyline.queue.edit`` function the matching
``whyline queue`` command calls and is saved at once with ``state.save``; Start
calls ``whyline.queue.cli.start_queue``, the function ``whyline queue start``
calls."""

from __future__ import annotations

import time
from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Label, Select, Static

from whyline.queue import cli as queue_cli
from whyline.queue import edit, goahead, runner, state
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

_STEP_TITLES = {
    "bring-in-main": "Bring in main", "ready": "Check ready", "version": "Set the version",
    "notes": "Write release notes", "commit": "Commit the release", "checks": "Run checks",
    "push": "Push", "ci": "Wait for CI", "tag": "Tag", "github_release": "Create the GitHub release",
    "verify": "Verify the release", "after": "Run after steps",
}
_TARGETS = ("github", "pypi", "npm", "docker", "homebrew")
_RELEASE_STAGES = ("go-ahead", "release", "install-check")
REFRESH_SECONDS = 2.0
RESTART_GRACE = 15.0


def _stem(plan: str) -> str:
    return queue_cli._stem(plan)


def _live_default(root):
    from whyline.console import relay_ops

    return relay_ops.live_status(Path(root))


def _release_default(root):
    from whyline.release import state as release_state

    return release_state.load(Path(root))


def release_step_title(saved, fallback: str = "") -> str:
    """The release step now under way, in words."""
    if saved is not None:
        pending = [s for s in saved.step_ids if s not in saved.done]
        if pending:
            return _STEP_TITLES.get(pending[0], pending[0].replace("_", " ").capitalize())
    return fallback or "starting"


def state_words(item, live=None, saved_release=None) -> str:
    """One item's state as the Queue screen words it."""
    if item.state == "running":
        if live is not None and getattr(live, "task", ""):
            return f"running · {live.task}, {live.done} of {live.total} tasks"
        return "running"
    if item.state == "releasing":
        return f"releasing · {release_step_title(saved_release, item.stage)}"
    if item.state == "waiting-for-you":
        return "waiting for you"
    if item.state == "done":
        return f"done · v{item.version}" if item.version and item.after == "release" \
            else "done · carried on"
    return item.state  # waiting, held, skipped


def title_suffix(root: Path | str) -> str:
    """What the console title adds while a queue is active; empty otherwise."""
    try:
        queue = state.load(Path(root))
    except Exception:  # noqa: BLE001 - the title is never worth an error
        return ""
    if queue is None or not state.active(queue):
        return ""
    item = state.current(queue)
    if item is not None and item.state == "held":
        return "queue held"
    if item is not None and item.state == "waiting-for-you":
        return "queue waiting for you"
    finished = sum(1 for i in queue.items if i.state in ("done", "skipped"))
    return f"queue {min(finished + 1, len(queue.items))} of {len(queue.items)}"


def _target_names(root: Path) -> str:
    try:
        from whyline.release import config as release_config

        cfg = release_config.load(root)
        names = [n for n in _TARGETS if getattr(cfg.targets, n, False)]
        names += [str(getattr(c, "name", c)) for c in getattr(cfg.targets, "custom", ())]
        return ", ".join(names) or "GitHub"
    except Exception:  # noqa: BLE001 - say something rather than nothing
        return "the configured targets"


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
    QueueScreen .qs-remove { width: 10; min-width: 10; }
    QueueScreen #qs-run { height: auto; display: none; }
    QueueScreen #qs-run-items { height: auto; display: none; }
    QueueScreen .qs-run-item { height: auto; border-bottom: solid $panel; padding: 0 1; }
    QueueScreen #qs-run-note, QueueScreen #qs-run-question { height: auto; }
    QueueScreen #qs-run-buttons, QueueScreen #qs-run-confirm-buttons,
    QueueScreen #qs-add-box { height: auto; }
    QueueScreen #qs-run-confirm, QueueScreen #qs-add-box { height: auto; display: none; }
    """

    def __init__(self, root: Path | str, start=None, *, live=None, release=None,
                 alive=None, clock=None) -> None:
        super().__init__()
        self.root = Path(root)
        self._qs_start = start or queue_cli.start_queue
        self._live = live or _live_default
        self._release = release or _release_default
        self._alive = alive or state.running
        self._clock = clock or time.monotonic
        self._run_mode = False
        self._run_sig: object = None
        self._restarted_at: float | None = None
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
                yield Vertical(id="qs-run-items")
                if not self._qs_order:
                    yield Static("No plans with tasks left.", markup=False)
                for name in self._qs_order:
                    yield self._compose_row(name)
            with Vertical(id="qs-run"):
                yield Static("", id="qs-run-note", markup=False)
                with Vertical(id="qs-run-confirm"):
                    yield Static("", id="qs-run-question", markup=False)
                    with Horizontal(id="qs-run-confirm-buttons"):
                        yield Button("Yes, publish", id="qs-run-yes", variant="warning")
                        yield Button("Cancel", id="qs-run-cancel")
                with Vertical(id="qs-add-box"):
                    yield Static("Add a plan", markup=False)
                    yield Vertical(id="qs-add-list")
                with Horizontal(id="qs-run-buttons"):
                    pass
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

    def _plain_title(self, name: str) -> str:
        info = self._infos[name]
        return f"{_title(info)}  {info.done} of {info.total} tasks"

    def _compose_row(self, name: str) -> Vertical:
        i = self._qs_index[name]
        info = self._infos[name]
        row = Vertical(
            Horizontal(
                Checkbox("", id=f"qs-tick-{i}", classes="qs-tick"),
                Static(self._plain_title(name), id=f"qs-title-{i}",
                       classes="qs-title", markup=False),
                Button("Remove", id=f"qs-remove-{i}", classes="qs-remove"),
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
        self._qs_refresh()
        self.set_interval(REFRESH_SECONDS, self._qs_refresh)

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
        self._view_rows()

    def _sync_footer(self) -> None:
        if self._run_mode:
            return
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
            if self._run_mode:
                self._queue = state.load(self.root) or self._queue
            new = make(self._queue)
            state.save(self.root, new)
        except QueueError as exc:
            self._qs_message(str(exc))
            self._qs_sync()
            return False
        self._queue = new
        self._qs_message(getattr(new, "notice", ""))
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
        if "qs-run-btn" in event.button.classes:
            event.stop()
            self._run_action(event.button.name or "")
        elif "qs-addplan" in event.button.classes:
            event.stop()
            self._add_plan(event.button.name or "")
        elif button_id.startswith("qs-remove-"):
            event.stop()
            name = self._name_of(button_id)
            self._qs_apply(lambda q: edit.remove(q, self._paths[name]))
            self._qs_sync()
            self._qs_refresh()
        elif button_id == "qs-run-yes":
            event.stop()
            self._give_go_ahead()
        elif button_id == "qs-run-cancel":
            event.stop()
            self.query_one("#qs-run-confirm").display = False
        elif button_id.startswith(("qs-up-", "qs-down-")):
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
        if self._run_mode:
            # hidden rows (done, running, not queued) sit between the waiting ones
            while 0 <= to < len(self._qs_order):
                item = self._qs_item(self._qs_order[to])
                if item is not None and item.state == "waiting":
                    break
                to += step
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

    def _run_start(self, publish: str | None, yes: bool | None = None) -> None:
        lines: list[str] = []
        yes = publish == "auto" if yes is None else yes

        def work() -> None:
            try:
                self._qs_start(self.root, publish=publish, yes=yes, say=lines.append)
            except QueueError as exc:
                self.app.call_from_thread(self._qs_finish, str(exc), False)
                return
            self.app.call_from_thread(self._qs_finish, "\n".join(lines), True)

        self.run_worker(work, thread=True, exclusive=True, group="qs-start")

    def _qs_finish(self, text: str, ok: bool) -> None:
        if ok:
            self._qs_started = True
            self._restarted_at = self._clock()
            self.query_one("#qs-start", Button).disabled = True
        self.query_one("#qs-result" if ok else "#qs-message", Static).update(text)

    # --- while it runs --------------------------------------------------------------

    def _view_rows(self) -> None:
        """The setup rows as they look now: all of them, or only the waiting plans'."""
        waiting: list[str] = []
        for name in self._qs_order:
            i = self._qs_index[name]
            item = self._qs_item(name)
            row = self.query_one(f"#qs-row-{i}")
            remove = self.query_one(f"#qs-remove-{i}", Button)
            title = self.query_one(f"#qs-title-{i}", Static)
            tick = self.query_one(f"#qs-tick-{i}", Checkbox)
            line2 = self.query_one(f"#qs-row-{i} .qs-line2")
            if not self._run_mode:
                row.display = tick.display = line2.display = True
                remove.display = False
                title.update(self._plain_title(name))
                continue
            shows = item is not None and item.state == "waiting"
            row.display = shows
            tick.display = False
            line2.display = remove.display = shows
            if shows:
                waiting.append(name)
                title.update(f"{_title(self._infos[name])}  waiting")
            else:
                self.query_one(f"#qs-note-{i}", Static).display = False
        for n, name in enumerate(waiting):
            i = self._qs_index[name]
            self.query_one(f"#qs-up-{i}", Button).disabled = n == 0
            self.query_one(f"#qs-down-{i}", Button).disabled = n == len(waiting) - 1

    def _runner_alive(self) -> bool:
        if self._alive(self.root):
            self._restarted_at = None
            return True
        return self._restarted_at is not None \
            and self._clock() - self._restarted_at < RESTART_GRACE

    def _safe(self, fn):
        try:
            return fn(self.root)
        except Exception:  # noqa: BLE001 - a read that fails just shows less
            return None

    def _qs_refresh(self) -> None:
        """Every 2 seconds: the queue file, the relay's live status, the release state."""
        try:
            queue = state.load(self.root)
        except QueueError as exc:
            self._qs_message(str(exc))
            return
        if queue is None or not state.active(queue):
            if self._run_mode:
                self._leave_run_mode()
            return
        entering = not self._run_mode
        self._run_mode = True
        self._queue = queue
        if entering:
            for selector in ("#qs-publish-row", "#qs-warn-box", "#qs-count",
                             "#qs-buttons", "#qs-confirm"):
                self.query_one(selector).display = False
            self.query_one("#qs-run").display = True
            self.query_one("#qs-run-items").display = True
        current = state.current(queue)
        live = saved = None
        if current is not None and current.state == "running":
            live = self._safe(self._live)
        if current is not None and current.state == "releasing":
            saved = self._safe(self._release)
        shown = [(item, state_words(item, live if item is current else None,
                                    saved if item is current else None))
                 for item in queue.items]
        alive = self._runner_alive()
        held = current is not None and current.state == "held"
        ask = goahead.saved_ask(queue) if current is not None \
            and current.state == "waiting-for-you" else None
        if held:
            note = current.hold_reason
        elif not alive:
            note = "The queue isn't running"
        elif ask is not None:
            note = ask.text
        elif queue.hold_after_current:
            note = "The queue will hold after this plan."
        else:
            note = ""
        if not alive and not held:
            buttons = [("Start it again", "restart"), ("Stop queue", "stop")]
        elif held:
            buttons = [("Resume queue", "resume"), ("Skip this plan", "skip"),
                       ("Stop queue", "stop"), ("Open", "open")]
        elif ask is not None:
            buttons = [("Publish", "publish"), ("Hold", "decline")]
        else:
            buttons = [("Hold after this plan", "hold-after"), ("Stop queue", "stop")]
        buttons.append(("Add a plan", "add"))
        disabled = {"hold-after"} if queue.hold_after_current else set()
        sig = (tuple((item.plan, words) for item, words in shown), note,
               tuple(buttons), frozenset(disabled))
        if entering or sig != self._run_sig:
            self._run_sig = sig
            self._draw_run(shown, note, buttons, disabled)
            self._qs_sync()

    def _draw_run(self, shown, note, buttons, disabled) -> None:
        self.query_one("#qs-run-note", Static).update(note)
        items = self.query_one("#qs-run-items")
        items.remove_children()
        items.mount(*[Static(f"{_stem(item.plan)}  {words}", classes="qs-run-item",
                             markup=False)
                      for item, words in shown if item.state != "waiting"])
        bar = self.query_one("#qs-run-buttons")
        bar.remove_children()
        bar.mount(*[Button(label, name=name, classes="qs-run-btn", disabled=name in disabled)
                    for label, name in buttons])

    def _leave_run_mode(self) -> None:
        self._run_mode = False
        self._run_sig = None
        self._queue = Queue()
        self._qs_started = False
        self.query_one("#qs-start", Button).disabled = False
        self.query_one("#qs-run").display = False
        self.query_one("#qs-run-items").display = False
        self.query_one("#qs-run-items").remove_children()
        for selector in ("#qs-publish-row", "#qs-count", "#qs-buttons"):
            self.query_one(selector).display = True
        self._qs_sync()

    def _run_action(self, name: str) -> None:
        self.query_one("#qs-run-confirm").display = False
        self.query_one("#qs-add-box").display = False
        calls = {
            "hold-after": lambda: runner.hold(self.root, after_current=True),
            "resume": lambda: runner.resume(self.root),
            "skip": lambda: runner.skip(self.root),
            "stop": lambda: runner.stop(self.root),
            "decline": lambda: goahead.decline(self.root),
        }
        if name == "publish":
            self._ask_publish()
        elif name == "restart":
            self._qs_message("")
            self._run_start(None, yes=True)
        elif name == "open":
            item = state.current(self._queue)
            self.dismiss("release" if item is not None and item.stage in _RELEASE_STAGES
                         else "relay")
        elif name == "add":
            self._show_add_box()
        elif name in calls:
            try:
                text = calls[name]()
            except QueueError as exc:
                self._qs_message(str(exc))
                return
            self._qs_message("")
            self.query_one("#qs-result", Static).update(text)
            self._qs_refresh()

    def _ask_publish(self) -> None:
        ask = goahead.saved_ask(self._queue)
        if ask is None:
            self._qs_message("The queue is not waiting for a go-ahead.")
            return
        self.query_one("#qs-run-question", Static).update(
            f"Release v{ask.version} to {_target_names(self.root)}? "
            "This can't be undone.")
        self.query_one("#qs-run-confirm").display = True

    def _give_go_ahead(self) -> None:
        self.query_one("#qs-run-confirm").display = False
        ask = goahead.saved_ask(self._queue)
        if ask is None:
            self._qs_message("The queue is not waiting for a go-ahead.")
            return

        def work() -> None:
            try:
                from whyline.release import config as release_config
                from whyline.release import ready as release_ready

                text = goahead.give(
                    self.root, ask.version, ask.commit, by="console",
                    cfg=release_config.load(self.root), item=state.current(self._queue),
                    ready=queue_cli._ready_fn(self.root), run=release_ready.default_run)
            except Exception as exc:  # noqa: BLE001 - a refusal's reason is shown as it is
                self.app.call_from_thread(self._run_done, str(exc), False)
                return
            self.app.call_from_thread(self._run_done, text, True)

        self.run_worker(work, thread=True, exclusive=True, group="qs-give")

    def _run_done(self, text: str, ok: bool) -> None:
        if ok:
            self._qs_message("")
            self.query_one("#qs-result", Static).update(text)
        else:
            self._qs_message(text)
        self._qs_refresh()

    def _show_add_box(self) -> None:
        listing = self.query_one("#qs-add-list")
        listing.remove_children()
        names = [n for n in self._qs_order if self._qs_item(n) is None]
        if not names:
            self._qs_message("There are no other plans with tasks left to add.")
            return
        listing.mount(*[Button(n, name=n, classes="qs-addplan") for n in names])
        self.query_one("#qs-add-box").display = True

    def _add_plan(self, name: str) -> None:
        self.query_one("#qs-add-box").display = False
        if name not in self._paths or self._qs_item(name) is not None:
            return
        self._qs_apply(lambda q: self._qs_arrange(edit.add(
            q, self._paths[name], after="release", bump="patch", ask=False)))
        self._qs_sync()
        self._qs_refresh()
