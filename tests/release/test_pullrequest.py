from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from whyline.release import pullrequest
from whyline.sdlc import close, docset, workspace


def _proc(returncode: int = 0, stdout: str = "", stderr: str = "") -> SimpleNamespace:
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class FakeRun:
    def __init__(self, responses: list[SimpleNamespace]) -> None:
        self._responses = list(responses)
        self.calls: list[list[str]] = []
        self.body_contents: list[str] = []

    def __call__(self, argv: list[str], cwd: Path | None = None, **kwargs: object) -> SimpleNamespace:
        self.calls.append(list(argv))
        if "--body-file" in argv:
            path = Path(argv[argv.index("--body-file") + 1])
            self.body_contents.append(path.read_text(encoding="utf-8"))
        return self._responses.pop(0)


def test_body_without_docset(tmp_path):
    plan = tmp_path / "plans" / "auth.plan.md"
    plan.parent.mkdir(parents=True)
    plan.write_text(
        "# Auth Flow\n\nSome intro.\n\n- [x] T-1: Login\n  details\n- [ ] T-2: Logout\n",
        encoding="utf-8",
    )
    rendered = pullrequest.body(tmp_path, plan_path=plan)
    assert rendered == "# Auth Flow\n\n- [x] T-1: Login\n- [ ] T-2: Logout\n"


def test_body_with_docset_uses_close_document_links(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "docs_root", lambda root: tmp_path)
    (tmp_path / "plans").mkdir()
    plan = tmp_path / "plans" / "login.plan.md"
    plan.write_text("# Login Plan\n\n- [x] T-1: Login\n- [ ] T-2: Reset\n", encoding="utf-8")
    (tmp_path / "plans" / "login.tests.md").write_text("# Tests\n", encoding="utf-8")
    ds = docset.create(tmp_path, "Login", "small", "auto", roles={"writer": "claude"})
    for doc in ds.documents:
        if doc["kind"] != "plan":
            (tmp_path / doc["path"]).write_text("# doc\n", encoding="utf-8")

    rendered = pullrequest.body(tmp_path, plan_path=plan, docset=ds)
    assert "# Login Plan" in rendered
    assert "- [x] T-1: Login" in rendered
    assert "- [ ] T-2: Reset" in rendered
    assert "## Documents" in rendered
    for link in close.document_links(tmp_path, ds):
        assert link in rendered


def test_body_includes_acceptance_table_when_docset_has_criteria(tmp_path, monkeypatch):
    from whyline.sdlc import evidence

    monkeypatch.setattr(workspace, "docs_root", lambda root: tmp_path)
    (tmp_path / "plans").mkdir()
    plan = tmp_path / "plans" / "login.plan.md"
    plan.write_text("# Login Plan\n\n- [x] T-1: Login\n  covers: R1\n", encoding="utf-8")
    (tmp_path / "plans" / "login.tests.md").write_text(
        "# Tests\n\n- [x] S-1: [R1] Login works\n  covers: T-1\n  kind: auto\n"
        "  Checks: R1.A1\n  Test: tests/test_login.py::test_ok\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_login.py").write_text("def test_ok():\n    pass\n", encoding="utf-8")
    ds = docset.create(tmp_path, "Login", "small", "auto", roles={"writer": "claude"})
    spec_doc = ds.document("spec")
    (tmp_path / spec_doc["path"]).write_text(
        "# Spec\n\n## Requirements\n\n- R1: Login\n\n## Acceptance criteria\n\n- R1.A1: Login works\n",
        encoding="utf-8",
    )
    spec_doc["status"] = "approved"
    docset.save(tmp_path, ds)
    ev_dir = evidence.folder(tmp_path, ds.slug)
    ev_dir.mkdir(parents=True, exist_ok=True)
    res = evidence.Results(per_test={"tests/test_login.py::test_ok": "passed"}, per_criterion={"R1.A1": "passed"}, ran_at="2026-01-01T00:00:00+00:00")
    (ev_dir / evidence.RESULTS_FILE).write_text(json.dumps(res.to_dict()), encoding="utf-8")

    rendered = pullrequest.body(tmp_path, plan_path=plan, docset=ds)
    assert "## Acceptance" in rendered
    assert "| Criterion | Check | Result |" in rendered
    assert "| R1.A1 | tests/test_login.py::test_ok | passed |" in rendered


