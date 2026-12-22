from __future__ import annotations

import os
import subprocess
from types import SimpleNamespace

import pytest

from whyline.sdlc import docset, effort, record, workspace
from whyline.sdlc.effort import Actual
from whyline.sdlc.stages import build_counts, build_label, plan_stages, stages_line

PLAN = (
    "# Plan\n\n"
    "- [ ] T-1: Login\n  Edit `a.py`.\n  Estimate: S\n"
    "- [ ] T-2: Logout\n  Edit `b.py`.\n  estimate: m\n"
    "- [ ] T-3: Reset\n  Edit `c.py`.\n  Estimate: L\n"
    "- [ ] T-4: Audit\n  Edit `d.py`.\n"
)


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


def test_estimates_are_parsed_per_task():
    assert effort.estimates(PLAN) == {"T-1": "S", "T-2": "M", "T-3": "L"}
    assert effort.counts(PLAN) == (4, 1, 1, 1)


def test_plan_without_estimates_has_none():
    assert effort.estimates("# Plan\n\n- [ ] T-1: Login\n  Edit `a.py`.\n") == {}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "docs_root", lambda root: tmp_path)
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "a@b.c")
    git(tmp_path, "config", "user.name", "a")
    (tmp_path / "plans").mkdir()
    (tmp_path / "plans" / "login.plan.md").write_text(PLAN)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    made = docset.create(tmp_path, "Login", "small", "human", roles={"writer": "claude"})
    logs = tmp_path / ".whyline" / "relay" / "logs"
    logs.mkdir(parents=True)

    def log(name, body="", *, started):
        path = logs / name
        path.write_text(body)
        os.utime(path, (started, started))

    return tmp_path, made, log


def test_actuals_come_from_logs_and_git(repo):
    root, made, log = repo
    git(root, "commit", "-q", "--allow-empty", "-m", "feat: login (T-1)")
    end = float(git(root, "log", "-1", "--format=%ct"))
    start = end - 600
    log("T-1-1-claude-draft.log", '{"usage": {"total_tokens":100}}\n', started=start)
    log("T-1-2-codex-test.log", "tokens used\n1,200\n", started=start + 100)
    log("T-1-3-claude-draft.log", "nothing\n", started=start + 200)
    log("__plan__-1-grok-draft.log", "x", started=start)
    found = effort.actuals(root, made)
    assert set(found) == {"T-1"}
    actual = found["T-1"]
    assert (actual.rounds, actual.turns) == (2, 3)
    assert actual.tokens == 1300
    assert actual.minutes is not None and 0 <= actual.minutes <= 10


def test_task_without_a_commit_has_no_minutes_and_none_without_a_total(repo):
    root, made, log = repo
    log("T-2-1-claude-draft.log", "nothing\n", started=1000.0)
    actual = effort.actuals(root, made)["T-2"]
    assert actual.minutes is None and actual.tokens is None and actual.rounds == 1


def test_table_marks_over_and_missing_values():
    measured = {
        "T-1": Actual(rounds=2, turns=5, minutes=12, tokens=3000),
        "T-2": Actual(rounds=3, turns=7),
        "T-3": Actual(rounds=9, turns=20, minutes=60),
    }
    rows = effort.table(effort.estimates(PLAN), measured).splitlines()
    assert rows[0] == "| Task | Estimate | Rounds | Minutes | Tokens | Over |"
    assert rows[2] == "| T-1 | S | 2 | 12 | 3000 | Over |"
    assert rows[3] == "| T-2 | M | 3 | — | — | — |"
    assert rows[4] == "| T-3 | L | 9 | 60 | — | — |"
    assert len(rows) == 5  # T-4 has no estimate and no actuals, so it has no row


def test_table_without_estimates_shows_actuals_only():
    text = effort.table({}, {"T-1": Actual(rounds=4, turns=8, minutes=5)})
    assert "| T-1 | — | 4 | 5 | — | — |" in text


def test_markdown_has_totals():
    text = effort.markdown({"T-1": "S"}, {"T-1": Actual(rounds=2, turns=4, minutes=7, tokens=10)})
    assert text.startswith("## Effort\n\n| Task")
    assert "Totals: 1 tasks built, 2 rounds, 7 minutes, 10 tokens, 1 over estimate." in text


def test_build_inputs_has_an_effort_section(repo):
    root, made, log = repo
    made.build_base = git(root, "rev-parse", "HEAD")
    log("T-1-1-claude-draft.log", "x", started=1000.0)
    text = record.build_inputs(root, made).read_text(encoding="utf-8")
    assert "## Effort" in text and "| T-1 | S | 1 |" in text


def test_stages_line_shows_the_build_once_the_plan_is_approved():
    stages = plan_stages("feature", "description", brainstorm_first=False, build=True)
    assert build_label((4, 1, 1, 1)) == "Build (4 tasks: 1 S, 1 M, 1 L)"
    line = stages_line(stages, {"implementer": "claude"}, (4, 1, 1, 1))
    assert "Build (4 tasks: 1 S, 1 M, 1 L) → Test" in line and "Implement" not in line
    assert "Implement" in stages_line(stages, {})


def test_build_counts_needs_an_approved_plan():
    approved = SimpleNamespace(document=lambda kind: {"status": "approved"})
    draft = SimpleNamespace(document=lambda kind: {"status": "draft"})
    assert build_counts(approved, PLAN) == (4, 1, 1, 1)
    assert build_counts(draft, PLAN) is None
    assert build_counts(approved, None) is None
