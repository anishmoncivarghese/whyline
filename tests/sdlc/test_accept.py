from __future__ import annotations

import json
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


def test_uncovered_criterion_is_shown(repo):
    spec_path = repo / "docs/sdlc/login/spec.md"
    spec_path.write_text(
        SPEC + "- R2.A2: Locked account cannot sign in.\n",
        encoding="utf-8",
    )
    (repo / "plans/login.tests.md").write_text(
        """# Tests

- [x] S-1: [R1] Valid sign-in redirects
  covers: T-1
  kind: auto
  Checks: R1.A1
  Test: tests/test_login.py::test_signin
""",
        encoding="utf-8",
    )
    found = docset.load(repo, "login")
    lines = accept.table(repo, repo, found)
    by_id = {line.criterion_id: line for line in lines}
    assert "R2.A2" in by_id
    assert by_id["R2.A2"].result == "uncovered"
    rendered = accept.format_table(lines)
    assert "| R2.A2 | R2 |" in rendered
    assert "| uncovered |" in rendered


def test_mismatch_flag_and_single_raaid_issue(repo):
    from whyline import handoff
    from whyline.raaid import store as raaid_store
    from whyline.sdlc import evidence

    handoff.create(
        repo,
        task="T-1",
        from_actor="claude",
        to_actor="codex",
        status="passed",
        summary="all tests pass",
    )
    results = evidence.Results(
        per_criterion={"R1.A1": "failed", "R1.A2": "manual", "R2.A1": "passed"},
        ran_at="2026-01-01T00:00:00+00:00",
    )
    found = docset.load(repo, "login")

    first = accept.table(repo, repo, found, results=results)
    second = accept.table(repo, repo, found, results=results)

    by_id = {line.criterion_id: line for line in first}
    assert by_id["R1.A1"].result == "failed"
    assert by_id["R1.A1"].flag == "tester said passed"
    assert by_id["R2.A1"].flag == ""
    assert "tester said passed" in accept.format_table(second)

    issues = [
        item
        for item in raaid_store.load(repo)
        if item.key == "evidence-mismatch:login:R1.A1"
    ]
    assert len(issues) == 1
    assert issues[0].kind.value == "issue"


def test_stale_results_rerun_and_owner_read_receives_results(repo, monkeypatch):
    from whyline.sdlc import evidence

    found = docset.load(repo, "login")
    calls: list[str] = []

    def fake_run_checks(root, docs, ds, **kwargs):
        calls.append(ds.slug)
        res = evidence.Results(
            per_criterion={"R1.A1": "passed", "R1.A2": "manual", "R2.A1": "failed"},
            ran_at="2026-01-01T00:00:00+00:00",
            commit=_git(repo, "rev-parse", "HEAD"),
        )
        ev_dir = evidence.folder(docs, ds.slug)
        ev_dir.mkdir(parents=True, exist_ok=True)
        (ev_dir / evidence.RESULTS_FILE).write_text(
            __import__("json").dumps(res.to_dict()), encoding="utf-8"
        )
        return res

    monkeypatch.setattr(evidence, "run_checks", fake_run_checks)

    # No results yet -> runs checks
    res1 = accept.ensure_results(repo, repo, found)
    assert calls == ["login"]
    assert res1.per_criterion["R1.A1"] == "passed"

    # Fresh results -> does not rerun
    accept.ensure_results(repo, repo, found)
    assert calls == ["login"]

    # New commit -> stale -> reruns checks
    (repo / "app.py").write_text("v3\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-qm", "advance head")
    res2 = accept.ensure_results(repo, repo, found)
    assert calls == ["login", "login"]

    # owner.read receives whyline's results
    run, seen = _fake_run("R1.A1: met — passed\nR1.A2: can't tell — manual\nR2.A1: not met — failed\n")
    owner.read(repo, repo, found, agent="claude", run_fn=run, results=res2)
    assert "evidence-results" in seen[0][1]
    assert "R2.A1: failed" in seen[0][1]


def test_manual_pass_and_fail_written_to_test_plan(repo):
    found = docset.load(repo, "login")
    accept.mark_manual(repo, repo, found, "S-2", passed=False, note="session lost on refresh")
    text = (repo / "plans/login.tests.md").read_text(encoding="utf-8")
    assert "- [ ] S-2:" in text
    assert "note: FAILED session lost on refresh" in text

    accept.mark_manual(repo, repo, found, "S-2", passed=True)
    text = (repo / "plans/login.tests.md").read_text(encoding="utf-8")
    assert "- [x] S-2:" in text


