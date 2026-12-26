"""Tests for GIT-2: gitflow.before_start wired into CLI, Console, Auto, and Ideas."""

from __future__ import annotations

import argparse
import asyncio
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from whyline import cli, gitflow
from whyline.console import auto_run
from whyline.console.settings_screen import ProviderSettingsScreen
from whyline.console.tui import ConfirmScreen, FreshStartScreen, WhylineConsoleApp
from whyline.ideas import run as ideas_run
from whyline.ideas import store as ideas_store


def _patch_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


# --- 1. start_from_latest setting & before_start ---


def test_setting_off_skips_fetch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_home(monkeypatch, tmp_path)
    assert gitflow.start_from_latest() is True

    gitflow.save_start_from_latest(False)
    assert gitflow.start_from_latest() is False

    called: list[object] = []

    def fake_run(cmd, cwd):
        called.append(cmd)
        return gitflow.Result(0, "", "")

    def fake_fetch(root, branch):
        called.append(("fetch", branch))
        return gitflow.Result(0, "", "")

    fresh = gitflow.before_start(tmp_path, run=fake_run, fetch=fake_fetch)
    assert fresh.state == "current"
    assert called == []


def test_cli_relay_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys) -> None:
    _patch_home(monkeypatch, tmp_path)

    rc = cli.cmd_relay(argparse.Namespace(args=["settings"]))
    assert rc == 0
    assert "start_from_latest: on" in capsys.readouterr().out

    rc = cli.cmd_relay(argparse.Namespace(args=["settings", "start_from_latest", "off"]))
    assert rc == 0
    assert "start_from_latest: off" in capsys.readouterr().out
    assert gitflow.start_from_latest() is False

    rc = cli.cmd_relay(argparse.Namespace(args=["settings", "start_from_latest", "on"]))
    assert rc == 0
    assert "start_from_latest: on" in capsys.readouterr().out
    assert gitflow.start_from_latest() is True


# --- 2. CLI whyline relay start / resume ---


def test_cli_start_calls_before_start_once_and_resume_does_not(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
) -> None:
    _patch_home(monkeypatch, tmp_path)
    calls: list[Path] = []
    relay_calls: list[list[str]] = []

    monkeypatch.setattr(
        gitflow,
        "before_start",
        lambda root, **kw: (calls.append(Path(root)), gitflow.Fresh("updated", "Brought in 2 commits from GitHub"))[1],
    )
    monkeypatch.setattr(cli, "_commit_raaid_log", lambda argv: None)

    fake_relay_cli = MagicMock()
    fake_relay_cli.main.side_effect = lambda argv, prog=None: (relay_calls.append(list(argv)), 0)[1]
    monkeypatch.setitem(__import__("sys").modules, "whyline_relay.cli", fake_relay_cli)
    fake_pkg = MagicMock()
    fake_pkg.cli = fake_relay_cli
    monkeypatch.setitem(__import__("sys").modules, "whyline_relay", fake_pkg)

    rc = cli.cmd_relay(argparse.Namespace(args=["start", "--repo", str(tmp_path)]))
    assert rc == 0
    assert len(calls) == 1
    assert "Brought in 2 commits from GitHub" in capsys.readouterr().out
    assert relay_calls == [["start", "--repo", str(tmp_path)]]

    # resume must not call before_start
    rc = cli.cmd_relay(argparse.Namespace(args=["resume", "--repo", str(tmp_path)]))
    assert rc == 0
    assert len(calls) == 1


@pytest.mark.parametrize("state", ["behind_dirty", "diverged"])
def test_cli_start_refuses_stale_with_exit_2_and_stale_ok_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys, state: str
) -> None:
    _patch_home(monkeypatch, tmp_path)
    detail = "2 local commits aren't on GitHub" if state == "diverged" else "Behind origin/main with uncommitted changes: a.py"
    relay_calls: list[list[str]] = []

    monkeypatch.setattr(gitflow, "before_start", lambda root, **kw: gitflow.Fresh(state, detail))
    monkeypatch.setattr(cli, "_commit_raaid_log", lambda argv: None)

    fake_relay_cli = MagicMock()
    fake_relay_cli.main.side_effect = lambda argv, prog=None: (relay_calls.append(list(argv)), 0)[1]
    monkeypatch.setitem(__import__("sys").modules, "whyline_relay.cli", fake_relay_cli)
    fake_pkg = MagicMock()
    fake_pkg.cli = fake_relay_cli
    monkeypatch.setitem(__import__("sys").modules, "whyline_relay", fake_pkg)

    rc = cli.cmd_relay(argparse.Namespace(args=["start", "--repo", str(tmp_path)]))
    assert rc == 2
    out, err = capsys.readouterr()
    assert detail in out
    assert "Use --stale-ok to start anyway." in err
    assert relay_calls == []

    rc = cli.cmd_relay(argparse.Namespace(args=["start", "--stale-ok", "--repo", str(tmp_path)]))
    assert rc == 0
    assert relay_calls == [["start", "--repo", str(tmp_path)]]


