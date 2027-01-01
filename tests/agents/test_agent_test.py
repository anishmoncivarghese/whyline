"""Tests for PRF-4: Test an agent from the form and CLI."""
from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.app import App
from textual.widgets import Button, Input, Static, TextArea

from whyline import cli
from whyline.agents import (
    before as before_steps,
    definitions as d,
    deliver,
    paths as agent_paths,
    records,
    runner,
    service,
    state,
    watch as watch_rules,
)
from whyline.console.agents_screens import AgentTestScreen, NewAgentScreen
from whyline.tools import approvals, mcp_config


def _make_agent(
    tmp_path: Path,
    name: str = "tester",
    *,
    kind: str = "personal",
    report_folder: str = "",
    gate: str = "",
    gate_args: dict | None = None,
    watch=None,
    before: str = "",
    tools: dict[str, str] | None = None,
    limits: dict | None = None,
    instructions: str = "Check the status.",
) -> d.AgentDef:
    return d.AgentDef(
        name=name,
        kind=kind,
        path=tmp_path / f"{name}.toml",
        root=tmp_path,
        workdir=str(tmp_path) if kind == "personal" else "",
        instructions=instructions,
        runner="claude",
        backup=("codex",),
        description="Test agent",
        report_folder=report_folder,
        gate=gate,
        gate_args=dict(gate_args or {}),
        watch=watch,
        before=before,
        tools=dict(tools or {}),
        limits=dict(limits or {}),
    )


def _patch_cli(monkeypatch):
    monkeypatch.setattr(runner, "_command", lambda _d, cli_name, _f=None, **_kw: [cli_name, "-p"])
    monkeypatch.setattr(runner, "_cli_permitted", lambda _c: True)


