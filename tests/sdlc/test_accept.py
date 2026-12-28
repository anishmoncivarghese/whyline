from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from whyline import cli, history
from whyline.relaychat import ask
from whyline.sdlc import (
    accept,
    backlog,
    cli as docs_cli,
    close,
    docset,
    guard,
    owner,
    stages,
    workspace,
)

SPEC = """# Spec: Login

## Requirements

- R1: Users can sign in with email and password.
- R2: Users see a clear error on wrong password.

## Acceptance criteria

- R1.A1: Valid credentials redirect to the dashboard.
- R1.A2: Session persists across page reload.
- R2.A1: Wrong password shows an inline error message.
"""

PLAN = """# Plan

- [x] T-1: Implement sign-in form
  covers: R1

- [x] T-2: Implement error banner
  covers: R2
"""

TESTS = """# Tests

- [x] S-1: [R1] Valid sign-in redirects
  covers: T-1
  kind: auto

- [ ] S-2: [R1] Reload keeps session
  covers: T-1
  kind: manual

- [ ] S-3: [R2] Wrong password shows error
  covers: T-2
  kind: auto
  note: FAILED expected banner
"""

BUILT = """# Build record

## What was built

Implemented login and error banner.

## Known gaps

None.
"""


def _git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _fake_run(output: str, *, exit_code: int = 0):
    seen = []

    def run(command, prompt, **kwargs):
        seen.append((command, prompt, kwargs))
        return SimpleNamespace(exit_code=exit_code, output=output)

    return run, seen


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(docs_cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(workspace, "docs_root", lambda root: tmp_path)
    monkeypatch.setattr(guard, "check", lambda root: None)
    monkeypatch.setattr(ask, "command", lambda repo, agent: [agent, "--read-only"])
    monkeypatch.setattr(ask, "extract", lambda repo, agent, raw, f: raw)
    monkeypatch.setattr("whyline.agents.runner._adapter", lambda defn, agent: None)

    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "po@example.com")
    _git(tmp_path, "config", "user.name", "Alice")
    (tmp_path / "app.py").write_text("v1\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")

    (tmp_path / "app.py").write_text("v2\n", encoding="utf-8")
    (tmp_path / "plans").mkdir()
    (tmp_path / "plans" / "login.plan.md").write_text(PLAN, encoding="utf-8")
    (tmp_path / "plans" / "login.tests.md").write_text(TESTS, encoding="utf-8")

    made = docset.create(tmp_path, "Login", "small", "human", roles={"writer": "claude"})
    made.build_base = base
    made.skipped["home"] = "chosen by the user: here"
    for doc in made.documents:
        if doc["kind"] == "spec":
            (tmp_path / doc["path"]).write_text(SPEC, encoding="utf-8")
            doc["status"] = "approved"
        elif doc["kind"] == "plan":
            doc["status"] = "approved"
        elif doc["kind"] == "build-record":
            (tmp_path / doc["path"]).write_text(BUILT, encoding="utf-8")
            doc["status"] = "approved"
    docset.save(tmp_path, made)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "docs and code")
    return tmp_path


def test_table_builds_one_line_per_criterion(repo):
    found = docset.load(repo, "login")
    lines = accept.table(repo, repo, found)

    assert [line.criterion_id for line in lines] == ["R1.A1", "R1.A2", "R2.A1"]
    assert lines[0].requirement == "R1"
    assert lines[0].tasks == ("T-1",)
    assert [(s.id, s.state) for s in lines[0].scenarios] == [
        ("S-1", "passed"),
        ("S-2", "open manual check"),
    ]
    assert lines[2].requirement == "R2"
    assert lines[2].tasks == ("T-2",)
    assert [(s.id, s.state) for s in lines[2].scenarios] == [("S-3", "failed")]


def test_agent_reading_never_accepts(repo):
    found = docset.load(repo, "login")
    long_reason = "r" * 260
    run, seen = _fake_run(
        f"R1.A1: met — {long_reason}\n"
        "R2.A1: not met — S-3 failed with missing banner\n"
    )

    readings = owner.read(repo, repo, found, agent="claude", run_fn=run)

    assert len(seen) == 1
    assert "--read-only" in seen[0][0]
    assert "criteria-table" in seen[0][1]
    assert "build-record" in seen[0][1]
    assert "diff-stat" in seen[0][1]

    assert readings["R1.A1"].verdict == "met"
    assert len(readings["R1.A1"].reason) == owner.REASON_MAX
    assert readings["R1.A2"] == owner.Reading(verdict="can't tell", reason="")
    assert readings["R2.A1"] == owner.Reading(
        verdict="not met", reason="S-3 failed with missing banner"
    )

    reloaded = docset.load(repo, "login")
    assert reloaded.accepted_at == ""
    assert reloaded.accepted_by == ""


def test_send_back_reopens_only_covering_tasks(repo):
    found = docset.load(repo, "login")

    with pytest.raises(ValueError, match="criterion"):
        accept.decide(repo, repo, found, "send_back", by="Alice", criteria=[], reason="Broken")
    with pytest.raises(ValueError, match="reason"):
        accept.decide(repo, repo, found, "send_back", by="Alice", criteria=["R1.A2"], reason="")

    outcome = accept.decide(
        repo,
        repo,
        found,
        "send_back",
        by="Alice",
        criteria=["R1.A2"],
        reason="Session drops on reload",
    )

    assert not outcome.accepted
    assert outcome.reopened_tasks == ("T-1",)
    plan_text = (repo / "plans" / "login.plan.md").read_text(encoding="utf-8")
    assert "- [ ] T-1: Implement sign-in form" in plan_text
    assert "- [x] T-2: Implement error banner" in plan_text

    record_text = (repo / "docs/sdlc/login/build-record.md").read_text(encoding="utf-8")
    assert "Sent back " in record_text
    assert "R1.A2 — Session drops on reload" in record_text

    reloaded = docset.load(repo, "login")
    assert reloaded.accepted_at == ""


