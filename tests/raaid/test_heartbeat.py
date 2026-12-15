from __future__ import annotations

import json
from datetime import datetime

import pytest

from whyline.raaid import heartbeat as H
from whyline.raaid import settings as S

MON = datetime(2026, 12, 14, 9, 30)  # a Monday, after the 09:00 import time
SAT = datetime(2026, 12, 19, 10, 30)  # a Saturday, after the 10:00 fix time


@pytest.fixture
def calls(monkeypatch):
    log = []
    monkeypatch.setattr(H.fixrun, "reap", lambda root: log.append(("reap", str(root))))
    monkeypatch.setattr(H.fixrun, "refresh", lambda root: log.append(("refresh", str(root))))

    def fake_import(root, **kw):
        log.append(("import", str(root)))
        return H.github.ImportResult()

    monkeypatch.setattr(H.github, "import_issues", fake_import)
    return log


def _repo(tmp_path, name="r", github=False, fix=False, last=None):
    root = tmp_path / name
    root.mkdir()
    S.save(root, S.RaaidSettings(github=S.GithubSection(on=github), fix=S.FixSection(on=fix)))
    if last:
        H.schedule_path(root).parent.mkdir(parents=True, exist_ok=True)
        H.schedule_path(root).write_text(json.dumps(last))
    return root


def test_import_due_runs_inline_and_records(tmp_path, calls):
    root = _repo(tmp_path, github=True, last={"github": "2026-12-07T09:30:00"})
    H.tick(MON, spawn=lambda c: None)
    assert ("import", str(root.resolve())) in calls
    assert json.loads(H.schedule_path(root).read_text())["github"] == MON.isoformat()


def test_import_not_due(tmp_path, calls):
    _repo(tmp_path, github=True, last={"github": "2026-12-14T09:10:00"})
    H.tick(MON, spawn=lambda c: None)
    assert not [c for c in calls if c[0] == "import"]


def test_fix_due_spawns_and_not_due_does_not(tmp_path, calls):
    root = _repo(tmp_path, fix=True, last={"fix": "2026-12-12T10:05:00"})
    spawned = []
    H.tick(SAT, spawn=spawned.append)
    assert len(spawned) == 1 and spawned[0][-3:] == ["_run", "--repo", str(root.resolve())]
    H.tick(SAT, spawn=spawned.append)
    assert len(spawned) == 1


def test_fix_not_due_midweek(tmp_path, calls):
    _repo(tmp_path, fix=True, last={"fix": "2026-12-12T10:05:00"})
    spawned = []
    H.tick(datetime(2026, 12, 16, 12, 0), spawn=spawned.append)
    assert spawned == []


def test_a_missed_week_runs_once(tmp_path, calls):
    _repo(tmp_path, fix=True, last={"fix": "2026-11-21T10:05:00"})
    spawned = []
    when = datetime(2026, 12, 20, 12, 0)
    H.tick(when, spawn=spawned.append)
    H.tick(when, spawn=spawned.append)
    assert len(spawned) == 1


def test_first_sight_starts_counting_without_running(tmp_path, calls):
    root = _repo(tmp_path, fix=True)
    spawned = []
    H.tick(SAT, spawn=spawned.append)
    assert spawned == []
    assert "fix" in json.loads(H.schedule_path(root).read_text())


def test_off_sections_do_nothing(tmp_path, calls):
    _repo(tmp_path, last={"fix": "2026-11-01T00:00:00", "github": "2026-11-01T00:00:00"})
    spawned = []
    H.tick(SAT, spawn=spawned.append)
    assert spawned == [] and not [c for c in calls if c[0] == "import"]


def test_reap_and_refresh_run_first(tmp_path, calls):
    root = _repo(tmp_path, github=True)
    H.tick(MON, spawn=lambda c: None)
    here = str(root.resolve())
    assert calls[:2] == [("reap", here), ("refresh", here)]


def test_missing_repository_is_skipped(tmp_path, calls):
    root = _repo(tmp_path, github=True)
    gone = tmp_path / "gone"
    S._write_atomic(S.repos_path(), json.dumps([str(gone), str(root.resolve())]))
    assert H.tick(MON, spawn=lambda c: None) == []
    assert [c for c in calls if c[0] == "reap"] == [("reap", str(root.resolve()))]


def test_a_failing_repository_does_not_stop_the_next(tmp_path, calls, monkeypatch):
    first = _repo(tmp_path, "a", github=True, last={"github": "2026-12-07T09:30:00"})
    second = _repo(tmp_path, "b", github=True, last={"github": "2026-12-07T09:30:00"})

    def fake_import(root, **kw):
        if str(root) == str(first.resolve()):
            raise RuntimeError("gh failed")
        calls.append(("import", str(root)))
        return H.github.ImportResult()

    monkeypatch.setattr(H.github, "import_issues", fake_import)
    failed = H.tick(MON, spawn=lambda c: None)
    assert failed == [str(first.resolve())]
    assert ("import", str(second.resolve())) in calls
