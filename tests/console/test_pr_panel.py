from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Button, Static

from whyline import cli, delivery, gitflow, merge
from whyline.console import pr_panel
from whyline.console.pr_panel import PullRequestPanel
from whyline.release import pullrequest
from whyline.release.pullrequest import Checks, PullRequest


def _ok(stdout: str = "", stderr: str = "") -> SimpleNamespace:
    return SimpleNamespace(returncode=0, stdout=stdout, stderr=stderr)


def _fail(stderr: str = "boom") -> SimpleNamespace:
    return SimpleNamespace(returncode=1, stdout="", stderr=stderr)


def _make_worktree(tmp_path: Path, *, plan_done: bool = True) -> Path:
    wt = tmp_path / "relay-login"
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: /tmp/fake\n", encoding="utf-8")
    plans = wt / "plans"
    plans.mkdir()
    tick = "x" if plan_done else " "
    (plans / "login.plan.md").write_text(
        f"# Login flow\n\n- [{tick}] LOG-1: Add login\n- [{tick}] LOG-2: Add logout\n",
        encoding="utf-8",
    )
    return wt


def test_open_plan_pr_pushes_and_ensures_once_and_saves_record(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    wt = _make_worktree(tmp_path, plan_done=True)
    calls: list[list[str]] = []

    def fake_run(argv, cwd=None):
        calls.append(list(argv))
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _ok("relay/login\n")
        if argv[:3] == ["git", "symbolic-ref", "--short"]:
            return _ok("origin/main\n")
        if argv[:2] == ["git", "push"]:
            return _ok()
        return _ok()

    ensured: list[tuple] = []

    def fake_ensure(root, branch, base, title, body, *, run=None):
        ensured.append((Path(root), branch, base, title, body))
        return PullRequest(number=42, url="https://github.com/o/r/pull/42")

    monkeypatch.setattr(pullrequest, "ensure", fake_ensure)

    pr = pr_panel.open_plan_pr(wt, run=fake_run, mode="auto")
    assert pr == PullRequest(number=42, url="https://github.com/o/r/pull/42")

    push_calls = [c for c in calls if c[:2] == ["git", "push"]]
    assert push_calls == [["git", "push", "-u", "origin", "relay/login"]]

    assert len(ensured) == 1
    _, branch, base, title, body = ensured[0]
    assert branch == "relay/login"
    assert base == "main"
    assert title == "Login flow"
    assert "# Login flow" in body
    assert "- [x] LOG-1: Add login" in body

    saved = pr_panel.load_pr(wt)
    assert saved is not None
    assert saved.number == 42
    assert saved.url == "https://github.com/o/r/pull/42"
    assert pr_panel.pr_record_path(wt).is_file()


def test_open_plan_pr_confirms_in_ask_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    wt = _make_worktree(tmp_path, plan_done=True)
    calls: list[list[str]] = []

    def fake_run(argv, cwd=None):
        calls.append(list(argv))
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _ok("relay/login\n")
        if argv[:3] == ["git", "symbolic-ref", "--short"]:
            return _ok("origin/main\n")
        return _ok()

    ensured: list[str] = []
    monkeypatch.setattr(
        pullrequest,
        "ensure",
        lambda root, branch, base, title, body, *, run=None: (
            ensured.append(branch),
            PullRequest(number=7, url="https://github.com/o/r/pull/7"),
        )[1],
    )

    # Decline first confirm (push) -> neither push nor ensure runs
    questions: list[str] = []
    pr = pr_panel.open_plan_pr(
        wt, run=fake_run, mode="ask", confirm=lambda q: (questions.append(q), False)[1]
    )
    assert pr is None
    assert len(questions) == 1
    assert "relay/login" in questions[0]
    assert not any(c[:2] == ["git", "push"] for c in calls)
    assert ensured == []

    # Accept push, decline PR open -> push runs, ensure does not
    answers = iter([True, False])
    questions.clear()
    pr = pr_panel.open_plan_pr(
        wt, run=fake_run, mode="ask", confirm=lambda q: (questions.append(q), next(answers))[1]
    )
    assert pr is None
    assert len(questions) == 2
    assert any(c[:2] == ["git", "push"] for c in calls)
    assert ensured == []

    # Accept both -> both run
    answers = iter([True, True])
    questions.clear()
    pr = pr_panel.open_plan_pr(
        wt, run=fake_run, mode="step", confirm=lambda q: (questions.append(q), next(answers))[1]
    )
    assert pr == PullRequest(number=7, url="https://github.com/o/r/pull/7")
    assert len(questions) == 2
    assert ensured == ["relay/login"]


class _PanelHostApp(App):
    def __init__(self, panel: PullRequestPanel) -> None:
        super().__init__()
        self.panel = panel
        self.ready_events: list[str] = []
        self.auto_merged_events: list[str] = []
        self.rcr_events: list[tuple[str, list[str]]] = []
        self.back_clicked = False
        self.merge_clicked = False

    def compose(self) -> ComposeResult:
        yield self.panel

    def on_pull_request_panel_ready_to_merge(self, event: PullRequestPanel.ReadyToMerge) -> None:
        self.ready_events.append(event.text)

    def on_pull_request_panel_auto_merged(self, event: PullRequestPanel.AutoMerged) -> None:
        self.auto_merged_events.append(event.text)

    def on_pull_request_panel_rcr_requested(self, event: PullRequestPanel.RcrRequested) -> None:
        self.rcr_events.append((event.action, event.failed))

    def on_pull_request_panel_back_requested(self, _event: PullRequestPanel.BackRequested) -> None:
        self.back_clicked = True

    def on_pull_request_panel_merge_requested(self, _event: PullRequestPanel.MergeRequested) -> None:
        self.merge_clicked = True


@pytest.mark.asyncio
async def test_panel_states_pending_failing_passing_and_wait_card(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    wt = _make_worktree(tmp_path, plan_done=True)
    delivery.save_who_merges("you", base=tmp_path / "home" / ".whyline")

    wait_cards: list[tuple[Path, PullRequest]] = []
    opened_urls: list[str] = []

    panel = PullRequestPanel(
        poll_interval=30.0,
        open_url=lambda url: opened_urls.append(url),
        notify_wait_card=lambda root, pr: (wait_cards.append((root, pr)), True)[1],
    )
    app = _PanelHostApp(panel)
    pr = PullRequest(number=19, url="https://github.com/o/r/pull/19")

    async with app.run_test() as pilot:
        # 1. Pending state
        panel.show_pr(wt, pr, project_name="myproj", initial_checks=Checks(state="pending"))
        await pilot.pause()

        assert panel.display is True
        assert panel.query_one("#pr-merge", Button).disabled is True
        assert panel.query_one("#pr-panel-rcr").display is False
        assert panel.query_one("#pr-panel-ready").display is False
        assert panel._poll_timer is not None
        assert str(panel.query_one("#pr-back", Button).label) == "Back to myproj"

        # 2. Failing state shows RCR Why / Rerun / Ask an agent
        panel.apply_checks(Checks(state="failing", failed=["pytest", "lint"]))
        await pilot.pause()

        assert panel.query_one("#pr-merge", Button).disabled is True
        assert panel.query_one("#pr-panel-rcr").display is True
        assert panel.query_one("#pr-why", Button).label.plain == "Why"
        assert panel.query_one("#pr-rerun", Button).label.plain == "Rerun"
        assert panel.query_one("#pr-ask", Button).label.plain == "Ask an agent"
        assert panel._poll_timer is not None  # a rerun on GitHub can still turn green

        # 3. Passing state with Who merges = you enables Merge, shows ready line, sends WAIT card once
        panel.apply_checks(Checks(state="passing"))
        await pilot.pause()

        assert panel.query_one("#pr-merge", Button).disabled is False
        assert panel.query_one("#pr-panel-rcr").display is False
        assert panel.query_one("#pr-panel-ready").display is True
        assert app.ready_events == ["Pull request #19 is ready to merge"]
        assert wait_cards == [(wt, pr)]

        # Re-applying passing does not duplicate the WAIT card
        panel.apply_checks(Checks(state="passing"))
        await pilot.pause()
        assert len(wait_cards) == 1

        # Clicking Open opens the PR URL
        await pilot.click("#pr-open")
        assert opened_urls == ["https://github.com/o/r/pull/19"]

        # Clicking Back emits BackRequested
        await pilot.click("#pr-back")
        assert app.back_clicked is True


@pytest.mark.asyncio
async def test_no_checks_waits_before_offering_merge_and_never_merges_by_itself(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    wt = _make_worktree(tmp_path, plan_done=True)
    delivery.save_run_who_merges(wt, "auto")
    monkeypatch.setattr(merge, "merge_plan", lambda *a, **k: pytest.fail("merged without checks"))
    clock = [0.0]
    panel = PullRequestPanel(now=lambda: clock[0], notify_wait_card=lambda root, pr: True)
    seen: list[bool] = []

    class Host(_PanelHostApp):
        def on_pull_request_panel_merge_requested(self, event) -> None:
            seen.append(event.allow_no_checks)

    app = Host(panel)
    async with app.run_test() as pilot:
        # GitHub reports none in the first seconds, before the checks start
        panel.show_pr(wt, PullRequest(5, "u"), project_name="p", initial_checks=Checks("none"))
        await pilot.pause()
        assert panel.query_one("#pr-merge", Button).disabled is True
        assert panel._poll_timer is not None

        clock[0] = pr_panel.NO_CHECKS_SECONDS + 1
        panel.apply_checks(Checks("none"))
        await pilot.pause()
        assert panel.query_one("#pr-merge", Button).disabled is False
        assert "nothing has been tested" in str(panel.query_one("#pr-panel-checks", Static).render())

        await pilot.click("#pr-merge")
        await pilot.pause()
        assert seen == [True]
        assert panel.query_one("#pr-merge", Button).disabled is True  # one merge at a time

        panel.apply_checks(Checks("pending"))
        await pilot.pause()
        assert panel.query_one("#pr-merge", Button).disabled is True


@pytest.mark.asyncio
async def test_refresh_reads_checks_off_the_screen_thread(tmp_path, monkeypatch):
    import threading

    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    wt = _make_worktree(tmp_path, plan_done=True)
    threads: list[bool] = []

    def fake_checks(root, number, *, run=None):
        threads.append(threading.current_thread() is threading.main_thread())
        return Checks(state="failing", failed=["pytest"])

    monkeypatch.setattr(pullrequest, "checks", fake_checks)
    panel = PullRequestPanel(notify_wait_card=lambda root, pr: True)
    app = _PanelHostApp(panel)
    async with app.run_test() as pilot:
        panel.show_pr(wt, PullRequest(6, "u"), project_name="p")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert threads == [False]
        assert panel.checks_state.failed == ["pytest"]


@pytest.mark.asyncio
async def test_automatic_merge_that_fails_says_why_and_offers_merge(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    wt = _make_worktree(tmp_path, plan_done=True)
    delivery.save_run_who_merges(wt, "auto")

    def refuse(*a, **k):
        raise pullrequest.PullRequestError("conflicts with main")

    monkeypatch.setattr(merge, "merge_plan", refuse)
    panel = PullRequestPanel(notify_auto_merged=lambda *a: pytest.fail("said it merged"))
    app = _PanelHostApp(panel)
    async with app.run_test() as pilot:
        panel.show_pr(wt, PullRequest(8, "u"), project_name="p", initial_checks=Checks("passing"))
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "conflicts with main" in str(panel.query_one("#pr-panel-ready", Static).render())
        assert panel.query_one("#pr-merge", Button).disabled is False
        assert app.auto_merged_events == []


@pytest.mark.asyncio
async def test_panel_restored_from_saved_file(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    wt = _make_worktree(tmp_path, plan_done=True)
    pr = PullRequest(number=55, url="https://github.com/o/r/pull/55")
    pr_panel.save_pr(wt, pr, branch="relay/login", base="main", title="Login flow")

    panel = PullRequestPanel(notify_wait_card=lambda root, pr: True)
    app = _PanelHostApp(panel)

    async with app.run_test() as pilot:
        restored = panel.restore_from_worktree(
            wt, project_name="myproj", initial_checks=Checks(state="pending")
        )
        await pilot.pause()
        assert restored is True
        assert panel.display is True
        assert panel.pr == pr


def test_send_ready_wait_card_enqueues_merge_verb(tmp_path, monkeypatch):
    from whyline.ideas import goahead, store, telegram_in

    monkeypatch.setenv("WHYLINE_HOME", str(tmp_path / "whyline-home"))
    monkeypatch.setattr(telegram_in, "allowed_chats", lambda conn: [12345])
    db = store.connect()
    try:

        queued: list[dict] = []

        def fake_queue(conn, request_id, chats, text, stage, names, labels, **kwargs):
            queued.append(
                {
                    "request_id": request_id,
                    "chats": chats,
                    "text": text,
                    "stage": stage,
                    "names": names,
                    "labels": labels,
                }
            )

        monkeypatch.setattr(goahead, "_queue", fake_queue)

        pr = PullRequest(number=88, url="https://github.com/o/r/pull/88")
        ok = pr_panel.send_ready_wait_card(tmp_path, pr, conn=db)
        assert ok is True
        assert len(queued) == 1
        assert queued[0]["text"] == "Pull request #88 is ready to merge"
        assert queued[0]["labels"]["yes"] == "merge"
    finally:
        db.close()


def test_cli_pr_open_and_status(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    wt = _make_worktree(tmp_path, plan_done=True)
    pr = PullRequest(number=12, url="https://github.com/o/r/pull/12")

    monkeypatch.setattr(
        pr_panel,
        "open_plan_pr",
        lambda root: (pr_panel.save_pr(root, pr, branch="relay/login", base="main"), pr)[1],
    )
    rc = cli.main(["pr", "open", "--repo", str(wt)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Pull request #12" in out
    assert "https://github.com/o/r/pull/12" in out

    monkeypatch.setattr(pullrequest, "state", lambda root, number: "open")
    monkeypatch.setattr(pullrequest, "checks", lambda root, number: Checks(state="passing"))
    rc = cli.main(["pr", "status", "--repo", str(wt)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Pull request #12" in out
    assert "State: open" in out
    assert "Checks: passing" in out
    assert "Pull request #12 is ready to merge" in out


def _fake_merge_result(number: int) -> merge.MergeResult:
    return merge.MergeResult(
        number=number,
        base="main",
        merge_sha="abc1234",
        branch="relay/login",
        fast_forwarded=True,
        default_branch_note="fast-forwarded main",
        worktree_removed=True,
        worktree_kept_reason="",
        branch_deleted=True,
        branch_kept_reason="",
    )


@pytest.mark.asyncio
async def test_auto_merge_passing_checks_merges_once_and_only_once(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    wt = _make_worktree(tmp_path, plan_done=True)
    project = tmp_path / "myproj"
    project.mkdir()
    delivery.save_who_merges("auto", base=tmp_path / "home" / ".whyline")

    merge_calls: list[tuple[Path, Path | None, int]] = []
    auto_notices: list[tuple[Path, PullRequest]] = []
    wait_cards: list[tuple[Path, PullRequest]] = []

    monkeypatch.setattr(merge, "project_root", lambda p, **kw: project)

    def fake_merge_plan(root, worktree, number, *, run=None, fetch=None, allow_no_checks=False):
        merge_calls.append((Path(root), Path(worktree) if worktree is not None else None, number))
        return _fake_merge_result(number)

    monkeypatch.setattr(merge, "merge_plan", fake_merge_plan)

    panel = PullRequestPanel(
        notify_wait_card=lambda root, pr: (wait_cards.append((root, pr)), True)[1],
        notify_auto_merged=lambda root, pr: (auto_notices.append((root, pr)), True)[1],
    )
    app = _PanelHostApp(panel)
    pr = PullRequest(number=91, url="https://github.com/o/r/pull/91")

    async with app.run_test() as pilot:
        panel.show_pr(wt, pr, project_name="myproj", initial_checks=Checks(state="passing"))
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert merge_calls == [(project, wt, 91)]
        assert auto_notices == [(wt, pr)]
        assert wait_cards == []
        assert app.auto_merged_events == ["Merged #91 automatically"]
        assert panel.query_one("#pr-panel-ready", Static).display is True
        assert panel.query_one("#pr-merge", Button).disabled is True

        # Re-applying passing checks never merges a second time
        panel.apply_checks(Checks(state="passing"))
        await pilot.pause()
        assert len(merge_calls) == 1
        assert len(auto_notices) == 1
        assert len(app.auto_merged_events) == 1


@pytest.mark.asyncio
async def test_auto_merge_failing_checks_never_merge_and_show_rcr(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    wt = _make_worktree(tmp_path, plan_done=True)
    delivery.save_run_who_merges(wt, "auto")

    merge_calls: list[tuple] = []
    auto_notices: list[tuple] = []
    monkeypatch.setattr(
        merge, "merge_plan", lambda *a, **kw: (merge_calls.append((a, kw)), _fake_merge_result(92))[1]
    )

    panel = PullRequestPanel(
        notify_auto_merged=lambda root, pr: (auto_notices.append((root, pr)), True)[1],
    )
    app = _PanelHostApp(panel)
    pr = PullRequest(number=92, url="https://github.com/o/r/pull/92")

    async with app.run_test() as pilot:
        panel.show_pr(
            wt,
            pr,
            project_name="myproj",
            initial_checks=Checks(state="failing", failed=["pytest", "lint"]),
        )
        await pilot.pause()

        assert merge_calls == []
        assert auto_notices == []
        assert app.auto_merged_events == []
        assert panel.query_one("#pr-merge", Button).disabled is True
        assert panel.query_one("#pr-panel-rcr").display is True
        assert panel.query_one("#pr-why", Button).label.plain == "Why"
        assert panel.query_one("#pr-rerun", Button).label.plain == "Rerun"
        assert panel.query_one("#pr-ask", Button).label.plain == "Ask an agent"


def test_send_auto_merged_notice_enqueues_telegram_message(tmp_path, monkeypatch):
    from whyline.ideas import bot, store, telegram_in

    monkeypatch.setenv("WHYLINE_HOME", str(tmp_path / "whyline-home"))
    monkeypatch.setattr(telegram_in, "allowed_chats", lambda conn: [12345, 67890])
    db = store.connect()
    try:
        enqueued: list[tuple[int, str, str]] = []

        def fake_enqueue(conn, chat_id, kind, text, **kwargs):
            enqueued.append((int(chat_id), kind, text))

        monkeypatch.setattr(bot, "_enqueue", fake_enqueue)

        pr = PullRequest(number=93, url="https://github.com/o/r/pull/93")
        ok = pr_panel.send_auto_merged_notice(tmp_path, pr, conn=db)
        assert ok is True
        assert enqueued == [
            (12345, "message", "Merged #93 automatically"),
            (67890, "message", "Merged #93 automatically"),
        ]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_switching_who_merges_to_you_mid_wait_stops_auto_merge(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    wt = _make_worktree(tmp_path, plan_done=True)
    delivery.save_who_merges("auto", base=tmp_path / "home" / ".whyline")

    merge_calls: list[tuple] = []
    auto_notices: list[tuple] = []
    wait_cards: list[tuple[Path, PullRequest]] = []
    monkeypatch.setattr(
        merge, "merge_plan", lambda *a, **kw: (merge_calls.append((a, kw)), _fake_merge_result(94))[1]
    )

    panel = PullRequestPanel(
        notify_wait_card=lambda root, pr: (wait_cards.append((root, pr)), True)[1],
        notify_auto_merged=lambda root, pr: (auto_notices.append((root, pr)), True)[1],
    )
    app = _PanelHostApp(panel)
    pr = PullRequest(number=94, url="https://github.com/o/r/pull/94")

    async with app.run_test() as pilot:
        panel.show_pr(wt, pr, project_name="myproj", initial_checks=Checks(state="pending"))
        await pilot.pause()
        assert merge_calls == []

        # User switches Who merges back to You while the PR is waiting
        delivery.save_run_who_merges(wt, "you")

        # Next check passes: must NOT auto-merge; should behave as You
        panel.apply_checks(Checks(state="passing"))
        await pilot.pause()

        assert merge_calls == []
        assert auto_notices == []
        assert app.auto_merged_events == []
        assert panel.query_one("#pr-merge", Button).disabled is False
        assert wait_cards == [(wt, pr)]
        assert app.ready_events == ["Pull request #94 is ready to merge"]
