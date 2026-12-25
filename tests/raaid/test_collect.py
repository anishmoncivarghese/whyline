"""Tests for whyline.raaid.collect (relay pauses and review issues)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from whyline import events, ledger, paths
from whyline.raaid import collect as raaid_collect
from whyline.raaid import store
from whyline.raaid.store import Kind


def _make_state(
    *,
    task_id: str = "T-1",
    round_num: int = 1,
    paused_reason: str = "tests failed on CI",
    log_path: str = ".whyline/relay/run.log",
    plan: str = "plans/demo.plan.md",
) -> SimpleNamespace:
    return SimpleNamespace(
        task_id=task_id,
        round=round_num,
        paused_reason=paused_reason,
        log_path=log_path,
        plan=plan,
    )


def _append_handoff(
    root: Path,
    *,
    task: str,
    status: str,
    from_actor: str = "claude",
    to_actor: str = "antigravity",
    issues: list[str] | None = None,
    ts: str | None = None,
) -> dict:
    ev = events.new_event(
        events.HANDOFF,
        task=task,
        from_actor=from_actor,
        to_actor=to_actor,
        status=status,
        summary="",
        files=[],
        tests=[],
        risks=[],
        issues=issues or [],
        questions=[],
    )
    if ts is not None:
        ev["ts"] = ts
    ledger.append(paths.ledger_path(root), ev)
    return ev


def test_pause_added_once_across_two_collects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = _make_state(
        task_id="RAAID-3",
        round_num=2,
        paused_reason="first line of pause\nsecond line detail",
        log_path="/tmp/relay.log",
        plan="plans/raaid-log.plan.md",
    )
    monkeypatch.setattr("whyline_relay.state.load", lambda root: state)

    first = raaid_collect.collect(tmp_path)
    assert first.problems == []
    assert first.added[Kind.ISSUE] == 1
    assert first.closed[Kind.ISSUE] == 0

    second = raaid_collect.collect(tmp_path)
    assert second.problems == []
    assert second.added[Kind.ISSUE] == 0
    assert second.closed[Kind.ISSUE] == 0

    items = store.load(tmp_path)
    assert len(items) == 1
    item = items[0]
    assert item.kind == Kind.ISSUE
    assert item.title == "RAAID-3 paused: first line of pause"
    assert item.severity == "major"
    assert item.source == {"type": "relay-pause", "path": "/tmp/relay.log"}
    assert item.source_plan == "plans/raaid-log.plan.md"
    assert item.task == "RAAID-3"
    assert item.raised_by == "whyline"
    expected_sha = hashlib.sha1(state.paused_reason.encode("utf-8")).hexdigest()
    assert item.key == f"pause:RAAID-3:2:{expected_sha}"


def test_pause_title_truncated_to_120_chars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    long_reason = "x" * 200
    state = _make_state(task_id="T-9", round_num=1, paused_reason=long_reason)
    monkeypatch.setattr("whyline_relay.state.load", lambda root: state)

    res = raaid_collect.collect(tmp_path)
    assert res.added[Kind.ISSUE] == 1
    items = store.load(tmp_path)
    assert len(items[0].title) <= 120
    assert items[0].title.startswith("T-9 paused: ")


def test_second_pause_in_later_round_added_as_own_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state1 = _make_state(task_id="T-2", round_num=1, paused_reason="timeout")
    monkeypatch.setattr("whyline_relay.state.load", lambda root: state1)
    res1 = raaid_collect.collect(tmp_path)
    assert res1.added[Kind.ISSUE] == 1

    state2 = _make_state(task_id="T-2", round_num=2, paused_reason="timeout")
    monkeypatch.setattr("whyline_relay.state.load", lambda root: state2)
    res2 = raaid_collect.collect(tmp_path)
    assert res2.added[Kind.ISSUE] == 1

    items = store.load(tmp_path)
    assert len(items) == 2
    assert items[0].key != items[1].key


def test_pause_closed_after_task_finishes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = _make_state(task_id="T-3", round_num=1, paused_reason="needs input")
    monkeypatch.setattr("whyline_relay.state.load", lambda root: state)

    res1 = raaid_collect.collect(tmp_path)
    assert res1.added[Kind.ISSUE] == 1
    assert res1.closed[Kind.ISSUE] == 0

    # Clear the pause and record a later terminal handoff for T-3
    monkeypatch.setattr("whyline_relay.state.load", lambda root: None)
    _append_handoff(
        tmp_path,
        task="T-3",
        status="approved",
        ts="2099-01-01T00:00:00.000Z",
    )

    res2 = raaid_collect.collect(tmp_path)
    assert res2.problems == []
    assert res2.closed[Kind.ISSUE] == 1

    items = store.load(tmp_path)
    assert len(items) == 1
    assert items[0].status == "closed"
    assert items[0].outcome == "Fixed"
    assert items[0].reason == "task finished"
    assert items[0].closed_by == "whyline"


def test_issues_in_passing_round_added(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("whyline_relay.state.load", lambda root: None)
    ts = "2026-12-25T10:00:00.000Z"
    _append_handoff(
        tmp_path,
        task="T-4",
        status="approved",
        from_actor="claude",
        issues=["Minor naming nit", "Unused import in helper"],
        ts=ts,
    )

    res1 = raaid_collect.collect(tmp_path)
    assert res1.problems == []
    assert res1.added[Kind.ISSUE] == 2

    # Second collect is idempotent
    res2 = raaid_collect.collect(tmp_path)
    assert res2.added[Kind.ISSUE] == 0

    items = store.load(tmp_path)
    assert len(items) == 2
    assert [i.title for i in items] == ["Minor naming nit", "Unused import in helper"]
    for idx, item in enumerate(items, start=1):
        assert item.severity == "nit"
        assert item.source == {"type": "review"}
        assert item.raised_by == "claude"
        assert item.task == "T-4"
        assert item.key == f"review:T-4:{ts}:{idx}"


def test_sent_back_rounds_add_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("whyline_relay.state.load", lambda root: None)
    # Round 1 sent back with issues, round 2 passed cleanly
    _append_handoff(
        tmp_path,
        task="T-5",
        status="changes-requested",
        from_actor="claude",
        issues=["Fix bug A", "Add test B"],
        ts="2026-12-25T09:00:00.000Z",
    )
    _append_handoff(
        tmp_path,
        task="T-5",
        status="approved",
        from_actor="claude",
        issues=[],
        ts="2026-12-25T10:00:00.000Z",
    )
    # Another task still sent back (not passed)
    _append_handoff(
        tmp_path,
        task="T-6",
        status="rejected",
        from_actor="claude",
        issues=["Still broken"],
        ts="2026-12-25T10:05:00.000Z",
    )

    res = raaid_collect.collect(tmp_path)
    assert res.problems == []
    assert res.added[Kind.ISSUE] == 0
    assert store.load(tmp_path) == []


def test_failing_source_listed_in_problems_while_others_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(root: Path) -> None:
        raise RuntimeError("corrupt relay state")

    monkeypatch.setattr("whyline_relay.state.load", boom)
    _append_handoff(
        tmp_path,
        task="T-7",
        status="approved",
        from_actor="claude",
        issues=["Follow-up nit"],
        ts="2026-12-25T11:00:00.000Z",
    )

    res = raaid_collect.collect(tmp_path)
    assert len(res.problems) == 1
    assert "relay-pause" in res.problems[0]
    assert "corrupt relay state" in res.problems[0]
    assert res.added[Kind.ISSUE] == 1
    items = store.load(tmp_path)
    assert len(items) == 1
    assert items[0].title == "Follow-up nit"


def test_equal_time_terminal_handoff_does_not_close_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _make_state(task_id="T-8", round_num=1, paused_reason="waiting on approval")
    monkeypatch.setattr("whyline_relay.state.load", lambda root: state)

    res1 = raaid_collect.collect(tmp_path)
    assert res1.added[Kind.ISSUE] == 1
    items = store.load(tmp_path)
    assert len(items) == 1
    raised_at = items[0].raised_at

    # Equal-time terminal handoff must not close the pause (strictly later required)
    monkeypatch.setattr("whyline_relay.state.load", lambda root: None)
    _append_handoff(
        tmp_path,
        task="T-8",
        status="approved",
        ts=raised_at,
    )

    res2 = raaid_collect.collect(tmp_path)
    assert res2.problems == []
    assert res2.closed[Kind.ISSUE] == 0
    items_after = store.load(tmp_path)
    assert items_after[0].status == "open"


def test_review_uses_ledger_append_order_for_last_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("whyline_relay.state.load", lambda root: None)
    # Earlier-appended handoff has a later timestamp and no issues
    _append_handoff(
        tmp_path,
        task="T-9",
        status="changes-requested",
        from_actor="claude",
        issues=["Old issue"],
        ts="2026-12-25T12:00:00.000Z",
    )
    # Later-appended passing handoff has an earlier timestamp (e.g. clock skew)
    later_ts = "2026-12-25T11:00:00.000Z"
    _append_handoff(
        tmp_path,
        task="T-9",
        status="approved",
        from_actor="claude",
        issues=["Later-appended nit"],
        ts=later_ts,
    )

    res = raaid_collect.collect(tmp_path)
    assert res.problems == []
    assert res.added[Kind.ISSUE] == 1
    items = store.load(tmp_path)
    assert len(items) == 1
    assert items[0].title == "Later-appended nit"
    assert items[0].key == f"review:T-9:{later_ts}:1"
