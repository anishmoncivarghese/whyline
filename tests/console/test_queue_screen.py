"""The Queue screen: rows in suggested order, ticking and reordering saved through
edit, the forced last Release, Ask me, warnings, the publish question, refusals."""

from __future__ import annotations

import pytest
from textual.widgets import Button, Checkbox, Select, Static

from whyline.console import tui
from whyline.console.queue_screen import QueueScreen
from whyline.queue import cli as qcli
from whyline.queue import edit, state
from whyline.queue.state import Item, Queue, QueueError
from whyline.release import config as release_config
from whyline.release.config import ReleaseConfig

pytestmark = [
    pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed"),
    pytest.mark.asyncio,
]

HEADER = "<!-- whyline-plan v1 | source: hand | drafted-by: me | created: 2026-01-01 -->\n"


def _plan(root, name, tasks=1, title=None):
    folder = root / "plans"
    folder.mkdir(parents=True, exist_ok=True)
    body = "".join(
        f"- [ ] {name.upper()}-{n}: Do it\n  Create a file.\n\n" for n in range(1, tasks + 1))
    (folder / f"{name}.plan.md").write_text(
        f"{HEADER}# {title or name}\n\n{body}", encoding="utf-8")


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(release_config, "load", lambda r: ReleaseConfig())
    _plan(tmp_path, "a", 2)
    _plan(tmp_path, "b")
    _plan(tmp_path, "c")
    return tmp_path


async def _open(app, pilot, root, start=None) -> QueueScreen:
    screen = QueueScreen(root, start=start)
    app.push_screen(screen)
    await pilot.pause()
    return screen


def _text(screen, selector) -> str:
    return str(screen.query_one(selector, Static).render())


def _titles(screen) -> list[str]:
    rows = screen.query_one("#qs-rows").children
    return [str(row.query(".qs-title").first(Static).render()).split("  ")[0] for row in rows]


def _plans(root) -> list[str]:
    return [i.plan for i in state.load(root).items]


async def test_rows_in_suggested_order_with_counts(root):
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        assert _titles(screen) == ["a", "b", "c"]
        assert "0 of 2 tasks" in str(screen.query(".qs-title").first(Static).render())
        assert _text(screen, "#qs-count") == "0 plans, 0 releases"
        assert screen.query_one("#qs-publish", Select).value == "ask"


async def test_ticking_saves_through_edit(root, monkeypatch):
    calls = []
    real = edit.add
    monkeypatch.setattr(edit, "add", lambda *a, **kw: calls.append(a[1]) or real(*a, **kw))
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        screen.query_one("#qs-tick-0", Checkbox).value = True
        await pilot.pause()
        screen.query_one("#qs-tick-2", Checkbox).value = True
        await pilot.pause()
        assert calls == ["plans/a.plan.md", "plans/c.plan.md"]
        assert _plans(root) == ["plans/a.plan.md", "plans/c.plan.md"]
        assert _text(screen, "#qs-count") == "2 plans, 2 releases"
        screen.query_one("#qs-tick-0", Checkbox).value = False
        await pilot.pause()
        assert _plans(root) == ["plans/c.plan.md"]


async def test_up_and_down_reorder_the_saved_queue(root, monkeypatch):
    moves = []
    real = edit.move
    monkeypatch.setattr(edit, "move", lambda q, plan, pos: moves.append((plan, pos)) or real(q, plan, pos))
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        for i in (0, 1):
            screen.query_one(f"#qs-tick-{i}", Checkbox).value = True
            await pilot.pause()
        await pilot.click("#qs-down-0")
        await pilot.pause()
        assert _titles(screen) == ["b", "a", "c"]
        assert _plans(root) == ["plans/b.plan.md", "plans/a.plan.md"]
        assert moves
        await pilot.click("#qs-up-2")
        await pilot.pause()
        assert _titles(screen) == ["b", "c", "a"]
        assert screen.query_one("#qs-up-1", Button).disabled
        assert screen.query_one("#qs-down-0", Button).disabled


async def test_last_ticked_row_is_forced_to_release_with_a_note(root):
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        for i in (0, 1):
            screen.query_one(f"#qs-tick-{i}", Checkbox).value = True
            await pilot.pause()
        after_a = screen.query_one("#qs-after-0", Select)
        after_b = screen.query_one("#qs-after-1", Select)
        after_a.value = "carry-on"
        await pilot.pause()
        assert state.load(root).items[0].after == "carry-on"
        assert not screen.query_one("#qs-note-0").display
        after_b.value = "carry-on"
        await pilot.pause()
        assert after_b.value == "release"
        assert state.load(root).items[1].after == "release"
        assert screen.query_one("#qs-note-1").display
        assert _text(screen, "#qs-note-1") == "The last plan always releases"
        assert not screen.query_one("#qs-bump-0", Select).display
        assert screen.query_one("#qs-bump-1", Select).display


async def test_version_choice_is_saved(root):
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        screen.query_one("#qs-tick-0", Checkbox).value = True
        await pilot.pause()
        screen.query_one("#qs-bump-0", Select).value = "minor"
        await pilot.pause()
        assert state.load(root).items[0].bump == "minor"


