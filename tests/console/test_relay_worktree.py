from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from whyline import cli, delivery, gitflow, worktrees
from whyline.console import relay_ops, relay_process
from whyline.console.tui import WhylineConsoleApp


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _make_repo_with_origin(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    monkeypatch.setenv("WHYLINE_HOME", str(tmp_path / "whyline-home"))
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    repo = tmp_path / "myproj"
    _git(tmp_path, "clone", str(origin), str(repo))
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("# hi\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial")
    _git(repo, "push", "-u", "origin", "main")
    _git(repo, "remote", "set-head", "origin", "main")
    return repo, origin


def test_pr_start_makes_worktree_from_origin_main_and_adds_branch(tmp_path, monkeypatch):
    repo, _ = _make_repo_with_origin(tmp_path, monkeypatch)
    monkeypatch.setattr(delivery, "deliver_as", lambda root: "pr")
    monkeypatch.setattr(gitflow, "default_branch", lambda root: "main")

    launch = relay_process.prepare_worktree_launch(repo, ["start", "--plan", "plans/login.plan.md"])
    assert launch.switched is True
    assert launch.root != repo
    assert launch.root.is_dir()
    assert launch.plan == "login"
    assert launch.branch == "relay/login"
    assert "--branch" in launch.args
    assert launch.args[launch.args.index("--branch") + 1] == "relay/login"
    assert _git(launch.root, "rev-parse", "HEAD") == _git(repo, "rev-parse", "origin/main")
    assert _git(launch.root, "rev-parse", "--abbrev-ref", "HEAD") == "relay/login"

    # A second start reuses the existing worktree
    again = relay_process.prepare_worktree_launch(repo, ["start", "--plan", "plans/login.plan.md"])
    assert again.switched is True
    assert again.root.resolve() == launch.root.resolve()
    assert again.branch == "relay/login"


def test_resume_stays_in_worktree(tmp_path, monkeypatch):
    repo, _ = _make_repo_with_origin(tmp_path, monkeypatch)
    monkeypatch.setattr(delivery, "deliver_as", lambda root: "pr")
    monkeypatch.setattr(gitflow, "default_branch", lambda root: "main")

    started = relay_process.prepare_worktree_launch(repo, ["start", "--plan", "plans/login.plan.md"])
    # Resuming while already in the worktree stays there without adding --branch
    resumed_in_wt = relay_process.prepare_worktree_launch(started.root, ["resume"])
    assert resumed_in_wt.root.resolve() == started.root.resolve()
    assert resumed_in_wt.args == ["resume"]
    assert resumed_in_wt.switched is False

    # Resuming from the main project switches into the existing worktree
    resumed_from_proj = relay_process.prepare_worktree_launch(repo, ["resume"])
    assert resumed_from_proj.root.resolve() == started.root.resolve()
    assert resumed_from_proj.switched is True
    assert resumed_from_proj.args == ["resume"]


def test_direct_delivery_takes_todays_path(tmp_path, monkeypatch):
    repo, _ = _make_repo_with_origin(tmp_path, monkeypatch)
    monkeypatch.setattr(delivery, "deliver_as", lambda root: "direct")

    launch = relay_process.prepare_worktree_launch(repo, ["start", "--plan", "plans/login.plan.md"])
    assert launch.switched is False
    assert launch.root == repo
    assert launch.args == ["start", "--plan", "plans/login.plan.md"]
    assert worktrees.list_all(repo) == []


def test_cli_relay_start_pr_makes_worktree_and_prints_path(tmp_path, monkeypatch, capsys):
    repo, _ = _make_repo_with_origin(tmp_path, monkeypatch)
    monkeypatch.setattr(delivery, "deliver_as", lambda root: "pr")
    monkeypatch.setattr(gitflow, "before_start", lambda root: gitflow.Fresh("current"))
    monkeypatch.setattr(gitflow, "default_branch", lambda root: "main")
    monkeypatch.setattr(cli, "_commit_raaid_log", lambda argv: None)

    seen: list[list[str]] = []
    import whyline_relay.cli as relay_cli

    monkeypatch.setattr(relay_cli, "main", lambda argv, prog="": (seen.append(list(argv)), 0)[1])

    rc = cli.cmd_relay(SimpleNamespace(args=["start", "--plan", "plans/login.plan.md", "--repo", str(repo)]))
    assert rc == 0
    out = capsys.readouterr().out
    wt = worktrees.for_plan(repo, "login")
    assert wt is not None
    assert str(wt.path) in out
    assert len(seen) == 1
    assert "--branch" in seen[0]
    assert seen[0][seen[0].index("--branch") + 1] == "relay/login"
    assert "--repo" in seen[0]
    assert Path(seen[0][seen[0].index("--repo") + 1]).resolve() == wt.path.resolve()


@pytest.mark.asyncio
async def test_console_moves_into_worktree_and_back_returns(tmp_path, monkeypatch):
    repo, _ = _make_repo_with_origin(tmp_path, monkeypatch)
    monkeypatch.setattr(delivery, "deliver_as", lambda root: "pr")
    monkeypatch.setattr(gitflow, "before_start", lambda root: gitflow.Fresh("current"))
    monkeypatch.setattr(gitflow, "default_branch", lambda root: "main")
    monkeypatch.setattr(relay_ops, "current_roles", lambda root: {"implementer": "claude", "tester": "codex", "reviewer": "claude", "backup": []})
    monkeypatch.setattr(relay_ops, "live_run", lambda root: None)

    started_procs: list[tuple[Path, list[str]]] = []

    class FakeRelayProcess:
        def __init__(self, root, args, *, on_line, on_exit, **kw):
            self.root = root
            self.args = list(args)
            self._running = False

        def start(self):
            self._running = True
            started_procs.append((self.root, self.args))

        def running(self):
            return self._running

        def stop_following(self):
            pass

    monkeypatch.setattr("whyline.console.tui.RelayProcess", FakeRelayProcess)

    app = WhylineConsoleApp(root=repo)
    async with app.run_test() as pilot:
        await pilot.pause()
        app._launch_relay(["start", "--plan", "plans/login.plan.md"])
        await pilot.pause()

        wt = worktrees.for_plan(repo, "login")
        assert wt is not None
        assert app.session.root.resolve() == wt.path.resolve()
        assert len(started_procs) == 1
        assert started_procs[0][0].resolve() == wt.path.resolve()
        assert "--branch" in started_procs[0][1]
        assert app.query_one("#plan-worktree-bar").display is True
        assert f"Plan worktree: login · {wt.path}" in str(app.query_one("#plan-worktree-label").render())
        assert str(app.query_one("#plan-worktree-back").label) == f"Back to {repo.name}"

        # Click Back to <project>: switches back without stopping the relay
        await pilot.click("#plan-worktree-back")
        await pilot.pause()
        assert app.session.root.resolve() == repo.resolve()
        assert app._relay is not None and app._relay.running() is True
        # Now back in project while plan worktree exists: shows "<plan> is running in its worktree" with "Open it"
        assert app.query_one("#plan-worktree-bar").display is True
        assert "login is running in its worktree" in str(app.query_one("#plan-worktree-label").render())
        assert app.query_one("#plan-worktree-open").display is True

        # Click Open it: returns to the worktree
        await pilot.click("#plan-worktree-open")
        await pilot.pause()
        assert app.session.root.resolve() == wt.path.resolve()
