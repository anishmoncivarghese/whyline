import pytest

from whyline.queue import edit
from whyline.queue.edit import Item, Queue, QueueError
from whyline.release.config import ReleaseConfig, Targets
from whyline.security.settings import SecuritySettings


def _plan(root, name, *, done=False, after="", folder="plans"):
    directory = root / folder
    directory.mkdir(parents=True, exist_ok=True)
    mark = "x" if done else " "
    runs = f"Runs after `plans/{after}.plan.md`.\n\n" if after else ""
    (directory / f"{name}.plan.md").write_text(
        "<!-- whyline-plan v1 | source: hand | drafted-by: me | created: 2026-01-01 -->\n"
        f"# {name}\n\n{runs}- [{mark}] T-1: Do it\n  Create a file.\n",
        encoding="utf-8",
    )


def _names(root):
    return [info.name for info in edit.candidates(root)]


def _queue(*states, publish="ask"):
    items = [Item(f"p{i}", state=s) for i, s in enumerate(states)]
    return Queue(publish=publish, items=items)


def test_candidates_skip_done_folder_and_finished(tmp_path):
    _plan(tmp_path, "a")
    _plan(tmp_path, "b", done=True)
    _plan(tmp_path, "c", folder="plans/done")
    assert _names(tmp_path) == ["a"]


def test_order_from_run_order(tmp_path):
    for name in ("a", "b", "c", "d"):
        _plan(tmp_path, name)
    (tmp_path / "plans" / "RUN-ORDER.md").write_text(
        "| # | Plan |\n|---|---|\n| 1 | `c.plan.md` |\n| 2 | `done/x.plan.md` |\n| 3 | `a.plan.md` |\n",
        encoding="utf-8",
    )
    assert edit.suggest_order(tmp_path, edit.candidates(tmp_path)) == ["c", "a", "b", "d"]


def test_order_by_runs_after_then_name(tmp_path):
    _plan(tmp_path, "a", after="c")
    _plan(tmp_path, "b")
    _plan(tmp_path, "c", after="b")
    assert edit.suggest_order(tmp_path, edit.candidates(tmp_path)) == ["b", "c", "a"]


def test_order_by_name_without_hints(tmp_path):
    for name in ("z", "m", "a"):
        _plan(tmp_path, name)
    assert edit.suggest_order(tmp_path, edit.candidates(tmp_path)) == ["a", "m", "z"]


def test_order_cycle_falls_back_to_name(tmp_path):
    _plan(tmp_path, "a", after="b")
    _plan(tmp_path, "b", after="a")
    _plan(tmp_path, "c")
    assert edit.suggest_order(tmp_path, edit.candidates(tmp_path)) == ["a", "b", "c"]


def test_add_and_refuse_duplicate():
    queue = edit.add(Queue(), "a", after="carry-on", bump="minor", ask=False)
    assert [i.plan for i in queue.items] == ["a"]
    assert queue.items[0].after == "release"
    assert "last plan" in queue.notice
    with pytest.raises(QueueError, match="already in the queue"):
        edit.add(queue, "a", after="release", bump="patch", ask=False)


def test_add_keeps_original_untouched_and_earlier_carry_on():
    base = edit.add(Queue(), "a", after="release", bump="patch", ask=False)
    queue = edit.add(base, "b", after="release", bump="patch", ask=False)
    assert len(base.items) == 1
    queue = edit.set_item(queue, "a", after="carry-on")
    assert queue.items[0].after == "carry-on"
    assert queue.notice == ""


def test_remove_and_refusals():
    queue = Queue(
        items=[Item("a", state="done"), Item("b", after="carry-on"), Item("c")]
    )
    out = edit.remove(queue, "c")
    assert [i.plan for i in out.items] == ["a", "b"]
    assert out.items[1].after == "release"
    assert out.notice
    with pytest.raises(QueueError, match="a is done"):
        edit.remove(queue, "a")
    with pytest.raises(QueueError, match="not in the queue"):
        edit.remove(queue, "zzz")


def test_move():
    queue = Queue(items=[Item("a", state="done"), Item("b"), Item("c"), Item("d")])
    out = edit.move(queue, "d", 1)
    assert [i.plan for i in out.items] == ["a", "d", "b", "c"]
    assert edit.move(queue, "b", 99).items[-1].plan == "b"
    with pytest.raises(QueueError, match="already started"):
        edit.move(queue, "d", 0)
    with pytest.raises(QueueError, match="a is done"):
        edit.move(queue, "a", 3)


def test_move_forces_release_on_new_last():
    queue = Queue(items=[Item("a", after="carry-on"), Item("b")])
    out = edit.move(queue, "b", 0)
    assert [i.plan for i in out.items] == ["b", "a"]
    assert out.items[-1].after == "release"
    assert "a" in out.notice


