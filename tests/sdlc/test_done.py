from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace

import pytest

from whyline.sdlc import cli as docs_cli, docset, done, goldfish, workspace

ROLES = {"writer": "claude"}


@pytest.fixture
def made(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "docs_root", lambda root: tmp_path)
    found = docset.create(tmp_path, "Login", "feature", "human", roles=ROLES, prd_mode="none")
    return tmp_path, found


def approve_all(found):
    for doc in found.documents:
        doc["status"] = "approved"


def runner(*, remote=True, gh=None, head="abc", log="100 feat: x\n"):
    """A fake subprocess.run answering by command."""
    def run(argv, **kw):
        def out(code=0, text=""):
            return SimpleNamespace(returncode=code, stdout=text, stderr="")
        if argv[:2] == ["git", "remote"]:
            return out(0 if remote else 2, "git@x:y/z.git\n")
        if argv[:2] == ["git", "rev-parse"]:
            return out(0, head + "\n")
        if argv[:2] == ["git", "log"]:
            return out(0, log)
        if argv[0] == "gh":
            if gh is None:
                raise FileNotFoundError("gh")
            return out(0, json.dumps(gh))
        raise AssertionError(argv)
    return run


def by_key(lines):
    return {line.key: line for line in lines}


def test_lines_degrade_to_not_applicable(made, monkeypatch):
    root, found = made
    monkeypatch.setitem(sys.modules, "whyline.raaid.store", None)
    monkeypatch.setitem(sys.modules, "whyline.sdlc.evidence", None)
    lines = by_key(done.checklist(root, root, found, run=runner(remote=False)))
    assert list(lines) == ["documents", "criteria", "findings", "raaid", "ci", "accepted", "record"]
    assert lines["criteria"].state == done.NOT_APPLICABLE
    assert lines["raaid"].state == done.NOT_APPLICABLE
    assert lines["ci"].state == done.NOT_APPLICABLE
    assert all(line.detail for line in lines.values() if line.state == done.NOT_APPLICABLE)


def test_documents_name_the_first_not_approved(made):
    root, found = made
    line = done.checklist(root, root, found, run=runner())[0]
    assert line.state == done.NOT_DONE and found.documents[0]["kind"] in line.detail
    approve_all(found)
    assert done.checklist(root, root, found, run=runner())[0].state == done.DONE
    found.documents[0]["status"] = "out_of_date"
    line = done.checklist(root, root, found, run=runner())[0]
    assert line.state == done.NOT_DONE and "out of date" in line.detail.lower()


def fake_evidence(monkeypatch, per, *, stale=False, marked=None):
    """`marked` is what the test plan says about the manual criteria."""
    from whyline.sdlc import accept

    results = SimpleNamespace(per_criterion=per)
    monkeypatch.setattr(accept, "table", lambda *a, **k: [
        SimpleNamespace(criterion_id=key, result=value) for key, value in (marked or {}).items()])
    monkeypatch.setitem(sys.modules, "whyline.sdlc.evidence", SimpleNamespace(
        load=lambda docs, slug: results, stale=lambda root, r: stale))


def test_criteria_done_not_done_and_stale(made, monkeypatch):
    root, found = made
    fake_evidence(monkeypatch, {"R1.A1": "passed", "R1.A2": "manual"}, marked={"R1.A2": "passed"})
    line = done.checklist(root, root, found, run=runner())[1]
    assert (line.state, line.detail) == (done.DONE, "2 of 2 passing")
    fake_evidence(monkeypatch, {"R1.A1": "passed", "R1.A2": "failed", "R1.A3": "manual"}, stale=True)
    line = done.checklist(root, root, found, run=runner())[1]
    assert line.state == done.NOT_DONE
    assert line.detail == "1 of 3 passing; results are older than the code"


def fake_store(monkeypatch, items):
    monkeypatch.setitem(sys.modules, "whyline.raaid.store", SimpleNamespace(load=lambda root: items))


def item(id, kind, severity, set="login", status="open"):
    return SimpleNamespace(id=id, kind=kind, severity=severity, set=set, status=status)


def test_raaid_scoped_blockers_and_high_risks(made, monkeypatch):
    root, found = made
    fake_store(monkeypatch, [item("ISS-1", "issue", "major"), item("ISS-2", "issue", "blocker", set="other")])
    assert done.checklist(root, root, found, run=runner())[3].state == done.DONE
    fake_store(monkeypatch, [
        item("ISS-1", "issue", "blocker"), item("RSK-1", "risk", "high"),
        item("ISS-2", "issue", "blocker"), item("ISS-3", "issue", "blocker"),
        item("ISS-4", "issue", "blocker"), item("ISS-5", "issue", "blocker", status="closed"),
    ])
    line = done.checklist(root, root, found, run=runner())[3]
    assert line.state == done.NOT_DONE
    assert line.detail == "ISS-1, RSK-1, ISS-2 and 2 more"


