"""Tests for delivery mode (`deliver_as`), merge ownership (`who_merges`), CLI and Console."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.app import App
from textual.widgets import Button, RadioButton, Select, Static

from whyline import cli, delivery, gitflow
from whyline.console import relay_ops
from whyline.console.relay_screens import RelaySetupScreen
from whyline.console.settings_screen import ProviderSettingsScreen
from whyline.release import config as release_config
from whyline.release import plan as release_plan


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )


def _init_repo(path: Path, *, github_remote: bool = False) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "init")
    if github_remote:
        _git(path, "remote", "add", "origin", "https://github.com/example/repo.git")
        sha = _git(path, "rev-parse", "HEAD").stdout.strip()
        _git(path, "update-ref", "refs/remotes/origin/main", sha)
    return path


def test_straight_to_main_is_unchanged(tmp_path: Path) -> None:
    """With `direct`, relay start argv and release step ids match today's fixed lists."""
    repo = _init_repo(tmp_path / "repo", github_remote=False)
    delivery.save_deliver_as(repo, "direct")
    assert delivery.deliver_as(repo) == "direct"

    plan_file = repo / "plans" / "demo.plan.md"
    assert relay_ops.start_args(repo, plan_file) == ["start"]

    cfg = release_config.ReleaseConfig(branch="main")

    def fake_run(cmd: list[str], cwd: Path | None = None, **_kwargs: object) -> SimpleNamespace:
        if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return SimpleNamespace(returncode=0, stdout="main\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    built = release_plan.build(repo, cfg, "1.0.0", run=fake_run)
    step_ids = [step.id for step in built.steps]
    assert step_ids == [
        "ready",
        "version",
        "notes",
        "commit",
        "checks",
        "push",
        "ci",
        "tag",
        "github_release",
        "after",
    ]


def test_deliver_as_defaults_on_and_off_github(tmp_path: Path) -> None:
    on_gh = _init_repo(tmp_path / "on-gh", github_remote=True)
    off_gh = _init_repo(tmp_path / "off-gh", github_remote=False)

    assert delivery.deliver_as(on_gh) == "pr"
    assert delivery.deliver_as(off_gh) == "direct"


def test_saved_pr_off_github_reads_as_direct(tmp_path: Path) -> None:
    off_gh = _init_repo(tmp_path / "off-gh", github_remote=False)
    toml_path = off_gh / ".whyline" / "delivery.toml"
    toml_path.parent.mkdir(parents=True, exist_ok=True)
    toml_path.write_text('deliver = "pr"\n', encoding="utf-8")

    assert delivery.deliver_as(off_gh) == "direct"


def test_save_deliver_as_refuses_pr_off_github(tmp_path: Path) -> None:
    off_gh = _init_repo(tmp_path / "off-gh", github_remote=False)
    expected_reason = gitflow.on_github(off_gh)
    assert expected_reason

    with pytest.raises(ValueError) as exc_info:
        delivery.save_deliver_as(off_gh, "pr")
    assert expected_reason in str(exc_info.value)


def test_save_deliver_as_and_who_merges_refuse_unknown_values(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo", github_remote=True)

    with pytest.raises(ValueError) as exc_deliver:
        delivery.save_deliver_as(repo, "banana")
    assert "banana" in str(exc_deliver.value)

    with pytest.raises(ValueError) as exc_who:
        delivery.save_who_merges("robot", base=tmp_path)
    assert "robot" in str(exc_who.value)

    with pytest.raises(ValueError) as exc_run:
        delivery.save_run_who_merges(repo, "wizard")
    assert "wizard" in str(exc_run.value)


def test_who_merges_global_and_per_run_override_ignored_by_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    repo = _init_repo(tmp_path / "repo", github_remote=True)

    assert delivery.who_merges() == "you"
    assert delivery.run_who_merges(repo) == "you"

    delivery.save_who_merges("auto")
    assert (home / ".whyline" / "delivery.json").exists()
    assert delivery.who_merges() == "auto"
    assert delivery.run_who_merges(repo) == "auto"

    delivery.save_run_who_merges(repo, "you")
    assert delivery.run_who_merges(repo) == "you"
    assert delivery.who_merges() == "auto"
    assert delivery.run_who_merges_path(repo).exists()

    # Must be ignored by git so it never dirties the working tree.
    status = _git(repo, "status", "--porcelain").stdout.strip()
    assert status == ""


def test_cli_saves_through_delivery_functions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    repo = _init_repo(tmp_path / "repo", github_remote=True)
    monkeypatch.chdir(repo)

    deliver_calls: list[tuple[Path, str]] = []
    real_save_deliver = delivery.save_deliver_as

    def spy_save_deliver(root: Path | str, value: str, **kwargs: object) -> str:
        deliver_calls.append((Path(root), value))
        return real_save_deliver(root, value, **kwargs)

    who_calls: list[str] = []
    real_save_who = delivery.save_who_merges

    def spy_save_who(value: str, **kwargs: object) -> str:
        who_calls.append(value)
        return real_save_who(value, **kwargs)

    monkeypatch.setattr(delivery, "save_deliver_as", spy_save_deliver)
    monkeypatch.setattr(delivery, "save_who_merges", spy_save_who)

    assert cli.main(["relay", "settings", "deliver", "direct"]) == 0
    assert deliver_calls == [(repo, "direct")]
    assert delivery.deliver_as(repo) == "direct"
    assert "deliver: direct" in capsys.readouterr().out

    assert cli.main(["settings", "who-merges", "auto"]) == 0
    assert who_calls == ["auto"]
    assert delivery.who_merges() == "auto"
    assert "who_merges: auto" in capsys.readouterr().out

    # Invalid values return non-zero.
    assert cli.main(["relay", "settings", "deliver", "nope"]) != 0
    assert cli.main(["settings", "who-merges", "nope"]) != 0


def test_settings_screen_saves_who_merges_through_delivery_function(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    saved_calls: list[str] = []
    real_save = delivery.save_who_merges

    def spy_save(value: str) -> str:
        saved_calls.append(value)
        return real_save(value)

    async def run() -> None:
        app = App()
        screen = ProviderSettingsScreen(
            {},
            lambda _agent: {},
            lambda _vals, _comp: None,
            who_merges=delivery.who_merges(),
            save_who_merges=spy_save,
        )
        async with app.run_test() as pilot:
            app.push_screen(screen)
            await pilot.pause()
            select = screen.query_one("#ss-who-merges", Select)
            assert select.value == "you"
            select.value = "auto"
            await pilot.pause()
            screen.query_one("#ss-save", Button).press()
            await pilot.pause()

    asyncio.run(run())
    assert saved_calls == ["auto"]
    assert delivery.who_merges() == "auto"


def test_relay_setup_screen_disables_pr_off_github_and_saves_through_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    delivery.save_who_merges("auto")

    off_gh = _init_repo(tmp_path / "off-gh", github_remote=False)
    on_gh = _init_repo(tmp_path / "on-gh", github_remote=True)

    # Stub relay_ops so RelaySetupScreen mounts without external tools.
    monkeypatch.setattr(
        relay_ops,
        "cached_agent_status",
        lambda _root: {"claude": {"enabled": True, "available": True}},
    )
    monkeypatch.setattr(relay_ops, "setup_choice_agents", lambda _r, _s: ["claude"])
    monkeypatch.setattr(relay_ops, "read_agent_model", lambda _r, _a: "")
    monkeypatch.setattr(
        relay_ops,
        "current_roles",
        lambda _r: {
            "implementer": "claude",
            "tester": "claude",
            "reviewer": "claude",
            "backup": [],
        },
    )
    monkeypatch.setattr(relay_ops, "roles_configured", lambda _r: False)
    monkeypatch.setattr(relay_ops, "list_plans", lambda _r: [])
    monkeypatch.setattr(relay_ops, "configured_plan", lambda _r: None)
    monkeypatch.setattr(relay_ops, "agent_readiness", lambda _r: [])
    monkeypatch.setattr(relay_ops, "release_role", lambda _r: "human")
    monkeypatch.setattr(relay_ops, "relay_timeout", lambda _r: 30)
    monkeypatch.setattr(relay_ops, "setup_max_rounds", lambda _r: 24)
    monkeypatch.setattr(relay_ops, "saved_max_rounds", lambda _r: 24)
    monkeypatch.setattr(relay_ops, "live_run", lambda _r: None)
    monkeypatch.setattr(relay_ops, "resolve_mode", lambda _r: "review")
    monkeypatch.setattr(relay_ops, "relay_test_command", lambda _r: ("", False))
    monkeypatch.setattr(relay_ops, "cached_model_options", lambda _a: [])
    monkeypatch.setattr(relay_ops, "antigravity_models_status", lambda: "ok")
    monkeypatch.setattr(relay_ops, "save_roles", lambda *_a, **_kw: {})
    monkeypatch.setattr(relay_ops, "save_release", lambda *_a, **_kw: None)
    monkeypatch.setattr(relay_ops, "prepare_agents", lambda *_a, **_kw: None)
    monkeypatch.setattr(relay_ops, "run_checks", lambda *_a, **_kw: [])
    monkeypatch.setattr(relay_ops, "round_cap_checks", lambda *_a, **_kw: [])

    # 1. Off GitHub: PR radio button is disabled and reason is shown; Who merges defaults to global ("auto").
    async def check_off_github() -> None:
        app = App()
        screen = RelaySetupScreen(off_gh)
        async with app.run_test() as pilot:
            app.push_screen(screen)
            await pilot.pause()
            pr_btn = screen.query_one("#rs-deliver-pr", RadioButton)
            direct_btn = screen.query_one("#rs-deliver-direct", RadioButton)
            pr_hint = str(screen.query_one("#rs-deliver-pr-hint", Static).render())
            who_select = screen.query_one("#rs-who-merges", Select)
            assert pr_btn.disabled is True
            assert direct_btn.value is True
            assert gitflow.on_github(off_gh) in pr_hint
            assert who_select.value == "auto"

    asyncio.run(check_off_github())

    # 2. On GitHub: switching to direct + you and running Check saves via delivery functions.
    deliver_calls: list[tuple[Path, str]] = []
    run_who_calls: list[tuple[Path, str]] = []
    real_save_deliver = delivery.save_deliver_as
    real_save_run_who = delivery.save_run_who_merges

    monkeypatch.setattr(
        delivery,
        "save_deliver_as",
        lambda r, v: (deliver_calls.append((Path(r), v)), real_save_deliver(r, v))[1],
    )
    monkeypatch.setattr(
        delivery,
        "save_run_who_merges",
        lambda r, v: (run_who_calls.append((Path(r), v)), real_save_run_who(r, v))[1],
    )

    async def check_on_github_save() -> None:
        app = App()
        screen = RelaySetupScreen(on_gh)
        async with app.run_test() as pilot:
            app.push_screen(screen)
            await pilot.pause()
            pr_btn = screen.query_one("#rs-deliver-pr", RadioButton)
            direct_btn = screen.query_one("#rs-deliver-direct", RadioButton)
            who_select = screen.query_one("#rs-who-merges", Select)
            assert pr_btn.disabled is False
            assert pr_btn.value is True
            direct_btn.value = True
            who_select.value = "you"
            await pilot.pause()
            screen._check()
            for _ in range(20):
                await pilot.pause(0.05)
                if deliver_calls and run_who_calls:
                    break

    asyncio.run(check_on_github_save())
    assert deliver_calls == [(on_gh, "direct")]
    assert run_who_calls == [(on_gh, "you")]
    assert delivery.deliver_as(on_gh) == "direct"
    assert delivery.run_who_merges(on_gh) == "you"
    assert delivery.who_merges() == "auto"
