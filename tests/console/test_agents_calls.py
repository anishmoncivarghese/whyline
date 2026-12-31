"""Tests for CAL-4: Can call in the console, drafter, and CLI."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
from textual.app import App
from textual.widgets import Button, Checkbox, Select, Static

from whyline import cli
from whyline.agents import definitions as d, draft, records, service, state
from whyline.console import agents_screens


def _write_agent(
    home: Path,
    name: str,
    *,
    description: str = "",
    calls: dict[str, str] | None = None,
    instructions: str = "Do the work.",
    runner: str = "claude",
) -> d.AgentDef:
    folder = home / ".whyline" / "agents"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.toml"
    defn = d.AgentDef(
        name=name,
        kind="personal",
        path=path,
        root=home,
        instructions=instructions,
        runner=runner,
        description=description,
        calls=dict(calls or {}),
        workdir=str(home),
    )
    d.save(defn)
    return d.load(path, kind="personal", repo_root=None)


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    home.mkdir()
    repo.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows reads the home folder from this
    monkeypatch.chdir(repo)
    return home


class _Host(App):
    def __init__(self, screen) -> None:
        super().__init__()
        self._screen = screen
        self.result = "UNSET"

    def on_mount(self) -> None:
        self.push_screen(self._screen, self._done)

    def _done(self, value) -> None:
        self.result = value


@pytest.mark.asyncio
async def test_call_pick_screen_greys_self_and_loops_and_defaults_to_ask(
    isolated_home: Path,
) -> None:
    # helper has description -> selectable
    _write_agent(isolated_home, "helper", description="Summarises notes")
    # no-desc has no description -> omitted
    _write_agent(isolated_home, "silent", description="")
    # caller is self -> greyed with reason
    _write_agent(isolated_home, "caller", description="Main agent")
    # looper calls caller -> greyed with loop reason
    _write_agent(isolated_home, "looper", description="Calls caller back", calls={"caller": "ask"})

    screen = agents_screens.CallPickScreen(
        None, {}, self_name="caller", self_kind="personal"
    )
    app = _Host(screen)
    async with app.run_test() as pilot:
        await pilot.pause()
        disabled = [str(w.render()) for w in screen.query(".cp-disabled")]
        assert any("caller" in line and "cannot call itself" in line for line in disabled)
        assert any("looper" in line and "would make a loop" in line for line in disabled)
        assert not any("silent" in line for line in disabled)

        cb = screen.query_one("#cp-c-0", Checkbox)
        assert "helper" in str(cb.label)
        sel = screen.query_one("#cp-s-0", Select)
        assert sel.value == "ask"

        cb.value = True
        await pilot.click("#cp-done")
        await pilot.pause()

    assert app.result == {"helper": "ask"}


def test_review_and_detail_show_can_call(isolated_home: Path) -> None:
    _write_agent(isolated_home, "helper", description="Summarises notes")
    caller = _write_agent(
        isolated_home, "caller", description="Main agent", calls={"helper": "ask"}
    )
    review = agents_screens.ReviewScreen(caller, "Summary text", scheduler_on=True)
    assert "Can call: helper" in review._body()


@pytest.mark.asyncio
async def test_detail_screen_shows_can_call(isolated_home: Path) -> None:
    _write_agent(isolated_home, "helper", description="Summarises notes")
    caller = _write_agent(
        isolated_home, "caller", description="Main agent", calls={"helper": "ask"}
    )
    row = service.Row(caller, "active", "", "", "", "on demand", description=caller.description)
    screen = agents_screens.AgentDetailScreen(row, service.describe(caller))
    app = _Host(screen)
    async with app.run_test() as pilot:
        await pilot.pause()
        calls_text = str(screen.query_one("#ad-calls", Static).render())
        assert "Can call: helper" in calls_text


@pytest.mark.asyncio
async def test_runs_screen_lists_calls_and_opens_called_run(isolated_home: Path) -> None:
    _write_agent(isolated_home, "helper", description="Summarises notes")
    caller = _write_agent(
        isolated_home, "caller", description="Main agent", calls={"helper": "ask"}
    )
    helper = service.find("helper", None)

    t0 = datetime(2026, 12, 31, 6, 0, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 12, 31, 6, 0, 5, tzinfo=timezone.utc)
    parent, p_folder = records.new_run(caller, source="manual", now=t0)
    parent.outcome = "succeeded"
    parent.ended = t1.isoformat()
    records.finish(parent, p_folder, final_text="Parent answer", defn=caller)

    child, c_folder = records.new_run(
        helper,
        source="call",
        now=t0,
        called_by={"agent": "caller", "run_id": parent.run_id, "depth": 1},
    )
    child.outcome = "succeeded"
    child.ended = t1.isoformat()
    records.finish(child, c_folder, final_text="Child answer", defn=helper)

    screen = agents_screens.RunsScreen(caller.label, [parent])
    app = _Host(screen)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        btn = screen.query_one("#rs-call-0", Button)
        assert "called helper · 5s · ok" in str(btn.label)
        await pilot.click("#rs-call-0")
        await pilot.pause()
        top = app.screen
        assert isinstance(top, agents_screens.RunsScreen)
        detail = str(top.query_one("#rs-text", Static).render())
        assert "called by caller" in detail
        assert "Child answer" in detail


def test_new_agent_screen_saves_calls_through_definitions(isolated_home: Path) -> None:
    _write_agent(isolated_home, "helper", description="Summarises notes")
    caller = _write_agent(
        isolated_home, "caller", description="Main agent", calls={"helper": "ask"}
    )
    reloaded = d.load(caller.path, kind="personal", repo_root=None)
    assert reloaded.calls == {"helper": "ask"}
    rendered = d.render(reloaded)
    assert "[calls]" in rendered
    assert '"helper" = "ask"' in rendered


def test_needs_review_when_called_agent_changed(isolated_home: Path) -> None:
    helper = _write_agent(isolated_home, "helper", description="Summarises notes")
    caller = _write_agent(
        isolated_home, "caller", description="Main agent", calls={"helper": "ask"}
    )
    conn = state.connect()
    state.accept(conn, helper)
    state.accept(conn, caller)

    # Modify helper's instructions
    updated_helper = _write_agent(
        isolated_home,
        "helper",
        description="Summarises notes",
        instructions="Do completely different work.",
    )
    assert updated_helper.instructions == "Do completely different work."

    rows = service.rows(None)
    caller_row = next(r for r in rows if not isinstance(r.defn, d.Broken) and r.defn.name == "caller")
    assert caller_row.status == "needs_review"
    assert agents_screens.AgentsListScreen._status_text(caller_row) == "needs review: helper changed"

    accept_screen = agents_screens.AcceptCallChangesScreen(caller, ["helper"], None)
    details = accept_screen._details_text()
    assert "helper changed:" in details
    assert "Summarises notes" in details


def test_draft_library_prompt_and_validate_calls(isolated_home: Path) -> None:
    _write_agent(isolated_home, "helper", description="Summarises notes")
    _write_agent(isolated_home, "silent", description="")

    lib = draft.library(None)
    assert any(a.name == "helper" and "Summarises notes" in a.description for a in lib.agents)
    assert not any(a.name == "silent" for a in lib.agents)

    prompt = draft.build_prompt("Use helper to summarise", lib)
    assert "Agents:" in prompt
    assert "- helper: Summarises notes" in prompt

    lib_with_cli = draft.Library(
        agents=lib.agents,
        clis=("claude",),
    )
    result = draft.validate(
        {
            "name": "boss",
            "description": "Coordinates work",
            "instructions": "Ask helper.",
            "calls": {"helper": "allowed", "ghost": "ask"},
        },
        lib_with_cli,
        kind="personal",
        repo_root=None,
    )
    assert result.defn.calls == {"helper": "ask"}
    assert "calls" in result.drafted
    assert any("ghost" in line for line in result.missing)


def test_cli_calls_and_runs_history(
    isolated_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_agent(isolated_home, "helper", description="Summarises notes")
    caller = _write_agent(isolated_home, "caller", description="Main agent")

    assert cli.main(["agents", "calls", "caller"]) == cli.EXIT_OK
    assert "No called agents." in capsys.readouterr().out

    assert cli.main(["agents", "calls", "caller", "--add", "helper"]) == cli.EXIT_OK
    assert service.find("caller", None).calls == {"helper": "ask"}

    assert cli.main(["agents", "calls", "caller", "--add", "helper", "--allowed"]) == cli.EXIT_OK
    assert service.find("caller", None).calls == {"helper": "allowed"}

    assert cli.main(["agents", "calls", "caller"]) == cli.EXIT_OK
    assert "helper  allowed" in capsys.readouterr().out

    # Record a parent run and a called run, then check both `history` and `runs`
    helper = service.find("helper", None)
    t0 = datetime(2026, 12, 31, 6, 0, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 12, 31, 6, 0, 4, tzinfo=timezone.utc)
    parent, p_folder = records.new_run(caller, source="manual", now=t0)
    parent.outcome = "succeeded"
    parent.ended = t1.isoformat()
    records.finish(parent, p_folder, final_text="ok", defn=caller)
    child, c_folder = records.new_run(
        helper,
        source="call",
        now=t0,
        called_by={"agent": "caller", "run_id": parent.run_id, "depth": 1},
    )
    child.outcome = "succeeded"
    child.ended = t1.isoformat()
    records.finish(child, c_folder, final_text="ok", defn=helper)

    for subcmd in ("history", "runs"):
        assert cli.main(["agents", subcmd, "caller"]) == cli.EXIT_OK
        out = capsys.readouterr().out
        assert "  called helper · 4s · ok" in out

    assert cli.main(["agents", "calls", "caller", "--remove", "helper"]) == cli.EXIT_OK
    assert service.find("caller", None).calls == {}
