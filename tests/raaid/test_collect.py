"""Tests for whyline.raaid.collect (relay pauses and review issues)."""

from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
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


def _write_plan(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_plan_dependencies_before_and_after_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("whyline_relay.state.load", lambda root: None)
    _write_plan(
        tmp_path,
        "plans/mid.plan.md",
        "# Mid\n\n"
        "Runs after `plans/early-a.plan.md` and `plans/early-b.plan.md`, "
        "and before `plans/late-a.plan.md` and `plans/late-b.plan.md`.\n\n"
        "## Tasks\n"
        "Runs after `plans/ignored.plan.md`.\n",
    )

    deps = raaid_collect.plan_dependencies(tmp_path)
    pairs = {(d.waiter, d.target) for d in deps}
    assert pairs == {
        ("plans/mid.plan.md", "plans/early-a.plan.md"),
        ("plans/mid.plan.md", "plans/early-b.plan.md"),
        ("plans/late-a.plan.md", "plans/mid.plan.md"),
        ("plans/late-b.plan.md", "plans/mid.plan.md"),
    }
    assert all(d.line == 3 for d in deps)
    assert all(d.plan_file == d.waiter for d in deps)

    res = raaid_collect.collect(tmp_path)
    assert res.problems == []
    assert res.added[Kind.DEPENDENCY] == 4
    items = store.load(tmp_path)
    assert len(items) == 4
    by_key = {item.key: item for item in items}
    assert by_key["dep:plans/mid.plan.md:plans/early-a.plan.md"].title == (
        "plans/mid.plan.md waits for plans/early-a.plan.md"
    )
    assert by_key["dep:plans/mid.plan.md:plans/early-a.plan.md"].source == {
        "type": "plan-header",
        "path": "plans/mid.plan.md",
        "line": 3,
    }
    assert by_key["dep:plans/mid.plan.md:plans/early-a.plan.md"].source_plan == "plans/mid.plan.md"
    assert by_key["dep:plans/late-a.plan.md:plans/mid.plan.md"].source == {
        "type": "plan-header",
        "path": "plans/late-a.plan.md",
        "line": 3,
    }
    assert by_key["dep:plans/late-a.plan.md:plans/mid.plan.md"].source_plan == "plans/late-a.plan.md"


def test_same_plan_pair_found_from_both_plans_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("whyline_relay.state.load", lambda root: None)
    _write_plan(
        tmp_path,
        "plans/alpha.plan.md",
        "# Alpha\n\nRuns after `plans/zero.plan.md`, and before `plans/beta.plan.md`.\n\n## Tasks\n",
    )
    _write_plan(
        tmp_path,
        "plans/beta.plan.md",
        "# Beta\n\n\nRuns after `plans/alpha.plan.md`.\n\n## Tasks\n",
    )

    deps = raaid_collect.plan_dependencies(tmp_path)
    alpha_beta = [
        d for d in deps if d.waiter == "plans/beta.plan.md" and d.target == "plans/alpha.plan.md"
    ]
    assert len(alpha_beta) == 1
    assert alpha_beta[0].plan_file == "plans/beta.plan.md"
    assert alpha_beta[0].line == 4

    res1 = raaid_collect.collect(tmp_path)
    assert res1.problems == []
    assert res1.added[Kind.DEPENDENCY] == 2  # alpha->zero and beta->alpha

    res2 = raaid_collect.collect(tmp_path)
    assert res2.added[Kind.DEPENDENCY] == 0

    items = store.load(tmp_path)
    beta_items = [i for i in items if i.key == "dep:plans/beta.plan.md:plans/alpha.plan.md"]
    assert len(beta_items) == 1
    assert beta_items[0].source == {
        "type": "plan-header",
        "path": "plans/beta.plan.md",
        "line": 4,
    }


def test_needs_package_met_unmet_and_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.metadata

    monkeypatch.setattr("whyline_relay.state.load", lambda root: None)
    _write_plan(
        tmp_path,
        "plans/pkg.plan.md",
        "# Pkg\n"
        "needs: metpkg >= 2.2\n"
        "needs: oldpkg >= 2.10\n"
        "needs: missingpkg >= 1.0\n"
        "## Tasks\n"
        "needs: ignoredpkg >= 1.0\n",
    )

    versions = {"metpkg": "2.10.0", "oldpkg": "2.2.0"}

    def fake_version(name: str) -> str:
        if name not in versions:
            raise importlib.metadata.PackageNotFoundError(name)
        return versions[name]

    monkeypatch.setattr(importlib.metadata, "version", fake_version)

    res1 = raaid_collect.collect(tmp_path)
    assert res1.problems == []
    assert res1.added[Kind.DEPENDENCY] == 3
    assert res1.closed[Kind.DEPENDENCY] == 1

    items = {i.key: i for i in store.load(tmp_path)}
    met_item = items["dep:plans/pkg.plan.md:metpkg >= 2.2"]
    assert met_item.status == "closed"
    assert met_item.outcome == "Met"
    assert met_item.closed_by == "whyline"

    unmet_item = items["dep:plans/pkg.plan.md:oldpkg >= 2.10"]
    assert unmet_item.status == "open"

    missing_item = items["dep:plans/pkg.plan.md:missingpkg >= 1.0"]
    assert missing_item.status == "open"

    # Second collect is idempotent
    res2 = raaid_collect.collect(tmp_path)
    assert res2.added[Kind.DEPENDENCY] == 0
    assert res2.closed[Kind.DEPENDENCY] == 0


def test_done_plan_closes_dependency_as_met(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("whyline_relay.state.load", lambda root: None)
    _write_plan(
        tmp_path,
        "plans/waiter.plan.md",
        "# Waiter\nRuns after `plans/target.plan.md`.\n## Tasks\n",
    )

    res1 = raaid_collect.collect(tmp_path)
    assert res1.added[Kind.DEPENDENCY] == 1
    assert res1.closed[Kind.DEPENDENCY] == 0
    assert store.load(tmp_path)[0].status == "open"

    _write_plan(tmp_path, "plans/done/target.plan.md", "# Target\n")

    res2 = raaid_collect.collect(tmp_path)
    assert res2.problems == []
    assert res2.added[Kind.DEPENDENCY] == 0
    assert res2.closed[Kind.DEPENDENCY] == 1

    item = store.load(tmp_path)[0]
    assert item.status == "closed"
    assert item.outcome == "Met"
    assert item.closed_by == "whyline"


def test_prd_wait_added_and_closed_when_claim_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from whyline.sdlc import docset, product

    monkeypatch.setattr("whyline_relay.state.load", lambda root: None)

    holder_set = docset.create(
        tmp_path, "Alpha", size=docset.Size.FEATURE, mode=docset.Mode.AUTO, prd_mode=docset.PrdMode.UPDATE, roles={}
    )
    waiting_set = docset.create(
        tmp_path, "Beta", size=docset.Size.FEATURE, mode=docset.Mode.AUTO, prd_mode=docset.PrdMode.UPDATE, roles={}
    )
    no_prd_set = docset.create(
        tmp_path, "Gamma", size=docset.Size.FEATURE, mode=docset.Mode.AUTO, prd_mode=docset.PrdMode.NONE, roles={}
    )
    approved_prd_set = docset.create(
        tmp_path, "Delta", size=docset.Size.FEATURE, mode=docset.Mode.AUTO, prd_mode=docset.PrdMode.UPDATE, roles={}
    )
    delta_prd = approved_prd_set.document("prd")
    assert delta_prd is not None
    delta_prd["status"] = docset.Status.APPROVED.value
    docset.save(tmp_path, approved_prd_set)

    assert no_prd_set.slug == "gamma"
    assert product.claim_update(tmp_path, holder_set.slug) is True

    res1 = raaid_collect.collect(tmp_path)
    assert res1.problems == []
    assert res1.added[Kind.DEPENDENCY] == 1
    assert res1.closed[Kind.DEPENDENCY] == 0

    items = store.load(tmp_path)
    assert len(items) == 1
    item = items[0]
    assert item.kind == Kind.DEPENDENCY
    assert item.title == f"{waiting_set.slug} waits for {holder_set.slug}'s PRD update"
    assert item.key == f"dep:prd:{waiting_set.slug}:{holder_set.slug}"
    assert item.set == waiting_set.slug
    assert item.raised_by == "whyline"
    assert item.status == "open"

    # Release the claim -> closed as Met
    product.release_update(tmp_path, holder_set.slug)

    res2 = raaid_collect.collect(tmp_path)
    assert res2.problems == []
    assert res2.added[Kind.DEPENDENCY] == 0
    assert res2.closed[Kind.DEPENDENCY] == 1

    closed_item = store.load(tmp_path)[0]
    assert closed_item.status == "closed"
    assert closed_item.outcome == "Met"
    assert closed_item.closed_by == "whyline"


def _write_file(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_docset_risks_and_assumptions_added_once_and_not_applicable_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from whyline.sdlc import docset

    monkeypatch.setattr("whyline_relay.state.load", lambda root: None)

    ds = docset.create(
        tmp_path,
        "Widget",
        size=docset.Size.FEATURE,
        mode=docset.Mode.HUMAN,
        prd_mode=docset.PrdMode.NEW,
        roles={"writer": "claude"},
    )
    spec_doc = ds.document("spec")
    assert spec_doc is not None
    spec_doc["status"] = docset.Status.APPROVED.value
    spec_doc["written_by"] = "alice"
    docset.save(tmp_path, ds)

    _write_file(
        tmp_path,
        spec_doc["path"],
        "# Widget spec\n\n"
        "## Risks\n"
        "- Latency spike under burst load\n"
        "- Not applicable — no external database\n"
        "\n"
        "## Assumptions\n"
        "- Users have Python 3.11+\n",
    )
    # Unapproved PRD should add nothing
    prd_doc = ds.document("prd")
    assert prd_doc is not None
    _write_file(
        tmp_path,
        prd_doc["path"],
        "# Widget PRD\n\n## Risks\n- Draft risk should be ignored\n",
    )

    res1 = raaid_collect.collect(tmp_path)
    assert res1.problems == []
    assert res1.added[Kind.RISK] == 1
    assert res1.added[Kind.ASSUMPTION] == 1

    res2 = raaid_collect.collect(tmp_path)
    assert res2.problems == []
    assert res2.added[Kind.RISK] == 0
    assert res2.added[Kind.ASSUMPTION] == 0

    items = store.load(tmp_path)
    assert len(items) == 2
    by_kind = {i.kind: i for i in items}

    risk = by_kind[Kind.RISK]
    risk_text = "Latency spike under burst load"
    assert risk.title == risk_text
    assert risk.key == f"doc:widget:spec:risks:{hashlib.sha1(risk_text.encode('utf-8')).hexdigest()}"
    assert risk.source == {"type": "docs", "path": spec_doc["path"], "line": 4}
    assert risk.set == "widget"
    assert risk.raised_by == "alice"

    asm = by_kind[Kind.ASSUMPTION]
    asm_text = "Users have Python 3.11+"
    assert asm.title == asm_text
    assert asm.key == f"doc:widget:spec:assumptions:{hashlib.sha1(asm_text.encode('utf-8')).hexdigest()}"
    assert asm.source == {"type": "docs", "path": spec_doc["path"], "line": 8}
    assert asm.set == "widget"
    assert asm.raised_by == "alice"


def test_docset_fresh_eyes_findings_severities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from whyline.sdlc import docset

    monkeypatch.setattr("whyline_relay.state.load", lambda root: None)

    ds = docset.create(
        tmp_path,
        "Finder",
        size=docset.Size.SMALL,
        mode=docset.Mode.HUMAN,
        roles={"writer": "claude"},
    )
    spec_doc = ds.document("spec")
    assert spec_doc is not None
    spec_doc["status"] = docset.Status.APPROVED.value
    spec_doc["version"] = 2
    docset.save(tmp_path, ds)

    _write_file(
        tmp_path,
        f"docs/sdlc/{ds.slug}/reviews/spec-v2.md",
        "Blockers: 1 · Major: 1 · Nits: 1 · Not run: none · Reviewer: codex\n\n"
        "## Blockers\n\n"
        "- Auth — Missing token check — Add token validation (lenses: security)\n\n"
        "## Major\n\n"
        "- Retry — No backoff on 503 — Add exponential backoff (lenses: reliability)\n\n"
        "## Nits\n\n"
        "- Intro — Minor typo — Fix spelling (lenses: clarity)\n",
    )

    res1 = raaid_collect.collect(tmp_path)
    assert res1.problems == []
    assert res1.added[Kind.RISK] == 2

    res2 = raaid_collect.collect(tmp_path)
    assert res2.added[Kind.RISK] == 0

    items = store.load(tmp_path)
    assert len(items) == 2
    by_key = {i.key: i for i in items}

    blocker = by_key["finding:finder:spec:2:1"]
    assert blocker.kind == Kind.RISK
    assert blocker.severity == "high"
    assert blocker.source["type"] == "docs"
    assert blocker.set == "finder"
    assert blocker.raised_by == "codex"

    major = by_key["finding:finder:spec:2:2"]
    assert major.kind == Kind.RISK
    assert major.severity == "medium"
    assert major.source["type"] == "docs"
    assert major.set == "finder"


def test_docset_build_record_known_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from whyline.sdlc import docset

    monkeypatch.setattr("whyline_relay.state.load", lambda root: None)

    ds = docset.create(
        tmp_path,
        "Builder",
        size=docset.Size.SMALL,
        mode=docset.Mode.HUMAN,
        roles={"writer": "claude"},
    )
    br_doc = ds.document("build-record")
    assert br_doc is not None
    _write_file(
        tmp_path,
        br_doc["path"],
        "# Build record\n\n"
        "## Known gaps\n"
        "- R-1: Export CSV — not run\n"
        "- R-2: Retry queue — failed\n"
        "- Not applicable — R-3 out of scope\n",
    )

    res1 = raaid_collect.collect(tmp_path)
    assert res1.problems == []
    assert res1.added[Kind.ISSUE] == 2

    res2 = raaid_collect.collect(tmp_path)
    assert res2.added[Kind.ISSUE] == 0

    items = store.load(tmp_path)
    by_key = {i.key: i for i in items}
    assert set(by_key) == {"gap:builder:R-1", "gap:builder:R-2"}
    for item in items:
        assert item.kind == Kind.ISSUE
        assert item.severity == "major"
        assert item.source["type"] == "docs"
        assert item.set == "builder"


def test_docset_actions_and_their_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from whyline.sdlc import docset

    monkeypatch.setattr("whyline_relay.state.load", lambda root: None)

    # Set 1: approved test plan with manual + auto tests, doc in review, and open PR
    ds1 = docset.create(
        tmp_path,
        "Launch",
        size=docset.Size.SMALL,
        mode=docset.Mode.HUMAN,
        roles={"writer": "claude"},
    )
    plan_doc = ds1.document("plan")
    spec_doc = ds1.document("spec")
    assert plan_doc is not None and spec_doc is not None
    plan_doc["status"] = docset.Status.APPROVED.value
    spec_doc["status"] = docset.Status.IN_REVIEW.value
    spec_doc["version"] = 1
    ds1.pr_url = "https://github.com/org/repo/pull/99"
    docset.save(tmp_path, ds1)

    _write_file(
        tmp_path,
        f"plans/{ds1.slug}.tests.md",
        "# Tests\n\n"
        "- [ ] TP-1: Automated smoke\n"
        "  covers: T-1\n"
        "  kind: auto\n"
        "- [ ] TP-2: Manual keyboard check\n"
        "  covers: T-1\n"
        "  kind: manual\n"
        "- [ ] TP-3: Manual dark mode check\n"
        "  covers: T-1\n"
        "  kind: manual\n",
    )

    # Set 2: another set with a doc in review that will be stopped
    ds2 = docset.create(
        tmp_path,
        "Paused Set",
        size=docset.Size.SMALL,
        mode=docset.Mode.HUMAN,
        roles={"writer": "claude"},
    )
    spec2 = ds2.document("spec")
    assert spec2 is not None
    spec2["status"] = docset.Status.IN_REVIEW.value
    spec2["version"] = 1
    docset.save(tmp_path, ds2)

    res1 = raaid_collect.collect(tmp_path)
    assert res1.problems == []
    # 2 manual tests + 2 review-wait + 1 pr = 5 actions
    assert res1.added[Kind.ACTION] == 5

    # Idempotent on second collect
    res2 = raaid_collect.collect(tmp_path)
    assert res2.added[Kind.ACTION] == 0
    assert res2.closed[Kind.ACTION] == 0

    items = {i.key: i for i in store.load(tmp_path)}
    assert "manual:launch:TP-1" not in items  # auto test skipped
    assert items["manual:launch:TP-2"].source["type"] == "docs"
    assert items["manual:launch:TP-3"].source["type"] == "docs"
    assert items["review-wait:launch:spec:1"].title == "Review the spec for Launch"
    assert items["review-wait:paused-set:spec:1"].title == "Review the spec for Paused Set"
    assert items["pr:launch"].title == "Merge or close https://github.com/org/repo/pull/99"
    assert items["pr:launch"].source["type"] == "docs"

    # Now: TP-2 passes in build-inputs.md, Launch spec v1 is approved, Paused Set is stopped
    _write_file(
        tmp_path,
        f"docs/sdlc/{ds1.slug}/build-inputs.md",
        "# Build inputs: Launch\n\n"
        "## Test scenarios\n\n"
        "- TP-2: Manual keyboard check — passed\n"
        "- TP-3: Manual dark mode check — failed\n",
    )
    spec_doc["status"] = docset.Status.APPROVED.value
    docset.save(tmp_path, ds1)

    ds2.state = "stopped"
    docset.save(tmp_path, ds2)

    res3 = raaid_collect.collect(tmp_path)
    assert res3.problems == []
    assert res3.closed[Kind.ACTION] == 3

    after = {i.key: i for i in store.load(tmp_path)}
    assert after["manual:launch:TP-2"].status == "closed"
    assert after["manual:launch:TP-2"].outcome == "Done"
    assert after["manual:launch:TP-2"].closed_by == "whyline"

    assert after["manual:launch:TP-3"].status == "open"

    assert after["review-wait:launch:spec:1"].status == "closed"
    assert after["review-wait:launch:spec:1"].outcome == "Done"
    assert after["review-wait:launch:spec:1"].closed_by == "whyline"

    assert after["review-wait:paused-set:spec:1"].status == "closed"
    assert after["review-wait:paused-set:spec:1"].outcome == "Dropped"
    assert after["review-wait:paused-set:spec:1"].closed_by == "whyline"

    # PR action is never auto-closed (closed only by user)
    assert after["pr:launch"].status == "open"


def test_stopping_a_set_drops_its_review_action_and_resuming_reopens_it(tmp_path, monkeypatch):
    from whyline.sdlc import docset, guard, review, runner

    monkeypatch.setattr(guard, "check", lambda root: "")
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"],
                 ["config", "user.name", "T"], ["commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
    ds = docset.create(tmp_path, "Paused Set", size=docset.Size.SMALL,
                       mode=docset.Mode.HUMAN, roles={"writer": "claude"})
    spec = ds.document("spec")
    spec["status"] = docset.Status.IN_REVIEW.value
    spec["version"] = 1
    docset.save(tmp_path, ds)

    def action():
        result = raaid_collect.collect(tmp_path)
        assert result.problems == []
        found = [i for i in store.load(tmp_path) if i.key == f"review-wait:{ds.slug}:spec:1"]
        assert len(found) == 1
        return found[0]

    assert action().status == "open"
    review.stop(tmp_path, ds.slug)
    assert (action().status, action().outcome) == ("closed", "Dropped")

    runner.run(tmp_path, ds.slug)
    assert docset.load(tmp_path, ds.slug).state == ""
    assert action().status == "open"
