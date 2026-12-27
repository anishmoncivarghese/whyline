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


def _plan(repo: Path, name: str = "login") -> Path:
    path = repo / "plans" / f"{name}.plan.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"# {name}\n\n- [ ] A-1: Do it\n", encoding="utf-8")
    return path


def _pr_mode(monkeypatch) -> None:
    monkeypatch.setattr(delivery, "deliver_as", lambda root, **kw: "pr")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@example.com")


def test_uncommitted_plan_and_setup_reach_the_new_worktree_committed(tmp_path, monkeypatch):
    repo, _ = _make_repo_with_origin(tmp_path, monkeypatch)
    _pr_mode(monkeypatch)
    plan = _plan(repo)
    config = repo / ".whyline" / "relay" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('plan = "plans/login.plan.md"\n', encoding="utf-8")

    launch = relay_process.prepare_worktree_launch(repo, ["start", "--plan", str(plan)])
    assert (launch.root / "plans/login.plan.md").read_text() == plan.read_text()
    assert (launch.root / ".whyline/relay/config.toml").is_file()
    # The relay refuses a tree with changes, and an absolute path would name the wrong copy
    assert _git(launch.root, "status", "--porcelain") == ""
    assert launch.args[launch.args.index("--plan") + 1] == "plans/login.plan.md"
    assert launch.args.count("--plan") == 1


def test_a_reused_worktree_keeps_its_ticked_plan(tmp_path, monkeypatch):
    repo, _ = _make_repo_with_origin(tmp_path, monkeypatch)
    _pr_mode(monkeypatch)
    _plan(repo)
    args = ["start", "--plan", "plans/login.plan.md"]
    wt = relay_process.prepare_worktree_launch(repo, args).root
    ticked = (wt / "plans/login.plan.md").read_text().replace("[ ]", "[x]")
    (wt / "plans/login.plan.md").write_text(ticked, encoding="utf-8")
    assert relay_process.prepare_worktree_launch(repo, args).root.resolve() == wt.resolve()
    assert (wt / "plans/login.plan.md").read_text() == ticked


def test_this_runs_choices_reach_the_worktree(tmp_path, monkeypatch):
    repo, _ = _make_repo_with_origin(tmp_path, monkeypatch)
    _pr_mode(monkeypatch)
    _plan(repo)
    delivery.save_who_merges("auto")
    delivery.save_run_who_merges(repo, "you")
    roles = repo / ".whyline" / "relay" / "active-roles.json"
    roles.write_text("{}", encoding="utf-8")
    args = ["start", "--plan", "plans/login.plan.md"]

    wt = relay_process.prepare_worktree_launch(repo, args).root
    assert delivery.run_who_merges(wt) == "you"  # or it would merge without the user
    assert (wt / ".whyline/relay/active-roles.json").is_file()
    assert _git(wt, "status", "--porcelain") == ""

    delivery.clear_run_who_merges(repo)
    relay_process.prepare_worktree_launch(repo, args)
    assert delivery.run_who_merges(wt) == "auto"


def test_plan_commits_not_on_github_go_into_the_plans_branch(tmp_path, monkeypatch):
    repo, _ = _make_repo_with_origin(tmp_path, monkeypatch)
    _pr_mode(monkeypatch)
    _plan(repo)
    _git(repo, "add", "plans")
    _git(repo, "commit", "-m", "docs: plan")
    fresh = gitflow.before_start(repo)
    assert gitflow.may_start(fresh)
    assert "pull request will include it" in fresh.detail
    wt = relay_process.prepare_worktree_launch(repo, ["start", "--plan", "plans/login.plan.md"]).root
    assert _git(wt, "rev-parse", "HEAD") == _git(repo, "rev-parse", "HEAD")


def test_background_relays_stay_in_the_folder_their_job_follows(tmp_path, monkeypatch):
    from whyline.ideas import run as ideas_run

    repo, _ = _make_repo_with_origin(tmp_path, monkeypatch)
    _pr_mode(monkeypatch)
    seen: dict = {}
    with monkeypatch.context() as patch:
        patch.setattr(ideas_run.subprocess, "Popen",
                      lambda command, **options: (seen.update(options), SimpleNamespace(pid=1))[1])
        ideas_run._spawn_relay(repo, ["start"])
    monkeypatch.setenv(relay_process.IN_PLACE_ENV, seen["env"][relay_process.IN_PLACE_ENV])
    launch = relay_process.prepare_worktree_launch(repo, ["start", "--plan", "plans/login.plan.md"])
    assert launch.root == repo and launch.switched is False
    assert worktrees.list_all(repo) == []


