import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

from whyline.queue import goahead, runner, stages, state
from whyline.queue.state import Item, Queue, QueueError

OK = stages.Outcome(True)
T0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
ALL = [runner.BRING_IN, runner.RELAY, runner.GO_AHEAD, runner.RELEASE, runner.INSTALL_CHECK]


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


class Fake:
    """Scripted stage_fn: per-stage outcomes; a list is used up one call at a time."""

    def __init__(self, root, clock=None, **script):
        self.root, self.clock, self.script, self.calls = root, clock, script, []
        self.on = {}

    def __call__(self, name, root, item):
        self.calls.append((name, item.plan))
        if name in self.on:
            self.on[name](item)
        out = self.script.get(name, OK)
        if isinstance(out, list):
            out = out.pop(0)
        return out


def make(root, *items, publish="auto", **kw):
    queue = Queue(publish=publish, items=list(items), **kw)
    state.save(root, queue)
    return queue


def drive(root, fake, clock=None, limit=60):
    for _ in range(limit):
        result = runner.step(root, stage_fn=fake, clock=clock or Clock())
        if result in ("held", "finished"):
            return result
    raise AssertionError("the queue never settled")


def items(root):
    return state.load(root).items


def log_text(root):
    return (state.queue_dir(root) / "queue.log").read_text()


@pytest.fixture(autouse=True)
def no_release_done(monkeypatch):
    monkeypatch.setattr(stages, "release_done", lambda root, item, run=None: False)
    monkeypatch.setattr(goahead, "given", lambda root, item: True)


@pytest.mark.parametrize("stage", ALL)
def test_hold_never_skips_ahead(tmp_path, stage):
    make(tmp_path, Item("a.plan.md", ask=True), Item("b.plan.md"), Item("c.plan.md"),
         publish="ask")
    fake = Fake(tmp_path)
    fake.on[stage] = lambda item: runner.hold(tmp_path, after_current=False)
    assert drive(tmp_path, fake) == "held"
    before = [(i.plan, i.state, i.stage, i.hold_reason) for i in items(tmp_path)]
    calls = list(fake.calls)
    assert calls[-1][0] == stage
    for _ in range(10):
        assert runner.step(tmp_path, stage_fn=fake, clock=Clock()) == "held"
    assert [(i.plan, i.state, i.stage, i.hold_reason) for i in items(tmp_path)] == before
    assert fake.calls == calls
    assert all(i.state in ("waiting", "held") for i in items(tmp_path)[1:])
    assert [i.plan for i in items(tmp_path)] == ["a.plan.md", "b.plan.md", "c.plan.md"]


def test_hold_with_no_stage_running_is_at_once(tmp_path):
    make(tmp_path, Item("a.plan.md"), Item("b.plan.md"))
    runner.hold(tmp_path, after_current=False)
    first = items(tmp_path)[0]
    assert (first.state, first.hold_reason) == ("held", "You asked to hold")
    fake = Fake(tmp_path)
    assert runner.step(tmp_path, stage_fn=fake, clock=Clock()) == "held"
    assert fake.calls == []


def test_release_is_not_started_twice(tmp_path):
    make(tmp_path, Item("a.plan.md"))

    def published(item):
        queue = state.load(tmp_path)
        queue.items[0].version = "1.2.3"
        state.save(tmp_path, queue)

    fake = Fake(tmp_path, release=stages.Outcome(False, hold="the check failed"))
    fake.on["release"] = published
    assert drive(tmp_path, fake) == "held"
    monkeypatched = pytest.MonkeyPatch()
    monkeypatched.setattr(stages, "release_done", lambda root, item, run=None: True)
    try:
        assert "install-check" in runner.resume(tmp_path)
        assert drive(tmp_path, fake) == "finished"
    finally:
        monkeypatched.undo()
    assert [c[0] for c in fake.calls].count("release") == 1
    assert items(tmp_path)[0].state == "done"


def test_step_does_not_rerun_a_release_that_is_already_published(tmp_path, monkeypatch):
    make(tmp_path, Item("a.plan.md", state="running", stage="release", version="1.0.1"))
    monkeypatch.setattr(stages, "release_done", lambda root, item, run=None: True)
    fake = Fake(tmp_path)
    assert drive(tmp_path, fake) == "finished"
    assert [c[0] for c in fake.calls] == ["install-check"]


def test_skip_refused_after_a_commit(tmp_path):
    make(tmp_path, Item("plans/a.plan.md", state="held", stage="relay", base_commit="abc"))
    calls = []

    def git(argv, **kw):
        calls.append(argv)
        return NS(returncode=0, stdout="2\n", stderr="")

    with pytest.raises(QueueError) as err:
        runner.skip(tmp_path, run=git)
    assert str(err.value) == ("plans/a.plan.md has commits; later plans may build on them. "
                              "Stop the queue or fix and resume.")
    assert calls == [["git", "rev-list", "--count", "abc..HEAD"]]
    assert items(tmp_path)[0].state == "held"


