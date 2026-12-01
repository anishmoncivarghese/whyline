from types import SimpleNamespace as NS

import pytest

from whyline.console import relay_ops
from whyline.queue import stages
from whyline.queue.state import Item
from whyline.release.config import ReleaseConfig

PLAN = "plans/a.plan.md"
OPEN = "- [ ] T-1: one\n- [x] T-2: two\n"
DONE = "- [x] T-1: one\n"


def cfg():
    return ReleaseConfig(branch="main") if "branch" in ReleaseConfig.__dataclass_fields__ else NS(branch="main")


class Git:
    """Scripted git: status, behind count, merge result, files after merge."""

    def __init__(self, status="", behind=0, merge_rc=0, conflicts=""):
        self.status, self.behind, self.merge_rc, self.conflicts = status, behind, merge_rc, conflicts
        self.calls = []

    def __call__(self, argv, **kw):
        args = argv[1:]
        self.calls.append(args)
        out, rc = "", 0
        if args[:1] == ["status"]:
            out = self.status
        elif args[:1] == ["rev-parse"]:
            out = "feature"
        elif args[:1] == ["rev-list"]:
            out = f"0\t{self.behind}"
        elif args[:1] == ["merge"] and args[1:2] == ["--no-ff"]:
            rc = self.merge_rc
        elif args[:1] == ["diff"]:
            out = self.conflicts
        return NS(returncode=rc, stdout=out, stderr="")


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "plans").mkdir()
    (tmp_path / PLAN).write_text(OPEN)
    return tmp_path


def run_bring(repo, git, text=None):
    if text is not None:
        (repo / PLAN).write_text(text)
    return stages.bring_in(repo, cfg(), Item(PLAN), run=git, fetch=lambda r, b: None)


def test_merge(repo):
    git = Git(behind=2)
    out = run_bring(repo, git)
    assert out == stages.Outcome(True)
    merge = next(c for c in git.calls if c[:2] == ["merge", "--no-ff"])
    assert merge[-1] == "merge: bring main in before a.plan.md"


def test_conflict_hold_aborts(repo):
    git = Git(behind=1, merge_rc=1, conflicts="x.py\n")
    out = run_bring(repo, git)
    assert not out.ok and "Conflicts: x.py" in out.hold
    assert ["merge", "--abort"] in git.calls


def test_dirty_checkout(repo):
    out = run_bring(repo, Git(status=" M src/a.py\n"))
    assert out.hold == "Commit or stash these first: src/a.py"


def test_plan_missing_after_merge(repo):
    (repo / PLAN).unlink()
    out = stages.bring_in(repo, cfg(), Item(PLAN), run=Git(), fetch=lambda r, b: None)
    assert out.hold == f"{PLAN} is missing after bringing in main"


def test_nothing_left(repo):
    assert run_bring(repo, Git(), DONE) == stages.Outcome(True, detail="nothing left")


def test_unparsable_plan(repo):
    out = run_bring(repo, Git(), "- [ ] T-1: a\n- [ ] T-1: b\n")
    assert not out.ok and out.hold


@pytest.fixture
def start(repo, monkeypatch):
    monkeypatch.setattr(relay_ops, "select_plan", lambda root, path: None)
    monkeypatch.setattr(stages, "_head", lambda root: "abc123")
    return repo


def test_preflight_fail_holds_without_launch(start):
    launched = []
    checks = lambda root, plan: [relay_ops.CheckLine("ok", "fine"), relay_ops.CheckLine("FAIL", "no agent"),
                                 relay_ops.CheckLine("FAIL", "second")]
    item = Item(PLAN)
    out = stages.start_relay(start, item, launch=lambda *a, **k: launched.append(a), checks=checks)
    assert out.hold == "no agent" and not launched and item.base_commit == ""


