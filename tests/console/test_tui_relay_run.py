import asyncio
from pathlib import Path
import pytest
from whyline.console import relay_ops, tui
from whyline.console.relay_screens import RelayPlanScreen, RunChoiceScreen
pytestmark = [
    pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed"),
    pytest.mark.asyncio,
]
class FakeProcess:
    """Stands in for RelayProcess. Its callbacks use call_from_thread, which
    Textual refuses on the app's own thread, so tests drive them through
    asyncio.to_thread, as the real follower thread would."""
    instances = []
    def __init__(self, root, args, *, on_line, on_exit, **kwargs):
        self.root, self.args = root, args
        self.on_line, self.on_exit = on_line, on_exit
        self.alive = False
        self.stopped = self.unfollowed = self.interrupted = False
        FakeProcess.instances.append(self)
    def start(self):
        self.alive = True
    def running(self):
        return self.alive
    def request_stop(self):
        self.stopped = True
    def interrupt(self):
        self.interrupted = True
    def stop_following(self):
        self.unfollowed = True
    def finish(self, code, text):
        self.alive = False
        self.on_exit(code, text)
@pytest.fixture(autouse=True)
def fake_relay(monkeypatch):
    FakeProcess.instances = []
    monkeypatch.setattr(tui, "RelayProcess", FakeProcess)
    monkeypatch.setattr(relay_ops, "live_run", lambda root: None)
    monkeypatch.setattr(relay_ops, "paused_run", lambda root: False)
    monkeypatch.setattr(relay_ops, "list_plans", lambda root: ["x"])
async def _click_quit(app, pilot, button_id: str) -> None:
    """Press a quit-dialog button and wait until the app has been told to exit.

    Both buttons end in `app.exit()`. Anything that waits for the screen to
    drain after that (`pilot.pause()`, and `pilot.click()`, which pauses after
    each mouse event) races the shutdown: on windows-latest it hung for
    Textual's 30 s timeout in the 0.3.41 and 0.3.42 release runs. So press the
    button directly (the same `Button.Pressed` a click sends) and wait on
    `return_code`, which stays None until `exit()` runs."""
    app.screen.query_one(button_id, tui.Button).press()
    for _ in range(1000):
        if app.return_code is not None:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"{button_id} did not quit the app")


def _lines(app):
    return [str(line) for line in app._main("#transcript", tui.RichLog).lines]
async def _relay_mode(app, pilot):
    app.session.mode = "relay"
    app._sync_mode_indicator()
    await pilot.pause()
async def test_typed_start_streams_lines_and_reports_completion(tmp_path):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        prompt = app.query_one("#prompt", tui.Input)
        prompt.value = "start --only T3"
        await pilot.press("enter")
        await pilot.pause()
        proc = FakeProcess.instances[-1]
        assert proc.args == ["start", "--only", "T3"]
        await asyncio.to_thread(proc.on_line, "T3: codex implementing")
        await pilot.pause()
        assert any("relay · T3: codex implementing" in line for line in _lines(app))
        assert not app.query_one("#stop", tui.Button).disabled
        await asyncio.to_thread(proc.finish, 0, "Plan complete: 1 task(s)\n")
        await pilot.pause()
        assert any("Relay finished." in line for line in _lines(app))
        assert app.query_one("#stop", tui.Button).disabled
async def test_stop_interrupts_our_relay_now(tmp_path):
    # Stop means stop: the relay is interrupted like Ctrl+C, which cuts the
    # agent's turn off and saves a paused state that Resume carries on from.
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._launch_relay(["start"])
        await pilot.pause()
        await pilot.click("#stop")
        await pilot.pause()
        proc = FakeProcess.instances[-1]
        assert proc.interrupted and not proc.stopped
        assert any("Stopping the relay" in line for line in _lines(app))


async def test_stop_works_for_a_relay_another_console_started(tmp_path, monkeypatch):
    # A relay outlives the console that started it. The next console must
    # still see it and be able to stop it.
    live = {"run": "AG-2, grok"}
    interrupted = []
    monkeypatch.setattr(relay_ops, "live_run", lambda root: live["run"])
    monkeypatch.setattr(
        relay_ops, "interrupt_live_run", lambda root: interrupted.append(root) or True
    )
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        stop = app.query_one("#stop", tui.Button)
        for _ in range(50):
            if not stop.disabled:
                break
            await pilot.pause(0.05)
        assert not stop.disabled
        await pilot.click("#stop")
        await pilot.pause()
        assert interrupted == [tmp_path]
        assert any("Stopping the relay (AG-2, grok)" in line for line in _lines(app))
        live["run"] = None
        for _ in range(50):
            if stop.disabled:
                break
            await pilot.pause(0.05)
        assert stop.disabled


async def test_start_is_refused_while_another_relay_runs_here(tmp_path, monkeypatch):
    monkeypatch.setattr(relay_ops, "live_run", lambda root: "T3, codex")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._launch_relay(["start"])
        await pilot.pause()
        assert FakeProcess.instances == []
        assert any("already running here (T3, codex)" in line for line in _lines(app))
async def test_a_second_start_is_refused_while_ours_runs(tmp_path):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._launch_relay(["start"])
        app._launch_relay(["start"])
        await pilot.pause()
        assert len(FakeProcess.instances) == 1
async def test_a_pause_enables_resume(tmp_path, monkeypatch):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._launch_relay(["start"])
        await pilot.pause()
        monkeypatch.setattr(relay_ops, "paused_run", lambda root: True)
        await asyncio.to_thread(FakeProcess.instances[-1].finish, 3, "Paused: tests failed\n")
        await pilot.pause()
        assert not app.query_one("#relay-resume", tui.Button).disabled
async def test_quitting_while_the_relay_runs_asks_first(tmp_path):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._launch_relay(["start"])
        await pilot.pause()
        await app.action_quit()
        await pilot.pause()
        assert isinstance(app.screen, tui.QuitRelayScreen)
        await _click_quit(app, pilot, "#quit-leave")
    proc = FakeProcess.instances[-1]
    assert proc.unfollowed and not proc.stopped
async def test_quitting_while_the_relay_runs_stop_choice(tmp_path):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._launch_relay(["start"])
        await pilot.pause()
        await app.action_quit()
        await pilot.pause()
        assert isinstance(app.screen, tui.QuitRelayScreen)
        await _click_quit(app, pilot, "#quit-stop")
    proc = FakeProcess.instances[-1]
    assert proc.interrupted and proc.unfollowed
@pytest.mark.parametrize("button_id", ["#quit-leave", "#quit-stop"])
async def test_quitting_after_relay_finishes_while_modal_open_exits_safely(tmp_path, button_id):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._launch_relay(["start"])
        await pilot.pause()
        await app.action_quit()
        await pilot.pause()
        assert isinstance(app.screen, tui.QuitRelayScreen)
        proc = FakeProcess.instances[-1]
        await asyncio.to_thread(proc.finish, 0, "Plan complete: 1 task(s)\n")
        await pilot.pause()
        assert app._relay is None
        await _click_quit(app, pilot, button_id)


async def test_typed_start_without_any_plan_opens_plan_form(tmp_path, monkeypatch, installed_agents):
    monkeypatch.setattr(relay_ops, "list_plans", lambda root: [])
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app.query_one("#prompt", tui.Input).value = "start"
        await pilot.press("enter")
        await pilot.pause()
        assert FakeProcess.instances == []
        assert isinstance(app.screen, RelayPlanScreen)
        assert any("No plan yet -- let's make one." in line for line in _lines(app))


async def test_typed_start_with_plans_opens_run_choice_screen(tmp_path):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app.query_one("#prompt", tui.Input).value = "start"
        await pilot.press("enter")
        await pilot.pause()
        assert FakeProcess.instances == []
        assert isinstance(app.screen, RunChoiceScreen)


async def test_typed_start_with_plan_flag_launches_directly(tmp_path):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app.query_one("#prompt", tui.Input).value = "start --plan myplan.plan.md"
        await pilot.press("enter")
        await pilot.pause()
        proc = FakeProcess.instances[-1]
        assert proc.args == ["start", "--plan", "myplan.plan.md"]