def test_follow_ups_create_backlog_rows_once_and_raaid_actions(repo):
    found = docset.load(repo, "login")
    items = ("Add remember-me toggle", "Log failed attempts")

    first = accept.decide(repo, repo, found, "follow_ups", by="Alice", follow_ups=items)
    second = accept.decide(repo, repo, found, "follow_ups", by="Alice", follow_ups=items)

    assert first.accepted and second.accepted
    rows = backlog.rows(repo)
    assert len(rows) == 2
    assert [r.title for r in rows] == list(items)
    assert all(r.source == "follow-up login" for r in rows)
    assert [r.id for r in first.backlog_rows] == [r.id for r in second.backlog_rows]
    assert len(first.raaid_items) == 2


def test_close_refused_until_accepted_and_unaccepted_flag(repo):
    refused = close.close(repo, "login")
    assert not refused.done
    assert refused.error == "Accept it first, or close with --unaccepted"

    forced = close.close(repo, "login", unaccepted=True)
    assert forced.done
    record_text = (repo / "docs/sdlc/login/build-record.md").read_text(encoding="utf-8")
    assert "Closed unaccepted on " in record_text


def test_older_set_without_criteria_skips_accept_stage(repo):
    spec_path = repo / "docs/sdlc/login/spec.md"
    spec_path.write_text("# Spec: Login\n\n## Requirements\n\n- R1: Sign in.\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "spec without criteria")

    found = docset.load(repo, "login")
    assert stages.next_stage(found, docs=repo).kind == "done"
    assert close.close(repo, "login").done


def test_next_stage_returns_accept_before_done(repo):
    found = docset.load(repo, "login")
    assert stages.next_stage(found, docs=repo).kind == "accept"

    accept.decide(repo, repo, found, "accept", by="Alice")
    reloaded = docset.load(repo, "login")
    assert stages.next_stage(reloaded, docs=repo).kind == "done"


def test_decision_records_whyline_note_and_acceptance_section(repo):
    found = docset.load(repo, "login")
    readings = {
        "R1.A1": owner.Reading("met", "S-1 passed"),
        "R1.A2": owner.Reading("can't tell", "Manual check open"),
        "R2.A1": owner.Reading("not met", "S-3 failed"),
    }

    outcome = accept.decide(
        repo, repo, found, "accept", by="Alice", reason="Acceptable for beta", readings=readings
    )

    assert outcome.note is not None
    assert outcome.note["actor"] == "Alice"
    assert outcome.note["role"] == "product-owner"
    assert outcome.note["task"] == "login"

    events = [e.event for e in history.load(repo, mechanical=False).active]
    assert any(
        e.get("role") == "product-owner" and e.get("actor") == "Alice" and e.get("task") == "login"
        for e in events
    )

    record_text = (repo / "docs/sdlc/login/build-record.md").read_text(encoding="utf-8")
    assert "## Acceptance" in record_text
    assert "| R1.A1 | R1 |" in record_text
    assert "met — S-1 passed" in record_text
    assert "Accepted " in record_text


def test_cli_accept_prints_table_and_decides(repo, capsys, monkeypatch):
    run, _ = _fake_run("R1.A1: met — S-1 passed\nR1.A2: can't tell — manual\nR2.A1: not met — failed\n")
    monkeypatch.setattr(owner, "read", lambda root, docs, ds, *, agent: owner._parse_readings(
        "R1.A1: met — S-1 passed\nR1.A2: can't tell — manual\nR2.A1: not met — failed\n",
        [line.criterion_id for line in accept.table(root, docs, ds)],
    ))

    rc = cli.main(["docs", "accept", "login"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "R1.A1" in out
    assert "met — S-1 passed" in out

    rc = cli.main(["docs", "accept", "login", "--accept"])
    assert rc == 0
    assert docset.load(repo, "login").accepted_by == "Alice"

    rc = cli.main(["docs", "close", "login"])
    assert rc == 0


def test_auto_runner_waits_for_accept_before_closing(repo):
    from whyline.sdlc import runner

    found = docset.load(repo, "login")
    found.mode = docset.Mode.AUTO.value
    docset.save(repo, found)

    waiting = runner.run(repo, "login")
    assert waiting.state == "waiting"
    assert waiting.stage == "accept"
    assert docset.load(repo, "login").accepted_at == ""

    accept.decide(repo, repo, docset.load(repo, "login"), "accept", by="Alice")
    done = runner.run(repo, "login")
    assert done.state == "done"


def test_review_approve_build_record_returns_accept_stage(repo):
    from whyline.sdlc import review

    found = docset.load(repo, "login")
    for doc in found.documents:
        if doc["kind"] == "build-record":
            doc["status"] = docset.Status.IN_REVIEW.value
    docset.save(repo, found)

    upcoming = review.approve(repo, "login", "build-record", approver="Alice")
    assert upcoming is not None
    assert upcoming.kind == "accept"
