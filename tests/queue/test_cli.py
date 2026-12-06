import pytest

from whyline import cli
from whyline.queue import cli as qcli
from whyline.queue import edit, goahead, runner, stages, state
from whyline.queue.state import Item, Queue
from whyline.release import config as release_config
from whyline.release import ready as release_ready
from whyline.release import state as release_state
from whyline.release.config import ReleaseConfig

HEADER = "<!-- whyline-plan v1 | source: hand | drafted-by: me | created: 2026-01-01 -->\n"


def _plan(root, name, tasks=1):
    folder = root / "plans"
    folder.mkdir(parents=True, exist_ok=True)
    body = "".join(
        f"- [ ] {name.upper()}-{n}: Do it\n  Create a file.\n\n" for n in range(1, tasks + 1))
    (folder / f"{name}.plan.md").write_text(f"{HEADER}# {name}\n\n{body}", encoding="utf-8")


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(qcli, "_root", lambda: tmp_path)
    _plan(tmp_path, "a", 2)
    _plan(tmp_path, "b")
    return tmp_path


def call(*argv):
    return cli.main(["queue", *argv])


def make(root, *items, **kw):
    state.save(root, Queue(items=list(items), **kw))


def plans(root):
    return [(i.plan, i.state) for i in state.load(root).items]


def test_list_shows_suggested_order_and_counts(root, capsys):
    assert call("list") == 0
    assert capsys.readouterr().out.splitlines() == ["1. a  0 of 2 tasks", "2. b  0 of 1 tasks"]


def test_add_calls_edit_add_and_saves(root, monkeypatch, capsys):
    seen = {}
    real = edit.add

    def spy(queue, plan, **kw):
        seen.update(plan=plan, **kw)
        return real(queue, plan, **kw)

    monkeypatch.setattr(edit, "add", spy)
    assert call("add", "a.plan.md", "--after", "carry-on", "--bump", "minor", "--ask") == 0
    assert seen == {"plan": "plans/a.plan.md", "after": "carry-on", "bump": "minor", "ask": True}
    assert plans(root) == [("plans/a.plan.md", "waiting")]
    assert "Added a." in capsys.readouterr().out


def test_add_by_stem_and_last_plan_notice(root, capsys):
    assert call("add", "a", "--after", "carry-on") == 0
    assert state.load(root).items[0].after == "release"
    assert "last plan" in capsys.readouterr().out


def test_remove_move_set_publish(root):
    assert call("add", "a") == 0 and call("add", "b") == 0
    assert call("move", "b", "1") == 0
    assert [i.plan for i in state.load(root).items] == ["plans/b.plan.md", "plans/a.plan.md"]
    assert call("set", "b", "--after", "carry-on", "--bump", "minor", "--ask") == 0
    item = state.load(root).items[0]
    assert (item.after, item.bump, item.ask) == ("carry-on", "minor", True)
    assert call("set", "b", "--no-ask") == 0
    assert state.load(root).items[0].ask is False
    assert call("publish", "auto") == 0
    assert state.load(root).publish == "auto"
    assert call("remove", "a") == 0
    assert [i.plan for i in state.load(root).items] == ["plans/b.plan.md"]


@pytest.mark.parametrize("name,fn,args", [
    ("remove", "remove", ()), ("move", "move", ("1",)), ("set", "set_item", ()),
])
def test_commands_call_their_edit_function(root, monkeypatch, name, fn, args):
    make(root, Item("plans/a.plan.md"), Item("plans/b.plan.md"))
    calls = []
    monkeypatch.setattr(edit, fn, lambda queue, plan, *a, **kw: calls.append(plan) or queue)
    assert call(name, "a", *args) == 0
    assert calls == ["plans/a.plan.md"]


def test_publish_calls_set_publish(root, monkeypatch):
    calls = []
    monkeypatch.setattr(edit, "set_publish", lambda q, mode: calls.append(mode) or q)
    assert call("publish", "ask") == 0
    assert calls == ["ask"]


def test_refusal_from_edit_is_stderr_and_exit_1(root, capsys):
    assert call("add", "a", "--bump", "huge") == 1
    assert "patch, minor or major" in capsys.readouterr().err
    assert call("remove", "a") == 1
    assert "is not in the queue" in capsys.readouterr().err


def test_move_position_starts_at_one(root, capsys):
    call("add", "a")
    assert call("move", "a", "0") == 1
    assert "starts at 1" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["nope", "plans/nope.plan.md", "../a.plan.md",
                                  "docs/a.plan.md", "/etc/passwd"])
