from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

from whyline.queue import goahead, state
from whyline.queue.state import Item, Queue, QueueError

PLAN = "plans/a.plan.md"
T0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)


class Head:
    value = "aaa1111"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "plans").mkdir()
    (tmp_path / PLAN).write_text("- [x] T-1: one\n- [x] T-2: two\n")
    Head.value = "aaa1111"
    monkeypatch.setattr(goahead, "_head", lambda root: Head.value)
    monkeypatch.setattr(goahead, "_next_version", lambda root, cfg, item, run: "1.2.3")
    from whyline.release import notes
    monkeypatch.setattr(notes, "commits_since_last_tag", lambda root, run=None: ["a", "b", "c"])
    state.save(tmp_path, Queue(publish="ask", items=[Item(PLAN, state="running", stage="go-ahead")]))
    return tmp_path


def ready_ok(root, cfg, version):
    return [NS(ok=True, text="fine")]


def ready_bad(root, cfg, version):
    return [NS(ok=True, text="fine"), NS(ok=False, text="gh is not signed in"),
            NS(ok=False, text="later")]


def prep(repo, ready=ready_ok):
    return goahead.prepare(repo, None, Item(PLAN), ready=ready, run=None)


def put(repo, ask):
    queue = state.load(repo)
    goahead.save_ask(repo, queue, ask, clock=lambda: T0)


def test_the_text(repo):
    ask = prep(repo)
    assert ask.text == (f"{repo.name}: a is ready to release as v1.2.3. "
                        "2 tasks, 3 commits. Checks passed.")
    assert (ask.version, ask.commit, ask.tasks, ask.commits, ask.ready_ok) == (
        "1.2.3", "aaa1111", 2, 3, True)


def test_a_failed_ready_check_holds_with_its_first_failing_item(repo):
    out = goahead.stage(repo, None, Item(PLAN), ready=ready_bad, run=None)
    assert not out.ok and out.hold == "gh is not signed in"


def test_the_stage_waits_for_you_and_saves_the_ask(repo):
    item = Item(PLAN)
    assert goahead.stage(repo, None, item, ready=ready_ok, run=None, clock=lambda: T0) is None
    queue = state.load(repo)
    assert queue.items[0].state == "waiting-for-you"
    assert goahead.saved_ask(queue).version == "1.2.3"


def test_go_ahead_is_for_one_commit(repo):
    put(repo, prep(repo))
    goahead.give(repo, "1.2.3", "aaa1111", by="console", clock=lambda: T0)
    item = Item(PLAN)
    assert goahead.given(repo, item)
    assert state.load(repo).go_ahead["by"] == "console"
    Head.value = "bbb2222"
    assert not goahead.given(repo, item)
    with pytest.raises(QueueError):
        goahead.give(repo, "1.2.3", "aaa1111", by="console", cfg=None)
    out = goahead.stage(repo, None, item, ready=ready_ok, run=None, clock=lambda: T0)
    assert out is None
    assert goahead.saved_ask(state.load(repo)).commit == "bbb2222"


def test_a_wrong_version_or_commit_is_refused_and_asked_again(repo):
    put(repo, prep(repo))
    with pytest.raises(QueueError, match="That go-ahead was for v1.2.2; the queue is now at"):
        goahead.give(repo, "1.2.2", "aaa1111", by="telegram", cfg=NS(), item=Item(PLAN),
                     ready=ready_ok, run=None, clock=lambda: T0)
    assert not state.load(repo).go_ahead
    with pytest.raises(QueueError, match="Check it again"):
        goahead.give(repo, "1.2.3", "ccc3333", by="terminal")
    assert not state.load(repo).go_ahead


def test_decline_holds_the_queue(repo):
    put(repo, prep(repo))
    assert goahead.decline(repo) == "You held the release of v1.2.3"
    item = state.load(repo).items[0]
    assert item.state == "held" and item.hold_reason == "You held the release of v1.2.3"


def test_the_reminder_is_due_once_after_six_hours(repo):
    put(repo, prep(repo))
    queue = state.load(repo)
    assert not goahead.reminder_due(queue, clock=lambda: T0 + timedelta(hours=5))
    assert goahead.reminder_due(queue, clock=lambda: T0 + timedelta(hours=6))
    assert not goahead.reminder_due(queue, clock=lambda: T0 + timedelta(hours=7))


def test_the_release_is_refused_without_a_go_ahead_when_asked(repo):
    queue = state.load(repo)
    item = queue.items[0]
    assert goahead.release_refused(repo, queue, item).hold
    queue.publish, item.ask = "auto", False
    assert goahead.release_refused(repo, queue, item) is None