async def test_a_stale_paused_run_offers_clear_instead_of_resume(tmp_path, monkeypatch):
    cleared = []
    monkeypatch.setattr(relay_ops, "paused_run", lambda root: True)
    monkeypatch.setattr(relay_ops, "stale_pause", lambda root: "CRS-4")
    monkeypatch.setattr(relay_ops, "clear_pause", lambda root: cleared.append(root))
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        button = app.query_one("#relay-resume", tui.Button)
        assert str(button.label) == "Clear old run" and not button.disabled
        await pilot.click("#relay-resume")
        await pilot.pause()
        assert cleared == [tmp_path] and FakeProcess.instances == []
        assert any("Cleared the finished run CRS-4." in line for line in _lines(app))


async def test_change_agents_opens_setup_from_a_pause(
    tmp_path, monkeypatch, installed_agents
):
    from whyline.console.relay_screens import RelaySetupScreen

    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._launch_relay(["start"])
        await pilot.pause()
        monkeypatch.setattr(relay_ops, "paused_run", lambda root: True)
        await asyncio.to_thread(FakeProcess.instances[-1].finish, 3, "Paused: tests failed\n")
        await pilot.pause()

        change_btn = app.query_one("#pause-change-agents", tui.Button)
        assert change_btn.display
        await pilot.click("#pause-change-agents")
        for _ in range(100):
            await pilot.pause(0.05)
            if isinstance(app.screen, RelaySetupScreen):
                break

        assert isinstance(app.screen, RelaySetupScreen)
        assert app.screen._paused


async def test_resume_in_setup_saves_and_then_resumes(tmp_path, monkeypatch, wait_until_settled):
    import subprocess
    from whyline.console.relay_screens import RelaySetupScreen
    from whyline_relay import failover

    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=tmp_path, capture_output=True)
    plan_file = tmp_path / "plans" / "myplan.plan.md"
    plan_file.parent.mkdir(parents=True, exist_ok=True)
    plan_file.write_text("- [ ] AGS-3: Test task\n")
    subprocess.run(["git", "add", "."], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, capture_output=True)

    failover.write_override(
        tmp_path, "implementer", failover.ActiveOverride("claude", "grok", "rate-limit", "2026-10-21T10:00:00")
    )
    plans = [
        relay_ops.PlanInfo(Path(tmp_path / "plans/myplan.plan.md"), "myplan", "draft", "2026-10-21T10:00:00", 0, 1)
    ]
    monkeypatch.setattr(relay_ops, "list_plans", lambda root: plans)
    monkeypatch.setattr(relay_ops, "select_plan", lambda *a: None)
    from whyline import account

    monkeypatch.setattr(
        relay_ops,
        "relay_agents",
        lambda root=None, which=None: ["claude", "codex", "grok", "antigravity"],
    )
    monkeypatch.setattr(
        account,
        "agent_status",
        lambda root, which=None: {
            agent: {
                "enabled": True,
                "installed": True,
                "available": True,
                "label": "ready",
                "hint": None,
            }
            for agent in ("claude", "codex", "grok", "antigravity")
        },
    )
    monkeypatch.setattr(
        relay_ops,
        "current_roles",
        lambda root: {
            "implementer": "grok",
            "tester": "codex",
            "reviewer": "claude",
            "backup": ["claude"],
        },
    )
    monkeypatch.setattr(
        relay_ops,
        "run_checks",
        lambda root, plan=None: [relay_ops.CheckLine("ok", "ok message")],
    )

    def do_save(root, i, t, r, b):
        return relay_ops.clear_stale_switches(
            root,
            saved={
                "implementer": ("grok", i),
                "tester": ("codex", t),
                "reviewer": ("claude", r),
            },
        )

    monkeypatch.setattr(relay_ops, "save_roles", do_save)

    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(110, 50)) as pilot:
        await _relay_mode(app, pilot)
        app._launch_relay(["start"])
        await pilot.pause()
        monkeypatch.setattr(relay_ops, "paused_run", lambda root: True)
        await asyncio.to_thread(FakeProcess.instances[-1].finish, 3, "Paused: limit hit\n")
        await pilot.pause()

        app.query_one("#pause-change-agents", tui.Button).press()
        await pilot.pause()
        assert isinstance(app.screen, RelaySetupScreen)
        screen = app.screen
        await wait_until_settled(pilot)

        screen.query_one("#rs-implementer", tui.Select).value = "antigravity"
        await pilot.pause()
        await pilot.click("#rs-check")
        for _ in range(50):
            if not screen.query_one("#rs-start", tui.Button).disabled:
                break
            await pilot.pause(0.05)
        assert not screen.query_one("#rs-start", tui.Button).disabled
        assert str(screen.query_one("#rs-start", tui.Button).label) == "Resume"

        await pilot.click("#rs-start")
        await pilot.pause()

        assert not isinstance(app.screen, RelaySetupScreen)
        lines = _lines(app)
        assert any("implementer was on backup claude; it now uses antigravity" in l for l in lines)
        assert FakeProcess.instances[-1].args[0] == "resume"


async def test_resume_allow_dirty_with_space_gets_hint(tmp_path):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        prompt = app.query_one("#prompt", tui.Input)
        prompt.value = "resume --allow dirty"
        await pilot.press("enter")
        await pilot.pause()
        lines = _lines(app)
        assert any("Did you mean --allow-dirty?" in l for l in lines)
        assert len(FakeProcess.instances) == 0


async def test_resume_passes_allow_dirty_when_task_draft_in_tree(tmp_path, monkeypatch):
    from whyline_relay import gitcheck, state as relay_state
    from whyline_relay.state import RelayState

    plan_file = tmp_path / "plans" / "myplan.plan.md"
    plan_file.parent.mkdir(parents=True, exist_ok=True)
    plan_file.write_text("- [ ] AGS-3: Test task\n")

    state = RelayState(
        task_id="AGS-3",
        branch="relay/myplan",
        plan="plans/myplan.plan.md",
        paused_reason="Paused: fail",
        round=1,
        log_path="",
        base_commit="abc",
    )
    relay_state.save(tmp_path, state)
    monkeypatch.setattr(relay_ops, "paused_run", lambda root: True)
    monkeypatch.setattr(gitcheck, "dirty_paths", lambda root: ["src/code.py"])

    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._setup_done(("resume", []))
        await pilot.pause()
        assert FakeProcess.instances[-1].args == ["resume", "--allow-dirty"]




def _paused_at_visit_cap(root, monkeypatch, dirty, handoff_files):
    from whyline import events, ledger, paths
    from whyline_relay import gitcheck, state as relay_state
    from whyline_relay.state import RelayState

    relay_state.save(root, RelayState(
        task_id="RSV-2",
        branch="relay/myplan",
        plan="plans/myplan.plan.md",
        paused_reason="RSV-2 hit stage 'draft''s 3-visit cap without reaching \"@complete\"",
        round=1,
        log_path="",
        base_commit="abc",
    ))
    ledger.append(paths.ledger_path(root), events.new_event(
        events.HANDOFF, task="RSV-2", from_actor="claude", to_actor="codex",
        status="ready", files=handoff_files,
    ))
    monkeypatch.setattr(relay_ops, "paused_run", lambda root: True)
    monkeypatch.setattr(gitcheck, "dirty_paths", lambda root: list(dirty))


async def _press_retry_stage(app, pilot):
    app.on_button_pressed(tui.Button.Pressed(app._main("#relay-retry-stage", tui.Button)))
    await pilot.pause()


async def test_retry_stage_keeps_the_capped_task_s_own_changes(tmp_path, monkeypatch):
    _paused_at_visit_cap(
        tmp_path, monkeypatch, ["src/a.py", ".whyline/relay/state.json"], ["src/a.py"]
    )
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        await _press_retry_stage(app, pilot)
        assert FakeProcess.instances[-1].args == ["resume", "--retry-stage", "--allow-dirty"]


async def test_retry_stage_names_an_unrelated_dirty_file_and_leaves_the_flag_off(
    tmp_path, monkeypatch
):
    _paused_at_visit_cap(tmp_path, monkeypatch, ["src/a.py", "notes.txt"], ["src/a.py"])
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        await _press_retry_stage(app, pilot)
        assert FakeProcess.instances[-1].args == ["resume", "--retry-stage"]
        transcript = " ".join(
            line.text.strip() for line in app._main("#transcript", tui.RichLog).lines
        )
        assert "unrelated uncommitted files block it: notes.txt" in transcript