def test_plan_outside_candidates_or_plans_is_refused(root, capsys, name):
    (root / "docs").mkdir()
    (root / "docs" / "a.plan.md").write_text("x")
    assert call("add", name) == 1
    assert capsys.readouterr().err
    assert state.load(root) is None


def test_finished_plan_is_not_a_candidate(root, capsys):
    (root / "plans" / "done.plan.md").write_text(
        f"{HEADER}# d\n\n- [x] D-1: Done\n  Did it.\n", encoding="utf-8")
    assert call("add", "done") == 1
    assert "not a plan with tasks left" in capsys.readouterr().err


# --- start --------------------------------------------------------------------------


@pytest.fixture
def clear(monkeypatch, root):
    from whyline_relay import running

    monkeypatch.setattr(release_config, "load", lambda r: ReleaseConfig())
    monkeypatch.setattr(release_state, "load", lambda r: None)
    monkeypatch.setattr(running, "live", lambda r: None)

    def ok(key):
        return lambda *a, **kw: release_ready.ReadyItem(key, True, key)

    monkeypatch.setattr(release_ready, "_clean", ok("clean"))
    monkeypatch.setattr(release_ready, "_gh_auth", ok("gh-auth"))
    monkeypatch.setattr(release_ready, "_origin", ok("origin"))
    spawned = []
    monkeypatch.setattr(qcli, "_spawn_runner", lambda r: spawned.append(r))
    make(root, Item("plans/a.plan.md"), Item("plans/b.plan.md"))
    return spawned


def test_start_asks_when_publishing_by_itself(root, clear, monkeypatch, capsys):
    questions = []
    monkeypatch.setattr(qcli, "_ask_yes", lambda q: questions.append(q) or True)
    assert call("start", "--publish", "auto") == 0
    assert questions == ["This queue will publish 2 releases without asking. "
                         "Each one can't be undone. Start? [y/N]"]
    assert state.load(root).publish == "auto"
    assert clear == [root]
    assert "The queue is running" in capsys.readouterr().out


def test_start_declined_does_not_start(root, clear, monkeypatch, capsys):
    monkeypatch.setattr(qcli, "_ask_yes", lambda q: False)
    assert call("start", "--publish", "auto") == 1
    assert clear == []
    assert state.load(root).publish == "ask"
    assert "not started" in capsys.readouterr().err


def test_start_yes_skips_the_question(root, clear, monkeypatch):
    monkeypatch.setattr(qcli, "_ask_yes", lambda q: pytest.fail("asked"))
    assert call("start", "--publish", "auto", "--yes") == 0
    assert clear == [root]


def test_start_ask_mode_does_not_ask_and_prints_warnings(root, clear, monkeypatch, capsys):
    monkeypatch.setattr(qcli, "_ask_yes", lambda q: pytest.fail("asked"))
    assert call("start") == 0
    assert "Warning: No publish target is set" in capsys.readouterr().out
    assert clear == [root]


def test_start_empty_queue_refused(root, clear, capsys):
    state.save(root, Queue())
    assert call("start") == 1
    assert "empty" in capsys.readouterr().err
    assert clear == []


def test_start_refuses_a_running_queue(root, clear, monkeypatch, capsys):
    monkeypatch.setattr(state, "running", lambda r: True)
    assert call("start") == 1
    assert "already running" in capsys.readouterr().err
    assert clear == []


def test_start_spawns_for_a_started_unfinished_queue_with_no_live_runner(root, clear):
    make(root, Item("plans/a.plan.md"), started="2026-12-02T10:00:00+00:00")
    assert call("start") == 0
    assert clear == [root]


def test_start_refuses_a_release(root, clear, monkeypatch, capsys):
    monkeypatch.setattr(release_state, "load", lambda r: object())
    assert call("start") == 1
    assert "release" in capsys.readouterr().err
    assert clear == []


def test_start_refuses_a_relay(root, clear, monkeypatch, capsys):
    from whyline_relay import running

    monkeypatch.setattr(running, "live", lambda r: object())
    assert call("start") == 1
    assert "relay is running" in capsys.readouterr().err
    assert clear == []