def test_ci_states(made):
    root, found = made
    ci = lambda gh: done.checklist(root, root, found, run=runner(gh=gh))[4]
    assert ci([{"status": "completed", "conclusion": "success"}]).state == done.DONE
    assert ci([{"status": "completed", "conclusion": "failure"}]).state == done.NOT_DONE
    assert ci([{"status": "in_progress", "conclusion": ""}]).state == done.NOT_DONE
    assert ci([]).state == done.NOT_APPLICABLE
    assert ci(None).state == done.NOT_APPLICABLE  # gh missing


def test_accepted_follows_the_decision(made, monkeypatch):
    root, found = made
    from whyline.sdlc import accept

    assert done.checklist(root, root, found, run=runner())[5].state == done.NOT_APPLICABLE
    monkeypatch.setattr(accept, "has_criteria", lambda docs, docset: True)
    assert done.checklist(root, root, found, run=runner())[5].state == done.NOT_DONE
    found.accepted_at, found.accepted_by = "2026-12-28T10:00:00+00:00", "anish"
    line = done.checklist(root, root, found, run=runner())[5]
    assert (line.state, line.detail) == (done.DONE, "Accepted by anish.")


def test_record_needs_a_file_newer_than_the_last_task_commit(made):
    root, found = made
    record = root / found.document("build-record")["path"]
    assert done.checklist(root, root, found, run=runner())[6].state == done.NOT_DONE
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("# Record", encoding="utf-8")
    os.utime(record, (50, 50))
    assert done.checklist(root, root, found, run=runner(log="100 feat: x\n"))[6].state == done.NOT_DONE
    # a docs commit after the task commit is not a task commit
    log = "300 docs: record\n100 feat: x\n"
    assert done.checklist(root, root, found, run=runner(log=log))[6].state == done.NOT_DONE
    os.utime(record, (200, 200))
    assert done.checklist(root, root, found, run=runner(log=log))[6].state == done.DONE


def test_findings_blocker_on_current_version(made, monkeypatch):
    root, found = made

    def review(version, severity):
        return goldfish.Review(root / f"spec-v{version}.md", [SimpleNamespace(severity=severity)])

    monkeypatch.setattr(goldfish, "latest_review", lambda r, f, kind: review(1, "blocker"))
    assert done.checklist(root, root, found, run=runner())[2].state == done.NOT_DONE
    for doc in found.documents:
        doc["version"] = 2  # an older review no longer counts
    assert done.checklist(root, root, found, run=runner())[2].state == done.DONE
    for doc in found.documents:
        doc["version"] = 1
    monkeypatch.setattr(goldfish, "latest_review", lambda r, f, kind: review(1, "major"))
    assert done.checklist(root, root, found, run=runner())[2].state == done.DONE


def test_summary_and_markdown():
    lines = [
        done.Line("a", "Documents", done.DONE, "ok"),
        done.Line("b", "CI", done.NOT_APPLICABLE, "no remote"),
        done.Line("c", "Criteria", done.NOT_DONE, "1 of 2 passing"),
        done.Line("d", "Accepted", done.NOT_DONE, ""),
    ]
    assert done.summary(lines) == "2 not done: Criteria, Accepted"
    assert done.summary(lines[:2]) == "Done"
    text = done.markdown(lines)
    assert "- [x] Documents: ok" in text
    assert "- [x] CI (not applicable): no remote" in text
    assert "- [ ] Criteria: 1 of 2 passing" in text
    assert "- [ ] Accepted\n" in text


@pytest.mark.parametrize("state, code", [(done.DONE, 0), (done.NOT_APPLICABLE, 0), (done.NOT_DONE, 1)])
def test_cli_exit_codes(tmp_path, monkeypatch, capsys, state, code):
    from whyline import cli

    monkeypatch.setattr(docs_cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(workspace, "docs_root", lambda root: tmp_path)
    found = docset.create(tmp_path, "Login", "feature", "human", roles=ROLES, prd_mode="none")
    monkeypatch.setattr(done, "checklist", lambda *a, **k: [done.Line("x", "Thing", state, "why")])
    assert cli.main(["docs", "done", found.slug]) == code
    out = capsys.readouterr().out
    assert out.splitlines()[0] == ("Done" if code == 0 else "1 not done: Thing")
    assert "Thing" in out