def test_test_run_leaves_no_trace(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    _patch_cli(monkeypatch)
    report_dir = tmp_path / "reports"
    defn = _make_agent(
        tmp_path,
        name="daily",
        report_folder=str(report_dir),
        gate="page",
        gate_args={"url": "https://example.com", "rule": "changed"},
        watch=watch_rules.Watch(daily_cap=1),
        before="jobs-fetch",
    )
    defn = d.AgentDef(**{**defn.__dict__, "trigger": d.Trigger(kind="every", every_minutes=60)})
    d.save(defn)
    # Seed state with using_backup_until in the future; test mode must not read or write it.
    conn = state.connect()
    state.accept(conn, defn)
    future = (datetime.now() + timedelta(hours=2)).isoformat()
    state.update(conn, defn.agent_id, using_backup_until=future, consecutive_failures=3)
    state.save_gate_state(conn, defn.agent_id, {"seen": "before"})

    gate_called = []
    monkeypatch.setattr(before_steps, "run_gate", lambda *a, **k: gate_called.append(1))
    before_called = []

    def fake_before(_defn, folder, _now, *, dry_run):
        assert dry_run is True  # a test marks nothing as seen
        before_called.append(folder)
        (folder / "jobs.md").write_text("real input", encoding="utf-8")
        return 1

    monkeypatch.setitem(
        before_steps.STEPS,
        "jobs-fetch",
        before_steps.Step(fake_before, skip_when_empty=True),
    )
    monkeypatch.setattr("whyline.jobs.step.jobs_fetch", fake_before)

    deliver_called = []
    monkeypatch.setattr(deliver, "after_run", lambda *a, **k: deliver_called.append(1))

    captured = []

    def fake_run(argv, prompt, **kwargs):
        captured.append({"argv": argv, "prompt": prompt, "log_path": kwargs["log_path"]})
        return SimpleNamespace(exit_code=0, output="Test answer.")

    result = service.test(defn, request="focus on today", run_fn=fake_run)

    assert result.error == ""
    assert result.answer.strip() == "Test answer."
    assert result.cli == "claude"  # did NOT use backup despite using_backup_until
    assert result.seconds >= 0.0
    assert len(before_called) == 1  # before step still ran
    assert "jobs.md" in captured[0]["prompt"]
    assert "focus on today" in captured[0]["prompt"]
    assert gate_called == []  # check-in gate did not run
    assert deliver_called == []  # deliver.after_run not called

    # No run record written in runs_dir
    assert list(agent_paths.runs_dir().iterdir()) == []
    # No report written
    assert not report_dir.exists()
    # Temp folder removed after service.test
    assert not captured[0]["log_path"].parent.exists()
    # Agent state untouched
    act = state.get(state.connect(), defn.agent_id)
    assert act.last_run_at == ""
    assert act.consecutive_failures == 3
    assert act.using_backup_until == future
    assert state.get_gate_state(state.connect(), defn.agent_id) == {"seen": "before"}


def test_test_run_asks_for_writes(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    _patch_cli(monkeypatch)
    monkeypatch.setattr(runner, "_tools_blockers", lambda _d: {})

    fake_server = SimpleNamespace(
        name="demo",
        tools=(
            mcp_config.Tool("read_item", description="read", read_only=True),
            mcp_config.Tool("write_item", description="write", read_only=False),
            mcp_config.Tool("pay_item", description="pay", read_only=True),
        ),
    )
    monkeypatch.setattr(mcp_config, "load", lambda: {"demo": fake_server})

    defn = _make_agent(
        tmp_path,
        name="writer",
        tools={
            "demo.read_item": "allowed",
            "demo.write_item": "allowed",
            "demo.pay_item": "allowed",
        },
        limits={"demo.pay_item": d.Limit(per_call=10.0, per_day=50.0, currency="USD")},
    )

    seen_tools = {}

    def fake_run(argv, prompt, **kwargs):
        folder = kwargs["log_path"].parent
        data = json.loads((folder / "tools.json").read_text(encoding="utf-8"))
        for item in data["tools"]:
            seen_tools[f"{item['server']}.{item['tool']}"] = item["permission"]
        # Simulate a tool call log entry and an approval in the test folder
        (folder / "tool-calls.jsonl").write_text(
            json.dumps({"tool": "demo__write_item", "decision": "approved"}) + "\n",
            encoding="utf-8",
        )
        approvals._create(folder / "approvals", {
            "tool": "demo__write_item",
            "arguments": '{"x": 1}',
            "asked_at": "2026-12-30T10:00:00+00:00",
            "status": approvals.WAITING,
        })
        # Global pending() must NOT see the test's approval
        assert approvals.pending() == []
        local = approvals.pending(run_folder=folder)
        assert len(local) == 1
        assert local[0].tool == "demo__write_item"
        approvals.answer(local[0].run_id, local[0].n, True, run_folder=folder)
        assert approvals.pending(run_folder=folder) == []
        return SimpleNamespace(exit_code=0, output="Done.")

    result = service.test(defn, run_fn=fake_run)
    assert result.error == ""
    assert seen_tools == {
        "demo.read_item": "allowed",
        "demo.write_item": "ask",
        "demo.pay_item": "ask",
    }
    assert result.tool_calls == [{"tool": "demo__write_item", "decision": "approved"}]


def test_invalid_form_runs_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    called = []

    def fake_run(*a, **k):
        called.append(1)
        return SimpleNamespace(exit_code=0, output="should not run")

    # Invalid name (uppercase / spaces) fails validation
    bad = _make_agent(tmp_path, name="Bad Name!", instructions="")
    result = service.test(bad, run_fn=fake_run)
    assert result.error != ""
    assert called == []


def test_console_test_pane_stop_and_cleanup(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    _patch_cli(monkeypatch)
    defn = _make_agent(
        tmp_path,
        name="slow",
        gate="page",
        gate_args={"url": "https://example.com", "rule": "changed"},
    )
    defn = d.AgentDef(**{**defn.__dict__, "trigger": d.Trigger(kind="every", every_minutes=60)})

    started = threading.Event()
    created_folders: list[Path] = []

    def blocking_run(argv, prompt, **kwargs):
        from whyline_relay import agents as relay_agents

        created_folders.append(kwargs["log_path"].parent)
        cancel = kwargs.get("cancel_event")
        started.set()
        assert cancel is not None
        cancel.wait(timeout=5.0)
        raise relay_agents.AgentCancelled("Stopped by you.")

    class _TestApp(App):
        pass

    async def drive():
        app = _TestApp()
        async with app.run_test(size=(120, 40)) as pilot:
            screen = AgentTestScreen(defn, run_fn=blocking_run)
            app.push_screen(screen)
            await pilot.pause()
            # Check-in note is shown
            note = screen.query_one("#at-note", Static)
            assert note.display is True
            assert AgentTestScreen.CHECKIN_NOTE in str(note.render())

            # Click Run test
            await pilot.click("#at-run")
            for _ in range(50):
                if started.is_set():
                    break
                await asyncio.sleep(0.05)
            assert started.is_set(), (
                f"meta={screen.query_one('#at-meta', Static).render()!r} "
                f"ans={screen.query_one('#at-answer', Static).render()!r}"
            )
            assert len(created_folders) == 1
            assert created_folders[0].is_dir()

            # Click Stop
            await pilot.click("#at-stop")
            for _ in range(50):
                if not screen._test_running:
                    break
                await asyncio.sleep(0.05)
            assert not screen._test_running
            assert "Stopped" in str(screen.query_one("#at-answer", Static).render())

            # Close pane -> temp folder removed
            await pilot.click("#at-close")
            await pilot.pause()
            assert not created_folders[0].exists()

    asyncio.run(drive())


def test_console_new_agent_invalid_form_test_button_runs_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))

    class _TestApp(App):
        pass

    async def drive():
        app = _TestApp()
        async with app.run_test(size=(120, 40)) as pilot:
            screen = NewAgentScreen(tmp_path, {})
            app.push_screen(screen)
            await pilot.pause()
            # Leave name and instructions blank, click Test
            await pilot.click("#na-test")
            await pilot.pause()
            # Should stay on NewAgentScreen with an error, not push AgentTestScreen
            assert isinstance(app.screen, NewAgentScreen)
            assert str(screen.query_one("#na-error", Static).render()).strip() != ""

    asyncio.run(drive())


def test_cli_agents_test_and_terminal_approval(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    _patch_cli(monkeypatch)
    defn = _make_agent(tmp_path, name="cli-tester")
    d.save(defn)
    monkeypatch.setattr(service, "find", lambda name, root: defn)

    def fake_run(argv, prompt, **kwargs):
        folder = kwargs["log_path"].parent
        decision = approvals.request(
            folder, "demo__send", {"to": "alice"}, sleep=lambda _: threading.Event().wait(0.05), timeout=60.0
        )
        assert decision.status == approvals.APPROVED
        assert "hello cli" in prompt
        return SimpleNamespace(exit_code=0, output="Approved! hello cli")

    prompts = []

    def fake_input(msg):
        prompts.append(msg)
        return "y"

    args = SimpleNamespace(name="cli-tester", request="hello cli")
    rc = cli._cmd_agents_test(args, tmp_path, input_fn=fake_input, run_fn=fake_run)
    captured = capsys.readouterr()
    out, err = captured.out, captured.err
    assert rc == cli.EXIT_OK, f"stderr: {err}"
    assert len(prompts) == 1
    assert "demo__send" in prompts[0]
    assert "Approved!" in out
    assert "hello cli" in out
    assert list(agent_paths.runs_dir().iterdir()) == []