@pytest.mark.parametrize("key,text", [
    ("_clean", "Uncommitted changes: x.py"),
    ("_gh_auth", "gh is not signed in"),
    ("_origin", "No origin remote"),
])
def test_start_refuses_dirty_sign_in_remote(root, clear, monkeypatch, capsys, key, text):
    monkeypatch.setattr(release_ready, key,
                        lambda *a, **kw: release_ready.ReadyItem("k", False, text, "Fix it"))
    assert call("start") == 1
    assert text in capsys.readouterr().err
    assert clear == []


def test_spawn_runner_is_detached_and_logs(root, monkeypatch):
    seen = {}

    class Popen:
        def __init__(self, argv, **kw):
            seen.update(argv=argv, **kw)

    monkeypatch.setattr(qcli.subprocess, "Popen", Popen)
    qcli._spawn_runner(root)
    assert seen["argv"][-2:] == ["queue", "run"]
    if qcli.os.name == "nt":
        assert seen["creationflags"] == (
            qcli.subprocess.DETACHED_PROCESS | qcli.subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        assert seen["start_new_session"] is True
    assert seen["stdout"].name.endswith("queue.log")


# --- status and steering ------------------------------------------------------------


def test_status_lines_for_every_state(root, capsys):
    make(root,
         Item("plans/a.plan.md", state="done", version="1.2.3"),
         Item("plans/b.plan.md", state="skipped"),
         Item("plans/c.plan.md", state="running", stage="relay"),
         Item("plans/d.plan.md", state="releasing", stage="release"),
         Item("plans/e.plan.md", state="waiting", bump="minor"),
         Item("plans/f.plan.md", state="waiting", after="carry-on"))
    assert call("status") == 0
    assert capsys.readouterr().out.splitlines() == [
        "1. a  done  v1.2.3", "2. b  skipped", "3. c  running  relay",
        "4. d  releasing  release", "5. e  waiting  release (minor)",
        "6. f  waiting  carry on"]


def test_status_shows_hold_reason(root, capsys):
    make(root, Item("plans/a.plan.md", state="held", stage="relay", hold_reason="It broke"))
    assert call("status") == 0
    assert capsys.readouterr().out.splitlines() == ["1. a  held  It broke", "Held: It broke"]


def test_status_shows_go_ahead_text(root, capsys):
    queue = Queue(items=[Item("plans/a.plan.md", state="waiting-for-you", stage="go-ahead")])
    goahead.save_ask(root, queue,
                     goahead.Ask("1.0.1", "abc", 2, 3, True, "repo: ready as v1.0.1."))
    assert call("status") == 0
    assert capsys.readouterr().out.splitlines() == [
        "1. a  waiting-for-you  go-ahead", "repo: ready as v1.0.1."]


def test_status_without_a_queue(root, capsys):
    assert call("status") == 0
    assert "no queue" in capsys.readouterr().out.lower()


@pytest.mark.parametrize("argv,fn", [
    (("hold",), "hold"), (("hold", "--after-current"), "hold"),
    (("resume",), "resume"), (("skip",), "skip"), (("stop",), "stop"),
])
def test_steering_commands_call_the_runner(root, monkeypatch, capsys, argv, fn):
    calls = []
    monkeypatch.setattr(runner, fn, lambda r, **kw: calls.append((r, kw)) or "Did it.")
    assert call(*argv) == 0
    kw = {"after_current": "--after-current" in argv} if fn == "hold" else {}
    assert calls == [(root, kw)]
    assert capsys.readouterr().out == "Did it.\n"


def test_steering_refusal_exit_1(root, capsys):
    assert call("resume") == 1
    assert "no queue running" in capsys.readouterr().err


def _waiting(root, monkeypatch):
    queue = Queue(items=[Item("plans/a.plan.md", state="waiting-for-you", stage="go-ahead")])
    goahead.save_ask(root, queue, goahead.Ask("1.0.1", "abc", 2, 3, True, "Ready as v1.0.1."))
    given = []
    monkeypatch.setattr(release_config, "load", lambda r: ReleaseConfig())
    monkeypatch.setattr(
        goahead, "give", lambda r, v, c, **kw: given.append((v, c, kw["by"])) or "Given.")
    return given


def test_go_ahead_asks_then_gives(root, monkeypatch, capsys):
    given = _waiting(root, monkeypatch)
    questions = []
    monkeypatch.setattr(qcli, "_ask_yes", lambda q: questions.append(q) or True)
    assert call("go-ahead") == 0
    assert questions == ["Release v1.0.1? This can't be undone. [y/N]"]
    assert given == [("1.0.1", "abc", "terminal")]
    assert "Ready as v1.0.1." in capsys.readouterr().out


def test_go_ahead_declined_gives_nothing(root, monkeypatch):
    given = _waiting(root, monkeypatch)
    monkeypatch.setattr(qcli, "_ask_yes", lambda q: False)
    assert call("go-ahead") == 1
    assert given == []


def test_go_ahead_yes_skips_question(root, monkeypatch):
    given = _waiting(root, monkeypatch)
    monkeypatch.setattr(qcli, "_ask_yes", lambda q: pytest.fail("asked"))
    assert call("go-ahead", "--yes") == 0
    assert given == [("1.0.1", "abc", "terminal")]


def test_go_ahead_when_not_waiting(root, capsys):
    make(root, Item("plans/a.plan.md"))
    assert call("go-ahead", "--yes") == 1
    assert "not waiting for a go-ahead" in capsys.readouterr().err


# --- the runner's commands ----------------------------------------------------------


def test_run_calls_the_runner(root, monkeypatch):
    calls = []
    monkeypatch.setattr(runner, "run", lambda r, **kw: calls.append(r) or "finished")
    assert call("run") == 0
    assert calls == [root]


@pytest.mark.parametrize("name,fn,outcome,code,line", [
    ("bring-in", "bring_in", stages.Outcome(True, detail="nothing left"), 0, "nothing left"),
    ("bring-in", "bring_in", stages.Outcome(False, hold="Commit first"), 1, "Commit first"),
    ("release", "release", stages.Outcome(True), 0, ""),
    ("release", "release", stages.Outcome(False, hold="Stopped"), 1, "Stopped"),
])
def test_stage_answers_with_exit_code_and_last_line(root, monkeypatch, capsys,
                                                    name, fn, outcome, code, line):
    make(root, Item("plans/a.plan.md"))
    monkeypatch.setattr(release_config, "load", lambda r: ReleaseConfig())
    monkeypatch.setattr(stages, fn, lambda *a, **kw: outcome)
    assert call("stage", name) == code
    assert capsys.readouterr().out.strip() == line


def test_stage_relay_launches_then_waits(root, monkeypatch):
    make(root, Item("plans/a.plan.md"))
    monkeypatch.setattr(release_config, "load", lambda r: ReleaseConfig())

    def start(r, item):
        item.base_commit = "abc"
        return stages.Outcome(True)

    monkeypatch.setattr(stages, "start_relay", start)
    assert call("stage", "relay") == 3
    assert state.load(root).items[0].base_commit == "abc"
    monkeypatch.setattr(stages, "relay_outcome", lambda r, item: None)
    assert call("stage", "relay") == 3
    monkeypatch.setattr(stages, "relay_outcome", lambda r, item: stages.Outcome(True))
    assert call("stage", "relay") == 0


def test_stage_go_ahead_waits_while_none(root, monkeypatch):
    make(root, Item("plans/a.plan.md"))
    monkeypatch.setattr(release_config, "load", lambda r: ReleaseConfig())
    monkeypatch.setattr(goahead, "stage", lambda *a, **kw: None)
    assert call("stage", "go-ahead") == 3


def test_stage_release_keeps_the_version_on_a_hold(root, monkeypatch):
    make(root, Item("plans/a.plan.md"))
    monkeypatch.setattr(release_config, "load", lambda r: ReleaseConfig())

    def release(r, cfg, item):
        item.version = "1.2.3"
        return stages.Outcome(False, hold="CI failed")

    monkeypatch.setattr(stages, "release", release)
    assert call("stage", "release") == 1
    assert state.load(root).items[0].version == "1.2.3"


def test_stage_unknown_name_refused(root, capsys, monkeypatch):
    make(root, Item("plans/a.plan.md"))
    monkeypatch.setattr(release_config, "load", lambda r: ReleaseConfig())
    assert call("stage", "nope") == 1
    assert "no stage called nope" in capsys.readouterr().err


# --- help ---------------------------------------------------------------------------


def test_hidden_commands_are_not_in_help(capsys):
    with pytest.raises(SystemExit):
        cli.main(["queue", "--help"])
    out = capsys.readouterr().out
    for shown in ("list", "add", "start", "status", "go-ahead"):
        assert shown in out
    assert "used by the runner" not in out
    assert "stage" not in out
    assert not [line for line in out.splitlines() if line.strip().startswith("run ")]
