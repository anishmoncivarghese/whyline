from __future__ import annotations

import importlib
import os
from types import SimpleNamespace

import pytest

from whyline.raaid import fixrun as F
from whyline.raaid import settings as S


def _on(max_items=5):
    return S.RaaidSettings(fix=S.FixSection(on=True, max_items=max_items))


def _gh(code=0):
    return lambda cmd, **kw: SimpleNamespace(returncode=code, stdout="", stderr="")


def _alive(value):
    return lambda pid: value


@pytest.fixture
def pr_delivery(monkeypatch):
    real = importlib.import_module

    def fake(name, *a, **k):
        if name == "whyline.delivery":
            return SimpleNamespace(deliver_as=lambda root: "pr")
        return real(name, *a, **k)
    monkeypatch.setattr(S.importlib, "import_module", fake)


def test_state_round_trip(tmp_path):
    assert F.load(tmp_path) is None
    state = F.RunState(run_id="r1", started_at="t", pid=5, stage="fixing", items=["ISS-1"],
                       plan="raaid-fix-x", set="s", branch="b", worktree="w", base_sha="a",
                       head_sha="c", pr={"number": 3, "url": "u"}, reason="why")
    F.save(tmp_path, state)
    assert F.load(tmp_path) == state
    assert not list(F.fix_dir(tmp_path).glob("*.tmp"))


def test_load_ignores_garbage(tmp_path):
    F.fix_dir(tmp_path).mkdir(parents=True)
    F.state_path(tmp_path).write_text("not json")
    assert F.load(tmp_path) is None
    F.state_path(tmp_path).write_text('{"stage": "weird"}')
    assert F.load(tmp_path) is None


def test_active(tmp_path):
    assert F.active(tmp_path, pid_alive=_alive(True)) is None
    for stage in ("planning", "fixing", "checking", "fix_ready", "pr_open"):
        F.save(tmp_path, F.RunState(stage=stage))
        assert F.active(tmp_path, pid_alive=_alive(True)).stage == stage
    for stage in ("done", "failed"):
        F.save(tmp_path, F.RunState(stage=stage))
        assert F.active(tmp_path, pid_alive=_alive(True)) is None


def test_skip_reasons_in_order(tmp_path, pr_delivery):
    busy = dict(relay_running=True, queue_running=True)
    assert F.skip_reason(tmp_path, S.RaaidSettings(), run=_gh(1), pid_alive=_alive(True),
                         **busy) == "Fixing is off"
    assert F.skip_reason(tmp_path, _on(), run=_gh(1), pid_alive=_alive(True),
                         **busy) == "Fixing needs this repository on GitHub"
    F.save(tmp_path, F.RunState(stage="fixing", pid=9))
    assert F.skip_reason(tmp_path, _on(), run=_gh(0), pid_alive=_alive(True),
                         **busy) == "A fix run is already running"
    F.save(tmp_path, F.RunState(stage="fix_ready", plan="raaid-fix-1", pid=9))
    assert F.skip_reason(tmp_path, _on(), run=_gh(0), pid_alive=_alive(True),
                         **busy) == "raaid-fix-1 is waiting for you"
    F.save(tmp_path, F.RunState(stage="pr_open", plan="raaid-fix-1"))
    assert F.skip_reason(tmp_path, _on(), run=_gh(0), pid_alive=_alive(False),
                         **busy) == "raaid-fix-1 is waiting for you"
    F.save(tmp_path, F.RunState(stage="done"))
    assert F.skip_reason(tmp_path, _on(), run=_gh(0), pid_alive=_alive(True),
                         **busy) == "A relay is running here"
    assert F.skip_reason(tmp_path, _on(), run=_gh(0), pid_alive=_alive(True),
                         relay_running=False, queue_running=True) == "The queue is running here"
    assert F.skip_reason(tmp_path, _on(), run=_gh(0), pid_alive=_alive(True),
                         relay_running=False, queue_running=False) is None


def test_dead_running_run_does_not_block(tmp_path, pr_delivery):
    F.save(tmp_path, F.RunState(stage="fixing", pid=9))
    assert F.skip_reason(tmp_path, _on(), run=_gh(0), pid_alive=_alive(False),
                         relay_running=False, queue_running=False) is None


def test_callable_flags(tmp_path, pr_delivery):
    assert F.skip_reason(tmp_path, _on(), run=_gh(0), pid_alive=_alive(True),
                         relay_running=lambda: True, queue_running=lambda: False) == "A relay is running here"


class _Store:
    def __init__(self):
        self.items = []

    def load(self, root):
        return list(self.items)


def _item(id, *, kind="issue", status="open", fix="to_fix", at="2026-12-01T00:00:00"):
    return SimpleNamespace(id=id, kind=kind, status=status, fix_status=fix, ticked_at=at)


@pytest.fixture
def store(monkeypatch):
    fake = _Store()
    monkeypatch.setattr(F, "_store", lambda: fake)
    return fake


def test_choose_filter_order_limit(tmp_path, store):
    store.items = [
        _item("ISS-1", at="2026-12-05T00:00:00"),
        _item("ISS-2", at="2026-12-02T00:00:00"),
        _item("ACT-3", kind="action", at="2026-12-03T00:00:00"),
        _item("RSK-4", kind="risk", at="2026-12-01T00:00:00"),
        _item("ISS-5", status="closed", at="2026-12-01T00:00:00"),
        _item("ISS-6", fix="none", at=""),
        _item("ISS-7", fix="planned"),
        _item("ISS-8", at="2026-12-04T00:00:00"),
    ]
    assert [i.id for i in F.choose(tmp_path, _on())] == ["ISS-2", "ACT-3", "ISS-8", "ISS-1"]
    assert [i.id for i in F.choose(tmp_path, _on(max_items=2))] == ["ISS-2", "ACT-3"]


def test_item_ticked_after_choose_is_not_in_the_run(tmp_path, store):
    store.items = [_item("ISS-1")]
    F.save(tmp_path, F.new_run(F.choose(tmp_path, _on()), pid=7))
    store.items.append(_item("ISS-2", at="2026-12-09T00:00:00"))
    assert F.load(tmp_path).items == ["ISS-1"]
    assert [i.id for i in F.choose(tmp_path, _on())] == ["ISS-1", "ISS-2"]


def test_lock_refuses_second_run(tmp_path):
    F.acquire(tmp_path)
    assert F._lock_path(tmp_path).read_text().strip() == str(os.getpid())
    F._lock_path(tmp_path).write_text("424242\n")
    with pytest.raises(F.FixBusy):
        F.acquire(tmp_path, pid_alive=_alive(True))
    F.release(tmp_path)
    assert not F._lock_path(tmp_path).exists()


def test_dead_holder_is_replaced(tmp_path):
    F.fix_dir(tmp_path).mkdir(parents=True)
    F._lock_path(tmp_path).write_text("424242\n")
    F.acquire(tmp_path, pid_alive=_alive(False))
    assert F._lock_path(tmp_path).read_text().strip() == str(os.getpid())
