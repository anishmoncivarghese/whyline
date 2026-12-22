"""The Done checklist inside the console's release confirmation."""
import pytest

from whyline.console import tui
from whyline.console.release_screens import ConfirmStepScreen
from whyline.release import plan as release_plan
from whyline.sdlc import done

from .test_tui_relay_run import _begin, _fake_plan, _output, _screen_is, _step, _until

pytestmark = [
    pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed"),
    pytest.mark.asyncio,
]


def _unfinished():
    return [done.Line("criteria", "Criteria", done.NOT_DONE, "1 of 2 passing"),
            done.Line("raaid", "RAAID", done.NOT_DONE, "R-1")]


async def _confirm_shown(app, pilot):
    await _until(pilot, lambda: _screen_is(app, ConfirmStepScreen) and app.screen.query("#release-go"))


def _label(app, button_id):
    return str(app.screen.query_one(button_id, tui.Button).label)


@pytest.mark.parametrize("mode", ["ask", "step"])
async def test_checklist_never_blocks_release(tmp_path, monkeypatch, mode):
    ran = []
    _fake_plan(monkeypatch, [_step("push", "Push", True, lambda c: ran.append("push")),
                             _step("pub", "Publish", True, lambda c: ran.append("pub"))])
    monkeypatch.setattr(release_plan, "done_checklist", lambda root, **kw: _unfinished())
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _begin(app, pilot, mode)
        await _confirm_shown(app, pilot)
        shown = str(app.screen.query_one("#release-confirm-done").render())
        assert shown.splitlines()[0] == "2 items aren't done:"
        assert "- Criteria: 1 of 2 passing" in shown
        assert _label(app, "#release-go") == "Release anyway"
        assert _label(app, "#release-stop-here") == "Stop"
        first = app.screen
        first.query_one("#release-go", tui.Button).press()
        if mode == "step":
            await _until(pilot, lambda: app.screen is not first and _screen_is(app, ConfirmStepScreen)
                         and app.screen.query("#release-go"))
            assert not app.screen.query("#release-confirm-done")  # the list is shown once
            assert _label(app, "#release-go") == "Go"
            app.screen.query_one("#release-go", tui.Button).press()
        await _until(pilot, lambda: not app._release_running())
        assert ran == ["push", "pub"]


async def test_stop_on_the_checklist_pauses_the_release(tmp_path, monkeypatch):
    ran = []
    _fake_plan(monkeypatch, [_step("push", "Push", True, lambda c: ran.append(1))])
    monkeypatch.setattr(release_plan, "done_checklist", lambda root, **kw: _unfinished())
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        await _confirm_shown(app, pilot)
        app.screen.query_one("#release-stop-here", tui.Button).press()
        await _until(pilot, lambda: not app._release_running())
        assert ran == [] and "You stopped before Push." in _output(app)


async def test_a_hand_plan_confirmation_has_no_checklist(tmp_path, monkeypatch):
    _fake_plan(monkeypatch, [_step("push", "Push", True)])
    app = tui.WhylineConsoleApp(root=tmp_path)
    async with app.run_test() as pilot:
        await _begin(app, pilot, "ask")
        await _confirm_shown(app, pilot)
        assert not app.screen.query("#release-confirm-done")
        assert _label(app, "#release-go") == "Go"
        app.screen.query_one("#release-go", tui.Button).press()
        await _until(pilot, lambda: not app._release_running())