async def test_retry_stage_on_a_clean_tree_has_no_flag(tmp_path, monkeypatch):
    _paused_at_visit_cap(tmp_path, monkeypatch, [], ["src/a.py"])
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        await _press_retry_stage(app, pilot)
        assert FakeProcess.instances[-1].args == ["resume", "--retry-stage"]
        assert not any("unrelated uncommitted" in line for line in _lines(app))


# ASK-1: Ask agent at every pause.


def _git_repo(path: Path, config: str) -> None:
    import subprocess

    for args in (
        ["init", "-q"],
        ["config", "user.name", "Test"],
        ["config", "user.email", "test@test.local"],
    ):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)
    relay = path / ".whyline" / "relay"
    relay.mkdir(parents=True)
    (relay / "config.toml").write_text(config, encoding="utf-8")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=path, check=True, capture_output=True)


def _sticky_switch(monkeypatch) -> None:
    """A sticky-switch pause whose only rule-based fix is not recommended."""
    from whyline.console import recovery

    problem = recovery.Problem(
        id="sticky-switch",
        summary="implementer is still switched to claude",
        evidence=["implementer: antigravity -> claude"],
        options=[
            recovery.Option("switch-back", "Switch back anyway", "roles reset implementer",
                            recommended=False, confirm=False),
            recovery.Option("show", "Show evidence", "print the evidence again",
                            recommended=False, confirm=False),
            recovery.Option("cancel", "Cancel", "cancel resolve", recommended=False, confirm=False),
        ],
    )
    monkeypatch.setattr(recovery, "_rule_problems", lambda root, fails, reason: [problem])


async def _ask_and_wait(app, pilot) -> None:
    await pilot.click("#resolve-ask-agent")
    await pilot.pause()
    for _ in range(300):  # 15 s ceiling; Windows git is slow
        if not getattr(app, "_resolve_running", False):
            break
        await pilot.pause(0.05)
    await pilot.pause()


async def test_ask_agent_is_offered_at_a_sticky_switch_pause(tmp_path, monkeypatch):
    _git_repo(tmp_path, 'plan = "plan.md"\n[roles]\nimplementer = "codex"\n')
    _sticky_switch(monkeypatch)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._start_resolve_flow(source="resume", fail_lines=[])
        await pilot.pause()
        ids = [b.id for b in app._main("#resolve-actions").query(tui.Button)]
        # Recommended first; with no recommended fix, that is Ask agent.
        assert ids == ["resolve-ask-agent", "resolve-switch-back", "resolve-show", "resolve-cancel"]
        assert any("Ask agent (recommended)" in line for line in _lines(app))


async def test_ask_agent_limit_on_first_agent_falls_to_backup_and_says_so(tmp_path, monkeypatch):
    _git_repo(
        tmp_path,
        'plan = "plan.md"\n[backup]\nchain = ["claude"]\n'
        '[roles]\nimplementer = "codex"\nreviewer = "claude"\n',
    )
    _sticky_switch(monkeypatch)
    called = []

    def fake_runner(command, prompt, **kwargs):
        called.append(kwargs["agent_name"])
        if kwargs["agent_name"] == "codex":
            return "ERROR: You've hit your usage limit.\n"
        return "EXPLANATION: Claude looked.\nRECOMMEND: wait\n"

    app = tui.WhylineConsoleApp(root=tmp_path, runner=fake_runner)
    app.session.agent = "codex"
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._start_resolve_flow(source="resume", fail_lines=[])
        await pilot.pause()
        await _ask_and_wait(app, pilot)
        assert called == ["codex", "claude"]
        lines = _lines(app)
        assert any("Asking codex to analyse the problem" in line for line in lines)
        assert any("codex hit a usage limit; asking claude" in line for line in lines)
        assert any("Claude looked." in line for line in lines)
        assert app.query("#resolve-wait")


async def test_ask_agent_that_edits_a_file_is_refused_and_the_edit_reported(tmp_path, monkeypatch):
    _git_repo(tmp_path, 'plan = "plan.md"\n[roles]\nimplementer = "codex"\n')
    _sticky_switch(monkeypatch)

    def fake_runner(command, prompt, **kwargs):
        (tmp_path / "README.md").write_text("edited\n", encoding="utf-8")
        return "EXPLANATION: Done.\nRECOMMEND: wait\n"

    app = tui.WhylineConsoleApp(root=tmp_path, runner=fake_runner)
    app.session.agent = "codex"
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._start_resolve_flow(source="resume", fail_lines=[])
        await pilot.pause()
        await _ask_and_wait(app, pilot)
        lines = _lines(app)
        assert any("modified files: README.md" in line for line in lines)
        assert not app.query("#resolve-wait")
        # The rule-based fix is still there to press.
        assert app.query("#resolve-switch-back")
        assert app.query("#resolve-cancel")


def _status(started=None, task="T3"):
    return relay_ops.LiveStatus(
        task=task, agent="codex", role="implementer", stage="implement",
        visit=1, round=1, max_rounds=3, started=started,
        position=3, total=10, done=2,
    )


def _thinking(app) -> str:
    return str(app._main("#thinking", tui.Static).render())


async def _running_relay(app, pilot, monkeypatch, status, reads=None):
    from datetime import datetime
    clock = {"mono": 100.0, "wall": datetime(2026, 11, 1, 12, 0).astimezone()}
    app._clock = lambda: clock["mono"]
    app._wall = lambda: clock["wall"]

    def fake_status(root):
        if reads is not None:
            reads.append(root)
        value = status["value"]
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(relay_ops, "live_status", fake_status)
    await _relay_mode(app, pilot)
    app._launch_relay(["start"])
    await pilot.pause()
    return clock


async def test_busy_line_shows_the_live_relay_summary(tmp_path, monkeypatch):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        status = {"value": _status()}
        await _running_relay(app, pilot, monkeypatch, status)
        app._tick()
        line = _thinking(app)
        assert "relay: T3 (3 of 10, 20%) · implementing · codex · round 1 of 3" in line
        assert "…" not in line


async def test_elapsed_follows_the_marker_start_not_the_launch(tmp_path, monkeypatch):
    from datetime import timedelta
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        status = {"value": None}
        clock = await _running_relay(app, pilot, monkeypatch, status)
        # The marker was written 7 minutes after the console launched.
        clock["wall"] += timedelta(minutes=7)
        clock["mono"] += 420
        status["value"] = _status(started=clock["wall"])
        app._tick()
        assert _thinking(app).endswith("· 0s")


async def test_two_ticks_within_two_seconds_read_once(tmp_path, monkeypatch):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        reads = []
        status = {"value": _status()}
        clock = await _running_relay(app, pilot, monkeypatch, status, reads)
        clock["mono"] += 10
        before = len(reads)
        app._tick()
        clock["mono"] += 1.5
        app._tick()
        assert len(reads) == before + 1
        clock["mono"] += 1
        app._tick()
        assert len(reads) == before + 2


async def test_a_failing_read_keeps_the_previous_line(tmp_path, monkeypatch):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        status = {"value": _status()}
        clock = await _running_relay(app, pilot, monkeypatch, status)
        clock["mono"] += 10
        app._tick()
        assert "relay: T3 (3 of 10" in _thinking(app)
        status["value"] = OSError("gone")
        clock["mono"] += 10
        app._tick()
        assert "relay: T3 (3 of 10" in _thinking(app)


async def test_finishing_clears_it_and_chat_replies_show_label_and_seconds(
    tmp_path, monkeypatch
):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        status = {"value": _status()}
        clock = await _running_relay(app, pilot, monkeypatch, status)
        clock["mono"] += 10
        app._tick()
        assert app._relay_status is not None
        await asyncio.to_thread(FakeProcess.instances[-1].finish, 0, "")
        await pilot.pause()
        assert app._relay_status is None
        app._busy_text = "thinking"
        app._busy_since = app._clock()
        app._tick()
        assert "thinking… " in _thinking(app) and _thinking(app).endswith("s")


