"""Console tests for ReleaseCleanupScreen."""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.app import App
from textual.widgets import Button, Static

from whyline import worktrees
from whyline.console.release_screens import ReleaseChoice, ReleaseCleanupScreen
from whyline.console.tui import WhylineConsoleApp
from whyline.release import engine as release_engine
from whyline.release import plan as release_plan


class _Host(App):
    pass


@pytest.mark.asyncio
async def test_release_cleanup_screen_shows_summary_and_runs_cleanup(tmp_path: Path) -> None:
    wt_path = tmp_path / "wt-1"
    wt_path.mkdir()
    candidates = release_plan.CleanupCandidates(
        branches=("relay/a", "relay/b"),
        worktrees=(worktrees.Worktree(wt_path, "relay/a", "relay", True),),
    )
    ran: list[release_plan.CleanupCandidates] = []

    def fake_cleanup(root: Path, cands: release_plan.CleanupCandidates) -> release_plan.CleanupResult:
        ran.append(cands)
        return release_plan.CleanupResult(
            removed_worktrees=(wt_path,),
            removed_branches=("relay/a", "relay/b"),
            errors=(),
        )

    app = _Host()
    async with app.run_test() as pilot:
        screen = ReleaseCleanupScreen(tmp_path, candidates, run_cleanup=fake_cleanup)
        app.push_screen(screen)
        await pilot.pause()

        summary = str(screen.query_one("#release-cleanup-summary", Static).render())
        assert summary == "2 merged branches and 1 worktrees can be removed"

        btn = screen.query_one("#release-cleanup-run", Button)
        assert not btn.disabled
        await pilot.click("#release-cleanup-run")
        await pilot.pause()

        assert ran == [candidates]
        assert btn.disabled
        status = str(screen.query_one("#release-cleanup-status", Static).render())
        assert "Removed 2 branches and 1 worktrees." in status


class _DoneEngine:
    def run(self, root, plan, **kwargs):
        return release_engine.Result("done", "")


async def _until(pilot, condition, tries=500):
    for _ in range(tries):
        if condition():
            return
        await pilot.pause(0.01)
    raise AssertionError("condition never became true")


@pytest.mark.asyncio
async def test_finished_release_opens_cleanup_screen_and_runs_cleanup(tmp_path: Path) -> None:
    wt_path = tmp_path / "wt-1"
    wt_path.mkdir()
    candidates = release_plan.CleanupCandidates(
        branches=("relay/a", "relay/b"),
        worktrees=(worktrees.Worktree(wt_path, "relay/a", "relay", True),),
    )
    ran: list[release_plan.CleanupCandidates] = []

    def fake_cleanup(root: Path, cands: release_plan.CleanupCandidates) -> release_plan.CleanupResult:
        ran.append(cands)
        return release_plan.CleanupResult(
            removed_worktrees=(wt_path,),
            removed_branches=("relay/a", "relay/b"),
            errors=(),
        )

    app = WhylineConsoleApp(root=tmp_path)
    app._release_engine = _DoneEngine()
    app._release_cleanup_candidates = lambda root, cfg, **kw: candidates
    app._release_run_cleanup = fake_cleanup

    async with app.run_test() as pilot:
        app._start_release(ReleaseChoice("1.2.3", "auto"))
        await _until(
            pilot,
            lambda: isinstance(app.screen, ReleaseCleanupScreen) and app.screen.is_mounted,
        )

        screen = app.screen
        assert isinstance(screen, ReleaseCleanupScreen)
        summary = str(screen.query_one("#release-cleanup-summary", Static).render())
        assert summary == "2 merged branches and 1 worktrees can be removed"

        await pilot.click("#release-cleanup-run")
        await pilot.pause()

        assert ran == [candidates]
        status = str(screen.query_one("#release-cleanup-status", Static).render())
        assert "Removed 2 branches and 1 worktrees." in status


@pytest.mark.asyncio
async def test_finished_release_skips_cleanup_screen_when_empty(tmp_path: Path) -> None:
    app = WhylineConsoleApp(root=tmp_path)
    app._release_engine = _DoneEngine()
    app._release_cleanup_candidates = lambda root, cfg, **kw: release_plan.CleanupCandidates()

    async with app.run_test() as pilot:
        app._start_release(ReleaseChoice("1.2.3", "auto"))
        await _until(pilot, lambda: not app._release_running())
        await pilot.pause()
        assert not isinstance(app.screen, ReleaseCleanupScreen)