# --- 3. Unattended: auto_run._launch ---


@pytest.mark.parametrize("state", ["behind_dirty", "diverged"])
def test_auto_run_pauses_on_stale_and_skips_on_resume(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str
) -> None:
    _patch_home(monkeypatch, tmp_path)
    calls: list[Path] = []
    launched: list[list[str]] = []
    detail = f"stale: {state}"

    monkeypatch.setattr(
        gitflow,
        "before_start",
        lambda root, **kw: (calls.append(Path(root)), gitflow.Fresh(state, detail))[1],
    )

    current = {"phase": "preflight"}
    result = auto_run._launch(current, root=tmp_path, launcher=launched.append, saved_phase="preflight")
    assert len(calls) == 1
    assert launched == []
    assert result["pause"]["reason"] == detail

    # saved_phase == "relay" (resume) does not call before_start
    result2 = auto_run._launch({"phase": "relay"}, root=tmp_path, launcher=launched.append, saved_phase="relay")
    assert len(calls) == 1
    assert result2["phase"] == "relay"


# --- 4. Unattended: ideas/run.py start_task ---


@pytest.mark.parametrize("state", ["behind_dirty", "diverged"])
def test_ideas_start_task_replies_with_detail_on_stale(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str
) -> None:
    _patch_home(monkeypatch, tmp_path)
    repo = tmp_path / "proj"
    repo.mkdir()
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row

    monkeypatch.setattr(ideas_run.setup, "list_repos", lambda c: {"proj": str(repo)})
    monkeypatch.setattr(ideas_run, "check_repo_clean_and_idle", lambda r, n: (True, None))

    fake_preflight = MagicMock()
    fake_preflight.run.return_value = []
    monkeypatch.setitem(__import__("sys").modules, "whyline_relay.preflight", fake_preflight)
    fake_pkg = MagicMock()
    fake_pkg.preflight = fake_preflight
    monkeypatch.setitem(__import__("sys").modules, "whyline_relay", fake_pkg)

    from whyline.ideas import assistant

    monkeypatch.setattr(assistant, "_active_or_configured_plan_file", lambda r: repo / "plan.md")

    detail = f"idea stale: {state}"
    calls: list[Path] = []
    monkeypatch.setattr(
        gitflow,
        "before_start",
        lambda root, **kw: (calls.append(Path(root)), gitflow.Fresh(state, detail))[1],
    )

    enqueued: list[tuple[int, str, str]] = []
    monkeypatch.setattr(
        ideas_run.bot,
        "_enqueue",
        lambda c, chat_id, kind, text, **kw: enqueued.append((chat_id, kind, text)),
    )

    launched: list[list[str]] = []
    res = ideas_run.start_task(
        conn, "proj", "T-1", chat_id=42, launcher=lambda argv: (launched.append(argv), 123)[1]
    )
    assert res.ok is False
    assert res.reason == detail
    assert len(calls) == 1
    assert launched == []
    assert enqueued == [(42, "message", detail)]


# --- 5. Console: FreshStartScreen dialog & _launch_relay & Settings ---


def test_console_launch_relay_dialog_choices_and_resume(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_home(monkeypatch, tmp_path)

    # Test FreshStartScreen widget buttons for behind_dirty vs diverged
    async def check_dialog(fresh: gitflow.Fresh, button_id: str, expected: str) -> None:
        from textual.app import App

        result: list[object] = []

        class Host(App):
            def on_mount(self) -> None:
                self.push_screen(FreshStartScreen(fresh), result.append)

        app = Host()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, FreshStartScreen)
            has_push = len(screen.query("#fresh-push")) > 0
            assert has_push == (fresh.state == "diverged")
            await pilot.click(f"#{button_id}")
            await pilot.pause()
        assert result == [expected]

    asyncio.run(check_dialog(gitflow.Fresh("behind_dirty", "dirty detail"), "fresh-anyway", "anyway"))
    asyncio.run(check_dialog(gitflow.Fresh("behind_dirty", "dirty detail"), "fresh-cancel", "cancel"))
    asyncio.run(check_dialog(gitflow.Fresh("diverged", "2 local commits"), "fresh-push", "push"))


