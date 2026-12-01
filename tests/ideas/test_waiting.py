from pathlib import Path
from types import SimpleNamespace

from whyline.ideas import waiting
from whyline.release.state import State

ROOT = Path("/repo")


def task(task_id, checked):
    return SimpleNamespace(task_id=task_id, checked=checked)


def relay(**over):
    base = dict(plan="plans/daily.plan.md", task_id="WAIT-1", paused_reason="",
                paused_at="")
    return SimpleNamespace(**{**base, **over})


def release(**over):
    base = dict(version="1.2.3", step_ids=["a"], failed_id="", reason="")
    return State(**{**base, **over})


def scan(*, rel=None, relay_saved=None, live=None, alive=False, tasks=None,
         repos=None):
    return waiting.scan(
        repos or [("app", ROOT)],
        relay_state=lambda root: relay_saved,
        relay_live=lambda root: live,
        release_state=lambda root: rel,
        pid_alive=lambda pid: alive,
        plan_tasks=lambda root, plan: tasks,
    )


def test_release_stopped():
    found = scan(rel=release(failed_id="tag", reason="tag failed: no remote"))
    assert len(found) == 1
    item = found[0]
    assert item.kind == "release_stopped"
    assert item.key == "1.2.3|tag|tag failed: no remote"
    assert item.text == "app v1.2.3 stopped at tag: tag failed: no remote"
    assert item.buttons == ("why", "resume", "ask")


def test_release_stopped_by_user_without_failed_id():
    found = scan(rel=release(reason="You stopped before Publish."))
    assert [w.kind for w in found] == ["release_stopped"]


def test_release_not_stopped_without_failure_or_stop():
    assert scan(rel=release()) == []


def test_running_release_with_live_pid_gives_nothing():
    rel = release(failed_id="tag", reason="x", running=True, pid=42)
    assert scan(rel=rel, alive=True) == []


def test_dead_pid_with_running_true_counts_as_stopped():
    rel = release(failed_id="tag", reason="x", running=True, pid=42)
    assert [w.kind for w in scan(rel=rel, alive=False)] == ["release_stopped"]


def test_ci_failure_offers_rerun_and_plain_sentence():
    failure = {"cause": "tests", "run_id": "99", "job": "test", "workflow": "ci"}
    rel = release(failed_id="ci", reason="raw reason", failure=failure)
    item = scan(rel=rel)[0]
    assert item.buttons == ("why", "rerun", "ask")
    assert "raw reason" not in item.text
    assert item.text.startswith("app v1.2.3 stopped at ci: ")


def test_relay_stopped_with_reason():
    saved = relay(paused_reason="tests failed", paused_at="2026-12-01T10:00")
    item = scan(relay_saved=saved, tasks=[task("WAIT-1", False)])[0]
    assert item.kind == "relay_stopped"
    assert item.text == "app relay paused at WAIT-1: tests failed"
    assert item.key == "plans/daily.plan.md|WAIT-1|2026-12-01T10:00"
    assert item.buttons == ("why", "resume", "ask")


def test_relay_stopped_without_reason_has_unticked_tasks():
    item = scan(relay_saved=relay(), tasks=[task("WAIT-1", True), task("WAIT-2", False)])[0]
    assert item.kind == "relay_stopped"
    assert item.text == "app relay stopped at WAIT-1"


def test_relay_key_falls_back_to_reason():
    item = scan(relay_saved=relay(paused_reason="quota"), tasks=[task("WAIT-1", False)])[0]
    assert item.key == "plans/daily.plan.md|WAIT-1|quota"


def test_live_relay_gives_nothing():
    saved = relay(paused_reason="x")
    assert scan(relay_saved=saved, live=object(), tasks=[task("A", False)]) == []


def test_relay_finished():
    item = scan(relay_saved=relay(), tasks=[task("A", True), task("B", True)])[0]
    assert item.kind == "relay_finished"
    assert item.text == "app relay finished daily: 2 tasks"
    assert item.key == "plans/daily.plan.md|done"
    assert item.buttons == ()


def test_unreadable_repo_is_skipped_and_others_scanned():
    def state(root):
        if root == Path("/bad"):
            raise OSError("unreadable")
        return relay()

    found = waiting.scan(
        [("bad", Path("/bad")), ("good", Path("/good"))],
        relay_state=state, relay_live=lambda r: None,
        release_state=lambda r: None, pid_alive=lambda p: False,
        plan_tasks=lambda r, p: [task("A", True)],
    )
    assert [w.repo for w in found] == ["good"]


def test_keys_differ_when_reason_or_task_changes():
    a = scan(rel=release(failed_id="tag", reason="one"))[0].key
    b = scan(rel=release(failed_id="tag", reason="two"))[0].key
    assert a != b
    c = scan(relay_saved=relay(task_id="WAIT-1", paused_reason="x"), tasks=[task("A", False)])[0].key
    d = scan(relay_saved=relay(task_id="WAIT-2", paused_reason="x"), tasks=[task("A", False)])[0].key
    e = scan(relay_saved=relay(paused_reason="y"), tasks=[task("A", False)])[0].key
    assert len({c, d, e}) == 3