def _outcome(issues=("fix a", "fix b"), sent_back=True):
    return relay_ops.RoundOutcome(
        at="t", from_actor="codex", to_actor="claude", status="failed", summary="",
        issues=tuple(issues), tests=(("uv run pytest", "1 failed"),), sent_back=sent_back,
    )


async def test_issues_text_labels_derived_issues_and_why_only_when_sent_back():
    from dataclasses import replace

    from whyline.console.relay_screens import issues_text

    back = replace(_outcome(), summary="It broke. More.", derived=True, source="summary")
    text = issues_text([back])
    assert "2 issues (from the summary)" in text
    assert text.index("2. fix b") < text.index("  Why: It broke.") < text.index("Test:")
    assert "(from the tests)" in issues_text([replace(back, source="tests")])
    passed = replace(back, sent_back=False)
    assert "Why:" not in issues_text([passed])
    assert "(from" not in issues_text([_outcome()])


async def test_issues_button_is_disabled_with_no_outcomes(tmp_path, monkeypatch):
    monkeypatch.setattr(relay_ops, "current_task", lambda root: "T1")
    monkeypatch.setattr(relay_ops, "task_rounds", lambda root, task: [])
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._sync_relay_buttons()
        assert app.query_one("#relay-issues", tui.Button).disabled


async def test_issues_button_opens_raaid_tab_on_current_task(tmp_path, monkeypatch):
    from whyline.console import file_pane
    from whyline.console.raaid_tab import RaaidPanel
    from whyline.raaid.store import Kind

    plan = tmp_path / "plans" / "demo.plan.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("- [ ] T1: First\n- [ ] T2: Second\n", encoding="utf-8")
    rounds = [_outcome(), _outcome(issues=(), sent_back=False)]
    monkeypatch.setattr(file_pane, "active_plan_file", lambda root: plan)
    monkeypatch.setattr(relay_ops, "current_task", lambda root: "T2")
    monkeypatch.setattr(relay_ops, "task_rounds", lambda root, task: rounds if task == "T2" else [])
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test(size=(140, 40)) as pilot:
        await _relay_mode(app, pilot)
        app._sync_relay_buttons()
        button = app.query_one("#relay-issues", tui.Button)
        assert not button.disabled
        button.press()
        await pilot.pause()
        await pilot.pause()
        assert app._files_on
        assert app._file_choice == "raaid"
        panel = app.query_one("#raaid-panel", RaaidPanel)
        assert panel._kind == Kind.ISSUE
        assert panel._scope == "plan"
        assert panel.query_one("#raaid-rounds-task", tui.Select).value == "T2"
        text = panel.query_one("#raaid-rounds-text", tui.TextArea).text
        first = text.index("Round 1 · codex → claude · ✗ sent back · 2 issues")
        second = text.index("Round 2 · codex → claude · ✓ passed · 0 issues")
        assert first < text.index("1. fix a") < text.index("2. fix b") < second
        assert "Test: uv run pytest: 1 failed" in text


async def test_tester_narration_shows_suite_progress(tmp_path, monkeypatch):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        base = _status()
        tester = relay_ops.LiveStatus(**{**base.__dict__, "stage": "test", "role": "tester"})
        await _running_relay(app, pilot, monkeypatch, {"value": tester})
        app._relay_line("The repository run has crossed 32% without an error")
        app._tick()
        assert "suite 32%, 0 failed (codex says)" in _thinking(app)


async def test_release_button_shows_only_in_relay_mode(tmp_path):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        app.session.mode = "chat"
        app._sync_mode_indicator()
        await pilot.pause()
        assert not app.query_one("#relay-release", tui.Button).display
        await _relay_mode(app, pilot)
        button = app.query_one("#relay-release", tui.Button)
        assert button.display and not button.disabled


async def test_release_button_disabled_while_running_but_not_on_release_pause(tmp_path):
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._launch_relay(["start"])
        await pilot.pause()
        app._sync_relay_buttons()
        assert app.query_one("#relay-release", tui.Button).disabled
        await asyncio.to_thread(FakeProcess.instances[-1].finish, 0, "")
        await pilot.pause()
        app._release_task = ("REL-1", [])
        app._sync_relay_buttons()
        assert not app.query_one("#relay-release", tui.Button).disabled


# -- REL-10: running a release from the console -------------------------------

import threading
from datetime import datetime, timezone

from whyline.console.release_screens import (
    ConfirmStepScreen, NotesReviewScreen, ReleaseChoice, ReleaseFailedScreen,
)
from whyline.release import engine as release_engine
from whyline.release import github as release_github
from whyline.release import plan as release_plan


def _step(step_id, title, irreversible=False, run=None, done=False):
    return release_engine.Step(
        step_id, title, irreversible, lambda: done, run or (lambda cancel: None))


def _fake_plan(monkeypatch, steps):
    monkeypatch.setattr(
        release_plan, "build",
        lambda root, cfg, version, **kw: release_engine.Plan(version, list(steps)))


async def _until(pilot, condition, tries=1500):  # 15 s: the Windows 3.11 runner is slow
    for _ in range(tries):
        if condition():
            return
        await pilot.pause(0.01)
    raise AssertionError("condition never became true")


def _screen_is(app, cls):
    # Pushed is not composed: on a slow runner the screen is current a few frames
    # before its children exist, and a query then finds nothing.
    return isinstance(app.screen, cls) and app.screen.is_mounted


async def _begin(app, pilot, mode="ask"):
    await _relay_mode(app, pilot)
    app._start_release(ReleaseChoice("1.2.3", mode))
    await pilot.pause()


def _output(app):
    return "\n".join(_lines(app))


class _Engine:
    """Stands in for the release engine module; only run is used."""

    def __init__(self, run):
        self.run = run


async def test_release_run_updates_busy_line_with_step_and_percent(tmp_path, monkeypatch):
    gate = threading.Event()
    seen = []

    def fake_run(root, plan, **kw):
        now = datetime.now(timezone.utc)
        kw["on_progress"](release_engine.Progress(1, 4, "Write release notes", "Running", now, now))
        seen.append(True)
        gate.wait(5)
        return release_engine.Result("done", "The release finished.")

    app = tui.WhylineConsoleApp(root=tmp_path)
    app._release_engine = _Engine(fake_run)
    _fake_plan(monkeypatch, [_step("a", "A")])
    async with app.run_test() as pilot:
        await _begin(app, pilot)
        await _until(pilot, lambda: seen)
        await pilot.pause()
        app._tick()
        line = _thinking(app)
        assert "release: v1.2.3 · step 2 of 4 (25%) · Write release notes · Running · " in line
        assert any("release · Write release notes: Running" in l for l in _lines(app))
        gate.set()
        await _until(pilot, lambda: not app._release_running())
        assert "Release v1.2.3 finished." in _output(app)


@pytest.mark.parametrize(
    "mode, expected",
    [("step", ["Push", "Publish"]), ("ask", ["Push"]), ("auto", [])],
)
async def test_confirm_modals_per_mode(tmp_path, monkeypatch, mode, expected):
    ran = []
    steps = [
        _step("push", "Push", True, lambda c: ran.append("push")),
        _step("pub", "Publish", True, lambda c: ran.append("pub")),
    ]
    _fake_plan(monkeypatch, steps)
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _begin(app, pilot, mode)
        asked = []
        for _ in range(len(expected)):
            await _until(pilot, lambda: _screen_is(app, ConfirmStepScreen))
            asked.append(str(app.screen.query_one("#release-confirm-title").render()))
            app.screen.query_one("#release-go", tui.Button).press()
            await pilot.pause()
        await _until(pilot, lambda: not app._release_running())
        assert [a.removeprefix("Next step: ") for a in asked] == expected
        assert ran == ["push", "pub"]


async def test_bring_in_main_confirmation_shows_source_text(tmp_path, monkeypatch):
    _fake_plan(monkeypatch, [_step("bring-in-main", "Bring in main", True)])
    monkeypatch.setattr(release_plan, "bring_confirmation",
                        lambda root, cfg, **kw: "Releasing from main at abc123.")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        await _until(pilot, lambda: _screen_is(app, ConfirmStepScreen)
                     and app.screen.query("#release-go"))
        detail = app.screen.query_one("#release-confirm-detail")
        assert "Releasing from main at abc123." in str(detail.render())
        app.screen.query_one("#release-go", tui.Button).press()
        await _until(pilot, lambda: not app._release_running())