def test_ensure_creates_when_no_open_pr(tmp_path):
    run = FakeRun([
        _proc(0, stdout="[]"),
        _proc(0, stdout="https://github.com/org/repo/pull/42\n"),
    ])
    pr = pullrequest.ensure(
        tmp_path, "relay/auth.plan", "main", "Auth Flow", "# Auth Flow\n", run=run
    )
    assert pr == pullrequest.PullRequest(number=42, url="https://github.com/org/repo/pull/42")
    assert run.calls[0] == [
        "gh", "pr", "list",
        "--head", "relay/auth.plan",
        "--base", "main",
        "--state", "open",
        "--json", "number,url",
    ]
    create_argv = run.calls[1]
    assert create_argv == [
        "gh", "pr", "create",
        "--base", "main",
        "--head", "relay/auth.plan",
        "--title", "Auth Flow",
        "--body-file", create_argv[10],
    ]
    assert run.body_contents == ["# Auth Flow\n"]
    assert not Path(create_argv[10]).exists()


def test_ensure_edits_existing_open_pr(tmp_path):
    run = FakeRun([
        _proc(0, stdout=json.dumps([{"number": 7, "url": "https://github.com/org/repo/pull/7"}])),
        _proc(0, stdout="https://github.com/org/repo/pull/7\n"),
    ])
    pr = pullrequest.ensure(
        tmp_path, "relay/auth.plan", "main", "Auth Flow", "updated body\n", run=run
    )
    assert pr == pullrequest.PullRequest(number=7, url="https://github.com/org/repo/pull/7")
    assert run.calls[0] == [
        "gh", "pr", "list",
        "--head", "relay/auth.plan",
        "--base", "main",
        "--state", "open",
        "--json", "number,url",
    ]
    edit_argv = run.calls[1]
    assert edit_argv == [
        "gh", "pr", "edit", "7",
        "--title", "Auth Flow",
        "--body-file", edit_argv[7],
    ]
    assert run.body_contents == ["updated body\n"]
    assert not Path(edit_argv[7]).exists()


@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr", "expected_state", "expected_failed"),
    [
        (
            0,
            json.dumps([
                {"name": "pytest", "state": "SUCCESS", "bucket": "pass"},
                {"name": "lint", "state": "SKIPPED", "bucket": "skipping"},
            ]),
            "",
            "passing",
            [],
        ),
        (
            1,
            json.dumps([
                {"name": "pytest", "state": "FAILURE", "bucket": "fail"},
                {"name": "lint", "state": "SUCCESS", "bucket": "pass"},
                {"name": "build", "state": "CANCELLED", "bucket": "cancel"},
            ]),
            "",
            "failing",
            ["pytest", "build"],
        ),
        (
            8,
            json.dumps([
                {"name": "pytest", "state": "IN_PROGRESS", "bucket": "pending"},
                {"name": "lint", "state": "SUCCESS", "bucket": "pass"},
            ]),
            "",
            "pending",
            [],
        ),
        (0, "[]", "", "none", []),
        (1, "", "no checks reported on the 'relay/x' branch", "none", []),
    ],
)
def test_checks_states(tmp_path, returncode, stdout, stderr, expected_state, expected_failed):
    run = FakeRun([_proc(returncode, stdout=stdout, stderr=stderr)])
    result = pullrequest.checks(tmp_path, 12, run=run)
    assert result == pullrequest.Checks(state=expected_state, failed=expected_failed)
    assert run.calls == [
        ["gh", "pr", "checks", "12", "--json", "name,state,bucket"]
    ]


def test_merge_succeeds_when_passing(tmp_path):
    run = FakeRun([
        _proc(0, stdout=json.dumps([{"name": "ci", "state": "SUCCESS", "bucket": "pass"}])),
        _proc(0, stdout="git@github.com:o/r.git"),
        _proc(0, stdout=""),
        _proc(0, stdout=json.dumps({"mergeCommit": {"oid": "abc123def456"}})),
    ])
    sha = pullrequest.merge(tmp_path, 19, run=run)
    assert sha == "abc123def456"
    assert run.calls == [
        ["gh", "pr", "checks", "19", "--json", "name,state,bucket"],
        ["git", "remote", "get-url", "origin"],
        ["gh", "pr", "merge", "19", "--merge", "--delete-branch", "--repo", "o/r"],
        ["gh", "pr", "view", "19", "--json", "mergeCommit"],
    ]


