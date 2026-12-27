"""Pull request opening, persistence, WAIT card notification, and Relay PR panel."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, Static

from whyline import delivery, gitflow, merge
from whyline.release import pullrequest
from whyline.release.pullrequest import Checks, PullRequest, PullRequestError
from whyline.release.ready import Run, default_run

_PR_RECORD_REL = ".whyline/relay/pull-request.json"
POLL_INTERVAL_SECONDS = 30.0


@dataclass(frozen=True)
class SavedPullRequest:
    number: int
    url: str
    branch: str = ""
    base: str = ""
    title: str = ""

    def to_pr(self) -> PullRequest:
        return PullRequest(number=self.number, url=self.url)


def pr_record_path(root: Path | str) -> Path:
    return Path(root) / _PR_RECORD_REL


def _ignore_pr_record(root: Path) -> None:
    """Keep `.whyline/relay/pull-request.json` out of `git status` via `.git/info/exclude`."""
    try:
        res = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--git-path", "info/exclude"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return
    target = Path(res.stdout.strip())
    if not target.is_absolute():
        target = root / target
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    if _PR_RECORD_REL in existing.splitlines():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        if existing and not existing.endswith("\n"):
            handle.write("\n")
        handle.write(_PR_RECORD_REL + "\n")


def save_pr(
    root: Path | str,
    pr: PullRequest,
    *,
    branch: str = "",
    base: str = "",
    title: str = "",
) -> Path:
    """Persist the pull request record in `.whyline/relay/pull-request.json`."""
    root_path = Path(root)
    _ignore_pr_record(root_path)
    target = pr_record_path(root_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": 1,
        "number": int(pr.number),
        "url": str(pr.url),
        "branch": branch,
        "base": base,
        "title": title,
    }
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, target)
    finally:
        temporary_path.unlink(missing_ok=True)
    return target


def load_pr(root: Path | str) -> SavedPullRequest | None:
    """Load the saved pull request record for `root`, or None if absent/unreadable."""
    path = pr_record_path(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        number = int(data["number"])
        url = str(data["url"])
    except (KeyError, TypeError, ValueError):
        return None
    if number <= 0 or not url:
        return None
    return SavedPullRequest(
        number=number,
        url=url,
        branch=str(data.get("branch") or ""),
        base=str(data.get("base") or ""),
        title=str(data.get("title") or ""),
    )


def clear_pr(root: Path | str) -> None:
    pr_record_path(root).unlink(missing_ok=True)


def _ok(proc: object) -> bool:
    return getattr(proc, "returncode", 1) == 0


def _out(proc: object, name: str = "stdout") -> str:
    return (getattr(proc, name, "") or "").strip()


def current_branch(root: Path | str, *, run: Run = default_run) -> str:
    res = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=Path(root))
    return _out(res) if _ok(res) else ""


def is_plan_worktree(root: Path | str, *, run: Run = default_run) -> bool:
    root_path = Path(root)
    if not (root_path / ".git").is_file():
        return False
    if root_path.name.startswith("relay-"):
        return True
    return current_branch(root_path, run=run).startswith("relay/")


def resolve_plan_path(root: Path | str) -> Path | None:
    root_path = Path(root)
    try:
        from whyline_relay import state as relay_state

        saved = relay_state.load(root_path)
        if saved and getattr(saved, "plan", None):
            candidate = Path(saved.plan)
            if not candidate.is_absolute():
                candidate = root_path / candidate
            if candidate.is_file():
                return candidate
    except Exception:
        pass
    try:
        from whyline.console import relay_ops

        configured = relay_ops.configured_plan(root_path)
        if configured:
            candidate = Path(configured)
            if not candidate.is_absolute():
                candidate = root_path / candidate
            if candidate.is_file():
                return candidate
        plans = relay_ops.list_plans(root_path)
        if plans:
            candidate = Path(plans[0].path)
            if not candidate.is_absolute():
                candidate = root_path / candidate
            if candidate.is_file():
                return candidate
    except Exception:
        pass
    plans_dir = root_path / "plans"
    if plans_dir.is_dir():
        found = sorted(plans_dir.glob("*.plan.md"))
        if found:
            return found[0]
    return None


def plan_all_done(root: Path | str, plan_path: Path | str | None = None) -> bool:
    """Return True when the plan has at least one task and every task is ticked."""
    resolved = Path(plan_path) if plan_path is not None else resolve_plan_path(root)
    if resolved is None:
        return False
    if not resolved.is_absolute():
        resolved = Path(root) / resolved
    try:
        from whyline_relay import plan as relay_plan

        tasks = relay_plan.parse(resolved.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(tasks) and all(t.checked for t in tasks)


def plan_title(plan_path: Path | str) -> str:
    path = Path(plan_path)
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                if title:
                    return title
    except OSError:
        pass
    name = path.name
    for suffix in (".plan.md", ".plan"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return path.stem


def push_branch(root: Path | str, branch: str, *, run: Run = default_run) -> None:
    res = run(["git", "push", "-u", "origin", branch], cwd=Path(root))
    if not _ok(res):
        detail = _out(res, "stderr") or _out(res) or "git push failed"
        raise PullRequestError(f"git push failed: {detail}")


def open_plan_pr(
    root: Path | str,
    *,
    run: Run = default_run,
    mode: str = "auto",
    confirm: Callable[[str], bool] | None = None,
    plan_path: Path | str | None = None,
    docset=None,
) -> PullRequest | None:
    """Push the plan worktree branch and ensure its GitHub pull request.

    In `ask` and `step` modes, calls `confirm(question)` before pushing and again
    before opening/updating the pull request. Returns None if declined.
    """
    root_path = Path(root)
    branch = current_branch(root_path, run=run)
    if not branch or not branch.startswith("relay/"):
        raise PullRequestError(
            f"Not on a plan branch (current branch: {branch or 'unknown'})."
        )

    resolved_plan = Path(plan_path) if plan_path is not None else resolve_plan_path(root_path)
    if resolved_plan is None:
        raise PullRequestError("No plan file found for this worktree.")
    if not resolved_plan.is_absolute():
        resolved_plan = root_path / resolved_plan

    base = gitflow.default_branch(root_path, run=run)
    title = plan_title(resolved_plan)
    pr_body = pullrequest.body(root_path, plan_path=resolved_plan, docset=docset)

    needs_confirm = mode in ("ask", "step")
    if needs_confirm and confirm is not None:
        if not confirm(f"Push branch {branch} to origin?"):
            return None

    push_branch(root_path, branch, run=run)

    if needs_confirm and confirm is not None:
        if not confirm(f"Open pull request for {title}?"):
            return None

    pr = pullrequest.ensure(root_path, branch, base, title, pr_body, run=run)
    save_pr(root_path, pr, branch=branch, base=base, title=title)
    return pr


def ready_message(number: int) -> str:
    return f"Pull request #{number} is ready to merge"


def auto_merged_message(number: int) -> str:
    return f"Merged #{number} automatically"


def send_auto_merged_notice(
    root: Path | str,
    pr: PullRequest,
    *,
    conn=None,
) -> bool:
    """Queue a Telegram notification that a pull request was merged automatically."""
    text = auto_merged_message(pr.number)
    try:
        from whyline.ideas import bot, store, telegram_in

        owns_conn = conn is None
        db = conn if conn is not None else store.connect()
        try:
            chats = telegram_in.allowed_chats(db)
            if not chats:
                return False
            for chat_id in chats:
                bot._enqueue(db, int(chat_id), "message", text)
            return True
        finally:
            if owns_conn:
                db.close()
    except Exception:
        return False


def send_ready_wait_card(
    root: Path | str,
    pr: PullRequest,
    *,
    conn=None,
) -> bool:
    """Send a Telegram WAIT card for a pull request ready to merge with go-ahead verb `merge`."""
    text = ready_message(pr.number)
    try:
        from whyline.ideas import goahead, store

        owns_conn = conn is None
        db = conn if conn is not None else store.connect()
        try:
            opened = goahead._open_request(
                db,
                {
                    "repo": Path(root).name,
                    "root": str(root),
                    "pr_number": pr.number,
                    "pr_url": pr.url,
                    "verb": "merge",
                    "stage": "pr_merge",
                },
            )
            if opened is None:
                return False
            created, chats = opened
            goahead._queue(
                db,
                created.id,
                chats,
                text,
                stage="pr_merge",
                names=("yes", "stop"),
                labels={"yes": "merge", "stop": "Stop"},
            )
            return True
        finally:
            if owns_conn:
                db.close()
    except Exception:
        return False


class PullRequestPanel(Vertical):
    """Relay view panel showing the plan's pull request, checks, and actions."""

    DEFAULT_CSS = """
    PullRequestPanel {
        height: auto;
        padding: 0 1;
        display: none;
    }
    PullRequestPanel #pr-panel-header {
        height: auto;
    }
    PullRequestPanel #pr-panel-checks {
        height: auto;
    }
    PullRequestPanel #pr-panel-ready {
        height: auto;
        display: none;
    }
    PullRequestPanel #pr-panel-actions {
        height: auto;
    }
    PullRequestPanel #pr-panel-rcr {
        height: auto;
        display: none;
    }
    """

    class MergeRequested(Message):
        def __init__(self, pr: PullRequest) -> None:
            super().__init__()
            self.pr = pr

    class BackRequested(Message):
        pass

    class RcrRequested(Message):
        def __init__(self, action: str, pr: PullRequest, failed: list[str]) -> None:
            super().__init__()
            self.action = action
            self.pr = pr
            self.failed = failed

    class ReadyToMerge(Message):
        def __init__(self, pr: PullRequest, text: str) -> None:
            super().__init__()
            self.pr = pr
            self.text = text

    class AutoMerged(Message):
        def __init__(
            self,
            pr: PullRequest,
            text: str,
            result: merge.MergeResult,
        ) -> None:
            super().__init__()
            self.pr = pr
            self.text = text
            self.result = result

    def __init__(
        self,
        *,
        run: Run = default_run,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        open_url: Callable[[str], object] | None = None,
        notify_wait_card: Callable[[Path, PullRequest], bool] | None = None,
        notify_auto_merged: Callable[[Path, PullRequest], bool] | None = None,
        id: str | None = "pr-panel",
    ) -> None:
        super().__init__(id=id)
        self._run = run
        self._poll_interval = poll_interval
        self._open_url = open_url or webbrowser.open
        self._notify_wait_card = notify_wait_card or send_ready_wait_card
        self._notify_auto_merged = notify_auto_merged or send_auto_merged_notice
        self._root: Path | None = None
        self._project_name: str = ""
        self._pr: PullRequest | None = None
        self._checks: Checks = Checks(state="pending", failed=[])
        self._poll_timer = None
        self._notified_ready_pr: int | None = None
        self._auto_merged_pr: int | None = None

    @property
    def pr(self) -> PullRequest | None:
        return self._pr

    @property
    def checks_state(self) -> Checks:
        return self._checks

    def compose(self) -> ComposeResult:
        yield Static("", id="pr-panel-header", markup=False)
        yield Static("", id="pr-panel-checks", markup=False)
        yield Static("", id="pr-panel-ready", markup=False)
        with Horizontal(id="pr-panel-actions"):
            yield Button("Open", id="pr-open")
            yield Button("Merge", id="pr-merge", variant="success", disabled=True)
            yield Button("Back", id="pr-back")
        with Horizontal(id="pr-panel-rcr"):
            yield Button("Why", id="pr-why")
            yield Button("Rerun", id="pr-rerun")
            yield Button("Ask an agent", id="pr-ask")

    def show_pr(
        self,
        root: Path | str,
        pr: PullRequest,
        *,
        project_name: str = "",
        initial_checks: Checks | None = None,
    ) -> None:
        self._root = Path(root)
        self._project_name = project_name or self._root.name
        if self._pr is None or self._pr.number != pr.number:
            self._notified_ready_pr = None
            self._auto_merged_pr = None
        self._pr = pr
        self.display = True
        self._stop_polling()
        if initial_checks is not None:
            self.apply_checks(initial_checks)
        else:
            self.refresh_checks()

    def hide_panel(self) -> None:
        self._stop_polling()
        self._pr = None
        self._root = None
        self._notified_ready_pr = None
        self._auto_merged_pr = None
        self.display = False

    def restore_from_worktree(
        self,
        root: Path | str,
        *,
        project_name: str = "",
        initial_checks: Checks | None = None,
    ) -> bool:
        saved = load_pr(root)
        if saved is None:
            self.hide_panel()
            return False
        self.show_pr(
            root,
            saved.to_pr(),
            project_name=project_name,
            initial_checks=initial_checks,
        )
        return True

    def refresh_checks(self) -> Checks:
        if self._root is None or self._pr is None:
            return self._checks
        try:
            result = pullrequest.checks(self._root, self._pr.number, run=self._run)
        except PullRequestError:
            result = Checks(state="pending", failed=[])
        self.apply_checks(result)
        return result

    def apply_checks(self, result: Checks) -> None:
        self._checks = result
        if self._pr is None or self._root is None:
            return
        header = self.query_one("#pr-panel-header", Static)
        checks_lbl = self.query_one("#pr-panel-checks", Static)
        ready_lbl = self.query_one("#pr-panel-ready", Static)
        merge_btn = self.query_one("#pr-merge", Button)
        back_btn = self.query_one("#pr-back", Button)
        rcr_row = self.query_one("#pr-panel-rcr", Horizontal)

        header.update(f"Pull request #{self._pr.number} · {self._pr.url}")
        back_btn.label = f"Back to {self._project_name}"

        if result.state == "passing":
            checks_lbl.update("Checks: passing")
            rcr_row.display = False
            self._stop_polling()
            who = delivery.run_who_merges(self._root)
            if who == "auto":
                merge_btn.disabled = True
                if self._auto_merged_pr != self._pr.number:
                    self._auto_merged_pr = self._pr.number
                    project = merge.project_root(self._root, run=self._run)
                    try:
                        merge_result = merge.merge_plan(
                            project, self._root, self._pr.number, run=self._run
                        )
                    except PullRequestError as err:
                        ready_lbl.update(str(err))
                        ready_lbl.display = True
                        return
                    msg = auto_merged_message(self._pr.number)
                    ready_lbl.update(msg)
                    ready_lbl.display = True
                    self._notify_auto_merged(self._root, self._pr)
                    self.post_message(self.AutoMerged(self._pr, msg, merge_result))
                else:
                    ready_lbl.update(auto_merged_message(self._pr.number))
                    ready_lbl.display = True
            else:
                merge_btn.disabled = False
                msg = ready_message(self._pr.number)
                ready_lbl.update(msg)
                ready_lbl.display = True
                if self._notified_ready_pr != self._pr.number:
                    self._notified_ready_pr = self._pr.number
                    self._notify_wait_card(self._root, self._pr)
                    self.post_message(self.ReadyToMerge(self._pr, msg))
        elif result.state == "failing":
            names = ", ".join(result.failed) if result.failed else "failed"
            checks_lbl.update(f"Checks: failing ({names})")
            merge_btn.disabled = True
            ready_lbl.display = False
            rcr_row.display = True
            self._stop_polling()
        elif result.state == "pending":
            checks_lbl.update("Checks: pending…")
            merge_btn.disabled = True
            ready_lbl.display = False
            rcr_row.display = False
            self._start_polling()
        else:
            checks_lbl.update("Checks: none")
            merge_btn.disabled = True
            ready_lbl.display = False
            rcr_row.display = False
            self._stop_polling()

    def _start_polling(self) -> None:
        if self._poll_timer is None and self.is_mounted:
            self._poll_timer = self.set_interval(self._poll_interval, self.refresh_checks)

    def _stop_polling(self) -> None:
        if self._poll_timer is not None:
            self._poll_timer.stop()
            self._poll_timer = None

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id == "pr-open" and self._pr is not None:
            event.stop()
            self._open_url(self._pr.url)
        elif button_id == "pr-merge" and self._pr is not None:
            event.stop()
            if self._checks.state == "passing":
                self.post_message(self.MergeRequested(self._pr))
        elif button_id == "pr-back":
            event.stop()
            self.post_message(self.BackRequested())
        elif button_id in ("pr-why", "pr-rerun", "pr-ask") and self._pr is not None:
            event.stop()
            action = button_id.removeprefix("pr-")
            self.post_message(self.RcrRequested(action, self._pr, list(self._checks.failed)))


__all__ = [
    "POLL_INTERVAL_SECONDS",
    "PullRequestPanel",
    "SavedPullRequest",
    "auto_merged_message",
    "clear_pr",
    "current_branch",
    "is_plan_worktree",
    "load_pr",
    "open_plan_pr",
    "plan_all_done",
    "plan_title",
    "pr_record_path",
    "push_branch",
    "ready_message",
    "resolve_plan_path",
    "save_pr",
    "send_auto_merged_notice",
    "send_ready_wait_card",
]