async def test_stop_here_pauses_the_release(tmp_path, monkeypatch):
    ran = []
    _fake_plan(monkeypatch, [_step("push", "Push", True, lambda c: ran.append(1))])
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _begin(app, pilot, "step")
        await _until(pilot, lambda: _screen_is(app, ConfirmStepScreen))
        app.screen.query_one("#release-stop-here", tui.Button).press()
        await _until(pilot, lambda: not app._release_running())
        assert ran == []
        assert "You stopped before Push." in _output(app)


async def test_notes_review_in_ask_mode(tmp_path, monkeypatch):
    results = []

    def fake_run(root, plan, **kw):
        step = next(s for s in plan.steps if s.id == "notes")
        try:
            step.run(threading.Event())
            results.append("used")
        except Exception as exc:
            results.append(str(exc))
        return release_engine.Result("done", "")

    opened = []
    app = tui.WhylineConsoleApp(root=tmp_path)
    app._release_engine = _Engine(fake_run)
    app._release_ask_agent = lambda prompt: (
        "<notes>\n## New\n- I fixed this\n- Users can do a thing\n</notes>"
    )
    app._release_open_file = lambda path: opened.append(path) or ""
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        # Wait for the window's buttons, not just the screen: under the full
        # suite the screen can be pushed before its children are mounted.
        await _until(pilot, lambda: _screen_is(app, NotesReviewScreen)
                     and app.screen.query("#release-notes-removed"))
        area = app.screen.query_one("#release-notes-text", tui.TextArea)
        assert area.read_only and "Users can do a thing" in area.text
        summary = app.screen.query_one("#release-notes-summary", tui.Static)
        assert "1 lines removed" in str(summary.renderable)
        app.screen.query_one("#release-notes-removed", tui.Button).press()
        await _until(pilot, lambda: app.screen.query("#release-notes-before"))
        before = app.screen.query_one("#release-notes-before", tui.TextArea).text
        after = app.screen.query_one("#release-notes-after", tui.TextArea).text
        assert "✗ - I fixed this" in before
        assert "I fixed this" not in after
        app.screen.query_one("#release-notes-use", tui.Button).press()
        await _until(pilot, lambda: not app._release_running())
        assert results == ["used"]

        await _begin(app, pilot, "ask")
        await _until(pilot, lambda: _screen_is(app, NotesReviewScreen)
                     and app.screen.query("#release-notes-edit"))
        app.screen.query_one("#release-notes-edit", tui.Button).press()
        await _until(pilot, lambda: bool(opened) and _screen_is(app, NotesReviewScreen)
                     and app.screen.query("#release-notes-use"))
        assert len(opened) == 1  # the notes are shown again after the editor
        app.screen.query_one("#release-notes-use", tui.Button).press()
        await _until(pilot, lambda: not app._release_running())
        assert results[-1] == "used"


async def test_notes_stop_cancels_without_a_failure_popup(tmp_path, monkeypatch):
    cancelled = []

    def fake_run(root, plan, **kw):
        step = next(s for s in plan.steps if s.id == "notes")
        try:
            step.run(kw["cancel_event"])
        except Exception:
            pass
        cancelled.append(kw["cancel_event"].is_set())
        return release_engine.Result("failed", "stopped")

    app = tui.WhylineConsoleApp(root=tmp_path)
    app._release_engine = _Engine(fake_run)
    app._release_ask_agent = lambda prompt: "<notes>\nnotes\n</notes>"
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        await _until(
            pilot,
            lambda: _screen_is(app, NotesReviewScreen) and app.screen.query("#release-notes-stop"),
        )
        app.screen.query_one("#release-notes-stop", tui.Button).press()
        await _until(pilot, lambda: not app._release_running())
        assert cancelled == [True]
        assert not _screen_is(app, ReleaseFailedScreen)


async def test_stop_button_cancels_the_release(tmp_path, monkeypatch):
    started = threading.Event()

    def slow(cancel):
        started.set()
        cancel.wait(5)

    _fake_plan(monkeypatch, [_step("a", "Slow", False, slow), _step("b", "Never")])
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _begin(app, pilot, "auto")
        await _until(pilot, started.is_set)
        stop = app.query_one("#stop", tui.Button)
        assert not stop.disabled
        stop.press()
        await _until(pilot, lambda: not app._release_running())
        assert "The release was cancelled." in _output(app)
        assert not _screen_is(app, ReleaseFailedScreen)


async def test_failure_offers_resume_and_open_pr_when_flagged(tmp_path, monkeypatch):
    attempts = []

    def push(cancel):
        attempts.append(1)
        if len(attempts) == 1:
            raise release_github.StepError(
                "main is protected; open a pull request instead", open_pr=True)

    _fake_plan(monkeypatch, [_step("push", "Push", False, push)])
    prs = []
    app = tui.WhylineConsoleApp(root=tmp_path)
    app._release_open_pr_fn = lambda root, branch: prs.append(branch) or "https://pr/1"
    async with app.run_test() as pilot:
        await _begin(app, pilot, "auto")
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen))
        assert "protected" in str(app.screen.query_one("#release-failed-reason").render())
        app.screen.query_one("#release-open-pr", tui.Button).press()
        await _until(pilot, lambda: "Pull request: https://pr/1" in _output(app))
        assert prs == ["main"]


async def test_failure_resume_release_runs_it_again(tmp_path, monkeypatch):
    attempts = []

    def push(cancel):
        attempts.append(1)
        if len(attempts) == 1:
            raise release_github.StepError("git push failed")

    _fake_plan(monkeypatch, [_step("push", "Push", False, push)])
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _begin(app, pilot, "auto")
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen))
        app.screen.query_one("#release-resume", tui.Button).press()
        await _until(pilot, lambda: len(attempts) == 2 and not app._release_running())
        assert "Release v1.2.3 finished." in _output(app)


async def test_failure_rerun_reaches_rerun_and_resume(tmp_path, monkeypatch):
    from whyline.release import ci_failure

    def boom(cancel):
        raise release_github.StepError("CI failed")

    _fake_plan(monkeypatch, [_step("ci", "CI", False, boom)])
    calls = []

    def fake_rerun(root, steps, **kwargs):
        calls.append(sorted(steps))
        return release_engine.Result("done", "ok")

    app = tui.WhylineConsoleApp(root=tmp_path)
    app._release_rerun_fn = fake_rerun
    monkeypatch.setattr(
        app, "_saved_failure",
        lambda: ci_failure.Failure(cause="no-runner", run_id="9", job="macos"))
    async with app.run_test() as pilot:
        await _begin(app, pilot, "auto")
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen))
        app.screen.query_one("#release-rerun", tui.Button).press()
        await _until(pilot, lambda: bool(calls) and not app._release_running())
        assert calls == [["ci"]]
        assert "Release v1.2.3 finished." in _output(app)


async def test_plain_failure_has_no_open_pr(tmp_path, monkeypatch):
    def boom(cancel):
        raise release_github.StepError("git push failed")

    _fake_plan(monkeypatch, [_step("push", "Push", False, boom)])
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _begin(app, pilot, "auto")
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen))
        assert app.screen.query_one("#release-resume", tui.Button)
        assert not app.screen.query("#release-open-pr")


async def test_relay_run_and_resume_disabled_during_a_release(tmp_path, monkeypatch):
    gate = threading.Event()
    started = threading.Event()

    def hold(cancel):
        started.set()
        gate.wait(5)

    monkeypatch.setattr(relay_ops, "paused_run", lambda root: True)
    _fake_plan(monkeypatch, [_step("a", "Hold", False, hold)])
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._sync_relay_buttons()
        assert not app.query_one("#relay-run", tui.Button).disabled
        assert not app.query_one("#relay-resume", tui.Button).disabled
        app._start_release(ReleaseChoice("1.2.3", "auto"))
        await _until(pilot, started.is_set)
        app._sync_relay_buttons()
        assert app.query_one("#relay-run", tui.Button).disabled
        assert app.query_one("#relay-resume", tui.Button).disabled
        gate.set()
        await _until(pilot, lambda: not app._release_running())
        assert not app.query_one("#relay-run", tui.Button).disabled
        assert not app.query_one("#relay-resume", tui.Button).disabled