def test_launch_argv_and_base_commit(start):
    launched = []
    item = Item(PLAN)
    out = stages.start_relay(start, item, launch=lambda argv, root: launched.append((argv, root)),
                             checks=lambda root, plan: [])
    assert out.ok and item.base_commit == "abc123"
    assert launched == [(relay_ops.start_args(start, start / PLAN), start)]


def outcome(repo, text, *, live=None, pause="paused"):
    from whyline_relay import plan as relay_plan

    (repo / PLAN).write_text(text)
    return stages.relay_outcome(
        repo, Item(PLAN), live=lambda r: live, paused=lambda r: object(),
        plan_tasks=lambda p: relay_plan.parse(p.read_text()))


def test_relay_running_is_none(repo):
    assert outcome(repo, OPEN, live=object()) is None


def test_relay_finished(repo):
    assert outcome(repo, DONE) == stages.Outcome(True)


def test_relay_stopped(repo, monkeypatch):
    from whyline_relay import status

    monkeypatch.setattr(status, "pause_line", lambda state: None)
    out = outcome(repo, OPEN)
    assert out.hold == "The relay stopped at T-1 with 1 tasks left"
    monkeypatch.setattr(status, "pause_line", lambda state: "Paused by you at T-1, round 1.")
    assert outcome(repo, OPEN).hold == "Paused by you at T-1, round 1."


# --- release stage ---------------------------------------------------------

from whyline.release import engine as release_engine
from whyline.release import state as release_state


def test_release_finished_stores_version(repo):
    item = Item(PLAN, bump="minor")
    seen = {}

    def auto(root, c, *, bump, say, on_progress=None):
        seen["bump"] = bump
        return NS(status=release_engine.DONE, message="ok", version="1.3.0")

    assert stages.release(repo, cfg(), item, run_auto=auto) == stages.Outcome(True)
    assert item.version == "1.3.0" and seen["bump"] == "minor"


def test_release_failed_holds_with_message(repo):
    out = stages.release(repo, cfg(), Item(PLAN), run_auto=lambda *a, **k: NS(
        status=release_engine.FAILED, message="CI failed", version=""))
    assert out == stages.Outcome(False, hold="CI failed")


def test_release_failed_keeps_version_so_release_done_works(repo):
    item = Item(PLAN)
    out = stages.release(repo, cfg(), item, run_auto=lambda *a, **k: NS(
        status=release_engine.FAILED, message="CI failed", version="1.3.0"))
    assert out.hold == "CI failed" and item.version == "1.3.0"
    tagged = NS(returncode=0, stdout="abc\trefs/tags/v1.3.0\n", stderr="")
    assert stages.release_done(repo, item, run=lambda a, **k: tagged)


def test_release_stopped_is_not_restarted(repo, monkeypatch):
    monkeypatch.setattr(release_state, "load", lambda r: release_state.State(
        version="1.3.0", step_ids=["a"], failed_id="a"))
    out = stages.release(repo, cfg(), Item(PLAN), run_auto=lambda *a, **k: 1 / 0)
    assert out.hold == "The release of v1.3.0 is stopped; resume it, then resume the queue"
    monkeypatch.setattr(release_state, "load", lambda r: release_state.State(
        version="1.3.0", step_ids=["a"], reason="You stopped before Publish."))
    assert not stages.release(repo, cfg(), Item(PLAN), run_auto=lambda *a, **k: 1 / 0).ok


def test_release_done(repo, monkeypatch):
    item = Item(PLAN, version="1.3.0")
    tagged = NS(returncode=0, stdout="abc\trefs/tags/v1.3.0\n", stderr="")
    untagged = NS(returncode=0, stdout="", stderr="")
    assert stages.release_done(repo, item, run=lambda a, **k: tagged)
    assert not stages.release_done(repo, item, run=lambda a, **k: untagged)
    monkeypatch.setattr(release_state, "load",
                        lambda r: release_state.State(version="1.3.0", step_ids=[]))
    assert not stages.release_done(repo, item, run=lambda a, **k: tagged)
