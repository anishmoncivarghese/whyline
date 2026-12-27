from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Button

from whyline import cli, delivery, merge, worktrees
from whyline.console import pr_panel
from whyline.console.pr_panel import PullRequestPanel
from whyline.ideas import confirm, goahead, requests
from whyline.release import pullrequest
from whyline.release.pullrequest import Checks, PullRequest, PullRequestError


def _ok(stdout: str = "", stderr: str = "") -> SimpleNamespace:
    return SimpleNamespace(returncode=0, stdout=stdout, stderr=stderr)


def _fail(stderr: str = "boom") -> SimpleNamespace:
    return SimpleNamespace(returncode=1, stdout="", stderr=stderr)


def _make_worktree(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "myproj"
    project.mkdir(parents=True)
    wt = tmp_path / "relay-login"
    wt.mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {project}/.git/worktrees/relay-login\n", encoding="utf-8")
    plans = wt / "plans"
    plans.mkdir()
    (plans / "login.plan.md").write_text(
        "# Login flow\n\n- [x] LOG-1: Add login\n",
        encoding="utf-8",
    )
    return project, wt


def test_merge_plan_fast_forwards_and_cleans_up(tmp_path, monkeypatch):
    project, wt = _make_worktree(tmp_path)
    calls: list[tuple[list[str], Path | None]] = []

    def fake_run(argv, cwd=None):
        calls.append((list(argv), Path(cwd) if cwd is not None else None))
        if argv[:3] == ["git", "symbolic-ref", "--short"]:
            return _ok("origin/main\n")
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _ok("relay/login\n" if Path(cwd) == wt else "main\n")
        if argv[:3] == ["git", "status", "--porcelain"]:
            return _ok("")
        if argv[:3] == ["git", "merge", "--ff-only"]:
            return _ok("Fast-forward\n")
        if argv[:3] == ["git", "branch", "-d"]:
            return _ok("Deleted branch relay/login\n")
        return _ok()

    fetched: list[tuple[Path, str]] = []
    removed: list[tuple[Path, Path]] = []

    monkeypatch.setattr(pullrequest, "merge", lambda root, number, *, run=None, allow_no_checks=False: "abc1234")
    monkeypatch.setattr(worktrees, "remove", lambda root, path: removed.append((Path(root), Path(path))))
    monkeypatch.setattr(worktrees, "branch_merged", lambda root, branch, base: True)

    result = merge.merge_plan(
        project,
        wt,
        42,
        run=fake_run,
        fetch=lambda r, b: (fetched.append((Path(r), b)), _ok())[1],
    )

    assert result.number == 42
    assert result.base == "main"
    assert result.merge_sha == "abc1234"
    assert result.fast_forwarded is True
    assert result.worktree_removed is True
    assert result.branch_deleted is True
    assert fetched == [(project, "main")]
    assert removed == [(project, wt)]
    assert any(argv == ["git", "merge", "--ff-only", "origin/main"] and cwd == project for argv, cwd in calls)
    assert any(argv == ["git", "branch", "-d", "relay/login"] and cwd == project for argv, cwd in calls)

    summary = result.format_summary()
    assert summary.startswith("Merged #42 into main")
    assert "fast-forwarded main" in summary
    assert "removed worktree" in summary
    assert "deleted branch relay/login" in summary
    assert result.format_summary(automatic=True).startswith("Merged #42 automatically")


def test_merge_plan_reports_behind_when_project_dirty_or_off_main(tmp_path, monkeypatch):
    project, wt = _make_worktree(tmp_path)

    def fake_run_dirty(argv, cwd=None):
        if argv[:3] == ["git", "symbolic-ref", "--short"]:
            return _ok("origin/main\n")
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _ok("relay/login\n" if Path(cwd) == wt else "main\n")
        if argv[:3] == ["git", "status", "--porcelain"]:
            return _ok(" M README.md\n")
        return _ok()

    monkeypatch.setattr(pullrequest, "merge", lambda root, number, *, run=None, allow_no_checks=False: "def5678")
    monkeypatch.setattr(worktrees, "remove", lambda root, path: None)
    monkeypatch.setattr(worktrees, "branch_merged", lambda root, branch, base: True)

    result = merge.merge_plan(project, wt, 9, run=fake_run_dirty, fetch=lambda r, b: _ok())
    assert result.fast_forwarded is False
    assert result.default_branch_note == "main is behind GitHub; pull when ready"
    assert "main is behind GitHub; pull when ready" in result.format_summary()

    # Also when project is on a different branch
    def fake_run_other_branch(argv, cwd=None):
        if argv[:3] == ["git", "symbolic-ref", "--short"]:
            return _ok("origin/main\n")
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _ok("relay/login\n" if Path(cwd) == wt else "feature/wip\n")
        if argv[:3] == ["git", "status", "--porcelain"]:
            return _ok("")
        return _ok()

    result2 = merge.merge_plan(project, wt, 10, run=fake_run_other_branch, fetch=lambda r, b: _ok())
    assert result2.fast_forwarded is False
    assert result2.default_branch_note == "main is behind GitHub; pull when ready"


def test_merge_cleanup_never_loses_work(tmp_path, monkeypatch):
    project, wt = _make_worktree(tmp_path)
    branch_delete_calls: list[list[str]] = []

    def fake_run(argv, cwd=None):
        if argv[:3] == ["git", "branch", "-d"]:
            branch_delete_calls.append(list(argv))
        if argv[:3] == ["git", "symbolic-ref", "--short"]:
            return _ok("origin/main\n")
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _ok("relay/login\n" if Path(cwd) == wt else "main\n")
        if argv[:3] == ["git", "status", "--porcelain"]:
            return _ok("")
        return _ok()

    monkeypatch.setattr(pullrequest, "merge", lambda root, number, *, run=None, allow_no_checks=False: "aaa1111")

    # Case 1: dirty worktree -> worktrees.remove raises WorktreeError, worktree & branch kept and named
    def refuse_dirty(root, path):
        raise worktrees.WorktreeError(f"{path} has uncommitted changes; commit or discard them first")

    monkeypatch.setattr(worktrees, "remove", refuse_dirty)
    monkeypatch.setattr(worktrees, "branch_merged", lambda root, branch, base: True)

    res_dirty = merge.merge_plan(project, wt, 11, run=fake_run, fetch=lambda r, b: _ok())
    assert res_dirty.worktree_removed is False
    assert str(wt) in res_dirty.worktree_kept_reason
    assert "uncommitted changes" in res_dirty.worktree_kept_reason
    assert res_dirty.branch_deleted is False
    assert "relay/login" in res_dirty.branch_kept_reason
    assert branch_delete_calls == []

    # Case 2: clean worktree removed, but branch is NOT merged into origin/main -> branch kept and named
    monkeypatch.setattr(worktrees, "remove", lambda root, path: None)
    monkeypatch.setattr(worktrees, "branch_merged", lambda root, branch, base: False)

    res_unmerged = merge.merge_plan(project, wt, 12, run=fake_run, fetch=lambda r, b: _ok())
    assert res_unmerged.worktree_removed is True
    assert res_unmerged.branch_deleted is False
    assert "relay/login" in res_unmerged.branch_kept_reason
    assert "not merged" in res_unmerged.branch_kept_reason
    assert branch_delete_calls == []


@pytest.mark.asyncio
async def test_merge_needs_green_checks_and_the_user(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    project, wt = _make_worktree(tmp_path)
    delivery.save_who_merges("you", base=tmp_path / "home" / ".whyline")

    # 1. merge_plan refuses unless checks pass (delegated to pullrequest.merge)
    def fake_run_failing_checks(argv, cwd=None):
        if argv[:3] == ["gh", "pr", "checks"]:
            return _ok(json.dumps([{"name": "pytest", "state": "FAILURE", "bucket": "fail"}]))
        if argv[:3] == ["git", "symbolic-ref", "--short"]:
            return _ok("origin/main\n")
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _ok("relay/login\n")
        return _ok()

    with pytest.raises(PullRequestError, match="checks are failing"):
        merge.merge_plan(project, wt, 77, run=fake_run_failing_checks)

    # 2. Auto mode + finished relay opening PR and receiving green checks NEVER calls merge_plan
    merge_calls: list[tuple] = []
    monkeypatch.setattr(
        merge,
        "merge_plan",
        lambda *a, **kw: (merge_calls.append((a, kw)), None)[1],
    )
    monkeypatch.setattr(
        pullrequest,
        "ensure",
        lambda root, branch, base, title, body, *, run=None: PullRequest(
            number=77, url="https://github.com/o/r/pull/77"
        ),
    )

    def fake_open_run(argv, cwd=None):
        if argv[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _ok("relay/login\n")
        if argv[:3] == ["git", "symbolic-ref", "--short"]:
            return _ok("origin/main\n")
        return _ok()

    pr = pr_panel.open_plan_pr(wt, run=fake_open_run, mode="auto")
    assert pr is not None
    assert merge_calls == []

    class _Host(App):
        def __init__(self, panel: PullRequestPanel) -> None:
            super().__init__()
            self.panel = panel
            self.merge_events: list[PullRequest] = []

        def compose(self) -> ComposeResult:
            yield self.panel

        def on_pull_request_panel_merge_requested(self, event: PullRequestPanel.MergeRequested) -> None:
            self.merge_events.append(event.pr)

    panel = PullRequestPanel(notify_wait_card=lambda root, pr: True)
    app = _Host(panel)
    async with app.run_test() as pilot:
        panel.show_pr(wt, pr, project_name="myproj", initial_checks=Checks(state="passing"))
        await pilot.pause()
        # Green checks with Who merges = you does NOT auto-merge
        assert merge_calls == []
        assert app.merge_events == []
        assert panel.query_one("#pr-merge", Button).disabled is False

        # Only the user clicking Merge emits MergeRequested
        await pilot.click("#pr-merge")
        await pilot.pause()
        assert app.merge_events == [pr]


def test_cli_pr_merge_calls_merge_plan(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    project, wt = _make_worktree(tmp_path)
    pr_panel.save_pr(wt, PullRequest(number=33, url="https://github.com/o/r/pull/33"), branch="relay/login", base="main")

    called: list[tuple[Path, Path | None, int]] = []
    monkeypatch.setattr(merge, "project_root", lambda p, **kw: project)

    def fake_merge_plan(root, worktree, number, *, run=None, fetch=None, allow_no_checks=False):
        called.append((Path(root), Path(worktree) if worktree is not None else None, number))
        return merge.MergeResult(
            number=number,
            base="main",
            merge_sha="abc",
            branch="relay/login",
            fast_forwarded=True,
            default_branch_note="fast-forwarded main",
            worktree_removed=True,
            worktree_kept_reason="",
            branch_deleted=True,
            branch_kept_reason="",
        )

    monkeypatch.setattr(merge, "merge_plan", fake_merge_plan)

    rc = cli.main(["pr", "merge", "--repo", str(wt)])
    assert rc == cli.EXIT_OK
    assert called == [(project, wt, 33)]
    out = capsys.readouterr().out
    assert "Merged #33 into main" in out


def test_telegram_merge_verb_calls_merge_plan(tmp_path, monkeypatch):
    from whyline.ideas import store, telegram_in

    monkeypatch.setenv("WHYLINE_HOME", str(tmp_path / "whyline-home"))
    monkeypatch.setattr(telegram_in, "allowed_chats", lambda conn: [101])
    project, wt = _make_worktree(tmp_path)
    conn = store.connect()
    try:
        pr = PullRequest(number=58, url="https://github.com/o/r/pull/58")
        assert pr_panel.send_ready_wait_card(wt, pr, conn=conn) is True

        row = conn.execute("SELECT id, args_json FROM requests").fetchone()
        req_id = int(row["id"])
        code = confirm.issue(
            conn, scope="goahead", subject=f"goahead:{req_id}:pr_merge:yes", actor="101", ttl_minutes=30
        )

        called: list[tuple[Path, Path | None, int]] = []
        monkeypatch.setattr(merge, "project_root", lambda p, **kw: project)

        def fake_merge_plan(root, worktree, number, *, run=None, fetch=None, allow_no_checks=False):
            called.append((Path(root), Path(worktree) if worktree is not None else None, number))
            return merge.MergeResult(
                number=number,
                base="main",
                merge_sha="fed",
                branch="relay/login",
                fast_forwarded=True,
                default_branch_note="fast-forwarded main",
                worktree_removed=True,
                worktree_kept_reason="",
                branch_deleted=True,
                branch_kept_reason="",
            )

        monkeypatch.setattr(merge, "merge_plan", fake_merge_plan)

        reply = goahead.handle_tap(conn, f"go:yes:{req_id}:{code}", 101)
        assert called == [(project, wt, 58)]
        assert "Merged #58 into main" in reply
    finally:
        conn.close()


def test_console_merge_moves_back_to_project_and_shows_summary(tmp_path, monkeypatch):
    from whyline.console.tui import WhylineConsoleApp

    project, wt = _make_worktree(tmp_path)
    app = WhylineConsoleApp.__new__(WhylineConsoleApp)
    app.session = SimpleNamespace(root=wt)
    app._worktree_project = project
    events: list[tuple[str, str]] = []
    moved_back: list[Path] = []

    app.render_event = lambda ev: events.append((ev.kind, ev.text))

    def fake_back():
        moved_back.append(app._worktree_project)
        app.session.root = app._worktree_project
        app._worktree_project = None

    app._back_to_project = fake_back

    def off_ui(work, done):
        done(work(), None)

    app._off_ui = off_ui

    monkeypatch.setattr(
        merge,
        "merge_plan",
        lambda root, worktree, number, **kw: merge.MergeResult(
            number=number,
            base="main",
            merge_sha="123",
            branch="relay/login",
            fast_forwarded=True,
            default_branch_note="fast-forwarded main",
            worktree_removed=True,
            worktree_kept_reason="",
            branch_deleted=True,
            branch_kept_reason="",
        ),
    )

    pr = PullRequest(number=64, url="https://github.com/o/r/pull/64")
    app.on_pull_request_panel_merge_requested(PullRequestPanel.MergeRequested(pr))

    assert moved_back == [project]
    assert app.session.root == project
    assert any(kind == "output" and "Merged #64 into main" in text for kind, text in events)
    assert any("removed worktree" in text for _, text in events)


def test_the_raaid_log_does_not_keep_main_behind(tmp_path):
    """Whyline writes the log itself, so it can't count as the user's unsaved work."""
    import subprocess

    from whyline.release.ready import default_run

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "T")
    log = tmp_path / ".whyline" / "raaid.jsonl"
    log.parent.mkdir()
    log.write_text("one\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "first")
    log.write_text("one\ntwo\n", encoding="utf-8")
    assert merge._is_clean(tmp_path, default_run)
    (tmp_path / "mine.txt").write_text("x", encoding="utf-8")
    assert not merge._is_clean(tmp_path, default_run)