# -- REL-12: a plan's release task, and release after a plan --------------------

from dataclasses import replace as _replace

from whyline.console.release_screens import ReleaseScreen
from whyline.release import config as release_config
from whyline.release import ready as release_ready
from whyline.release import version as release_version


def _ready(monkeypatch, ok=True):
    monkeypatch.setattr(release_version, "current", lambda root, cfg: "1.2.2")
    items = [release_ready.ReadyItem("git", ok, "git is installed", "" if ok else "Install git")]
    monkeypatch.setattr(release_ready, "check", lambda root, cfg, version, **kw: items)


def _plan_done(monkeypatch, tmp_path, done=3, total=3):
    plan = tmp_path / "plans" / "x.plan.md"
    monkeypatch.setattr(relay_ops, "configured_plan", lambda root: plan)
    monkeypatch.setattr(
        relay_ops, "list_plans",
        lambda root: [relay_ops.PlanInfo(plan, "x", "hand", "", done, total)])


def _after_plan_config(tmp_path, mode):
    release_config.save(tmp_path, _replace(
        release_config.ReleaseConfig(), mode=mode, start_after_plan=True))


async def _run_release_from_pause(app, pilot):
    await _relay_mode(app, pilot)
    app._release_task = ("REL-1", ["1. Tag it", "2. Push it"])
    app._ask_mark_released()
    await pilot.pause()
    app.screen.query_one("#run-release", tui.Button).press()
    await pilot.pause()
    assert _screen_is(app, ReleaseScreen)
    assert "Tag it" in str(app.screen.query_one("#release-body").query(tui.Static).first().render())
    app.screen.query_one("#release-check", tui.Button).press()
    await _until(pilot, lambda: not app.screen.query_one("#release-start", tui.Button).disabled)
    app.screen.query_one("#release-start", tui.Button).press()


async def test_run_release_on_a_release_pause_sends_done_after_success(tmp_path, monkeypatch):
    _ready(monkeypatch)
    app = tui.WhylineConsoleApp(root=tmp_path)
    app._release_engine = _Engine(lambda root, plan, **kw: release_engine.Result("done", ""))
    _fake_plan(monkeypatch, [_step("a", "A")])
    async with app.run_test() as pilot:
        await _run_release_from_pause(app, pilot)
        await _until(pilot, lambda: bool(FakeProcess.instances))
        assert FakeProcess.instances[-1].args == ["done", "REL-1"]
        assert app._release_task is None


async def test_run_release_that_fails_leaves_the_relay_paused(tmp_path, monkeypatch):
    _ready(monkeypatch)
    app = tui.WhylineConsoleApp(root=tmp_path)
    app._release_engine = _Engine(lambda root, plan, **kw: release_engine.Result("failed", "boom"))
    _fake_plan(monkeypatch, [_step("a", "A")])
    async with app.run_test() as pilot:
        await _run_release_from_pause(app, pilot)
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen))
        assert FakeProcess.instances == []
        assert app._release_task == ("REL-1", ["1. Tag it", "2. Push it"])


async def test_start_after_plan_opens_the_screen_checked_and_waits_in_ask_mode(tmp_path, monkeypatch):
    _ready(monkeypatch)
    _plan_done(monkeypatch, tmp_path)
    _after_plan_config(tmp_path, "ask")
    ran = []
    app = tui.WhylineConsoleApp(root=tmp_path)
    app._release_engine = _Engine(lambda root, plan, **kw: ran.append(1))
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._launch_relay(["start"])
        await pilot.pause()
        await asyncio.to_thread(FakeProcess.instances[-1].finish, 0, "all done")
        await _until(pilot, lambda: _screen_is(app, ReleaseScreen))
        await pilot.pause(0.1)
        await _until(pilot, lambda: "✓ git is installed" in str(
            app.screen.query_one("#release-check-result").render()))
        await pilot.pause(0.1)
        assert not app._release_running() and not ran
        assert not app.screen.query_one("#release-start", tui.Button).disabled


async def test_start_after_plan_does_nothing_while_tasks_are_unticked(tmp_path, monkeypatch):
    _ready(monkeypatch)
    _plan_done(monkeypatch, tmp_path, done=2, total=3)
    _after_plan_config(tmp_path, "ask")
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._release_after_plan()
        await pilot.pause()
        assert not _screen_is(app, ReleaseScreen)


async def test_no_release_after_plan_while_the_queue_is_active(tmp_path, monkeypatch):
    from whyline.queue import state as queue_state

    _ready(monkeypatch)
    _plan_done(monkeypatch, tmp_path)
    _after_plan_config(tmp_path, "ask")
    app = tui.WhylineConsoleApp(root=tmp_path)
    assert app._plan_release_due()
    queue_state.save(tmp_path, queue_state.Queue(started="2026-12-02T10:00:00+00:00"))
    assert not app._plan_release_due()
    queue_state.save(tmp_path, queue_state.Queue(
        started="2026-12-02T10:00:00+00:00", finished="2026-12-02T11:00:00+00:00"))
    assert app._plan_release_due()


@pytest.mark.parametrize("ok, starts", [(True, True), (False, False)])
async def test_auto_release_after_a_plan_only_starts_on_an_all_ready_check(
        tmp_path, monkeypatch, ok, starts):
    _ready(monkeypatch, ok)
    _plan_done(monkeypatch, tmp_path)
    _after_plan_config(tmp_path, "auto")
    ran = []

    def fake_run(root, plan, **kw):
        ran.append(1)
        return release_engine.Result("done", "")

    _fake_plan(monkeypatch, [_step("a", "A")])
    app = tui.WhylineConsoleApp(root=tmp_path)
    app._release_engine = _Engine(fake_run)
    async with app.run_test() as pilot:
        await _relay_mode(app, pilot)
        app._release_after_plan()
        await pilot.pause()
        if starts:
            await _until(pilot, lambda: bool(ran))
        else:
            await _until(pilot, lambda: "✗" in str(
                app.screen.query_one("#release-check-result").render()))
            await pilot.pause(0.1)
            assert not ran and _screen_is(app, ReleaseScreen)


# -- RCR-5: Ask an agent, then Fix with an agent ------------------------------


async def _failed_with_answer(app, pilot, monkeypatch, reply):
    from types import SimpleNamespace

    from whyline.release import ci_failure

    def boom(cancel):
        raise release_github.StepError("CI failed")

    _fake_plan(monkeypatch, [_step("ci", "CI", False, boom)])
    monkeypatch.setattr(
        app, "_saved_failure",
        lambda: ci_failure.Failure(cause="tests", run_id="9", job="test"))
    app._release_ask_agent = lambda prompt: reply
    app._release_run = lambda args, cwd=None, **kw: SimpleNamespace(
        returncode=1, stdout="", stderr="")
    await _begin(app, pilot, "auto")
    await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen))
    app.screen.query_one("#release-ask", tui.Button).press()


async def test_ask_an_agent_shows_the_answer_without_fix_when_not_needed(tmp_path, monkeypatch):
    from whyline.console.release_screens import ReleaseAnswerScreen

    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _failed_with_answer(
            app, pilot, monkeypatch, "<answer>Just rerun.</answer>\nNEEDS_CODE_FIX: no")
        await _until(pilot, lambda: _screen_is(app, ReleaseAnswerScreen))
        assert "Asking" in _output(app)
        assert "Just rerun." in str(app.screen.query_one("#release-answer-text").render())
        assert not app.screen.query("#release-fix")