def test_cli_docs_check_runs_checks_and_prints_table(repo, capsys, monkeypatch):
    from whyline.sdlc import evidence

    def fake_run_checks(root, docs, ds, **kwargs):
        return evidence.Results(
            per_criterion={"R1.A1": "passed", "R1.A2": "manual", "R2.A1": "failed"},
            ran_at="2026-01-01T00:00:00+00:00",
        )

    monkeypatch.setattr(evidence, "run_checks", fake_run_checks)
    rc = cli.main(["docs", "check", "login"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "| Criterion |" in out
    assert "| Check |" in out
    assert "| Result |" in out
    assert "R1.A1" in out
    assert "passed" in out


def test_build_record_acceptance_section_has_criterion_check_result(repo):
    from whyline.sdlc import evidence

    found = docset.load(repo, "login")
    ev_dir = evidence.folder(repo, found.slug)
    ev_dir.mkdir(parents=True, exist_ok=True)
    res = evidence.Results(
        per_criterion={"R1.A1": "passed", "R1.A2": "manual", "R2.A1": "failed"},
        ran_at="2026-01-01T00:00:00+00:00",
    )
    (ev_dir / evidence.RESULTS_FILE).write_text(
        __import__("json").dumps(res.to_dict()), encoding="utf-8"
    )
    accept.update_build_record(repo, repo, found)
    record_text = (repo / "docs/sdlc/login/build-record.md").read_text(encoding="utf-8")
    assert "## Acceptance" in record_text
    assert "| Criterion |" in record_text
    assert "| Check |" in record_text
    assert "| Result |" in record_text
    assert "passed" in record_text
    assert "failed" in record_text


def test_done_checklist_reads_the_real_decision_and_manual_marks(repo):
    """The checklist was built before Accept; both must use the same names."""
    from whyline.sdlc import done, evidence

    root, found = repo, docset.load(repo, "login")
    evidence.folder(root, found.slug).mkdir(parents=True, exist_ok=True)
    tests = root / "plans" / f"{found.slug}.tests.md"
    tests.write_text(
        "# Tests\n\n- [ ] S-1: [R1] Look at it\n  kind: manual\n  Checks: R1.A1, R1.A2, R2.A1\n", encoding="utf-8")
    results = evidence.Results(per_criterion={"R1.A1": "manual", "R1.A2": "manual", "R2.A1": "manual"})
    (evidence.folder(root, found.slug) / "results.json").write_text(
        json.dumps(results.to_dict()), encoding="utf-8")

    lines = {line.key: line for line in done.checklist(root, root, found)}
    assert lines["criteria"].state == done.NOT_DONE
    assert lines["accepted"].state == done.NOT_DONE

    accept.mark_manual(root, root, found, "S-1", passed=True)
    accept.decide(root, root, found, "accept", by="Alice")
    lines = {line.key: line for line in done.checklist(root, root, docset.load(root, found.slug))}
    assert (lines["criteria"].state, lines["criteria"].detail[:14]) == (done.DONE, "3 of 3 passing")
    assert (lines["accepted"].state, lines["accepted"].detail) == (done.DONE, "Accepted by Alice.")


def test_send_back_refuses_an_unknown_criterion(repo):
    root, found = repo, docset.load(repo, "login")
    plan = root / "plans" / f"{found.slug}.plan.md"
    before = plan.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="No such criterion: R9.A1"):
        accept.decide(root, root, found, "send_back", by="Alice", criteria=["R9.A1"], reason="typo")
    assert plan.read_text(encoding="utf-8") == before


def test_no_decision_while_a_relay_runs(repo, monkeypatch):
    root, found = repo, docset.load(repo, "login")
    monkeypatch.setattr(guard, "check", lambda root: "A relay is running.")
    with pytest.raises(docset.DocSetError, match="relay is running"):
        accept.decide(root, root, found, "accept", by="Alice")
    assert not docset.load(root, found.slug).accepted_at


def test_a_test_added_to_the_plan_later_is_not_passed(repo):
    from whyline.sdlc import evidence, trace

    results = evidence.Results(per_test={"tests/a.py::one": "passed"}, per_criterion={"R1.A1": "passed"})
    old = [trace.Check("S-1", "auto", ("tests/a.py::one",))]
    new = [trace.Check("S-1", "auto", ("tests/a.py::one", "tests/a.py::two"))]
    assert accept._criterion_result("R1.A1", old, {}, results) == "passed"
    assert accept._criterion_result("R1.A1", new, {}, results) == "not run"


def test_product_owner_command_and_fallback(repo, monkeypatch, capsys):
    from whyline.relaychat import agent_choice

    root, found = repo, docset.load(repo, "login")
    monkeypatch.setattr(agent_choice, "choices", lambda repo: ["claude", "codex"])
    call = lambda **kw: docs_cli._owner(root, SimpleNamespace(**{"agent": None, "clear": False, **kw}))  # noqa: E731
    assert call(agent="nobody") != 0
    assert call(agent="codex") == 0
    assert owner.agent_for(root) == "codex"
    assert "Product owner: codex" in capsys.readouterr().out
    assert call(clear=True) == 0
    assert docset.default_product_owner(root) == ""
