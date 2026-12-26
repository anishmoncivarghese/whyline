from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.widgets import Button, Select

from whyline import paths
from whyline.console import tui
from whyline.console.docs_screen import DocsScreen
from whyline.console.session import ConsoleSession
from whyline.raaid.collect import CollectResult
from whyline.raaid.store import Kind
from whyline.sdlc import docset

pytestmark = [
    pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed"),
    pytest.mark.asyncio,
]


def _make_app(tmp_path: Path) -> tui.WhylineConsoleApp:
    (tmp_path / ".whyline").mkdir(parents=True, exist_ok=True)
    app = tui.WhylineConsoleApp(root=tmp_path)
    app.session.mode = "relay"
    return app


async def _wait_for(predicate, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("Timed out waiting for condition")
        await asyncio.sleep(0.02)


async def test_relay_task_finish_triggers_collect_in_worker_and_logs_added(tmp_path):
    calls: list[tuple[Path, int]] = []
    main_tid = threading.get_ident()

    def stub_collect(root: Path) -> CollectResult:
        calls.append((root, threading.get_ident()))
        return CollectResult(added={Kind.RISK: 1, Kind.ACTION: 1})

    app = _make_app(tmp_path)
    app._raaid_collector = stub_collect
    logged: list[str] = []
    orig_render = app.render_event

    def capture(event):
        logged.append(event.text)
        orig_render(event)

    app.render_event = capture

    async with app.run_test() as pilot:
        app._relay_line("==> relay: ticked RAAID-13 in the plan")
        await _wait_for(lambda: len(calls) == 1 and any(line.startswith("RAAID:") for line in logged))
        await pilot.pause()
        assert len(calls) == 1
        assert calls[0][1] != main_tid
        assert "RAAID: 2 added (1 risk, 1 action)" in logged


async def test_relay_pause_triggers_collect_once(tmp_path):
    calls: list[Path] = []

    def stub_collect(root: Path) -> CollectResult:
        calls.append(root)
        return CollectResult()

    app = _make_app(tmp_path)
    app._raaid_collector = stub_collect

    async with app.run_test() as pilot:
        app._relay_finished(2, "Paused: waiting for user")
        await _wait_for(lambda: len(calls) == 1)
        await pilot.pause()
        assert len(calls) == 1


async def test_relay_plan_finish_triggers_collect_once(tmp_path):
    calls: list[Path] = []

    def stub_collect(root: Path) -> CollectResult:
        calls.append(root)
        return CollectResult()

    app = _make_app(tmp_path)
    app._raaid_collector = stub_collect
    app._release_after_plan = lambda: None

    async with app.run_test() as pilot:
        app._relay_finished(0, "All tasks complete.")
        await _wait_for(lambda: len(calls) == 1)
        await pilot.pause()
        assert len(calls) == 1


async def test_collect_problems_shown_once_each(tmp_path):
    calls: list[Path] = []

    def stub_collect(root: Path) -> CollectResult:
        calls.append(root)
        return CollectResult(problems=["github: token expired"])

    app = _make_app(tmp_path)
    app._raaid_collector = stub_collect
    logged: list[str] = []
    orig_render = app.render_event

    def capture(event):
        logged.append(event.text)
        orig_render(event)

    app.render_event = capture

    async with app.run_test() as pilot:
        app.trigger_raaid_collect()
        await _wait_for(lambda: len(calls) == 1 and any("token expired" in line for line in logged))
        app.trigger_raaid_collect()
        await _wait_for(lambda: len(calls) == 2)
        await pilot.pause(0.1)
        problem_lines = [line for line in logged if "token expired" in line]
        assert len(problem_lines) == 1


async def test_docs_show_in_raaid_opens_tab_on_this_feature(tmp_path, monkeypatch):
    from whyline.console import file_pane

    found = docset.create(tmp_path, "Job search", "feature", "human", roles={"implementer": "claude"})
    docset.add_version(tmp_path, found, "prd", "# PRD\n\nBody.\n", author="claude", note="x")
    plans = tmp_path / "plans"
    plans.mkdir(parents=True, exist_ok=True)
    plan_file = plans / "job-search.plan.md"
    plan_file.write_text("<!-- whyline-plan v1 -->\n- [ ] A-1: do\n", encoding="utf-8")
    monkeypatch.setattr(file_pane, "active_plan_file", lambda _root: plan_file)

    app = _make_app(tmp_path)
    async with app.run_test() as pilot:
        screen = DocsScreen(tmp_path, docs=tmp_path, check=lambda root: None, set_slug="job-search")
        app.push_screen(screen)
        await pilot.pause()
        screen.query_one("#docs-raaid", Button).press()
        await pilot.pause()
        assert app._file_choice == "raaid"
        panel = app._main_widget("#raaid-panel")
        assert panel is not None
        assert panel._scope == "feature"
        assert panel.query_one("#raaid-scope", Select).value == "feature"