def test_console_launch_relay_wires_before_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_home(monkeypatch, tmp_path)

    app = object.__new__(WhylineConsoleApp)
    app.session = MagicMock(root=tmp_path)
    app._relay = None
    app._files_on = False
    app._antigravity_ok = False
    events: list[tuple[str, str]] = []
    app.render_event = lambda ev: events.append((ev.kind, ev.text))
    app._refuse_in_home = lambda: False
    app._relay_running = lambda: False
    app._main = MagicMock()
    app._sync_mode_indicator = MagicMock()
    app._sync_relay_buttons = MagicMock()
    app._update_relay_controls = MagicMock()
    app._set_relay_thinking = MagicMock()
    app._start_relay_timer = MagicMock()
    app.call_from_thread = lambda fn, *a, **kw: fn(*a, **kw)

    started: list[list[str]] = []

    class FakeRelayProcess:
        def __init__(self, root, args, on_line, on_exit):
            self.args = list(args)

        def start(self):
            started.append(self.args)

        def running(self):
            return False

    from whyline.console import relay_ops, tui

    monkeypatch.setattr(tui, "RelayProcess", FakeRelayProcess)
    monkeypatch.setattr(relay_ops, "list_plans", lambda r: [tmp_path / "p.md"])
    monkeypatch.setattr(
        relay_ops,
        "current_roles",
        lambda r: {"implementer": "claude", "tester": "claude", "reviewer": "claude", "backup": ()},
    )
    monkeypatch.setattr(relay_ops, "live_run", lambda r: None)

    # 1. updated prints detail and starts; resume does not call before_start
    calls: list[Path] = []
    monkeypatch.setattr(
        gitflow,
        "before_start",
        lambda root, **kw: (calls.append(Path(root)), gitflow.Fresh("updated", "Brought in 1 commit from GitHub"))[1],
    )
    app._launch_relay(["start"])
    assert len(calls) == 1
    assert started == [["start"]]
    assert any("Brought in 1 commit from GitHub" in text for _, text in events)

    app._launch_relay(["resume"])
    assert len(calls) == 1
    assert started == [["start"], ["resume"]]

    # 2. diverged -> Push them first -> Confirm -> push -> freshen again -> start
    pushed_screens: list[tuple[object, object]] = []
    app.push_screen = lambda screen, cb=None: pushed_screens.append((screen, cb))

    responses = iter([
        gitflow.Fresh("diverged", "1 local commit isn't on GitHub"),
        gitflow.Fresh("current", "main is up to date"),
    ])
    monkeypatch.setattr(gitflow, "before_start", lambda root, **kw: next(responses))
    push_calls: list[Path] = []
    monkeypatch.setattr(
        gitflow, "push", lambda root, **kw: (push_calls.append(Path(root)), (True, ""))[1]
    )

    started.clear()
    app._launch_relay(["start"])
    assert started == []
    assert len(pushed_screens) == 1
    screen, cb = pushed_screens[0]
    assert isinstance(screen, FreshStartScreen)
    cb("push")
    assert len(pushed_screens) == 2
    confirm_screen, confirm_cb = pushed_screens[1]
    assert isinstance(confirm_screen, ConfirmScreen)
    confirm_cb(True)
    assert len(push_calls) == 1
    assert started == [["start"]]


def test_settings_screen_saves_start_from_latest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_home(monkeypatch, tmp_path)
    saved: list[bool] = []

    async def run() -> None:
        from textual.app import App

        class Host(App):
            def on_mount(self) -> None:
                self.push_screen(
                    ProviderSettingsScreen(
                        {},
                        lambda agent: {"available": False},
                        lambda values, completed: None,
                        start_from_latest=True,
                        save_start_from_latest=saved.append,
                    )
                )

        app = Host()
        async with app.run_test() as pilot:
            await pilot.pause()
            cb = app.screen.query_one("#ss-start-from-latest")
            assert cb.value is True
            cb.value = False
            await pilot.click("#ss-save")
            await pilot.pause()

    asyncio.run(run())
    assert saved == [False]
