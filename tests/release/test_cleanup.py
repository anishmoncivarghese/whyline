"""Tests for post-release cleanup of merged relay branches and clean worktrees."""

from __future__ import annotations

import threading
from pathlib import Path

from whyline import worktrees
from whyline.release import config as release_config
from whyline.release import plan as release_plan
from whyline.release import ready as release_ready


def _fake_runner(
    *,
    current_branch: str = "main",
    relay_branches: list[str] | None = None,
    merged_branches: set[str] | None = None,
    dirty_paths: set[Path] | None = None,
    on_github: bool = True,
):
    merged = merged_branches or set()
    dirty = {p.resolve() for p in (dirty_paths or set())}
    calls: list[tuple[list[str], Path]] = []

    def run(cmd: list[str], *, cwd: Path | str | None = None, env=None, timeout: float = 30.0):
        cwd_path = Path(cwd) if cwd is not None else Path(".")
        calls.append((list(cmd), cwd_path))
        if cmd[:3] == ["git", "remote", "get-url"]:
            return (
                release_ready.Result(0, "https://github.com/owner/repo.git\n", "")
                if on_github
                else release_ready.Result(1, "", "no remote")
            )
        if cmd[:2] == ["gh", "auth"]:
            return (
                release_ready.Result(0, "Logged in\n", "")
                if on_github
                else release_ready.Result(1, "", "not logged in")
            )
        if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return release_ready.Result(0, f"{current_branch}\n", "")
        if cmd[:2] == ["git", "for-each-ref"]:
            text = "\n".join(relay_branches or []) + ("\n" if relay_branches else "")
            return release_ready.Result(0, text, "")
        if cmd[:3] == ["git", "merge-base", "--is-ancestor"]:
            branch = cmd[3]
            return release_ready.Result(0, "", "") if branch in merged else release_ready.Result(1, "", "")
        if cmd[:3] == ["git", "status", "--porcelain"]:
            return (
                release_ready.Result(0, " M dirty.txt\n", "")
                if cwd_path.resolve() in dirty
                else release_ready.Result(0, "", "")
            )
        if cmd[:3] == ["git", "branch", "-d"]:
            return release_ready.Result(0, f"Deleted branch {cmd[3]}\n", "")
        return release_ready.Result(0, "", "")

    return run, calls


def test_only_merged_branches_and_clean_merged_worktrees_listed(tmp_path: Path) -> None:
    wt_clean = tmp_path / "wt-clean"
    wt_dirty = tmp_path / "wt-dirty"
    wt_unmerged = tmp_path / "wt-unmerged"
    wt_plan = tmp_path / "wt-plan"
    for p in (wt_clean, wt_dirty, wt_unmerged, wt_plan):
        p.mkdir()

    run, _ = _fake_runner(
        current_branch="main",
        relay_branches=["relay/merged-a", "relay/unmerged-b"],
        merged_branches={"relay/merged-a", "relay/wt-clean", "relay/wt-dirty"},
        dirty_paths={wt_dirty},
    )
    wts = [
        worktrees.Worktree(wt_clean, "relay/wt-clean", "relay", True),
        worktrees.Worktree(wt_dirty, "relay/wt-dirty", "relay", True),
        worktrees.Worktree(wt_unmerged, "relay/wt-unmerged", "relay", True),
        worktrees.Worktree(wt_plan, "plan/other", "plan", True),
    ]
    cfg = release_config.ReleaseConfig(branch="main")
    candidates = release_plan.cleanup_candidates(
        tmp_path, cfg, run=run, list_worktrees=lambda _: wts
    )

    assert candidates.branches == ("relay/merged-a",)
    assert candidates.worktrees == (wts[0],)
    assert candidates.summary() == "1 merged branches and 1 worktrees can be removed"


def test_current_branch_is_never_listed(tmp_path: Path) -> None:
    wt_other = tmp_path / "wt-other"
    wt_other.mkdir()
    run, _ = _fake_runner(
        current_branch="relay/current",
        relay_branches=["relay/current", "relay/other"],
        merged_branches={"relay/current", "relay/other"},
    )
    wts = [
        worktrees.Worktree(tmp_path, "relay/current", "relay", True),
        worktrees.Worktree(wt_other, "relay/current", "relay", True),
    ]
    cfg = release_config.ReleaseConfig(branch="main")
    candidates = release_plan.cleanup_candidates(
        tmp_path, cfg, run=run, list_worktrees=lambda _: wts
    )

    assert candidates.branches == ("relay/other",)
    assert candidates.worktrees == ()


def test_run_cleanup_uses_git_branch_d_and_worktrees_remove_only(tmp_path: Path) -> None:
    wt_path = tmp_path / "wt-clean"
    wt_path.mkdir()
    wt = worktrees.Worktree(wt_path, "relay/done", "relay", True)
    candidates = release_plan.CleanupCandidates(
        branches=("relay/done", "relay/old"),
        worktrees=(wt,),
    )
    run, calls = _fake_runner()
    removed_wts: list[tuple[Path, Path]] = []

    def fake_remove(root: Path, path: Path) -> None:
        removed_wts.append((root, path))

    result = release_plan.run_cleanup(
        tmp_path, candidates, run=run, remove_worktree=fake_remove
    )

    assert result.errors == ()
    assert result.removed_worktrees == (wt_path,)
    assert result.removed_branches == ("relay/done", "relay/old")
    assert removed_wts == [(tmp_path, wt_path)]
    branch_cmds = [cmd for cmd, _ in calls if cmd[:2] == ["git", "branch"]]
    assert branch_cmds == [
        ["git", "branch", "-d", "relay/done"],
        ["git", "branch", "-d", "relay/old"],
    ]
    assert all("-D" not in cmd for cmd in branch_cmds)


def test_straight_to_main_shows_no_cleanup_line(tmp_path: Path) -> None:
    (tmp_path / ".whyline").mkdir()
    (tmp_path / ".whyline" / "delivery.toml").write_text('deliver = "direct"\n', encoding="utf-8")

    run, _ = _fake_runner(
        current_branch="main",
        relay_branches=["relay/merged-a"],
        merged_branches={"relay/merged-a"},
    )
    cfg = release_config.ReleaseConfig(branch="main")
    candidates = release_plan.cleanup_candidates(tmp_path, cfg, run=run, list_worktrees=lambda _: [])
    assert candidates.empty
    assert candidates.summary() == ""

    messages: list[str] = []
    built = release_plan.build(
        tmp_path,
        cfg,
        "1.0.0",
        run=run,
        telegram_target=lambda: None,
        say=messages.append,
    )
    after_step = next(s for s in built.steps if s.id == "after")
    after_step.run(threading.Event())
    assert not any("can be removed" in m for m in messages)


def test_after_step_announces_cleanup_summary(tmp_path: Path, monkeypatch) -> None:
    run, _ = _fake_runner(
        current_branch="main",
        relay_branches=["relay/merged-a", "relay/merged-b"],
        merged_branches={"relay/merged-a", "relay/merged-b"},
    )
    monkeypatch.setattr(worktrees, "list_all", lambda _: [])
    cfg = release_config.ReleaseConfig(branch="main")
    messages: list[str] = []
    built = release_plan.build(
        tmp_path,
        cfg,
        "1.0.0",
        run=run,
        telegram_target=lambda: None,
        say=messages.append,
    )
    after_step = next(s for s in built.steps if s.id == "after")
    after_step.run(threading.Event())
    assert "2 merged branches and 0 worktrees can be removed" in messages
