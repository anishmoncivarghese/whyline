from __future__ import annotations

from types import SimpleNamespace

import pytest

from whyline.raaid import fixrun as F
from whyline.raaid import planstatus


class _Store:
    def __init__(self):
        self.closed, self.status, self.reasons = [], {}, {}

    def close(self, root, item_id, **kw):
        self.closed.append((item_id, kw))

    def set_fix(self, root, item_id, status, reason=""):
        self.status[item_id] = status
        self.reasons[item_id] = reason


def _pr(value):
    return SimpleNamespace(state=lambda root, number, run=None: value)


def _saved(tmp_path, stage, pr=True):
    F.save(tmp_path, F.RunState(run_id="r", stage=stage, items=["A-1", "A-2"], plan="raaid-fix-x",
                                pr={"number": 7, "url": "http://pr/7"} if pr else None))


@pytest.fixture
def store(monkeypatch):
    s = _Store()
    monkeypatch.setattr(F, "_store", lambda: s)
    return s


def test_merged_closes_items_as_fixed_by_whyline(tmp_path, store):
    _saved(tmp_path, "pr_open")
    F.refresh(tmp_path, pullrequest=_pr("merged"))
    assert [i for i, _ in store.closed] == ["A-1", "A-2"]
    assert store.closed[0][1] == {"outcome": "Fixed", "by": "whyline",
                                  "reason": "Merged in pull request #7 (http://pr/7)"}
    assert F.load(tmp_path).stage == "done"


def test_closed_without_merging_fails_items(tmp_path, store):
    _saved(tmp_path, "pr_open")
    F.refresh(tmp_path, pullrequest=_pr("closed"))
    assert store.status == {"A-1": "fix_failed", "A-2": "fix_failed"}
    assert store.reasons["A-1"] == "The pull request was closed without merging"
    assert F.load(tmp_path).stage == "failed" and not store.closed


def test_injected_store_used_without_loading_real_one(tmp_path, monkeypatch):
    def boom():
        raise ModuleNotFoundError("whyline.raaid.store")
    monkeypatch.setattr(F, "_store", boom)
    for value in ("merged", "closed", "open"):
        s = _Store()
        _saved(tmp_path, "pr_open")
        F.refresh(tmp_path, store=s, pullrequest=_pr(value))
        assert bool(s.closed) == (value == "merged")
        assert bool(s.status) == (value == "closed")


def test_open_changes_nothing(tmp_path, store):
    _saved(tmp_path, "pr_open")
    F.refresh(tmp_path, pullrequest=_pr("open"))
    assert F.load(tmp_path).stage == "pr_open" and not store.closed and not store.status


def test_other_stage_is_ignored(tmp_path, store):
    _saved(tmp_path, "fix_ready", pr=False)
    F.refresh(tmp_path, pullrequest=_pr("merged"))
    assert F.load(tmp_path).stage == "fix_ready" and not store.closed


@pytest.mark.parametrize("stage,pr,want", [
    ("fix_ready", False, "Fix ready"), ("pr_open", True, "Pull request"),
    ("done", True, "Merged"), ("failed", False, "Failed")])
def test_plan_status_from_run(tmp_path, stage, pr, want):
    _saved(tmp_path, stage, pr=pr)
    assert planstatus.status(tmp_path, "raaid-fix-x", relay=lambda r: (None, False)) == want


def test_plan_status_other_plan_and_blank(tmp_path):
    _saved(tmp_path, "fix_ready")
    assert planstatus.status(tmp_path, "other", relay=lambda r: (None, False)) == "Planned"
    assert planstatus.status(tmp_path, "") == ""
