"""Tests for Settings → Claude connector screen."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from textual.widgets import Input, Static

from whyline.connector import agents, claude_app, jobs, settings
from whyline.console import tui
from whyline.console.connector_screen import ConfirmRemoveScreen, ConnectorScreen
from whyline.console.settings_screen import PROVIDERS, ProviderSettingsScreen

pytestmark = pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed")


class _Host(tui.App):
    def compose(self):
        yield tui.Static("host")


def _patch_defaults(monkeypatch, tmp_path: Path, *, app_status: claude_app.AppStatus | None = None):
    status_val = app_status or claude_app.AppStatus(
        state="not added",
        whyline_path=None,
        path_saved_at=None,
    )
    monkeypatch.setattr(claude_app, "status", lambda: status_val)
    monkeypatch.setattr(
        agents,
        "readiness",
        lambda: [
            agents.AgentStatus("claude", True, ""),
            agents.AgentStatus("codex", False, "not installed"),
        ],
    )
    monkeypatch.setattr(settings, "projects", lambda: {"demo": tmp_path})
    monkeypatch.setattr(settings, "load", lambda: settings.ConnectorSettings(3, 10))
    monkeypatch.setattr(jobs, "_log_path", lambda: tmp_path / "log.jsonl")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "whyline_path"),
    [
        ("added", "/usr/local/bin/whyline"),
        ("not added", None),
        ("points elsewhere", "/old/bin/whyline"),
        ("unreadable", None),
    ],
)
async def test_each_status_rendered(monkeypatch, tmp_path: Path, state: str, whyline_path: str | None):
    _patch_defaults(
        monkeypatch,
        tmp_path,
        app_status=claude_app.AppStatus(
            state=state,
            whyline_path=whyline_path,
            path_saved_at="2026-12-21T10:00:00+00:00",
        ),
    )
    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = ConnectorScreen()
        app.push_screen(screen)
        await pilot.pause()

        status_text = str(screen.query_one("#cc-status", Static).render())
        assert state in status_text
        if whyline_path:
            assert whyline_path in status_text
        path_text = str(screen.query_one("#cc-path-saved", Static).render())
        assert "Agents' PATH saved from your shell on 2026-12-21" in path_text


@pytest.mark.asyncio
async def test_add_calls_claude_app_and_shows_restart_message(monkeypatch, tmp_path: Path):
    _patch_defaults(monkeypatch, tmp_path)
    calls: list[tuple[str, str]] = []

    def fake_add(whyline_path: str, path_env: str) -> str:
        calls.append((whyline_path, path_env))
        return "Added. Restart the Claude app to load it."

    monkeypatch.setattr("shutil.which", lambda name: "/usr/local/bin/whyline" if name == "whyline" else None)
    monkeypatch.setenv("PATH", "/custom/bin:/usr/bin")
    monkeypatch.setattr(claude_app, "add", fake_add)

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = ConnectorScreen()
        app.push_screen(screen)
        await pilot.pause()

        await pilot.click("#cc-add")
        await pilot.pause()

        assert calls == [("/usr/local/bin/whyline", "/custom/bin:/usr/bin")]
        notice = str(screen.query_one("#cc-notice", Static).render())
        assert notice == "Added. Restart the Claude app to load it."


@pytest.mark.asyncio
async def test_remove_confirms_before_calling_claude_app(monkeypatch, tmp_path: Path):
    _patch_defaults(
        monkeypatch,
        tmp_path,
        app_status=claude_app.AppStatus(state="added", whyline_path="/usr/local/bin/whyline"),
    )
    removed: list[bool] = []

    def fake_remove() -> str:
        removed.append(True)
        return "Removed. Restart the Claude app to unload it."

    monkeypatch.setattr(claude_app, "remove", fake_remove)

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = ConnectorScreen()
        app.push_screen(screen)
        await pilot.pause()

        # First click Remove -> confirmation dialog appears; Cancel does not remove.
        await pilot.click("#cc-remove")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmRemoveScreen)
        await pilot.click("#cc-confirm-cancel")
        await pilot.pause()
        assert removed == []

        # Second click Remove -> Confirm calls claude_app.remove().
        await pilot.click("#cc-remove")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmRemoveScreen)
        await pilot.click("#cc-confirm-remove")
        await pilot.pause()
        assert removed == [True]
        notice = str(screen.query_one("#cc-notice", Static).render())
        assert "Removed" in notice


@pytest.mark.asyncio
async def test_update_calls_add_with_console_path(monkeypatch, tmp_path: Path):
    _patch_defaults(
        monkeypatch,
        tmp_path,
        app_status=claude_app.AppStatus(
            state="added",
            whyline_path="/usr/local/bin/whyline",
            path_saved_at="2026-12-20T08:00:00+00:00",
        ),
    )
    calls: list[tuple[str, str]] = []

    def fake_add(whyline_path: str, path_env: str) -> str:
        calls.append((whyline_path, path_env))
        return "Added. Restart the Claude app to load it."

    monkeypatch.setattr("shutil.which", lambda name: "/usr/local/bin/whyline" if name == "whyline" else None)
    monkeypatch.setenv("PATH", "/console/bin:/usr/bin")
    monkeypatch.setattr(claude_app, "add", fake_add)

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = ConnectorScreen()
        app.push_screen(screen)
        await pilot.pause()

        await pilot.click("#cc-update")
        await pilot.pause()

        assert calls == [("/usr/local/bin/whyline", "/console/bin:/usr/bin")]


@pytest.mark.asyncio
async def test_agents_projects_and_limits_saved(monkeypatch, tmp_path: Path):
    _patch_defaults(monkeypatch, tmp_path)
    saved: list[settings.ConnectorSettings] = []
    monkeypatch.setattr(settings, "save", lambda cfg: saved.append(cfg))

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = ConnectorScreen()
        app.push_screen(screen)
        await pilot.pause()

        agents_text = str(screen.query_one("#cc-agents", Static).render())
        assert "claude: ready" in agents_text
        assert "codex: not installed" in agents_text

        projects_text = str(screen.query_one("#cc-projects", Static).render())
        assert f"demo: {tmp_path}" in projects_text

        await pilot.click("#cc-manage-projects")
        await pilot.pause()
        assert "whyline idea repos add <name> <path>" in str(
            screen.query_one("#cc-notice", Static).render()
        )

        screen.query_one("#cc-max-running", Input).value = "5"
        screen.query_one("#cc-ask-minutes", Input).value = "20"
        screen.query_one("#cc-save-limits").scroll_visible(animate=False)
        await pilot.pause()
        await pilot.click("#cc-save-limits")
        await pilot.pause()

        assert saved == [settings.ConnectorSettings(max_running=5, ask_minutes=20)]
        assert str(screen.query_one("#cc-notice", Static).render()) == "Limits saved."


@pytest.mark.asyncio
async def test_log_shows_last_20_lines(monkeypatch, tmp_path: Path):
    _patch_defaults(monkeypatch, tmp_path)
    log_file = tmp_path / "log.jsonl"
    lines = []
    for i in range(25):
        lines.append(
            json.dumps(
                {
                    "time": f"2026-12-21T10:{i:02d}:00",
                    "agent": "claude",
                    "project": f"proj-{i}",
                    "question": "q",
                    "state": "done",
                    "seconds": i + 1,
                }
            )
        )
    log_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    app = _Host()
    async with app.run_test(size=(120, 40)) as pilot:
        screen = ConnectorScreen()
        app.push_screen(screen)
        await pilot.pause()

        log_text = str(screen.query_one("#cc-log", Static).render())
        rendered_lines = log_text.splitlines()
        assert len(rendered_lines) == 20
        assert "proj-0" not in log_text
        assert "proj-4" not in log_text
        assert "proj-5" in rendered_lines[0]
        assert "2026-12-21T10:24:00" in rendered_lines[-1]
        assert "claude" in rendered_lines[-1]
        assert "proj-24" in rendered_lines[-1]
        assert "done" in rendered_lines[-1]
        assert "25s" in rendered_lines[-1]


@pytest.mark.asyncio
async def test_settings_screen_opens_connector_screen(monkeypatch, tmp_path: Path):
    _patch_defaults(monkeypatch, tmp_path)
    records = {a: {"enabled": True, "available": True, "plan": "max"} for a in PROVIDERS}
    app = _Host()
    async with app.run_test(size=(160, 50)) as pilot:
        screen = ProviderSettingsScreen(
            records,
            lambda agent: {"available": True, "plan": "max"},
            lambda v, c=None: None,
        )
        app.push_screen(screen)
        await pilot.pause()

        await pilot.click("#ss-connector")
        await pilot.pause()
        assert isinstance(app.screen, ConnectorScreen)
