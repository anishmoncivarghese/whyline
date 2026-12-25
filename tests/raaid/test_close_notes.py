"""Tests for decisions.record_note and RAAID store.close decision recording."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from whyline import cli, decisions, ledger, paths
from whyline.raaid.store import CloseResult, Kind, add, close, load

JUDGMENT_CASES = [
    (Kind.RISK, "Accepted"),
    (Kind.ASSUMPTION, "Confirmed"),
    (Kind.ASSUMPTION, "Wrong"),
    (Kind.ACTION, "Dropped"),
    (Kind.ISSUE, "Accepted (won't fix)"),
    (Kind.DEPENDENCY, "Dropped"),
]

FACT_CASES = [
    (Kind.RISK, "Mitigated"),
    (Kind.RISK, "Happened"),
    (Kind.RISK, "No longer applies"),
    (Kind.ASSUMPTION, "No longer applies"),
    (Kind.ACTION, "Done"),
    (Kind.ISSUE, "Fixed"),
    (Kind.ISSUE, "Duplicate"),
    (Kind.DEPENDENCY, "Met"),
]

FOLLOW_UP_CASES = {
    (Kind.RISK, "Happened"): Kind.ISSUE,
    (Kind.ASSUMPTION, "Wrong"): Kind.ISSUE,
}


def test_record_note_writes_decisions_and_ledger(tmp_path: Path) -> None:
    event = decisions.record_note(
        tmp_path,
        decision="Use\nSQLite",
        because="Single\nfile",
        alternatives=[{"option": "Postgres\n", "why_not": "Too\nheavy"}],
        files=["src/db.py\n"],
        actor="you",
        role="implementer",
        task="RAAID-2",
        verdict="approved",
    )

    assert event["decision"] == "Use SQLite"
    assert event["because"] == "Single file"
    assert event["alternatives"] == [{"option": "Postgres", "why_not": "Too heavy"}]
    assert event["files"] == ["src/db.py"]
    assert event["verdict"] == "approved"

    md_entries = decisions.parse_entries(paths.decisions_path(tmp_path))
    assert len(md_entries) == 1
    assert md_entries[0]["id"] == event["id"]
    assert md_entries[0]["decision"] == "Use SQLite"
    assert md_entries[0]["because"] == "Single file"
    assert md_entries[0]["actor"] == "you"
    assert md_entries[0]["role"] == "implementer"
    assert md_entries[0]["task"] == "RAAID-2"

    ledger_entries, skipped = ledger.read_all(paths.ledger_path(tmp_path))
    assert skipped == 0
    assert len(ledger_entries) == 1
    assert ledger_entries[0]["id"] == event["id"]
    assert ledger_entries[0]["decision"] == "Use SQLite"


def test_cmd_note_records_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "n")
    assert cli.main(["init", "--no-instructions", "--no-hooks"]) == cli.EXIT_OK
    capsys.readouterr()

    rc = cli.main(
        [
            "note",
            "Keep CLI contract",
            "--because",
            "Backwards compatible",
            "--rejected",
            "Rewrite: unnecessary",
            "--file",
            "src/whyline/cli.py",
            "--actor",
            "tester",
            "--role",
            "reviewer",
            "--task",
            "RAAID-2",
        ]
    )
    assert rc == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Recorded: Keep CLI contract" in out

    md_entries = decisions.parse_entries(paths.decisions_path(tmp_path))
    assert len(md_entries) == 1
    assert md_entries[0]["decision"] == "Keep CLI contract"
    assert md_entries[0]["because"] == "Backwards compatible"
    assert md_entries[0]["alternatives"] == [{"option": "Rewrite", "why_not": "unnecessary"}]
    assert md_entries[0]["files"] == ["src/whyline/cli.py"]

    ledger_entries, skipped = ledger.read_all(paths.ledger_path(tmp_path))
    assert skipped == 0
    assert any(e.get("id") == md_entries[0]["id"] for e in ledger_entries)


@pytest.mark.parametrize(("kind", "outcome"), JUDGMENT_CASES)
def test_close_records_note_for_judgment_outcomes(
    tmp_path: Path, kind: Kind, outcome: str
) -> None:
    item = add(tmp_path, kind, "Sample title", task="TASK-7", by="claude")
    result = close(tmp_path, item.id, outcome=outcome, reason="We decided this", by="you")

    assert isinstance(result, CloseResult)
    assert result.item.status == "closed"
    assert result.item.outcome == outcome

    expected_decision = f"{item.id} {outcome}: Sample title"
    md_entries = decisions.parse_entries(paths.decisions_path(tmp_path))
    assert len(md_entries) == 1
    entry = md_entries[0]
    assert entry["decision"] == expected_decision
    assert entry["because"] == "We decided this"
    assert entry["actor"] == "you"
    assert entry["role"] == "raaid"
    assert entry["task"] == "TASK-7"

    ledger_entries, skipped = ledger.read_all(paths.ledger_path(tmp_path))
    assert skipped == 0
    assert len(ledger_entries) == 1
    assert ledger_entries[0]["id"] == entry["id"]
    assert ledger_entries[0]["decision"] == expected_decision


def test_close_note_defaults_task_to_raaid_when_item_has_no_task(tmp_path: Path) -> None:
    item = add(tmp_path, Kind.RISK, "No task risk", by="you")
    close(tmp_path, item.id, outcome="Accepted", reason="Low impact", by="you")

    md_entries = decisions.parse_entries(paths.decisions_path(tmp_path))
    assert len(md_entries) == 1
    assert md_entries[0]["task"] == "raaid"


@pytest.mark.parametrize(("kind", "outcome"), FACT_CASES)
def test_close_never_records_note_for_fact_outcomes(
    tmp_path: Path, kind: Kind, outcome: str
) -> None:
    item = add(tmp_path, kind, "Fact item", by="you")
    result = close(tmp_path, item.id, outcome=outcome, reason="Just a fact", by="you")

    assert isinstance(result, CloseResult)
    assert result.item.status == "closed"
    assert not paths.decisions_path(tmp_path).exists()
    assert not paths.ledger_path(tmp_path).exists()


@pytest.mark.parametrize(("kind", "outcome"), JUDGMENT_CASES + FACT_CASES)
def test_close_follow_up_kind_and_does_not_add_follow_up(
    tmp_path: Path, kind: Kind, outcome: str
) -> None:
    item = add(tmp_path, kind, "Check follow-up", by="you")
    result = close(tmp_path, item.id, outcome=outcome, reason="Closing", by="you")

    expected = FOLLOW_UP_CASES.get((kind, outcome))
    assert result.follow_up_kind == expected
    # close() never creates the follow-up item itself
    assert len(load(tmp_path)) == 1