def test_skip_allowed_without_commits_or_before_the_relay_started(tmp_path):
    make(tmp_path, Item("a.plan.md", state="held", stage="relay", base_commit="abc"),
         Item("b.plan.md"))
    runner.skip(tmp_path, run=lambda argv, **kw: NS(returncode=0, stdout="0\n", stderr=""))
    assert [i.state for i in items(tmp_path)] == ["skipped", "waiting"]
    make(tmp_path, Item("a.plan.md", state="held", stage="bring-in"))
    never = []
    runner.skip(tmp_path, run=lambda *a, **k: never.append(1))
    assert items(tmp_path)[0].state == "skipped" and never == []


def test_three_items_with_a_carry_on_run_to_finished(tmp_path):
    clock = Clock()
    make(tmp_path, Item("a.plan.md"), Item("b.plan.md", after="carry-on"),
         Item("c.plan.md", bump="minor"))
    fake = Fake(tmp_path, relay=None)
    fake.script["relay"] = [None, OK, OK, None, None, OK]
    versions = iter(["1.0.1", "1.1.0"])

    def release(item):
        queue = state.load(tmp_path)
        next(i for i in queue.items if i.plan == item.plan).version = next(versions)
        state.save(tmp_path, queue)

    def advance(item):
        clock.now += timedelta(seconds=100)

    fake.on["release"] = release
    fake.on["install-check"] = advance
    assert drive(tmp_path, fake, clock) == "finished"
    assert [c for c in fake.calls if c[1] == "b.plan.md"] == [
        ("bring-in", "b.plan.md"), ("relay", "b.plan.md")]
    assert [i.state for i in items(tmp_path)] == ["done", "done", "done"]
    assert all(i.finished for i in items(tmp_path))
    assert state.load(tmp_path).finished
    assert ("Queue finished: 3 plans, 2 releases (v1.0.1, v1.1.0), 3m 20s." in log_text(tmp_path))
    assert "Started relay for a.plan.md" in log_text(tmp_path)
    assert "Finished relay for a.plan.md" in log_text(tmp_path)
    assert runner.step(tmp_path, stage_fn=fake, clock=clock) == "finished"


def test_a_plan_with_nothing_left_skips_its_relay(tmp_path):
    make(tmp_path, Item("a.plan.md", after="carry-on"))
    fake = Fake(tmp_path, **{"bring-in": stages.Outcome(True, detail="nothing left")})
    assert drive(tmp_path, fake) == "finished"
    assert [c[0] for c in fake.calls] == ["bring-in"]


def test_the_go_ahead_stage_runs_only_when_asked(tmp_path):
    make(tmp_path, Item("a.plan.md"), Item("b.plan.md", ask=True), publish="auto")
    fake = Fake(tmp_path)
    drive(tmp_path, fake)
    assert [c for c in fake.calls if c[0] == "go-ahead"] == [("go-ahead", "b.plan.md")]


def test_hold_after_current(tmp_path):
    make(tmp_path, Item("a.plan.md", after="carry-on"), Item("b.plan.md"))
    assert "after a.plan.md" in runner.hold(tmp_path, after_current=True)
    fake = Fake(tmp_path)
    assert drive(tmp_path, fake) == "held"
    first, second = items(tmp_path)
    assert first.state == "done"
    assert (second.state, second.stage) == ("held", "")
    assert second.hold_reason == "You asked to hold after a.plan.md"
    assert not state.load(tmp_path).hold_after_current
    assert fake.calls == [("bring-in", "a.plan.md"), ("relay", "a.plan.md")]


def test_a_failed_stage_holds_with_its_reason_and_stage(tmp_path):
    make(tmp_path, Item("a.plan.md"), Item("b.plan.md"))
    fake = Fake(tmp_path, relay=stages.Outcome(False, hold="The relay stopped at T-2"))
    assert drive(tmp_path, fake) == "held"
    first = items(tmp_path)[0]
    assert (first.state, first.stage, first.hold_reason) == (
        "held", "relay", "The relay stopped at T-2")
    assert "Held a.plan.md at relay" in log_text(tmp_path)


def test_resume_refused_while_the_relay_is_paused(tmp_path, monkeypatch):
    make(tmp_path, Item("a.plan.md", state="held", stage="relay", base_commit="abc",
                        started="x", hold_reason="paused"))
    monkeypatch.setattr(stages, "relay_outcome",
                        lambda root, item: stages.Outcome(False, hold="The relay is paused at T-3"))
    with pytest.raises(QueueError, match="paused at T-3"):
        runner.resume(tmp_path)
    assert items(tmp_path)[0].state == "held"
    monkeypatch.setattr(stages, "relay_outcome", lambda root, item: None)
    runner.resume(tmp_path)
    first = items(tmp_path)[0]
    assert (first.state, first.stage, first.hold_reason) == ("running", "relay", "")