class _IdleRelay:
    def __init__(self, root, args, *, on_line, on_exit, **kw):
        self.root, self.args = root, list(args)

    def start(self):
        pass

    def running(self):
        return True

    def stop_following(self):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize("finished", [True, False])
async def test_relay_ending_after_back_uses_its_own_worktree(tmp_path, monkeypatch, finished):
    repo, _ = _make_repo_with_origin(tmp_path, monkeypatch)
    _pr_mode(monkeypatch)
    plan = _plan(repo)
    if finished:
        plan.write_text(plan.read_text().replace("[ ]", "[x]"), encoding="utf-8")
    monkeypatch.setattr(gitflow, "before_start", lambda root: gitflow.Fresh("current"))
    monkeypatch.setattr(relay_ops, "current_roles", lambda root: {
        "implementer": "claude", "tester": "codex", "reviewer": "claude", "backup": []})
    monkeypatch.setattr(relay_ops, "live_run", lambda root: None)
    monkeypatch.setattr(relay_ops, "resolve_mode", lambda root: "ask")
    monkeypatch.setattr("whyline.console.tui.RelayProcess", _IdleRelay)

    app = WhylineConsoleApp(root=repo)
    async with app.run_test() as pilot:
        await pilot.pause()
        opened: list[Path] = []
        released: list[bool] = []
        monkeypatch.setattr(app, "_open_plan_pr_after_relay",
                            lambda mode, root=None: opened.append(root))
        monkeypatch.setattr(app, "_release_after_plan", lambda *a, **k: released.append(True))
        app._launch_relay(["start", "--plan", "plans/login.plan.md"])
        await pilot.pause()
        wt = app.session.root
        app._back_to_project()
        await pilot.pause()
        assert app.session.root.resolve() == repo.resolve()

        text = "Plan complete.\n" if finished else "Paused: needs you\n"
        app._relay_finished(0 if finished else 2, text)
        await pilot.pause()
        assert released == []  # never offer to release the project folder instead
        if finished:
            assert opened == [wt]
            assert app.session.root.resolve() == repo.resolve()
        else:
            assert opened == []
            assert app.session.root.resolve() == wt.resolve()
            assert app._worktree_project.resolve() == repo.resolve()


@pytest.mark.asyncio
async def test_why_rerun_and_ask_use_the_failed_run(tmp_path, monkeypatch):
    from whyline.console.pr_panel import PullRequestPanel
    from whyline.release import ci_failure, pullrequest

    repo, _ = _make_repo_with_origin(tmp_path, monkeypatch)
    failure = ci_failure.Failure(cause=ci_failure.TIMEOUT, run_id="77", job="test (macos)")
    monkeypatch.setattr(pullrequest, "failed_run", lambda root, number, *, run: "77")
    monkeypatch.setattr(ci_failure, "diagnose", lambda root, run_id, *, run: failure)
    reruns: list[str] = []
    monkeypatch.setattr(ci_failure, "rerun", lambda root, f, *, run: reruns.append(f.run_id))

    app = WhylineConsoleApp(root=repo)
    async with app.run_test() as pilot:
        await pilot.pause()
        said: list[str] = []
        asked: list[str] = []
        monkeypatch.setattr(app, "render_event", lambda event: said.append(event.text))
        monkeypatch.setattr(app, "_ask_about_failure", lambda root, f, run: asked.append(f.run_id))
        pr = pullrequest.PullRequest(9, "u")
        for action in ("why", "rerun", "ask"):
            app.on_pull_request_panel_rcr_requested(PullRequestPanel.RcrRequested(action, pr, ["test"]))
            for _ in range(2):  # rerun starts a second worker
                await app.workers.wait_for_complete()
                await pilot.pause()
        assert any("ran past its time limit" in text for text in said)
        assert reruns == ["77"]
        assert any("Rerunning the failed checks" in text for text in said)
        assert asked == ["77"]
