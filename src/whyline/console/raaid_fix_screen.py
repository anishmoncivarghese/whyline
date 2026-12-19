"""Review a RAAID fix that is ready: the summary, then Approve, Ask for changes or Discard."""
from __future__ import annotations

from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static

from whyline.raaid import changes, fixrun

BY = "console"


def summary_text(root: Path, state) -> str:
    """The card's text for a run: its plan, item count and what changed."""
    from whyline.ideas import waiting

    text = f"Fix ready: {state.plan} · {len(state.items)} items"
    detail = changes.summary(state.worktree, state.base_sha, state.head_sha,
                             waiting._fix_items(root, state.items))
    return text + ("\n" + detail if detail else "")


class RaaidFixScreen(ModalScreen):
    """Every button acts on the sha shown here, so a fix that moved on is refused, not approved."""

    BINDINGS = [("escape", "close", "Back")]
    DEFAULT_CSS = """
    RaaidFixScreen { align: center middle; }
    RaaidFixScreen #raaid-fix-box { width: 90%; max-width: 100; height: auto; max-height: 90%;
        border: round $accent; padding: 1 2; background: $surface; }
    RaaidFixScreen #raaid-fix-summary { height: auto; max-height: 20; overflow-y: auto; }
    RaaidFixScreen #raaid-fix-buttons { height: auto; margin-top: 1; }
    RaaidFixScreen #raaid-fix-buttons Button { margin-right: 1; }
    RaaidFixScreen #raaid-fix-changes, RaaidFixScreen #raaid-fix-confirm { height: auto; display: none; }
    RaaidFixScreen #raaid-fix-message { margin-top: 1; }
    """

    def __init__(self, root: Path | str, state=None) -> None:
        super().__init__()
        self._root = Path(root)
        self._state = state if state is not None else fixrun.load(self._root)

    @property
    def sha(self) -> str:
        return self._state.head_sha if self._state is not None else ""

    def compose(self) -> ComposeResult:
        state = self._state
        text = summary_text(self._root, state) if state is not None else "No fix is waiting."
        with Vertical(id="raaid-fix-box"):
            yield Label("Review fix")
            yield Static(text, id="raaid-fix-summary", markup=False)
            with Horizontal(id="raaid-fix-buttons"):
                yield Button("Open worktree", id="raaid-fix-open")
                yield Button("Approve", id="raaid-fix-approve", variant="success")
                yield Button("Ask for changes", id="raaid-fix-ask")
                yield Button("Discard", id="raaid-fix-discard", variant="error")
                yield Button("Close", id="raaid-fix-close")
            with Horizontal(id="raaid-fix-changes"):
                yield Input(placeholder="What should change?", id="raaid-fix-feedback")
                yield Button("Send", id="raaid-fix-send")
            with Horizontal(id="raaid-fix-confirm"):
                yield Label("Throw away this fix and its branch?")
                yield Button("Yes, discard", id="raaid-fix-yes", variant="error")
                yield Button("Keep", id="raaid-fix-no")
            yield Static("", id="raaid-fix-message", markup=False)

    def _say(self, text: str) -> None:
        self.query_one("#raaid-fix-message", Static).update(text)

    def _show(self, selector: str, on: bool) -> None:
        self.query_one(selector).styles.display = "block" if on else "none"

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button = event.button.id
        if button == "raaid-fix-close":
            self.dismiss(None)
        elif self._state is None:
            self._say("No fix is waiting.")
        elif button == "raaid-fix-open":
            self.dismiss(("worktree", self._state.worktree))
        elif button == "raaid-fix-approve":
            self._work(self._approve, "Pushing the fix…")
        elif button == "raaid-fix-ask":
            self._show("#raaid-fix-confirm", False)
            self._show("#raaid-fix-changes", True)
            self.query_one("#raaid-fix-feedback", Input).focus()
        elif button == "raaid-fix-send":
            self._send_changes()
        elif button == "raaid-fix-discard":
            self._show("#raaid-fix-changes", False)
            self._show("#raaid-fix-confirm", True)
        elif button == "raaid-fix-no":
            self._show("#raaid-fix-confirm", False)
        elif button == "raaid-fix-yes":
            self._show("#raaid-fix-confirm", False)
            self._work(self._discard, "Discarding…")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "raaid-fix-feedback":
            self._send_changes()

    def _send_changes(self) -> None:
        feedback = self.query_one("#raaid-fix-feedback", Input).value.strip()
        if not feedback:
            self._say("Say what to change.")
            return
        self._show("#raaid-fix-changes", False)
        self._work(lambda: self._revise(feedback), "Asking for changes…")

    def _work(self, job, busy: str) -> None:
        self._say(busy)
        for button in self.query("#raaid-fix-buttons Button"):
            button.disabled = True

        def run() -> None:
            try:
                done = job()
            except Exception as exc:  # noqa: BLE001 - shown, not a crash
                done = (False, str(exc) or exc.__class__.__name__)
            self.app.call_from_thread(self._finished, *done)

        self.run_worker(run, thread=True)

    def _finished(self, ok: bool, message: str) -> None:
        self._say(message)
        if ok:
            self.dismiss(("done", message))
            return
        for button in self.query("#raaid-fix-buttons Button"):
            button.disabled = False

    def _approve(self) -> tuple[bool, str]:
        result = changes.approve(self._root, self.sha, by=BY)
        if result.state == "pushed":
            number = (result.pr or {}).get("number")
            return True, f"Pushed. Pull request #{number}" if number else "Pushed."
        return False, f"{result.state}: {result.reason}"

    def _revise(self, feedback: str) -> tuple[bool, str]:
        state = changes.revise(self._root, feedback, by=BY)
        if state.stage == "fix_ready" and not state.reason:
            self._state = state
            return True, f"Changed. Review it again, then approve {state.head_sha}"
        return False, state.reason or f"The fix run is {state.stage}, not waiting for changes."

    def _discard(self) -> tuple[bool, str]:
        changes.discard(self._root, by=BY)
        return True, "Discarded."


__all__ = ["RaaidFixScreen", "summary_text"]
