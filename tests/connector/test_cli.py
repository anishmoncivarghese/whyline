"""Tests for `whyline connector` CLI subcommands."""
from __future__ import annotations

from pathlib import Path

import pytest

from whyline import cli as root_cli
from whyline.connector import agents, claude_app, jobs, serve as serve_mod, settings


def test_serve_calls_connector_serve(monkeypatch):
    called = []
    monkeypatch.setattr(serve_mod, "serve", lambda: (called.append(True), 0)[1])

    code = root_cli.main(["connector", "serve"])

    assert code == 0
    assert called == [True]


def test_setup_calls_claude_app_add_with_which_and_path(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr("shutil.which", lambda name: "/opt/bin/whyline" if name == "whyline" else None)
    monkeypatch.setenv("PATH", "/opt/bin:/usr/bin")
    monkeypatch.setattr(
        claude_app,
        "add",
        lambda whyline_path, path_env: (
            seen.append((whyline_path, path_env)),
            "Added. Restart the Claude app to load it.",
        )[1],
    )

    code = root_cli.main(["connector", "setup"])
    out = capsys.readouterr()

    assert code == 0
    assert seen == [("/opt/bin/whyline", "/opt/bin:/usr/bin")]
    assert "Added. Restart the Claude app to load it." in out.out
    assert out.err == ""


def test_setup_fails_when_whyline_not_on_path(monkeypatch, capsys):
    called = []
    monkeypatch.setattr("shutil.which", lambda _name: None)
    monkeypatch.setattr(claude_app, "add", lambda *a, **kw: called.append((a, kw)))

    code = root_cli.main(["connector", "setup"])
    out = capsys.readouterr()

    assert code == 1
    assert "whyline isn't on your PATH" in out.err
    assert called == []


def test_setup_returns_1_on_claude_app_error(monkeypatch, capsys):
    monkeypatch.setattr("shutil.which", lambda _name: "/opt/bin/whyline")

    def boom(_whyline_path, _path_env):
        raise claude_app.ClaudeAppError("invalid JSON")

    monkeypatch.setattr(claude_app, "add", boom)

    code = root_cli.main(["connector", "setup"])
    out = capsys.readouterr()

    assert code == 1
    assert "invalid JSON" in out.err


def test_remove_calls_claude_app_remove(monkeypatch, capsys):
    called = []
    monkeypatch.setattr(
        claude_app,
        "remove",
        lambda: (called.append(True), "Removed. Restart the Claude app to unload it.")[1],
    )

    code = root_cli.main(["connector", "remove"])
    out = capsys.readouterr()

    assert code == 0
    assert called == [True]
    assert "Removed. Restart the Claude app to unload it." in out.out


def test_remove_returns_1_on_claude_app_error(monkeypatch, capsys):
    def boom():
        raise claude_app.ClaudeAppError("corrupt config")

    monkeypatch.setattr(claude_app, "remove", boom)

    code = root_cli.main(["connector", "remove"])
    out = capsys.readouterr()

    assert code == 1
    assert "corrupt config" in out.err


def test_status_prints_state_path_saved_agents_projects_and_limits(monkeypatch, capsys):
    monkeypatch.setattr(
        claude_app,
        "status",
        lambda: claude_app.AppStatus(
            state="added",
            whyline_path="/opt/bin/whyline",
            path_saved_at="2026-12-21T10:00:00+00:00",
        ),
    )
    monkeypatch.setattr(
        agents,
        "readiness",
        lambda: [
            agents.AgentStatus("claude", True, ""),
            agents.AgentStatus("codex", False, "not installed"),
        ],
    )
    monkeypatch.setattr(
        settings,
        "projects",
        lambda: {"alpha": Path("/tmp/alpha"), "beta": Path("/tmp/beta")},
    )
    monkeypatch.setattr(
        settings,
        "load",
        lambda: settings.ConnectorSettings(max_running=4, ask_minutes=15),
    )

    code = root_cli.main(["connector", "status"])
    out = capsys.readouterr()

    assert code == 0
    assert "added" in out.out
    assert "/opt/bin/whyline" in out.out
    assert "2026-12-21T10:00:00+00:00" in out.out
    assert "claude: ready" in out.out
    assert "codex: not installed" in out.out
    assert f"alpha: {Path('/tmp/alpha')}" in out.out
    assert f"beta: {Path('/tmp/beta')}" in out.out
    assert "max_running: 4" in out.out
    assert "ask_minutes: 15" in out.out


def test_status_returns_1_on_settings_error(monkeypatch, capsys):
    def boom():
        raise settings.SettingsError("settings.json is not valid JSON")

    monkeypatch.setattr(settings, "load", boom)

    code = root_cli.main(["connector", "status"])
    out = capsys.readouterr()

    assert code == 1
    assert "settings.json is not valid JSON" in out.err


def test_settings_show_calls_load(monkeypatch, capsys):
    saved = []
    monkeypatch.setattr(
        settings,
        "load",
        lambda: settings.ConnectorSettings(max_running=3, ask_minutes=10),
    )
    monkeypatch.setattr(settings, "save", lambda cfg: saved.append(cfg))

    code = root_cli.main(["connector", "settings"])
    out = capsys.readouterr()

    assert code == 0
    assert saved == []
    assert "max_running: 3" in out.out
    assert "ask_minutes: 10" in out.out


def test_settings_updates_and_calls_save(monkeypatch, capsys):
    saved = []
    monkeypatch.setattr(
        settings,
        "load",
        lambda: settings.ConnectorSettings(max_running=3, ask_minutes=10),
    )
    monkeypatch.setattr(settings, "save", lambda cfg: saved.append(cfg))

    code = root_cli.main(["connector", "settings", "--max-running", "5", "--ask-minutes", "20"])
    out = capsys.readouterr()

    assert code == 0
    assert saved == [settings.ConnectorSettings(max_running=5, ask_minutes=20)]
    assert "max_running: 5" in out.out
    assert "ask_minutes: 20" in out.out


def test_settings_partial_update_preserves_other_limit(monkeypatch):
    saved = []
    monkeypatch.setattr(
        settings,
        "load",
        lambda: settings.ConnectorSettings(max_running=4, ask_minutes=12),
    )
    monkeypatch.setattr(settings, "save", lambda cfg: saved.append(cfg))

    code = root_cli.main(["connector", "settings", "--ask-minutes", "25"])

    assert code == 0
    assert saved == [settings.ConnectorSettings(max_running=4, ask_minutes=25)]


def test_settings_invalid_value_returns_1(monkeypatch, capsys):
    monkeypatch.setattr(
        settings,
        "load",
        lambda: settings.ConnectorSettings(max_running=3, ask_minutes=10),
    )

    def boom(_cfg):
        raise settings.SettingsError("max_running must be a whole number from 1 to 6")

    monkeypatch.setattr(settings, "save", boom)

    code = root_cli.main(["connector", "settings", "--max-running", "99"])
    out = capsys.readouterr()

    assert code == 1
    assert "max_running" in out.err


def test_ask_calls_jobs_run_job(monkeypatch):
    seen = []
    monkeypatch.setattr(jobs, "run_job", lambda job_id: seen.append(job_id))

    code = root_cli.main(["connector", "_ask", "abc123def456"])

    assert code == 0
    assert seen == ["abc123def456"]


def test_ask_unknown_job_returns_1(monkeypatch, capsys):
    def boom(job_id):
        raise jobs.UnknownJob(f"Unknown job {job_id}")

    monkeypatch.setattr(jobs, "run_job", boom)

    code = root_cli.main(["connector", "_ask", "deadbeef0000"])
    out = capsys.readouterr()

    assert code == 1
    assert "Unknown job deadbeef0000" in out.err


def test_ask_is_hidden_from_help(capsys):
    with pytest.raises(SystemExit) as exc:
        root_cli.main(["connector", "--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "_ask" not in help_text
    for public in ("serve", "setup", "remove", "status", "settings"):
        assert public in help_text


def test_connector_without_subcommand_returns_usage_exit_code(capsys):
    code = root_cli.main(["connector"])
    out = capsys.readouterr()

    assert code == 2
    assert "usage: whyline connector" in out.err
    assert "_ask" not in out.err
