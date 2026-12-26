"""Tests for whyline.raaid.store."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from whyline.raaid import store
from whyline.raaid.store import (
    FIX_LABELS,
    Item,
    Kind,
    SOURCE_LABELS,
    add,
    close,
    display_status,
    edit,
    load,
    load_problems,
    log_path,
    reopen,
    set_fix,
    source_label,
    tick,
    untick,
)


def test_add_numbering_per_kind_and_defaults(tmp_path: Path) -> None:
    r1 = add(tmp_path, Kind.RISK, "First risk", by="you")
    r2 = add(tmp_path, "risk", "Second risk", severity="high", by="claude")
    a1 = add(tmp_path, Kind.ASSUMPTION, "First assumption", by="claude")
    act1 = add(tmp_path, Kind.ACTION, "First action", by="you")
    i1 = add(tmp_path, Kind.ISSUE, "First issue", by="you")
    d1 = add(tmp_path, Kind.DEPENDENCY, "First dep", by="whyline")

    assert r1.id == "RSK-1" and r1.severity == "medium" and r1.source == {"type": "you"}
    assert r2.id == "RSK-2" and r2.severity == "high" and r2.source == {"type": "agent"}
    assert a1.id == "ASM-1" and a1.severity is None
    assert act1.id == "ACT-1" and act1.severity is None
    assert i1.id == "ISS-1" and i1.severity == "major"
    assert d1.id == "DEP-1" and d1.severity is None

    assert [k.prefix for k in Kind] == ["RSK", "ASM", "ACT", "ISS", "DEP"]
    assert [k.label for k in Kind] == ["Risk", "Assumption", "Action", "Issue", "Dependency"]


def test_key_dedupe_open_and_closed(tmp_path: Path) -> None:
    first = add(tmp_path, Kind.ISSUE, "Dup me", key="gh:org/repo#1", by="github")
    again_open = add(tmp_path, Kind.ISSUE, "Different title", key="gh:org/repo#1", by="github")
    assert again_open.id == first.id
    assert again_open.title == "Dup me"

    lines_before_close = log_path(tmp_path).read_text(encoding="utf-8").splitlines()
    assert len(lines_before_close) == 1

    close(tmp_path, first.id, outcome="Fixed", reason="Patched", by="you")
    lines_after_close = log_path(tmp_path).read_text(encoding="utf-8").splitlines()
    assert len(lines_after_close) == 2

    again_closed = add(tmp_path, Kind.ISSUE, "Re-imported", key="gh:org/repo#1", by="github")
    assert again_closed.id == first.id
    assert again_closed.status == "closed"
    assert len(log_path(tmp_path).read_text(encoding="utf-8").splitlines()) == 2


def test_task_to_plan_lookup(tmp_path: Path) -> None:
    (tmp_path / "plans").mkdir()
    (tmp_path / "plans" / "done").mkdir()
    (tmp_path / "plans" / "active.plan.md").write_text(
        "# Active\n\n- [ ] ACT-42: Do thing\n", encoding="utf-8"
    )
    (tmp_path / "plans" / "done" / "finished.plan.md").write_text(
        "# Done\n\n- [x] OLD-9: Done thing\n", encoding="utf-8"
    )

    from_active = add(tmp_path, Kind.ASSUMPTION, "From active", task="ACT-42", by="claude")
    from_done = add(tmp_path, Kind.ASSUMPTION, "From done", task="OLD-9", by="claude")
    explicit = add(
        tmp_path,
        Kind.ASSUMPTION,
        "Explicit plan",
        task="ACT-42",
        source_plan="plans/custom.plan.md",
        by="claude",
    )
    unknown = add(tmp_path, Kind.ASSUMPTION, "Unknown task", task="NOPE-1", by="claude")

    assert from_active.source_plan == "plans/active.plan.md"
    assert from_done.source_plan == "plans/done/finished.plan.md"
    assert explicit.source_plan == "plans/custom.plan.md"
    assert unknown.source_plan is None


def test_edit_close_reopen_events_and_refusals(tmp_path: Path) -> None:
    item = add(tmp_path, Kind.RISK, "Original", detail="d1", by="you")
    edited = edit(tmp_path, item.id, title="Updated", detail="d2", severity="high", by="you")
    assert edited.title == "Updated"
    assert edited.detail == "d2"
    assert edited.severity == "high"
    assert len(edited.history) == 2

    with pytest.raises(ValueError, match="Invalid outcome"):
        close(tmp_path, item.id, outcome="Fixed", reason="wrong kind", by="you")

    with pytest.raises(ValueError, match="Reason is required"):
        close(tmp_path, item.id, outcome="Mitigated", reason="   ", by="you")

    with pytest.raises(ValueError, match="already open"):
        reopen(tmp_path, item.id, reason="not closed", by="you")

    closed = close(tmp_path, item.id, outcome="Mitigated", reason="Added guard", by="you").item
    assert closed.status == "closed"
    assert closed.outcome == "Mitigated"
    assert closed.reason == "Added guard"
    assert closed.closed_by == "you"
    assert closed.closed_at

    reopened = reopen(tmp_path, item.id, reason="Regressed", by="you")
    assert reopened.status == "open"
    assert reopened.outcome is None
    assert reopened.closed_by is None
    assert reopened.reason == "Regressed"
    assert len(reopened.history) == 4


def test_merge_suffix_and_next_number(tmp_path: Path) -> None:
    path = log_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    events = [
        {"v": 1, "event": "add", "id": "ISS-7", "at": "2026-12-20T00:00:00+00:00", "by": "you", "kind": "issue", "title": "First 7"},
        {"v": 1, "event": "add", "id": "ISS-7", "at": "2026-12-20T00:01:00+00:00", "by": "claude", "kind": "issue", "title": "Second 7"},
        {"v": 1, "event": "add", "id": "ISS-7", "at": "2026-12-20T00:02:00+00:00", "by": "grok", "kind": "issue", "title": "Third 7"},
    ]
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    items = load(tmp_path)
    assert [i.id for i in items] == ["ISS-7", "ISS-7b", "ISS-7c"]
    assert [i.title for i in items] == ["First 7", "Second 7", "Third 7"]

    nxt = add(tmp_path, Kind.ISSUE, "After merge", by="you")
    assert nxt.id == "ISS-8"


def test_bad_line_skipped_and_counted(tmp_path: Path) -> None:
    add(tmp_path, Kind.ACTION, "Good one", by="you")
    with log_path(tmp_path).open("a", encoding="utf-8") as fh:
        fh.write("not valid json\n")
        fh.write('{"v":1,"event":"unknown","id":"ACT-99"}\n')
    add(tmp_path, Kind.ACTION, "Good two", by="you")

    items = load(tmp_path)
    assert [i.id for i in items] == ["ACT-1", "ACT-2"]
    assert load_problems(tmp_path) == 2


def test_gitattributes_has_union_merge() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    content = (repo_root / ".gitattributes").read_text(encoding="utf-8")
    assert ".whyline/raaid.jsonl merge=union" in content.splitlines()


def test_tick_untick_refusals_and_re_tick_from_fix_failed(tmp_path: Path) -> None:
    issue = add(tmp_path, Kind.ISSUE, "Fixable issue", by="you")
    action = add(tmp_path, Kind.ACTION, "Fixable action", by="you")
    risk = add(tmp_path, Kind.RISK, "A risk", by="you")
    assumption = add(tmp_path, Kind.ASSUMPTION, "An assumption", by="you")
    dep = add(tmp_path, Kind.DEPENDENCY, "A dep", by="you")

    # Non-issue/action refusals with exact message
    for item, kind_name in ((risk, "risk"), (assumption, "assumption"), (dep, "dependency")):
        with pytest.raises(
            ValueError,
            match=f"Only issues and actions can be fixed; a {kind_name} is a judgment, not a ticket",
        ):
            tick(tmp_path, item.id, by="you")

    # Closed item refusal
    closed_issue = add(tmp_path, Kind.ISSUE, "Already closed", by="you")
    close(tmp_path, closed_issue.id, outcome="Fixed", reason="Done", by="you")
    with pytest.raises(ValueError, match="closed"):
        tick(tmp_path, closed_issue.id, by="you")

    # Untick refusal when not to_fix
    with pytest.raises(ValueError, match="not To fix"):
        untick(tmp_path, issue.id, by="you")

    # Tick and untick happy path
    ticked = tick(tmp_path, issue.id, by="you")
    assert ticked.fix_status == "to_fix"
    assert ticked.ticked_by == "you"
    assert ticked.ticked_at

    unticked = untick(tmp_path, issue.id, by="you")
    assert unticked.fix_status == "none"

    # Tick again, then move through planned / fixing / fix_ready (each refuses tick and untick)
    tick(tmp_path, issue.id, by="you")
    for status in ("planned", "fixing", "fix_ready"):
        set_fix(tmp_path, issue.id, status=status, plan="raaid-fix-2026-12-25")
        with pytest.raises(ValueError, match="already"):
            tick(tmp_path, issue.id, by="you")
        with pytest.raises(ValueError, match="not To fix"):
            untick(tmp_path, issue.id, by="you")

    # From fix_failed, ticking again is allowed
    failed = set_fix(tmp_path, issue.id, status="fix_failed", reason="Guard refused")
    assert failed.fix_status == "fix_failed"
    assert failed.fix_reason == "Guard refused"
    reticked = tick(tmp_path, issue.id, by="you")
    assert reticked.fix_status == "to_fix"

    # Action can also be ticked
    ticked_action = tick(tmp_path, action.id, by="you")
    assert ticked_action.fix_status == "to_fix"


def test_set_fix_refuses_to_fix_and_close_preserves_fix_fields(tmp_path: Path) -> None:
    issue = add(tmp_path, Kind.ISSUE, "Bug", by="you")
    with pytest.raises(ValueError, match="to_fix"):
        set_fix(tmp_path, issue.id, status="to_fix")

    tick(tmp_path, issue.id, by="you")
    set_fix(tmp_path, issue.id, status="fix_ready", plan="raaid-fix-2026-12-25", reason="PR ready")
    closed = close(tmp_path, issue.id, outcome="Fixed", reason="Merged PR #1", by="whyline").item

    assert closed.status == "closed"
    assert closed.fix_status == "fix_ready"
    assert closed.fix_plan == "raaid-fix-2026-12-25"
    assert closed.fix_reason == "PR ready"
    assert closed.ticked_by == "you"


def test_display_status_and_source_labels() -> None:
    base = Item(id="ISS-1", kind=Kind.ISSUE, title="T")
    assert display_status(base) == "Open"

    for fix_status, expected in FIX_LABELS.items():
        item = Item(id="ISS-1", kind=Kind.ISSUE, title="T", status="open", fix_status=fix_status)
        assert display_status(item) == (expected if expected else "Open")

    closed = Item(id="ISS-1", kind=Kind.ISSUE, title="T", status="closed", fix_status="fix_ready")
    assert display_status(closed) == "Closed"

    assert SOURCE_LABELS == {
        "you": "You",
        "agent": "Agent",
        "relay-pause": "Relay",
        "review": "Relay",
        "plan-header": "Plan header",
        "docs": "Docs",
        "github": "GitHub",
        "self-check": "Self-check",
    }
    assert source_label({"type": "github"}) == "GitHub"
    assert source_label({"type": "something-else"}) == "Other"
    assert source_label(None) == "Other"


def _repo(root: Path) -> None:
    for args in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "T"],
                 ["commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def test_commit_log_commits_only_the_log(tmp_path: Path) -> None:
    _repo(tmp_path)
    assert store.commit_log(tmp_path) is False  # no log yet
    add(tmp_path, Kind.RISK, "First risk", by="you")
    (tmp_path / "work.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "work.py")

    assert store.commit_log(tmp_path) is True
    assert _git(tmp_path, "show", "--name-only", "--format=", "HEAD").split() == [".whyline/raaid.jsonl"]
    assert _git(tmp_path, "status", "--porcelain").split() == ["A", "work.py"]
    assert store.commit_log(tmp_path) is False  # nothing new


def test_commit_log_outside_a_repository_is_quiet(tmp_path: Path) -> None:
    add(tmp_path, Kind.RISK, "First risk", by="you")
    assert store.commit_log(tmp_path) is False
