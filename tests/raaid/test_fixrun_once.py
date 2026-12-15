from __future__ import annotations

from types import SimpleNamespace

import pytest

from whyline.raaid import fix as fixmod
from whyline.raaid import fixrun as F
from whyline.raaid import guard
from whyline.raaid import settings as S


class _Store:
    def __init__(self, ids=("ISS-1", "ISS-2")):
        self.status = {i: "to_fix" for i in ids}
        self.reasons = {}

    def load(self, root):
        return [SimpleNamespace(id=i, kind="issue", status="open", fix_status=s, ticked_at=i)
                for i, s in self.status.items()]

    def set_fix(self, root, id, *, status, reason="", **kw):
        self.status[id] = status
        self.reasons[id] = reason


@pytest.fixture
def env(tmp_path, monkeypatch):
    store = _Store()
    box = SimpleNamespace(
        root=tmp_path, store=store, notes=[], skip=None, refusals=[],
        plan=fixmod.PlanResult(plan_path="plans/raaid-fix-2026-12-15.plan.md", set_slug="s1"),
        fix=fixmod.FixResult(state="done", worktree="/wt", branch="relay/raaid-fix-2026-12-15"),
    )
    monkeypatch.setattr(F, "_store", lambda: store)
    monkeypatch.setattr(F.raaid_settings, "load", lambda root: S.RaaidSettings(fix=S.FixSection(on=True)))
    monkeypatch.setattr(F, "skip_reason", lambda *a, **k: box.skip)
    monkeypatch.setattr(F, "_default_branch", lambda root: "main")
    monkeypatch.setattr(fixmod, "write_plan", lambda *a, **k: box.plan)
    monkeypatch.setattr(fixmod, "run_fix", lambda *a, **k: box.fix)
    monkeypatch.setattr(guard, "check", lambda *a: box.refusals)

    def run(cmd, **kw):
        out = {"merge-base": "base1", "rev-parse": "head1"}.get(cmd[3], "")
        return SimpleNamespace(returncode=0, stdout=out + "\n", stderr="")
    box.deps = F.Deps(run=run, notify=lambda root, state: box.notes.append(state.stage))
    return box


def _lock(root):
    return F._lock_path(root).exists()


def test_skip_logs_and_writes_no_state(env):
    env.skip = "Fixing is off"
    state = F.run_once(env.root, deps=env.deps)
    assert state.reason == "Fixing is off"
    assert F.load(env.root) is None
    assert "Fixing is off" in (F.fix_dir(env.root) / "runs.log").read_text()
    assert not _lock(env.root)


def test_nothing_ticked(env):
    env.store.status = {}
    state = F.run_once(env.root, deps=env.deps)
    assert (state.stage, state.reason) == ("done", "Nothing ticked")
    assert F.load(env.root).stage == "done"
    assert env.notes == [] and not _lock(env.root)


def test_plan_error(env):
    env.plan = fixmod.PlanResult(error="Docs stopped")
    state = F.run_once(env.root, deps=env.deps)
    assert state.stage == "failed" and F.load(env.root).stage == "failed"
    assert env.store.status == {"ISS-1": "fix_failed", "ISS-2": "fix_failed"}
    assert env.store.reasons["ISS-1"] == "Docs stopped"
    assert not _lock(env.root)


@pytest.mark.parametrize("result", ["paused", "stopped", "failed"])
def test_relay_not_done(env, result):
    env.fix = fixmod.FixResult(state=result, reason="time limit", worktree="/wt", branch="b")
    state = F.run_once(env.root, deps=env.deps)
    assert state.stage == "failed" and state.worktree == "/wt"
    assert set(env.store.status.values()) == {"fix_failed"}
    assert env.store.reasons["ISS-2"] == "time limit"
    assert env.notes == [] and not _lock(env.root)


def test_guard_refusal(env):
    env.refusals = ["a.py: test file deleted", "b.py: matches never_touch"]
    state = F.run_once(env.root, deps=env.deps)
    assert state.stage == "failed"
    assert set(env.store.status.values()) == {"fix_failed"}
    assert "a.py: test file deleted" in env.store.reasons["ISS-1"]
    assert "b.py: matches never_touch" in env.store.reasons["ISS-1"]
    assert env.notes == []


def test_fix_ready(env):
    state = F.run_once(env.root, deps=env.deps)
    assert state.stage == "fix_ready"
    assert (state.base_sha, state.head_sha) == ("base1", "head1")
    assert state.plan == "raaid-fix-2026-12-15" and state.set == "s1"
    assert F.load(env.root) == state
    assert set(env.store.status.values()) == {"fix_ready"}
    assert env.notes == ["fix_ready"] and not _lock(env.root)


def test_lock_released_after_exception(env, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("kaput")
    monkeypatch.setattr(fixmod, "run_fix", boom)
    with pytest.raises(RuntimeError):
        F.run_once(env.root, deps=env.deps)
    assert not _lock(env.root)
    assert F.load(env.root).stage == "failed"
    assert set(env.store.status.values()) == {"fix_failed"}


def test_reap_dead_pid(env):
    F.save(env.root, F.RunState(stage="fixing", pid=99, items=["ISS-1"]))
    assert F.reap(env.root, pid_alive=lambda p: False) is True
    state = F.load(env.root)
    assert (state.stage, state.reason) == ("failed", "stopped: whyline was not running")
    assert env.store.status["ISS-1"] == "fix_failed"
    assert F.reap(env.root, pid_alive=lambda p: False) is False


def test_reap_leaves_live_and_waiting_runs(env):
    F.save(env.root, F.RunState(stage="checking", pid=99, items=["ISS-1"]))
    assert F.reap(env.root, pid_alive=lambda p: True) is False
    F.save(env.root, F.RunState(stage="fix_ready", pid=99, items=["ISS-1"]))
    assert F.reap(env.root, pid_alive=lambda p: False) is False
    assert env.store.status["ISS-1"] == "to_fix"


def test_failed_run_is_not_retried(env, monkeypatch):
    env.fix = fixmod.FixResult(state="failed", reason="x", worktree="/wt", branch="b")
    F.run_once(env.root, deps=env.deps)
    calls = []
    monkeypatch.setattr(fixmod, "write_plan", lambda *a, **k: calls.append(1))
    second = F.run_once(env.root, deps=env.deps)
    assert second.reason == "Nothing ticked" and calls == []
    assert set(env.store.status.values()) == {"fix_failed"}
