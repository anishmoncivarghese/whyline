"""The Queue screen while a queue runs: state words, the 2-second refresh, the buttons
for each state, the go-ahead's second yes, refusals, the console title and Start it again."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from textual.widgets import Button, Static

from whyline.console import queue_screen, tui
from whyline.console.queue_screen import QueueScreen
from whyline.queue import goahead, runner, state
from whyline.queue.state import Item, Queue, QueueError
from whyline.release import config as release_config
from whyline.release.config import ReleaseConfig

pytestmark = [
    pytest.mark.skipif(not tui.TUI_AVAILABLE, reason="textual not installed"),
    pytest.mark.asyncio,
]

HEADER = "<!-- whyline-plan v1 | source: hand | drafted-by: me | created: 2026-01-01 -->\n"


def _plan(root, name, tasks=1):
    folder = root / "plans"
    folder.mkdir(parents=True, exist_ok=True)
    body = "".join(
        f"- [ ] {name.upper()}-{n}: Do it\n  Create a file.\n\n" for n in range(1, tasks + 1))
    (folder / f"{name}.plan.md").write_text(f"{HEADER}# {name}\n\n{body}", encoding="utf-8")


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(release_config, "load", lambda r: ReleaseConfig())
    for name in "abc":
        _plan(tmp_path, name)
    return tmp_path


def _active(root, items, **kw):
    state.save(root, Queue(items=items, started="2026-01-01T00:00:00+00:00", **kw))


def _it(plan, st="waiting", **kw):
    return Item(f"plans/{plan}.plan.md", state=st, **kw)


def _ask_extra():
    ask = goahead.Ask(version="0.2.0", commit="abc", tasks=1, commits=2, ready_ok=True,
                      text="repo: a is ready to release as v0.2.0.", plan="plans/a.plan.md")
    return {"ask": dict(ask.__dict__)}


async def _open(app, pilot, root, result=None, **kw) -> QueueScreen:
    kw.setdefault("alive", lambda r: True)
    kw.setdefault("live", lambda r: None)
    kw.setdefault("release", lambda r: None)
    screen = QueueScreen(root, **kw)
    app.push_screen(screen, (lambda r: result.append(r)) if result is not None else None)
    await pilot.pause()
    return screen


def _text(screen, selector) -> str:
    return str(screen.query_one(selector, Static).render())


def _lines(screen) -> list[str]:
    return [str(s.render()) for s in screen.query(".qs-run-item")]


def _labels(screen) -> list[str]:
    return [str(b.label) for b in screen.query("#qs-run-buttons Button")]


def _buttons(screen) -> list[Button]:
    return list(screen.query("#qs-run-buttons Button"))


def _plans(root) -> list[str]:
    return [i.plan for i in state.load(root).items]


async def test_state_words_for_every_state():
    live = SimpleNamespace(task="X-3", done=2, total=5)
    saved = SimpleNamespace(step_ids=["ready", "tag"], done=["ready"])
    words = queue_screen.state_words
    assert words(Item("p", state="waiting")) == "waiting"
    assert words(Item("p", state="running"), live) == "running · X-3, 2 of 5 tasks"
    assert words(Item("p", state="releasing"), None, saved) == "releasing · Tag"
    assert words(Item("p", state="waiting-for-you")) == "waiting for you"
    assert words(Item("p", state="held")) == "held"
    assert words(Item("p", state="done", version="1.2.3")) == "done · v1.2.3"
    assert words(Item("p", state="done", after="carry-on")) == "done · carried on"
    assert words(Item("p", state="skipped")) == "skipped"


async def test_rows_show_each_state_in_words(root):
    _active(root, [_it("a", "done", version="0.1.1"), _it("b", "running"), _it("c")])
    live = SimpleNamespace(task="B-1", done=1, total=4)
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root, live=lambda r: live)
        assert _lines(screen) == ["a  done · v0.1.1", "b  running · B-1, 1 of 4 tasks"]
        assert "waiting" in _text(screen, "#qs-title-2")
        assert _labels(screen) == ["Hold after this plan", "Stop queue", "Add a plan"]


async def test_controls_only_on_waiting_rows(root):
    _active(root, [_it("a", "running"), _it("b")])
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        assert not screen.query_one("#qs-row-0").display      # the running plan
        assert screen.query_one("#qs-row-1").display
        assert screen.query_one("#qs-remove-1", Button).display
        assert screen.query_one("#qs-row-1 .qs-line2").display
        assert not screen.query_one("#qs-row-2").display      # not queued
        screen.query_one("#qs-remove-1", Button).press()
        await pilot.pause()
        assert _plans(root) == ["plans/a.plan.md"]
        assert not screen.query_one("#qs-row-1").display


async def test_refresh_reads_the_files_every_two_seconds(root):
    _active(root, [_it("a", "running")])
    calls = []
    live = SimpleNamespace(task="A-1", done=0, total=2)
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root, live=lambda r: calls.append(1) or live)
        assert _lines(screen) == ["a  running · A-1, 0 of 2 tasks"]
        before = len(calls)
        live.done = 1
        await pilot.pause(2.3)
        assert len(calls) > before
        assert _lines(screen) == ["a  running · A-1, 1 of 2 tasks"]
        _active(root, [_it("a", "releasing")])
        screen._release = lambda r: SimpleNamespace(step_ids=["push"], done=[])
        await pilot.pause(2.3)
        assert _lines(screen) == ["a  releasing · Push"]


async def test_hold_after_and_stop_call_the_runner(root, monkeypatch):
    calls = []
    monkeypatch.setattr(runner, "hold", lambda r, after_current: calls.append(("hold", after_current)) or "Held.")
    monkeypatch.setattr(runner, "stop", lambda r: calls.append(("stop",)) or "Stopped.")
    _active(root, [_it("a", "running")])
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        _buttons(screen)[0].press()
        await pilot.pause()
        _buttons(screen)[1].press()
        await pilot.pause()
        assert calls == [("hold", True), ("stop",)]
        assert _text(screen, "#qs-result") == "Stopped."


async def test_publish_needs_the_second_yes(root, monkeypatch):
    given = []
    monkeypatch.setattr(goahead, "give", lambda r, v, c, **kw: given.append((v, c, kw["by"])) or "Go-ahead recorded.")
    _active(root, [_it("a", "waiting-for-you")], extra=_ask_extra())
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        assert _text(screen, "#qs-run-note") == "repo: a is ready to release as v0.2.0."
        assert _labels(screen) == ["Publish", "Hold", "Add a plan"]
        assert not screen.query_one("#qs-run-confirm").display
        _buttons(screen)[0].press()
        await pilot.pause()
        assert screen.query_one("#qs-run-confirm").display
        assert _text(screen, "#qs-run-question") == (
            "Release v0.2.0 to github? This can't be undone.")
        assert given == []
        screen.query_one("#qs-run-yes", Button).press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert given == [("0.2.0", "abc", "console")]
        assert _text(screen, "#qs-result") == "Go-ahead recorded."


async def test_a_refused_go_ahead_shows_its_reason(root, monkeypatch):
    def refuse(r, v, c, **kw):
        raise QueueError("That go-ahead was for v0.2.0; the queue is now at commit 123abcd.")

    monkeypatch.setattr(goahead, "give", refuse)
    _active(root, [_it("a", "waiting-for-you")], extra=_ask_extra())
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        _buttons(screen)[0].press()
        await pilot.pause()
        screen.query_one("#qs-run-yes", Button).press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "commit 123abcd" in _text(screen, "#qs-message")


async def test_hold_at_a_go_ahead_calls_decline(root, monkeypatch):
    calls = []
    monkeypatch.setattr(goahead, "decline", lambda r: calls.append(1) or "You held it")
    _active(root, [_it("a", "waiting-for-you")], extra=_ask_extra())
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        _buttons(screen)[1].press()
        await pilot.pause()
        assert calls == [1]


async def test_held_shows_reason_buttons_and_a_refused_resume(root, monkeypatch):
    calls = []

    def refuse(r):
        raise QueueError("A merge is in progress. Finish or abort it, then resume.")

    monkeypatch.setattr(runner, "resume", refuse)
    monkeypatch.setattr(runner, "skip", lambda r: calls.append("skip") or "Skipped.")
    _active(root, [_it("a", "held", stage="relay", hold_reason="The relay stopped at A-1")])
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        assert _text(screen, "#qs-run-note") == "The relay stopped at A-1"
        assert _labels(screen) == [
            "Resume queue", "Skip this plan", "Stop queue", "Open", "Add a plan"]
        _buttons(screen)[0].press()
        await pilot.pause()
        assert _text(screen, "#qs-message") == (
            "A merge is in progress. Finish or abort it, then resume.")
        _buttons(screen)[1].press()
        await pilot.pause()
        assert calls == ["skip"]


async def test_open_goes_to_resolve_for_a_relay_hold_and_release_for_a_release_hold(root):
    for stage, wanted in (("relay", "relay"), ("release", "release")):
        _active(root, [_it("a", "held", stage=stage, hold_reason="stopped")])
        result = []
        app = tui.WhylineConsoleApp(root=root)
        async with app.run_test(size=(100, 40)) as pilot:
            screen = await _open(app, pilot, root, result=result)
            _buttons(screen)[3].press()
            await pilot.pause()
            assert result == [wanted]


async def test_add_a_plan_lists_the_ones_not_in_the_queue(root):
    _active(root, [_it("a", "running")])
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        _buttons(screen)[-1].press()
        await pilot.pause()
        assert [str(b.label) for b in screen.query("#qs-add-list Button")] == ["b", "c"]
        list(screen.query("#qs-add-list Button"))[0].press()
        await pilot.pause()
        assert _plans(root) == ["plans/a.plan.md", "plans/b.plan.md"]


async def test_title_suffix_forms(root):
    assert queue_screen.title_suffix(root) == ""
    _active(root, [_it("a", "done"), _it("b", "running"), _it("c")])
    assert queue_screen.title_suffix(root) == "queue 2 of 3"
    _active(root, [_it("a", "held")])
    assert queue_screen.title_suffix(root) == "queue held"
    _active(root, [_it("a", "waiting-for-you")])
    assert queue_screen.title_suffix(root) == "queue waiting for you"
    state.save(root, Queue(items=[_it("a")]))  # not started
    assert queue_screen.title_suffix(root) == ""


async def test_the_console_title_follows_the_queue(root):
    _active(root, [_it("a", "running"), _it("b")])
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        app._queue_title_tick()
        assert "queue 1 of 2" in app.sub_title
        _active(root, [_it("a", "held")])
        app._queue_title_tick()
        assert "queue held" in app.sub_title and "queue 1 of" not in app.sub_title
        state.save(root, Queue(items=[_it("a")], started="x", finished="y"))
        app._queue_title_tick()
        assert "queue" not in app.sub_title


async def test_start_it_again_when_the_runner_is_gone(root):
    _active(root, [_it("a", "running")])
    calls = []

    def fake_start(r, *, publish, yes, say):
        calls.append((publish, yes))
        say("The queue is running")

    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root, start=fake_start, alive=lambda r: False)
        assert _text(screen, "#qs-run-note") == "The queue isn't running"
        assert _labels(screen)[0] == "Start it again"
        _buttons(screen)[0].press()
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert calls == [(None, True)]


async def test_a_held_queue_with_no_runner_is_not_called_not_running(root):
    _active(root, [_it("a", "held", hold_reason="stopped")])
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root, alive=lambda r: False)
        assert _text(screen, "#qs-run-note") == "stopped"


async def test_a_dead_runner_at_a_go_ahead_says_the_queue_isnt_running(root):
    _active(root, [_it("a", "waiting-for-you")], extra=_ask_extra())
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root, alive=lambda r: False)
        assert _text(screen, "#qs-run-note") == "The queue isn't running"
        assert _labels(screen)[0] == "Start it again"


async def test_moving_a_waiting_row_skips_hidden_plans(root):
    _plan(root, "d")
    _active(root, [_it("a", "running"), _it("b")])
    app = tui.WhylineConsoleApp(root=root)
    async with app.run_test(size=(100, 40)) as pilot:
        screen = await _open(app, pilot, root)
        _buttons(screen)[-1].press()
        await pilot.pause()
        list(screen.query("#qs-add-list Button"))[1].press()   # d; c stays unqueued
        await pilot.pause()
        assert _plans(root) == ["plans/a.plan.md", "plans/b.plan.md", "plans/d.plan.md"]
        screen.query_one(f"#qs-up-{screen._qs_index['d']}", Button).press()
        await pilot.pause()
        assert _plans(root) == ["plans/a.plan.md", "plans/d.plan.md", "plans/b.plan.md"]
