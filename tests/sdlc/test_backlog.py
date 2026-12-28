from __future__ import annotations

import importlib
import sys
from types import SimpleNamespace

import pytest

from whyline.sdlc import backlog
from whyline.sdlc.backlog import Row

from .test_cli import docs, env  # noqa: F401


def test_round_trip(tmp_path):
    assert backlog.rows(tmp_path) == []

    first = backlog.add(
        tmp_path,
        title="Dark mode",
        outcome="Users can switch to a dark theme.",
        priority="Now",
        size="Small",
    )
    second = backlog.add(
        tmp_path,
        title="Export PDF",
        outcome="Download a PDF summary.",
    )
    assert first == Row(
        id="B1",
        title="Dark mode",
        outcome="Users can switch to a dark theme.",
        priority="Now",
        size="Small",
        source="typed",
        status="open",
    )
    assert second == Row(
        id="B2",
        title="Export PDF",
        outcome="Download a PDF summary.",
        priority="Later",
        size="Feature",
        source="typed",
        status="open",
    )
    assert backlog.rows(tmp_path) == [first, second]

    updated = backlog.update(tmp_path, "B2", status="planned:export-pdf", size="Large")
    assert updated.status == "planned:export-pdf"
    assert updated.size == "Large"
    assert backlog.rows(tmp_path)[1] == updated


def test_surrounding_text_is_kept(tmp_path):
    path = backlog.path_for(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# Our Backlog\n\n"
        "Intro paragraph written by a human.\n\n"
        "| ID | Title | Outcome | Priority | Size | Source | Status |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| B1 | Existing | Already here | Now | Small | typed | open |\n\n"
        "## Notes\n\n"
        "Footer text that must survive rewrites.\n",
        encoding="utf-8",
    )

    backlog.add(tmp_path, title="New item", outcome="Added via API", priority="Next")
    text = path.read_text(encoding="utf-8")
    assert "Intro paragraph written by a human." in text
    assert "## Notes\n\nFooter text that must survive rewrites." in text
    assert [row.id for row in backlog.rows(tmp_path)] == ["B1", "B2"]


def test_pipe_newlines_and_length_limits(tmp_path):
    long_title = "A" * 50 + " | " + "B" * 50
    long_outcome = "Line one\nLine two | " + "C" * 220

    row = backlog.add(tmp_path, title=long_title, outcome=long_outcome)
    assert "|" not in row.title
    assert "\n" not in row.title
    assert len(row.title) <= 80

    assert "|" not in row.outcome
    assert "\n" not in row.outcome
    assert len(row.outcome) <= 200

    # Reading back from disk parses cleanly as a single row.
    loaded = backlog.rows(tmp_path)
    assert loaded == [row]


def test_ids_never_reused_after_drop(tmp_path):
    b1 = backlog.add(tmp_path, title="First", outcome="One")
    b2 = backlog.add(tmp_path, title="Second", outcome="Two")
    dropped = backlog.drop(tmp_path, b2.id, "Not needed")
    assert dropped.status == "dropped"
    assert "Not needed" in dropped.outcome

    b3 = backlog.add(tmp_path, title="Third", outcome="Three")
    assert b1.id == "B1"
    assert b2.id == "B2"
    assert b3.id == "B3"


def test_move_within_and_across_priorities(tmp_path):
    b1 = backlog.add(tmp_path, title="Now 1", outcome="o1", priority="Now")
    b2 = backlog.add(tmp_path, title="Now 2", outcome="o2", priority="Now")
    b3 = backlog.add(tmp_path, title="Next 1", outcome="o3", priority="Next")
    b4 = backlog.add(tmp_path, title="Later 1", outcome="o4", priority="Later")

    assert [r.id for r in backlog.rows(tmp_path)] == [b1.id, b2.id, b3.id, b4.id]

    # Move within the same priority: B2 before B1
    backlog.move(tmp_path, b2.id, b1.id)
    assert [r.id for r in backlog.rows(tmp_path)] == [b2.id, b1.id, b3.id, b4.id]

    # Move to end of its own priority (before_id=None): B2 after B1
    backlog.move(tmp_path, b2.id, None)
    assert [r.id for r in backlog.rows(tmp_path)] == [b1.id, b2.id, b3.id, b4.id]

    # Move across priorities: B4 (Later) before B2 (Now) -> adopts Now
    moved = backlog.move(tmp_path, b4.id, b2.id)
    assert moved.priority == "Now"
    rows = backlog.rows(tmp_path)
    assert [(r.id, r.priority) for r in rows] == [
        ("B1", "Now"),
        ("B4", "Now"),
        ("B2", "Now"),
        ("B3", "Next"),
    ]