async def test_ask_me_is_disabled_and_ticked_under_the_queue_setting(root):
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        ask = screen.query_one("#qs-ask-0", Checkbox)
        assert ask.disabled and ask.value
        screen.query_one("#qs-publish", Select).value = "auto"
        await pilot.pause()
        assert state.load(root).publish == "auto"
        assert not ask.disabled and not ask.value
        screen.query_one("#qs-tick-0", Checkbox).value = True
        await pilot.pause()
        ask.value = True
        await pilot.pause()
        assert state.load(root).items[0].ask is True


async def test_warnings_are_shown(root, monkeypatch):
    monkeypatch.setattr(edit, "warnings", lambda *a, **kw: ["No publish target is set.", "Careful [x]"])
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        assert _text(screen, "#qs-warnings") == "No publish target is set.\nCareful [x]"


async def test_publishing_by_itself_asks_first(root):
    started = []

    def start(root_, *, publish=None, yes=False, say=print, **kw):
        started.append((publish, yes))
        say("The queue is running: 2 plans, 2 releases.")

    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root, start)
        for i in (0, 1):
            screen.query_one(f"#qs-tick-{i}", Checkbox).value = True
            await pilot.pause()
        screen.query_one("#qs-publish", Select).value = "auto"
        await pilot.pause()
        await pilot.click("#qs-start")
        await pilot.pause()
        assert started == []
        assert _text(screen, "#qs-question") == (
            "This queue will publish 2 releases without asking. Each one can't be undone.")
        assert screen.query_one("#qs-confirm").display
        assert str(screen.query_one("#qs-confirm-start", Button).label) == "Start"
        await pilot.click("#qs-confirm-ask")
        await pilot.pause()
        assert state.load(root).publish == "ask"
        assert screen.query_one("#qs-publish", Select).value == "ask"
        assert started == []
        screen.query_one("#qs-publish", Select).value = "auto"
        await pilot.pause()
        await pilot.click("#qs-start")
        await pilot.pause()
        await pilot.click("#qs-confirm-start")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert started == [("auto", True)]
        assert "The queue is running" in _text(screen, "#qs-result")


async def test_start_in_ask_mode_starts_without_a_question(root):
    started = []
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root,
                             lambda r, **kw: started.append(kw.get("publish")))
        screen.query_one("#qs-tick-0", Checkbox).value = True
        await pilot.pause()
        await pilot.click("#qs-start")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert started == [None]
        assert not screen.query_one("#qs-confirm").display


async def test_a_refusal_is_shown_with_its_reason(root):
    def refuse(*a, **kw):
        raise QueueError("A relay is running. Wait for it to finish or pause it first.")

    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root, refuse)
        await pilot.click("#qs-start")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert _text(screen, "#qs-message") == (
            "A relay is running. Wait for it to finish or pause it first.")


async def test_start_calls_the_cli_start_function_by_default(root, monkeypatch):
    seen = []
    monkeypatch.setattr(qcli, "start_queue", lambda r, **kw: seen.append(r))
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        await pilot.click("#qs-start")
        await app.workers.wait_for_complete()
        assert seen == [root]


async def test_titles_with_square_brackets_are_plain_text(root):
    _plan(root, "d", 1, title="Fix [bold]this[/bold] [red]now")
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        shown = [str(s.render()) for s in screen.query(".qs-title")]
        assert any("Fix [bold]this[/bold] [red]now" in line for line in shown)


async def test_a_queued_plan_is_ticked_when_the_screen_opens(root):
    state.save(root, Queue(items=[Item("plans/c.plan.md"), Item("plans/a.plan.md")]))
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        assert _titles(screen) == ["c", "a", "b"]
        assert screen.query_one("#qs-tick-2", Checkbox).value
        assert not screen.query_one("#qs-tick-1", Checkbox).value


async def test_the_screen_fits_80_by_24_and_scrolls_its_rows(root):
    for name in "defgh":
        _plan(root, name)
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(80, 24)) as pilot:
        screen = await _open(app, pilot, root)
        for button in ("#qs-start", "#qs-close"):
            region = screen.query_one(button).region
            assert region.height > 0 and region.bottom <= 24 and region.right <= 80
        assert screen.query_one("#qs-rows").max_scroll_y > 0
        await pilot.click("#qs-start")
        screen.query_one("#qs-publish", Select).value = "auto"
        await pilot.pause()
        screen.query_one("#qs-tick-0", Checkbox).value = True
        await pilot.pause()
        await pilot.click("#qs-start")
        await pilot.pause()
        region = screen.query_one("#qs-confirm-start").region
        assert region.height > 0 and region.bottom <= 24


async def test_queue_button_opens_the_screen(root):
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        app.session.mode = "relay"
        app._sync_mode_indicator()
        await pilot.pause()
        await pilot.click("#relay-queue")
        await pilot.pause()
        assert isinstance(app.screen, QueueScreen)


async def test_queue_slash_command_opens_the_screen(root):
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        assert app._handle_slash("/queue") is True
        await pilot.pause()
        assert isinstance(app.screen, QueueScreen)