def test_set_item_and_refusals():
    queue = Queue(items=[Item("a"), Item("b", state="running")])
    out = edit.set_item(queue, "a", bump="major", ask=True)
    assert (out.items[0].bump, out.items[0].ask) == ("major", True)
    with pytest.raises(QueueError, match="b is running"):
        edit.set_item(queue, "b", bump="minor")
    with pytest.raises(QueueError, match="patch, minor or major"):
        edit.set_item(queue, "a", bump="huge")
    with pytest.raises(QueueError, match="release or carry-on"):
        edit.set_item(queue, "a", after="never")


def test_set_item_last_forced_to_release():
    queue = Queue(items=[Item("a")])
    out = edit.set_item(queue, "a", after="carry-on")
    assert out.items[0].after == "release"
    assert out.notice


def test_last_ignores_finished_items():
    queue = Queue(items=[Item("a", after="carry-on"), Item("b", state="done", after="carry-on")])
    out = edit.set_item(queue, "a", bump="minor")
    assert out.items[0].after == "release"
    assert out.items[1].after == "carry-on"


def test_set_publish():
    queue = Queue()
    assert edit.set_publish(queue, "auto").publish == "auto"
    with pytest.raises(QueueError, match="ask or auto"):
        edit.set_publish(queue, "maybe")


@pytest.mark.parametrize(
    "publish, ask, expected",
    [("ask", False, True), ("ask", True, True), ("auto", False, False), ("auto", True, True)],
)
def test_asks(publish, ask, expected):
    assert edit.asks(Queue(publish=publish), Item("a", ask=ask)) is expected


def _warn(root, queue, cfg=None, sec=None):
    return edit.warnings(
        root,
        queue,
        release_cfg=cfg or ReleaseConfig(targets=Targets(pypi=True)),
        security_settings=sec or SecuritySettings(pre_commit=True),
    )


def test_no_warnings_when_clean(tmp_path):
    assert _warn(tmp_path, Queue()) == []


def test_runs_after_warning(tmp_path):
    _plan(tmp_path, "a")
    _plan(tmp_path, "b", after="a")
    late = Queue(items=[Item("b"), Item("a")])
    assert _warn(tmp_path, late) == [
        "b runs after a, which isn't finished and isn't earlier in this queue."
    ]
    assert _warn(tmp_path, Queue(items=[Item("a"), Item("b")])) == []
    _plan(tmp_path, "a", done=True)
    assert _warn(tmp_path, late) == []


def test_runs_after_warning_with_repo_relative_paths(tmp_path):
    _plan(tmp_path, "a")
    _plan(tmp_path, "b", after="a")
    late = Queue(items=[Item("plans/b.plan.md"), Item("plans/a.plan.md")])
    assert _warn(tmp_path, late) == [
        "b runs after a, which isn't finished and isn't earlier in this queue."
    ]
    ok = Queue(items=[Item("plans/a.plan.md"), Item("plans/b.plan.md")])
    assert _warn(tmp_path, ok) == []


def test_runs_after_warning_when_dependency_skipped(tmp_path):
    _plan(tmp_path, "a")
    _plan(tmp_path, "b", after="a")
    queue = Queue(items=[Item("plans/a.plan.md", state="skipped"), Item("plans/b.plan.md")])
    assert _warn(tmp_path, queue) == [
        "b runs after a, which isn't finished and isn't earlier in this queue."
    ]


def test_no_target_warning(tmp_path):
    out = _warn(tmp_path, Queue(), cfg=ReleaseConfig())
    assert out == ["No publish target is set, so Release will only push and tag."]


def test_security_warnings(tmp_path):
    off = SecuritySettings(secrets="off", dependencies="off", contents="off", pre_commit=False)
    out = _warn(tmp_path, Queue(), sec=off)
    assert out == ["The security check is off.", "Secrets are only checked at release."]
    only_hook = SecuritySettings(pre_commit=False)
    assert _warn(tmp_path, Queue(), sec=only_hook) == ["Secrets are only checked at release."]


def test_tool_upgrade_warning(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "whyline"\n', encoding="utf-8")
    note = "Nothing upgrades the installed tool after a release."
    assert _warn(tmp_path, Queue()) == [note]
    assert _warn(tmp_path, Queue(), cfg=ReleaseConfig(targets=Targets(pypi=True), after=("x",))) == []
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "other"\n', encoding="utf-8")
    assert _warn(tmp_path, Queue()) == []


def test_releases():
    queue = Queue(
        items=[
            Item("a", after="release", state="done"),
            Item("b", after="release"),
            Item("c", after="carry-on"),
            Item("d", after="release", state="skipped"),
        ]
    )
    assert edit.releases(queue) == 2