def test_from_idea_and_from_raaid_no_duplicate_source(tmp_path):
    idea = SimpleNamespace(id=42, title="Smart search", original_text="Find anything fast.")
    r1 = backlog.from_idea(tmp_path, idea)
    r2 = backlog.from_idea(tmp_path, idea)
    assert r1 == r2
    assert r1.source == "idea 42"

    raaid_item = SimpleNamespace(id="ISS-7", title="Fix login timeout", detail="Sessions drop early.")
    r3 = backlog.from_raaid(tmp_path, raaid_item)
    r4 = backlog.from_raaid(tmp_path, raaid_item)
    assert r3 == r4
    assert r3.source == "RAAID ISS-7"

    assert len(backlog.rows(tmp_path)) == 2


def test_from_raaid_unavailable_when_raaid_not_importable(monkeypatch):
    monkeypatch.setitem(sys.modules, "whyline.raaid", None)
    reloaded = importlib.reload(backlog)
    try:
        assert not hasattr(reloaded, "from_raaid")
    finally:
        monkeypatch.undo()
        importlib.reload(backlog)


def test_cli_commands_call_backlog_functions(env, capsys, monkeypatch):
    calls: list[tuple[str, tuple, dict]] = []
    sample = Row(
        id="B1",
        title="Dark mode",
        outcome="Switch theme",
        priority="Now",
        size="Small",
        source="typed",
        status="open",
    )

    def spy_rows(docs_path):
        calls.append(("rows", (docs_path,), {}))
        return [sample]

    def spy_add(docs_path, **kw):
        calls.append(("add", (docs_path,), kw))
        return sample

    def spy_update(docs_path, row_id, **kw):
        calls.append(("update", (docs_path, row_id), kw))
        return sample

    def spy_move(docs_path, row_id, before_id):
        calls.append(("move", (docs_path, row_id, before_id), {}))
        return sample

    def spy_drop(docs_path, row_id, reason):
        calls.append(("drop", (docs_path, row_id, reason), {}))
        return sample

    monkeypatch.setattr(backlog, "rows", spy_rows)
    monkeypatch.setattr(backlog, "add", spy_add)
    monkeypatch.setattr(backlog, "update", spy_update)
    monkeypatch.setattr(backlog, "move", spy_move)
    monkeypatch.setattr(backlog, "drop", spy_drop)

    assert docs("backlog", "list") == 0
    assert "B1" in capsys.readouterr().out

    assert docs("backlog", "add", "Dark mode", "--outcome", "Switch theme", "--priority", "Now", "--size", "Small") == 0
    assert "Added B1" in capsys.readouterr().out

    assert docs("backlog", "set", "B1", "priority", "Next") == 0
    assert "Updated B1" in capsys.readouterr().out

    assert docs("backlog", "move", "B1", "--before", "B2") == 0
    assert "Moved B1" in capsys.readouterr().out

    assert docs("backlog", "drop", "B1", "--reason", "Duplicate") == 0
    assert "Dropped B1" in capsys.readouterr().out

    assert [name for name, _, _ in calls] == ["rows", "add", "update", "move", "drop"]
    assert calls[1][2] == {
        "title": "Dark mode",
        "outcome": "Switch theme",
        "priority": "Now",
        "size": "Small",
    }
    assert calls[2][1] == (env, "B1") and calls[2][2] == {"priority": "Next"}
    assert calls[3][1] == (env, "B1", "B2")
    assert calls[4][1] == (env, "B1", "Duplicate")


def test_a_row_broken_by_hand_never_shares_its_id(tmp_path):
    backlog.add(tmp_path, title="One", outcome="a")
    path = backlog.path_for(tmp_path)
    path.write_text(path.read_text(encoding="utf-8") + "| B7 | a | title | with | too | many | bars | here |\n",
                    encoding="utf-8")
    assert backlog.add(tmp_path, title="Two", outcome="b").id == "B8"