def test_resume_refused_during_a_merge_and_while_a_release_is_stopped(tmp_path, monkeypatch):
    make(tmp_path, Item("a.plan.md", state="held", stage="bring-in"))
    merge = tmp_path / ".git" / "MERGE_HEAD"
    merge.write_text("abc\n")
    with pytest.raises(QueueError, match="merge"):
        runner.resume(tmp_path)
    merge.unlink()
    make(tmp_path, Item("a.plan.md", state="held", stage="release", started="x"))
    saved = NS(failed_id="push", reason="", version="1.0.1")
    monkeypatch.setattr(runner.release_state, "load", lambda root: saved)
    with pytest.raises(QueueError, match="v1.0.1 is stopped"):
        runner.resume(tmp_path)


def test_resume_skips_a_release_finished_by_hand(tmp_path, monkeypatch):
    make(tmp_path, Item("a.plan.md", state="held", stage="release", version="1.0.1",
                        started="x"))
    monkeypatch.setattr(runner.release_state, "load", lambda root: None)
    monkeypatch.setattr(stages, "release_done", lambda root, item, run=None: True)
    runner.resume(tmp_path)
    assert items(tmp_path)[0].stage == "install-check"


def test_stop_is_refused_while_a_release_runs(tmp_path):
    make(tmp_path, Item("a.plan.md", state="releasing", stage="release",
                        extra={runner.IN_STAGE: True}))
    with pytest.raises(QueueError, match="release"):
        runner.stop(tmp_path)
    assert not state.load(tmp_path).finished


def test_stop_finishes_and_leaves_the_rest_alone(tmp_path):
    make(tmp_path, Item("a.plan.md", state="held", stage="relay"), Item("b.plan.md"))
    runner.stop(tmp_path, clock=Clock())
    queue = state.load(tmp_path)
    assert queue.finished
    assert [i.state for i in queue.items] == ["held", "waiting"]
    assert "Queue stopped" in log_text(tmp_path)


def spawner(results, calls):
    def spawn(argv, cwd):
        calls.append(argv)
        return results.pop(0)

    return spawn


def test_each_stage_is_spawned_as_its_own_process(tmp_path):
    make(tmp_path, Item("a.plan.md", after="carry-on"))
    calls, sleeps = [], []
    results = [NS(returncode=0, stdout="", stderr=""),
               NS(returncode=runner.EXIT_WAIT, stdout="", stderr=""),
               NS(returncode=0, stdout="", stderr="")]
    out = runner.run(tmp_path, spawn=spawner(results, calls), sleep=sleeps.append,
                     pid_alive=lambda pid: False, clock=Clock())
    assert out == "finished"
    assert calls == [[sys.executable, "-m", "whyline", "queue", "stage", name]
                     for name in ("bring-in", "relay", "relay")]
    assert sleeps == [20]
    assert not state._lock_path(tmp_path).exists()
    assert state.load(tmp_path).finished


def test_a_failing_stage_process_holds_with_its_last_line(tmp_path):
    make(tmp_path, Item("a.plan.md"))
    results = [NS(returncode=1, stdout="working\nCommit or stash these first: x\n", stderr="")]
    out = runner.run(tmp_path, spawn=spawner(results, []), sleep=lambda s: None,
                     pid_alive=lambda pid: False, clock=Clock())
    assert out == "held"
    assert items(tmp_path)[0].hold_reason == "Commit or stash these first: x"


def test_an_exception_becomes_a_hold_and_the_lock_is_released(tmp_path):
    make(tmp_path, Item("a.plan.md"), Item("b.plan.md"))

    def spawn(argv, cwd):
        raise RuntimeError("boom\nsecond line")

    out = runner.run(tmp_path, spawn=spawn, sleep=lambda s: None,
                     pid_alive=lambda pid: False, clock=Clock())
    assert out == "held"
    first = items(tmp_path)[0]
    assert (first.state, first.hold_reason) == ("held", "boom second line")
    assert not state._lock_path(tmp_path).exists()
    assert "The runner failed: boom second line" in log_text(tmp_path)


def test_run_refuses_a_second_runner_and_keeps_the_first_lock(tmp_path):
    make(tmp_path, Item("a.plan.md"))
    state.acquire(tmp_path, pid_alive=lambda pid: True)
    state._lock_path(tmp_path).write_text("99999\n")
    with pytest.raises(state.QueueBusy):
        runner.run(tmp_path, spawn=lambda a, c: None, sleep=lambda s: None,
                   pid_alive=lambda pid: True, clock=Clock())
    assert state._lock_path(tmp_path).read_text().strip() == "99999"


def test_the_release_is_refused_without_a_go_ahead_when_asked(tmp_path, monkeypatch):
    monkeypatch.setattr(goahead, "given", lambda root, item: False)
    make(tmp_path, Item("a.plan.md", ask=True), publish="auto")
    fake = Fake(tmp_path)
    assert drive(tmp_path, fake) == "held"
    assert "release" not in [c[0] for c in fake.calls]
    assert "go-ahead" in items(tmp_path)[0].hold_reason


def test_the_release_runs_without_a_go_ahead_when_not_asked(tmp_path, monkeypatch):
    monkeypatch.setattr(goahead, "given", lambda root, item: False)
    make(tmp_path, Item("a.plan.md"), publish="auto")
    fake = Fake(tmp_path)
    assert drive(tmp_path, fake) == "finished"
    assert "release" in [c[0] for c in fake.calls]