_PASSING = json.dumps([{"name": "ci", "state": "SUCCESS", "bucket": "pass"}])


@pytest.mark.parametrize(("raw_state", "merged"), [("MERGED", True), ("OPEN", False)])
def test_a_failed_merge_command_believes_github(tmp_path, raw_state, merged):
    run = FakeRun([
        _proc(0, stdout=_PASSING),
        _proc(0, stdout="git@github.com:o/r.git"),
        _proc(1, stderr="fatal: 'main' is already checked out"),
        _proc(0, stdout=json.dumps({"state": raw_state})),
        _proc(0, stdout=json.dumps({"mergeCommit": {"oid": "abc123"}})),
    ])
    if merged:
        assert pullrequest.merge(tmp_path, 19, run=run) == "abc123"
    else:
        with pytest.raises(pullrequest.PullRequestError, match="already checked out"):
            pullrequest.merge(tmp_path, 19, run=run)


def test_merge_without_checks_only_when_allowed(tmp_path):
    answers = [
        _proc(0, stdout="[]"),
        _proc(0, stdout="git@github.com:o/r.git"),
        _proc(0),
        _proc(0, stdout=json.dumps({"mergeCommit": {"oid": "abc123"}})),
    ]
    with pytest.raises(pullrequest.PullRequestError, match="checks are none"):
        pullrequest.merge(tmp_path, 19, run=FakeRun(answers[:1]))
    assert pullrequest.merge(tmp_path, 19, run=FakeRun(answers), allow_no_checks=True) == "abc123"
    failing = json.dumps([{"name": "ci", "state": "FAILURE", "bucket": "fail"}])
    with pytest.raises(pullrequest.PullRequestError, match="failing"):
        pullrequest.merge(tmp_path, 19, run=FakeRun([_proc(1, stdout=failing)]),
                          allow_no_checks=True)


def test_failed_run_reads_the_run_id_from_the_failed_check(tmp_path):
    items = [
        {"name": "lint", "bucket": "pass", "link": "https://github.com/o/r/actions/runs/1/job/2"},
        {"name": "other", "bucket": "fail", "link": "https://example.com/build/9"},
        {"name": "test", "bucket": "fail", "link": "https://github.com/o/r/actions/runs/77/job/3"},
    ]
    assert pullrequest.failed_run(tmp_path, 19, run=FakeRun([_proc(1, stdout=json.dumps(items))])) == "77"
    assert pullrequest.failed_run(
        tmp_path, 19, run=FakeRun([_proc(1, stdout=json.dumps(items[:2]))])) == ""


@pytest.mark.parametrize(
    ("returncode", "stdout", "expected_state"),
    [
        (1, json.dumps([{"name": "ci", "state": "FAILURE", "bucket": "fail"}]), "failing"),
        (8, json.dumps([{"name": "ci", "state": "PENDING", "bucket": "pending"}]), "pending"),
        (0, "[]", "none"),
    ],
)
def test_merge_refuses_unless_passing(tmp_path, returncode, stdout, expected_state):
    run = FakeRun([_proc(returncode, stdout=stdout)])
    with pytest.raises(pullrequest.PullRequestError, match=expected_state):
        pullrequest.merge(tmp_path, 19, run=run)
    assert run.calls == [
        ["gh", "pr", "checks", "19", "--json", "name,state,bucket"],
    ]


@pytest.mark.parametrize(
    ("raw_state", "expected"),
    [("OPEN", "open"), ("MERGED", "merged"), ("CLOSED", "closed")],
)
def test_state(tmp_path, raw_state, expected):
    run = FakeRun([_proc(0, stdout=json.dumps({"state": raw_state}))])
    assert pullrequest.state(tmp_path, 5, run=run) == expected
    assert run.calls == [["gh", "pr", "view", "5", "--json", "state"]]