async def test_fix_with_an_agent_gets_the_failure_and_answer(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from whyline.console import fixmode
    from whyline.console.release_screens import ReleaseAnswerScreen, ReleaseFixResultScreen

    seen = []

    def fake_fix(root, session, **kw):
        seen.append(([t.text for t in session.turns], kw["agent_chain"]))
        return SimpleNamespace(status="proposal", agent="claude", diagnosis="done", changes=[],
                               snapshot=None, violations=[])

    monkeypatch.setattr(fixmode, "run_fix", fake_fix)
    monkeypatch.setattr(fixmode, "fix_level", lambda root: fixmode.LEVEL_APPROVAL)
    monkeypatch.setattr(fixmode, "open_session",
                        lambda root, pid, agent="": fixmode.Session(pause_id=pid, agent="claude"))
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _failed_with_answer(
            app, pilot, monkeypatch, "<answer>Fix the test.</answer>\nNEEDS_CODE_FIX: yes")
        await _until(pilot, lambda: _screen_is(app, ReleaseAnswerScreen))
        app.screen.query_one("#release-fix", tui.Button).press()
        await _until(pilot, lambda: _screen_is(app, ReleaseFixResultScreen))
        texts, chain = seen[0]
        assert "CI failed" in texts[0] or "test" in texts[0]
        assert texts[1] == "Fix the test."
        app.screen.query_one("#release-fix-keep", tui.Button).press()
        await _until(pilot, lambda: "Start a new release when the fix is in; v1.2.3 is already tagged."
                     in _output(app))
        assert "Nothing was pushed" in _output(app)


# -- RSO-9: Resolve on a stopped release ---------------------------------------


class _Stop(Exception):
    def __init__(self, message, kind):
        super().__init__(message)
        self.kind = kind
        self.data = {}


def _stopped_on(monkeypatch, app, kind, ask=None):
    from whyline.release import resolve as release_resolve

    seen = []

    def explain_stop(root, cfg, version, got_kind, data, reason, **kw):
        seen.append(got_kind)
        return release_resolve.Resolution(got_kind, "Problem", ("a fact",))

    def boom(cancel):
        raise _Stop("it stopped", kind)

    monkeypatch.setattr(release_resolve, "explain_stop", explain_stop)
    monkeypatch.setattr(app, "_saved_failure", lambda: None)
    app._release_ask_agent = ask or (lambda prompt: "")
    _fake_plan(monkeypatch, [_step("s", "S", False, boom)])
    return seen


def _shown_buttons(app):
    return {b.id for b in app.screen.query(tui.Button)
            if all(w.display for w in b.ancestors_with_self)}


def _resolve_ready(app):
    from whyline.console.release_screens import ResolveScreen

    screen = app.screen
    return isinstance(screen, ResolveScreen) and screen._res is not None and not screen._working


@pytest.mark.parametrize("kind", ["merge-conflict", "dirty", "check-failed", "push-behind",
                                  "tag-exists", "release-exists", "publish-failed"])
async def test_resolve_opens_for_each_stop_kind(tmp_path, monkeypatch, kind):
    app = tui.WhylineConsoleApp(root=tmp_path)
    seen = _stopped_on(monkeypatch, app, kind)
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen))
        resolve = app.screen.query_one("#release-resolve", tui.Button)
        assert resolve.variant == "primary"
        assert app.screen.query_one("#release-resume", tui.Button).variant == "default"
        resolve.press()
        await _until(pilot, lambda: _resolve_ready(app))
        assert seen == [kind]


async def test_a_ci_timeout_resolves_to_keep_waiting_or_open_the_run(tmp_path, monkeypatch):
    from whyline.console.release_screens import ResolveScreen

    app = tui.WhylineConsoleApp(root=tmp_path)
    monkeypatch.setattr(app, "_saved_failure", lambda: None)
    url = "https://github.com/o/r/actions/runs/9"

    def boom(cancel):
        raise release_github.StepError(
            "CI is still running after 120 minutes (0 of 1 checks); resume to keep waiting",
            kind="ci-timeout", data={"sha": "abc", "url": url, "minutes": 120})

    _fake_plan(monkeypatch, [_step("ci", "CI", False, boom)])
    opened = []
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen)
                     and app.screen.query("#release-resolve"))
        failed = app.screen
        failed._open_url = opened.append
        failed.query_one("#release-resolve", tui.Button).press()
        await _until(pilot, lambda: _resolve_ready(app))
        labels = [str(b.label) for b in app.screen.query("#resolve-options Button")]
        assert labels == ["Keep waiting", "Open the run"]
        app.screen.query_one("#resolve-opt-1", tui.Button).press()
        await _until(pilot, lambda: opened == [url])
        assert app.screen is failed  # the stop stays after opening the run
        resumed = []
        monkeypatch.setattr(app, "_run_release", lambda **kw: resumed.append(kw))
        failed.query_one("#release-resolve", tui.Button).press()
        await _until(pilot, lambda: _resolve_ready(app))
        app.screen.query_one("#resolve-opt-0", tui.Button).press()
        await _until(pilot, lambda: resumed == [{"resume": True}])
        assert not isinstance(app.screen, ResolveScreen)


async def test_a_ci_failure_keeps_the_old_buttons_only(tmp_path, monkeypatch):
    from whyline.release import ci_failure

    app = tui.WhylineConsoleApp(root=tmp_path)
    monkeypatch.setattr(
        app, "_saved_failure", lambda: ci_failure.Failure(cause="tests", run_id="9", job="t"))

    def boom(cancel):
        raise release_github.StepError("CI failed")

    _fake_plan(monkeypatch, [_step("ci", "CI", False, boom)])
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen))
        ids = {b.id for b in app.screen.query(tui.Button)}
        assert ids == {"release-rerun", "release-ask", "release-open-run",
                       "release-failed-close"}


async def _propose(app, pilot, text="fix it"):
    app.screen.query_one("#resolve-say", tui.Input).value = text
    await pilot.pause()
    app.screen.query_one("#resolve-ask-go", tui.Button).press()
    await _until(pilot, lambda: _resolve_ready(app)
                 and not app.screen.query_one("#resolve-proposal").has_class("-hidden"))


REPLY = ("<cause>Two files disagree</cause>\n<steps>\n1. Edit a.py\n"
         "2. git push --force\n</steps>")


async def test_ask_shows_cause_steps_and_refused_steps(tmp_path, monkeypatch):
    from whyline.release import resolve as release_resolve

    prompts = []
    app = tui.WhylineConsoleApp(root=tmp_path)
    _stopped_on(monkeypatch, app, "check-failed", ask=lambda p: prompts.append(p) or REPLY)
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen)
                     and app.screen.query("#release-resolve"))
        app.screen.query_one("#release-resolve", tui.Button).press()
        await _until(pilot, lambda: _resolve_ready(app))
        assert app.screen.query_one("#resolve-ask-go", tui.Button).disabled
        await _propose(app, pilot)
        shown = str(app.screen.query_one("#resolve-proposal").render())
        assert "Two files disagree" in shown and "1. Edit a.py" in shown
        assert release_resolve.refusal("git push --force") in shown
        assert "fix it" in prompts[0] and "Problem" in prompts[0]
        visible = _shown_buttons(app)
        assert visible == {"resolve-dothis", "resolve-change", "resolve-pcancel"}
        app.screen.query_one("#resolve-change", tui.Button).press()
        await pilot.pause()
        assert app.screen.query_one("#resolve-say", tui.Input).value == "fix it"
        assert app.screen.query_one("#resolve-proposal").has_class("-hidden")
        assert "resolve-close" in _shown_buttons(app)


class _SlowAgent:
    """An ask agent named grok that answers only once the test lets it."""

    agent = "grok"

    def __init__(self, reply=REPLY):
        import threading

        self.go = threading.Event()
        self.reply = reply

    def __call__(self, prompt):
        self.go.wait(10)
        return self.reply


async def _ask_slowly(app, pilot, text="fix it"):
    app.screen.query_one("#release-resolve", tui.Button).press()
    await _until(pilot, lambda: _resolve_ready(app))
    app.screen.query_one("#resolve-say", tui.Input).value = text
    await pilot.pause()
    app.screen.query_one("#resolve-ask-go", tui.Button).press()
    await _until(pilot, lambda: "grok is working" in str(
        app.screen.query_one("#resolve-asking").render()))


async def test_ask_shows_the_question_and_who_is_working(tmp_path, monkeypatch):
    slow = _SlowAgent()
    app = tui.WhylineConsoleApp(root=tmp_path)
    _stopped_on(monkeypatch, app, "check-failed", ask=slow)
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen)
                     and app.screen.query("#release-resolve"))
        await _ask_slowly(app, pilot)
        asking = app.screen.query_one("#resolve-asking")
        assert not asking.has_class("-hidden")
        assert "You asked: fix it" in str(asking.render())
        assert app.screen.query_one("#resolve-say", tui.Input).value == ""
        assert not app.screen.query_one("#resolve-close", tui.Button).disabled
        slow.go.set()
        await _until(pilot, lambda: _resolve_ready(app)
                     and not app.screen.query_one("#resolve-proposal").has_class("-hidden"))
        shown = str(asking.render())
        assert "You asked: fix it" in shown and "working" not in shown
        app.screen.query_one("#resolve-change", tui.Button).press()
        await pilot.pause()
        assert app.screen.query_one("#resolve-say", tui.Input).value == "fix it"


