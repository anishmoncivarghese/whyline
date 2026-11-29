"""RSR-10: the optional Research phase in Auto."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from whyline.console import adapters, auto_run
from whyline.console.session import SessionEvent

from .test_auto_run import _CLEAN, _install_planning, _repo, _request, _write_synthesis


def test_fingerprint_with_and_without_a_research_depth(tmp_path):
    root = _repo(tmp_path)
    plain = auto_run.document(root, _request())
    deep = auto_run.document(root, _request(research_depth="deep"))
    assert "research_depth" not in plain
    assert deep["research_depth"] == "deep"
    assert auto_run.fingerprint(root, _request()) != auto_run.fingerprint(
        root, _request(research_depth="deep")
    )
    assert auto_run.fingerprint(root, _request(research_depth="quick")) != auto_run.fingerprint(
        root, _request(research_depth="deep")
    )


def test_old_checkpoint_without_a_depth_still_matches(tmp_path):
    root = _repo(tmp_path)
    request = _request()
    assert request.research_depth == ""
    dismissed = auto_run.fingerprint(root, request)
    old = {
        "schema": auto_run.SCHEMA,
        "fingerprint": dismissed,
        "last_check": dismissed,
        "request": auto_run.form_document(root, request),
    }
    assert "research_depth" not in old["request"]
    assert auto_run._matches(auto_run.document(root, request), dismissed, old)


def _research_job(tmp_path, monkeypatch, calls, *, state="done", error=""):
    from whyline.research import jobs, run

    folder = tmp_path / "research-job"
    folder.mkdir(exist_ok=True)

    def create(question, *, depth="standard", packs=(), review_plan=False, **_kw):
        calls.append(("create", question, depth, review_plan))
        return SimpleNamespace(id="job1", path=folder)

    def fake_run(job_id, **_kw):
        calls.append(("run", job_id))
        if state == "done":
            (folder / "report.md").write_text("# Facts\nthe report\n", encoding="utf-8")
        return SimpleNamespace(state=state, error=error, path=folder)

    monkeypatch.setattr(jobs, "create", create)
    monkeypatch.setattr(run, "run", fake_run)
    return folder


def _brainstorm(root, calls, seen=None):
    def fake(_root, **kwargs):
        calls.append("brainstorm")
        if seen is not None:
            seen["attachments"] = kwargs["attachments"]
        _write_synthesis(root, _CLEAN)
        return SessionEvent("output", "saved")

    return fake


def test_research_runs_first_and_its_report_reaches_the_brainstorm(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    request = _request(replace=True, research_depth="quick")
    dismissed = auto_run.fingerprint(root, request)
    calls: list = []
    folder = _research_job(tmp_path, monkeypatch, calls)
    seen: dict = {}
    monkeypatch.setattr(adapters, "run_brainstorm", _brainstorm(root, calls, seen))
    _install_planning(monkeypatch, root, [], [], [])
    lines: list[str] = []
    result = auto_run.run(root, request, dismissed, through="plan", progress=lines.append)
    assert [c if isinstance(c, str) else c[0] for c in calls] == ["create", "run", "brainstorm"]
    assert calls[0] == ("create", "topic", "quick", False)
    assert folder / "report.md" in seen["attachments"]
    assert result["facts"]["path"] == str(folder / "report.md")
    assert any("Research" in line for line in lines)
    assert not any("facts" in line for line in lines)


def test_resume_does_not_run_a_finished_research_again(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    request = _request(replace=True, research_depth="standard")
    dismissed = auto_run.fingerprint(root, request)
    calls: list = []
    _research_job(tmp_path, monkeypatch, calls)
    monkeypatch.setattr(adapters, "run_brainstorm", _brainstorm(root, calls))
    _install_planning(monkeypatch, root, [], [], [])
    auto_run.run(root, request, dismissed, through="plan")
    auto_run.run(root, request, dismissed, through="plan")
    assert [c for c in calls if isinstance(c, tuple) and c[0] == "create"] == [calls[0]]
    assert calls.count("brainstorm") == 1


@pytest.mark.parametrize(
    "state, error, reason",
    [
        ("failed", "no way to search", "Research stopped: no way to search"),
        ("cancelled", "", "Research stopped: cancelled"),
    ],
)
def test_a_failed_or_cancelled_research_pauses_auto(tmp_path, monkeypatch, state, error, reason):
    root = _repo(tmp_path)
    request = _request(replace=True, research_depth="deep")
    dismissed = auto_run.fingerprint(root, request)
    calls: list = []
    _research_job(tmp_path, monkeypatch, calls, state=state, error=error)
    monkeypatch.setattr(adapters, "run_brainstorm", _brainstorm(root, calls))
    result = auto_run.run(root, request, dismissed, through="plan")
    assert result["pause"]["reason"] == reason
    assert "brainstorm" not in calls