@pytest.mark.parametrize("key", ["close", "escape"])
async def test_close_and_escape_work_while_the_agent_answers(tmp_path, monkeypatch, key):
    from whyline.console.release_screens import ResolveScreen

    slow = _SlowAgent()
    app = tui.WhylineConsoleApp(root=tmp_path)
    _stopped_on(monkeypatch, app, "check-failed", ask=slow)
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen)
                     and app.screen.query("#release-resolve"))
        await _ask_slowly(app, pilot)
        resolve = app.screen
        if key == "close":
            resolve.query_one("#resolve-close", tui.Button).press()
        else:
            await pilot.press("escape")
        await _until(pilot, lambda: not isinstance(app.screen, ResolveScreen))
        slow.go.set()  # the late answer is dropped, not shown on a closed window
        await _until(pilot, lambda: not resolve._asking or resolve._gone)
        assert not isinstance(app.screen, ResolveScreen)


async def test_a_reply_without_an_answer_says_so_and_shows_the_notes(tmp_path, monkeypatch):
    app = tui.WhylineConsoleApp(root=tmp_path)
    _stopped_on(monkeypatch, app, "check-failed",
                ask=lambda p: "I'll read the release watcher code next.")
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen)
                     and app.screen.query("#release-resolve"))
        app.screen.query_one("#release-resolve", tui.Button).press()
        await _until(pilot, lambda: _resolve_ready(app))
        await _propose(app, pilot)
        shown = str(app.screen.query_one("#resolve-proposal").render())
        assert "The agent didn't give an answer." in shown
        assert "Its notes:" in shown and "release watcher code" in shown
        assert "Cause:" not in shown and "No steps to take." not in shown
        assert _shown_buttons(app) == {"resolve-change", "resolve-close"}


async def test_cancel_a_proposal_closes_resolve(tmp_path, monkeypatch):
    from whyline.console.release_screens import ResolveScreen

    app = tui.WhylineConsoleApp(root=tmp_path)
    _stopped_on(monkeypatch, app, "check-failed", ask=lambda p: REPLY)
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen)
                     and app.screen.query("#release-resolve"))
        app.screen.query_one("#release-resolve", tui.Button).press()
        await _until(pilot, lambda: _resolve_ready(app))
        await _propose(app, pilot)
        app.screen.query_one("#resolve-pcancel", tui.Button).press()
        await _until(pilot, lambda: not isinstance(app.screen, ResolveScreen))


async def test_conflict_ask_an_agent_fills_the_resolve_box(tmp_path, monkeypatch):
    from whyline.console.release_screens import ConflictScreen, ResolveScreen

    app = tui.WhylineConsoleApp(root=tmp_path)
    _stopped_on(monkeypatch, app, "merge-conflict")
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen)
                     and app.screen.query("#release-resolve"))
        app.screen.query_one("#release-resolve", tui.Button).press()
        await _until(pilot, lambda: _resolve_ready(app))
        resolve = app.screen
        conflict = ConflictScreen(resolve.root, resolve._cfg, resolve._version)
        app.push_screen(conflict, resolve._conflicts_done)
        await _until(pilot, lambda: app.screen is conflict)
        conflict.dismiss(("ask", "src/a.py"))
        box = resolve.query_one("#resolve-say", tui.Input)
        await _until(pilot, lambda: app.screen is resolve and "src/a.py" in box.value)
        assert not resolve.query_one("#resolve-ask-go", tui.Button).disabled


async def test_no_steps_offers_only_change_it_and_close(tmp_path, monkeypatch):
    app = tui.WhylineConsoleApp(root=tmp_path)
    _stopped_on(monkeypatch, app, "check-failed",
                ask=lambda p: "<cause>Nothing to do</cause>\n<steps>\n</steps>")
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen)
                     and app.screen.query("#release-resolve"))
        app.screen.query_one("#release-resolve", tui.Button).press()
        await _until(pilot, lambda: _resolve_ready(app))
        await _propose(app, pilot)
        assert app.screen.query_one("#resolve-dothis", tui.Button).has_class("-hidden")
        visible = _shown_buttons(app)
        assert visible == {"resolve-change", "resolve-close"}


def _fix_fakes(monkeypatch, undone=None):
    from types import SimpleNamespace

    from whyline.console import fixmode

    seen = []

    def fake_fix(root, session, **kw):
        seen.append([t.text for t in session.turns])
        return SimpleNamespace(status="proposal", agent="claude", diagnosis="done", changes=[],
                               snapshot="snap", violations=[])

    monkeypatch.setattr(fixmode, "run_fix", fake_fix)
    monkeypatch.setattr(fixmode, "fix_level", lambda root: fixmode.LEVEL_APPROVAL)
    monkeypatch.setattr(fixmode, "open_session",
                        lambda root, pid, agent="": fixmode.Session(pause_id=pid, agent="claude"))
    if undone is not None:
        monkeypatch.setattr(fixmode, "undo", lambda root, snap: undone.append(snap) or ["a.py"])
    return seen


async def _do_this(app, pilot):
    await _begin(app, pilot, "ask")
    await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen)
                 and app.screen.query("#release-resolve"))
    app.screen.query_one("#release-resolve", tui.Button).press()
    await _until(pilot, lambda: _resolve_ready(app))
    await _propose(app, pilot)
    app.screen.query_one("#resolve-dothis", tui.Button).press()


async def test_do_this_starts_a_fix_turn_and_keep_makes_resume_primary(tmp_path, monkeypatch):
    from whyline.console.release_screens import ReleaseFixResultScreen
    from whyline.release import resolve as release_resolve

    seen = _fix_fakes(monkeypatch)
    app = tui.WhylineConsoleApp(root=tmp_path)
    _stopped_on(monkeypatch, app, "check-failed", ask=lambda p: REPLY)
    async with app.run_test() as pilot:
        await _do_this(app, pilot)
        await _until(pilot, lambda: _screen_is(app, ReleaseFixResultScreen))
        proposal = release_resolve.parse_proposal(REPLY, "fix it")
        res = release_resolve.Resolution("check-failed", "Problem", ("a fact",))
        assert seen[0][-1] == release_resolve.fix_request(res, proposal, "fix it")
        app.screen.query_one("#release-fix-keep", tui.Button).press()
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen))
        assert app.screen.query_one("#release-resume", tui.Button).variant == "primary"
        assert "already tagged" not in _output(app)


async def test_undo_after_do_this_leaves_resolve_primary(tmp_path, monkeypatch):
    from whyline.console.release_screens import ReleaseFixResultScreen

    undone = []
    _fix_fakes(monkeypatch, undone=undone)
    app = tui.WhylineConsoleApp(root=tmp_path)
    _stopped_on(monkeypatch, app, "check-failed", ask=lambda p: REPLY)
    async with app.run_test() as pilot:
        await _do_this(app, pilot)
        await _until(pilot, lambda: _screen_is(app, ReleaseFixResultScreen))
        app.screen.query_one("#release-fix-undo", tui.Button).press()
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen))
        assert undone == ["snap"]
        assert app.screen.query_one("#release-resume", tui.Button).variant == "default"
        assert app.screen.query_one("#release-resolve", tui.Button).variant == "primary"


@pytest.mark.parametrize("mode, line", [("auto", True), ("ask", False)])
async def test_auto_mode_says_resolve_is_waiting(tmp_path, monkeypatch, mode, line):
    app = tui.WhylineConsoleApp(root=tmp_path)
    _stopped_on(monkeypatch, app, "check-failed")
    async with app.run_test() as pilot:
        await _begin(app, pilot, mode)
        await _until(pilot, lambda: _screen_is(app, ReleaseFailedScreen))
        assert ("Resolve is waiting in the Release window." in _output(app)) is line
